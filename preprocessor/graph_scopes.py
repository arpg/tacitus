#!/usr/bin/env python3
"""The Microsoft Graph permissions Tacitus uses, and what the saved
sign-in carries beyond them.

What the code asks for. graph_client asks for a fixed list: SCOPES, or the
GRAPH_SCOPES setting, or the published app's set for the mode
(published_apps.GRAPH_SCOPES_BY_PROFILE), and Chat.Read on its own for
Teams chats. The silent sign-in passes that list, never what the cache
holds; the confidential setup asks once for `.default` to learn what the
app grants (graph_client.setup_confidential_and_align). NEEDED is every
permission a verb uses, with what uses it; SIGN_IN the ones MSAL adds to
every sign-in. PLANNED are read-only ones a planned feature will use (the
people store's directory reads), asked for by nothing yet; People.Read and
Chat.Read are among them and already in use.

Why a saved sign-in carries more. Microsoft's sign-in service puts in each
token every permission the user or an administrator has granted that app,
not only the ones the request named, and MSAL keeps that granted list as
the cache entry's `target`. So the list is set where the app's
permissions are granted: an app registration's consented permissions, or,
for Microsoft Graph PowerShell's client (graph_client's fallback when no
app is configured), every permission anyone in the organization granted
that tool. Tacitus's request cannot narrow it.

Reading the cache (cache_entries). Only each entry's `target` and
`client_id` are read; a token itself (`secret`) is dropped as the JSON is
parsed, nothing is decoded and nothing is sent. Owner process only: the
resident cannot read the cache, and these checks never try.

The doctor's row (doctor_row): PASS when the cache carries nothing outside
NEEDED, SIGN_IN and PLANNED (the planned ones counted apart); a WARN,
never a FAIL, otherwise, with counts by kind and never a permission's
name, so `--share` prints the same line. The names stay on the owner's
machine: `graph_scopes.py report`.

    graph_scopes.py report [--json]   the permissions by name (owner only)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

try:
    from . import owner_trust as _ot
except ImportError:  # run from preprocessor/
    import owner_trust as _ot

# Each permission a verb uses, and what uses it.
NEEDED = {
    "Mail.Read": "reading mail",
    "Mail.ReadWrite": "drafts, filing and categories",
    "Mail.Send": "the Send button",
    "Calendars.Read": "the calendar, in a read-only install",
    "Calendars.ReadBasic": "other people's free time",
    "Calendars.ReadWrite": "the Create button and holds",
    "MailboxSettings.Read": "the time zone and working hours",
    "Tasks.ReadWrite": "Microsoft To Do lists (create-todo)",
    "People.Read": "a person's address by name (resolve-contact) or by id (Teams keep rules)",
    "Chat.Read": "Teams chats in the briefing, on a token of its own",
    "Chat.ReadWrite": "the Send button on a Teams message, on a token of its own",
    "User.Read": "the sign-in: the account's own name",
}
SIGN_IN = ("openid", "profile", "offline_access", "email")
# Read-only permissions a planned feature will use; nothing asks for them yet.
PLANNED = {
    "User.ReadBasic.All": "the people store: a directory user's name and address",
    "User.Read.All": "the people store: a directory user's department and title",
    "People.Read": "the people store: the people the owner works with most",
    "Contacts.Read": "the people store: the owner's own Outlook contacts",
    "Chat.Read": "the people store: the members of the owner's Teams chats",
}

# The kinds the doctor counts, in its order, and the words it uses.
KINDS = ("directory", "policy", "roles", "devices", "security", "other")
KIND_WORDS = {
    "directory": "the directory (people, groups, apps)",
    "policy": "sign-in and security policy",
    "roles": "admin roles and grants",
    "devices": "devices",
    "security": "security alerts and logs",
    "other": "other areas",
}
_KIND_PREFIXES = (
    ("roles", ("rolemanagement", "roleassignmentschedule", "roleeligibilityschedule", "privilegedaccess",
               "privilegedassignmentschedule", "privilegedeligibilityschedule", "approleassignment",
               "delegatedpermissiongrant")),
    ("policy", ("policy.", "conditionalaccess", "authenticationcontext", "userauthenticationmethod",
                "identityprovider", "identityuserflow", "trustframeworkkeyset", "accessreview",
                "entitlementmanagement", "agreement", "consentrequest")),
    ("devices", ("device.", "devicemanagement", "devicelocalcredential", "bitlockerkey")),
    ("security", ("security", "threat", "auditlog", "identityrisk", "informationprotection", "ediscovery")),
    ("directory", ("directory.", "user.", "user-", "group.", "groupmember.", "application.",
                   "administrativeunit.", "organization.", "domain.", "orgcontact.", "serviceprincipal",
                   "customsecattribute")),
)
_WRITE_WORDS = ("write", "accessasuser", "manage", "fullcontrol", "send", "invite", "revoke",
                "enabledisable", "create", "delete", "approve")

# The resources whose scopes are Graph's: no prefix, Graph's address, or
# Graph's application id.
_GRAPH_PREFIXES = ("https://graph.microsoft.com/", "00000003-0000-0000-c000-000000000000/")
GRAPH_POWERSHELL_CLIENT_ID = "14d82eec-204b-4c2f-b7e8-296a70dab67e"
DOC = "docs/AUTHENTICATION.md 'Permissions the saved sign-in carries'"


def cache_path() -> Path:
    """graph_client's MSAL token cache (graph_client.CACHE_FILE), under the
    EA tree."""
    return _ot.ea_dir() / "auth" / "msal_token_cache.json"


def cache_entries(text: str) -> list[tuple[str, set[str]]]:
    """(client id, the Graph scopes it was granted) for each access and
    refresh token in the cache text (each entry's `target`). A token itself
    (`secret`) is dropped as it is parsed."""
    data = json.loads(text, object_hook=lambda o: {k: v for k, v in o.items() if k != "secret"})
    out: list[tuple[str, set[str]]] = []
    for section in ("AccessToken", "RefreshToken"):
        for entry in ((data or {}).get(section) or {}).values():
            entry = entry if isinstance(entry, dict) else {}
            scopes: set[str] = set()
            for s in str(entry.get("target") or "").split():
                if "/" not in s:
                    scopes.add(s)
                elif s.lower().startswith(_GRAPH_PREFIXES):
                    scopes.add(s.rsplit("/", 1)[-1])
            out.append((str(entry.get("client_id") or ""), {s for s in scopes if s and not s.startswith(".")}))
    return out


def scopes_in_cache(text: str) -> set[str]:
    """The Graph scopes the cached tokens were granted, all entries
    together."""
    out: set[str] = set()
    for _client, scopes in cache_entries(text):
        out |= scopes
    return out


def read_cache_text(path: Path | None = None) -> str | None:
    """The cache file's text (cache_path() unless `path` names another)
    through the owner checks, or None when there is none or it cannot be
    read as the owner."""
    try:
        return _ot.read_owner_file(path or cache_path(), allow_private_group=True).decode("utf-8")
    except (OSError, _ot.OwnerTrustError, UnicodeDecodeError):
        return None


def _lower(names) -> set[str]:
    return {str(n).lower() for n in names}


def kind_of(scope: str) -> str:
    low = scope.lower()
    for kind, prefixes in _KIND_PREFIXES:
        if low.startswith(prefixes):
            return kind
    return "other"


def is_write(scope: str) -> bool:
    low = scope.lower()
    return any(w in low for w in _WRITE_WORDS)


def client_label(client_id: str, configured: str = "", published: str = "") -> str:
    """The app a cache entry came from, in the owner's words."""
    if configured and client_id == configured:
        return "your app registration"
    if published and client_id == published:
        return "the Tacitus app"
    if client_id == GRAPH_POWERSHELL_CLIENT_ID:
        return "Microsoft Graph PowerShell's client"
    return "another app"


def review(text: str, *, configured: str = "", published: str = "") -> dict:
    """What the cache text carries against what the code uses: every
    scope; the extra ones (outside NEEDED, SIGN_IN and PLANNED); the
    planned ones present; counts of the extra ones by kind, write and
    read; the apps the extra ones came from."""
    entries = cache_entries(text)
    allowed = _lower(NEEDED) | _lower(SIGN_IN)
    planned = _lower(PLANNED) - allowed
    every: set[str] = set()
    extra: set[str] = set()
    clients: list[str] = []
    for client, scopes in entries:
        every |= scopes
        mine = {s for s in scopes if s.lower() not in allowed and s.lower() not in planned}
        extra |= mine
        label = client_label(client, configured, published)
        if mine and label not in clients:
            clients.append(label)
    by_kind = {k: {"write": 0, "read": 0} for k in KINDS}
    for s in extra:
        by_kind[kind_of(s)]["write" if is_write(s) else "read"] += 1
    return {"scopes": sorted(every), "extra": sorted(extra),
            "planned": sorted(s for s in every if s.lower() in planned),
            "write": sum(v["write"] for v in by_kind.values()),
            "by_kind": {k: v for k, v in by_kind.items() if v["write"] or v["read"]},
            "clients": clients}


def _n(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def doctor_row(*, path: Path | None = None, cache_text: str | None = None, configured: str = "",
               published: str = "") -> tuple[str, str, str] | None:
    """(status, detail, fix) for the doctor's `auth: graph sign-in
    permissions` row, or None: in a process that is not the owner's (it
    never reads the cache there), and when there is no cache it can read
    (`path`, or cache_path()). Counts and kinds only, never a permission's
    name."""
    if not _ot.is_owner_process():
        return None
    text = read_cache_text(path) if cache_text is None else cache_text
    if not text:
        return None
    try:
        r = review(text, configured=configured, published=published)
    except (ValueError, AttributeError, TypeError):
        return ("WARN", "the saved Microsoft sign-in could not be read for its permissions",
                "sign in again: python3 preprocessor/graph_client.py")
    planned = (f", and {_n(len(r['planned']), 'read-only one', 'read-only ones')} "
               "a planned feature will use") if r["planned"] else ""
    if not r["extra"]:
        used = sum(1 for s in r["scopes"] if s.lower() in _lower(NEEDED))
        return ("PASS", f"the saved Microsoft sign-in carries only what Tacitus uses "
                        f"({_n(used, 'permission', 'permissions')}){planned}", "")
    writes = [f"{v['write']} on {KIND_WORDS[k]}" for k, v in r["by_kind"].items() if v["write"]]
    reads = len(r["extra"]) - r["write"]
    detail = f"the saved Microsoft sign-in carries {_n(len(r['extra']), 'permission', 'permissions')} " \
             f"Tacitus never uses"
    if writes:
        detail += f". {r['write']} of them can change things: {', '.join(writes)}"
    if reads:
        detail += f". {reads} only read"
    if r["clients"]:
        detail += f". They came with {' and '.join(r['clients'])}"
    apps = "your own app registration or the Tacitus app" if published else "your own app registration"
    fix = ("Tacitus asks only for what it uses; Microsoft adds every permission granted to the app you "
           f"signed in with. To carry less, sign in with {apps} ({DOC}). If you cannot change it, "
           "nothing breaks: this stays a warning. The names, as the owner: "
           "python3 preprocessor/graph_scopes.py report")
    return ("WARN", detail, fix)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The Graph permissions Tacitus uses and what the saved "
                                             "sign-in carries (no network; owner only).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("report", help="the needed, planned and extra permissions by name")
    r.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not _ot.is_owner_process():
        print("graph_scopes.py reads the owner's sign-in: run it as the owner.", file=sys.stderr)
        return 2
    text = read_cache_text()
    if not text:
        print("No saved Microsoft sign-in can be read here.", file=sys.stderr)
        return 1
    rep = review(text)
    if args.json:
        print(json.dumps(rep, indent=2, sort_keys=True))
        return 0
    print("Tacitus uses: " + ", ".join(sorted(NEEDED)))
    print("A planned feature will use: " + ", ".join(sorted(set(PLANNED) - set(NEEDED))))
    print("Present and planned: " + (", ".join(rep["planned"]) or "none"))
    print("Present and never used: " + (", ".join(rep["extra"]) or "none"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
