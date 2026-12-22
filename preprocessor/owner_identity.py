#!/usr/bin/env python3
"""The owner's own copy of who he is to his mail: his addresses and his
institution's mail domains.

user-profile.json names the user's addresses (institution.OWNER_ADDRESS_KEYS)
and the internal and related domains (its `institution` block). The file
is the resident's to write. An address added there would make that
address's mail count as the owner's own (his reply in a thread, his
engagement with a sender, a guest who is him), and a domain added there
would make its mail internal; both decide how closely mail is kept and
which rows a reply closes.

So there are two copies, as for the policy switches (policy_switches.py).
The resident's copy is user-profile.json. The owner's copy is
`<private_dir>/identity.json` (0600), which only the owner can write. An
owner process counts an address as the owner's, or a domain as internal or
related, only when both copies name it: the resident's file can take one
away, never add one. Any other process (the resident) reads its own file
as before.

The owner's copy starts as the resident's. `adopt` copies the lists from
user-profile.json (the values every process used until then) and writes
identity.json, under its lock, once: every scheduled run calls it as it
starts (run-agent.sh), so an install gets its copy with no step of the
owner's. Until the copy exists an owner process reads the file alone, as
before; a read never writes. From then on a value added to
user-profile.json counts for owner processes only once the owner accepts
it: setup does that for the answers it writes (record_setup), `accept`
does it by hand, and the doctor says when a value waits. An identity.json
that fails the owner checks or does not parse counts no address and no
domain, and says so once on stderr.

    owner_identity.py show [--json]
    owner_identity.py adopt [--quiet]    make the copy when there is none
    owner_identity.py accept [--address A]... [--domain D]... [--related-domain D]...
    owner_identity.py accept --all       every value user-profile.json names now
    owner_identity.py drop [--address A]... [--domain D]... [--related-domain D]...
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust

IDENTITY_FILE = "identity.json"
VERSION = 1
# The lists the owner's copy holds, and what each is in plain words.
LISTS = ("addresses", "domains", "related_domains")
SAYS = {"addresses": "your own addresses",
        "domains": "your institution's mail domains",
        "related_domains": "related campuses' mail domains"}

_WARNED: set[str] = set()


class Refused(RuntimeError):
    """The owner's copy cannot be used: no address and no domain counts."""


def _default_is_owner() -> bool:
    return _owner_trust.is_owner_process()


# A seam for tests: whether this process is the install's owner.
_is_owner = _default_is_owner


def _owner() -> bool:
    try:
        return bool(_is_owner())
    except Exception:
        return False


def _warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"owner_identity: {msg}", file=sys.stderr)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def path() -> Path:
    return _owner_trust.private_dir() / IDENTITY_FILE


def _institution():
    try:
        import institution
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import institution
    return institution


def _clean(name: str, value) -> str:
    v = str(value or "").strip().lower()
    return v if name == "addresses" else v.lstrip("@")


# What an address and a domain are made of, whole value: letters, digits
# and the few marks a mailbox or a host name takes. A value is shown to
# the owner and offered back to him as a command to run, so nothing a
# shell or a terminal reads as more than text may pass.
_DOMAIN = r"[a-z0-9-]+(?:\.[a-z0-9-]+)+"
_ADDRESS_RE = re.compile(rf"[a-z0-9._%+-]+@{_DOMAIN}")
_DOMAIN_RE = re.compile(_DOMAIN)
MAX_VALUE_CHARS = 254


def _valid(name: str, value: str) -> bool:
    if not isinstance(value, str) or len(value) > MAX_VALUE_CHARS:
        return False
    return bool((_ADDRESS_RE if name == "addresses" else _DOMAIN_RE).fullmatch(value))


def resident_values() -> dict[str, list[str]]:
    """Each list as user-profile.json names it now (institution.py's own
    reading of the file, with no owner copy applied)."""
    inst = _institution()
    return {"addresses": sorted(inst.resident_addresses()),
            "domains": list(inst.resident_domains()),
            "related_domains": list(inst.resident_related_domains())}


def _parse(text: str) -> dict:
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise Refused(f"{IDENTITY_FILE} is not valid JSON: {e}") from None
    if not isinstance(doc, dict):
        raise Refused(f"{IDENTITY_FILE} must be a JSON object")
    for name in LISTS:
        if name in doc and not (isinstance(doc[name], list)
                                and all(isinstance(v, str) for v in doc[name])):
            raise Refused(f"{IDENTITY_FILE}: \"{name}\" must be a list of strings")
    return doc


def _render(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def _filled(old: str, add: dict | None = None, drop: dict | None = None) -> str | None:
    """The new text of identity.json: every list it does not hold copied
    from user-profile.json, then `add` joined and `drop` taken out. None
    when nothing changes."""
    doc = _parse(old) if old.strip() else {"version": VERSION}
    before = json.dumps(doc, sort_keys=True)
    missing = [n for n in LISTS if n not in doc]
    res = resident_values() if missing else {}
    if missing and not res["addresses"] and not add:
        # A profile that names no address (none written yet, or a file
        # that did not read) is not the install's answer: nothing is
        # copied, and the next read tries again.
        return None
    if missing:
        adopted = doc.get("adopted") if isinstance(doc.get("adopted"), dict) else {}
        stamp = _now()
        for n in missing:
            doc[n] = [v for v in dict.fromkeys(_clean(n, x) for x in res[n]) if _valid(n, v)]
            adopted[n] = stamp
        doc["adopted"] = adopted
    for n in LISTS:
        have = [_clean(n, v) for v in doc[n]]
        for v in (_clean(n, x) for x in (add or {}).get(n) or ()):
            if _valid(n, v) and v not in have:
                have.append(v)
        gone = {_clean(n, x) for x in (drop or {}).get(n) or ()}
        doc[n] = [v for v in dict.fromkeys(have) if v not in gone]
    if json.dumps(doc, sort_keys=True) == before:
        return None
    doc["version"] = VERSION
    return _render(doc)


def _read() -> dict:
    """The owner's copy as written; {} when there is none yet. Raises
    Refused when it fails the owner checks or does not parse."""
    try:
        raw = _owner_trust.read_owner_file(path())
    except FileNotFoundError:
        return {}
    except (_owner_trust.OwnerTrustError, OSError) as e:
        raise Refused(f"{path()} refused: {e}") from None
    return _parse(raw.decode("utf-8", errors="replace"))


def owner_copy() -> dict[str, frozenset[str]] | None:
    """Each list as the owner's copy holds it; None while the copy is not
    made yet (adopt makes it). A read: it writes nothing. Owner processes
    only. Raises Refused when the copy cannot be used."""
    doc = _read()
    if any(n not in doc for n in LISTS):
        return None
    return {n: frozenset(_clean(n, v) for v in doc.get(n) or ()) for n in LISTS}


def adopt() -> dict:
    """Make the owner's copy from user-profile.json when it holds no list
    yet (once): every scheduled run does this as it starts (run-agent.sh),
    so an install gets its copy with no step of the owner's. A profile
    that names no address is not copied. Owner processes only. Returns
    {"written": bool, "why": str}; never raises."""
    if not _owner():
        return {"written": False, "why": "not the owner's process"}
    try:
        if owner_copy() is not None:
            return {"written": False, "why": "the copy exists"}
        wrote = bool(_owner_trust.update_owner_file(path(), _filled))
    except (Refused, _owner_trust.OwnerTrustError, OSError) as e:
        return {"written": False, "why": str(e)[:200]}
    return {"written": wrote,
            "why": "copied from user-profile.json" if wrote
            else "user-profile.json names no address yet"}


def held() -> dict[str, frozenset[str]] | None:
    """What an owner process may count: each list of the owner's copy.
    None in any process that is not the owner's, and while the copy is
    not made yet (adopt): user-profile.json alone decides there. A copy
    that cannot be used holds nothing."""
    if not _owner():
        return None
    try:
        return owner_copy()
    except Refused as e:
        _warn(f"{e}; no address counts as yours and no domain as internal until it is fixed "
              f"(owner_identity.py show)")
        return {n: frozenset() for n in LISTS}


def allowed(name: str, values) -> list[str]:
    """`values` of the list `name`, in order, less what the owner's copy
    does not hold. Unchanged in any process that is not the owner's."""
    if name not in LISTS:
        raise ValueError(f"{name} is not one of {', '.join(LISTS)}")
    mine = held()
    values = list(values)
    if mine is None:
        return values
    return [v for v in values if _clean(name, v) in mine[name]]


# ── the owner's changes ───────────────────────────────────────────────

def change(add: dict | None = None, drop: dict | None = None) -> bool:
    """Join `add` to the owner's copy and take `drop` out of it
    ({list name: [values]}). Owner processes only: raises Refused in any
    other. True when the copy changed."""
    for group in (add or {}), (drop or {}):
        for name in group:
            if name not in LISTS:
                raise ValueError(f"{name} is not one of {', '.join(LISTS)}")
    if not _owner():
        raise Refused("only the part of Tacitus that runs as you may change this")
    try:
        return bool(_owner_trust.update_owner_file(path(), lambda old: _filled(old, add, drop)))
    except (_owner_trust.OwnerTrustError, OSError) as e:
        raise Refused(f"{path()} could not be written: {e}") from None


def record_setup(values: dict) -> bool:
    """Setup's answers for the owner's copy ({list name: [values]}): what
    the owner typed at setup is his, so it counts at once. Only in the
    install's owner process (on a scratch tree, in a test or as the
    resident it does nothing: the first owner read copies the profile).
    True when the owner's copy was written."""
    add = {n: list(v) for n, v in (values or {}).items() if n in LISTS and v}
    if not add or not _owner():
        return False
    try:
        return change(add=add)
    except (Refused, ValueError) as e:
        _warn(f"setup's answer was not recorded in {path()}: {e}")
        return False


def waiting() -> dict[str, list[str]]:
    """What user-profile.json names that the owner's copy does not hold:
    values no owner process counts yet. Only values that are an address
    or a domain (_valid): the rest can never be accepted, and malformed()
    counts them. {} in any process that is not the owner's and when the
    copy cannot be used."""
    mine = held() if _owner() else None
    if mine is None:
        return {}
    res = resident_values()
    out = {n: [v for v in dict.fromkeys(_clean(n, x) for x in res[n])
               if _valid(n, v) and v not in mine[n]]
           for n in LISTS}
    return {n: v for n, v in out.items() if v}


def _well_formed(values: dict) -> dict[str, list[str]]:
    """`values` ({list name: [values]}) less what is not an address or a
    domain."""
    return {n: [v for v in (_clean(n, x) for x in (values or {}).get(n) or ()) if _valid(n, v)]
            for n in LISTS}


def malformed(values: dict | None = None) -> int:
    """How many entries of user-profile.json (or of `values`) are not an
    address or a domain. A count, never the entries: their text is not
    safe to show."""
    res = resident_values() if values is None else values
    return sum(1 for n in LISTS for x in (res.get(n) or ())
               if str(x or "").strip() and not _valid(n, _clean(n, x)))


# ── the CLI ───────────────────────────────────────────────────────────

def report() -> dict:
    """What `show` and the doctor say. Every value in it is an address or
    a domain (_valid); `malformed` counts the profile's entries that are
    not, and `owner_malformed` those of the owner's copy."""
    raw = resident_values()
    owner, why, owner_bad = None, "", 0
    if _owner():
        try:
            mine = owner_copy()
            if mine is not None:
                listed = {n: sorted(v) for n, v in mine.items()}
                owner, owner_bad = _well_formed(listed), malformed(listed)
        except Refused as e:
            why = str(e)
    return {"owner_process": _owner(), "refused": why, "owner": owner,
            "resident": _well_formed(raw), "malformed": malformed(raw),
            "owner_malformed": owner_bad,
            "waiting": waiting() if owner is not None else {},
            "file": str(path()) if _owner() else ""}


def _shown(name: str, values) -> list[str]:
    """`values` as a line for the owner may carry them: addresses and
    domains only, so nothing else reaches his terminal."""
    return [v for v in (values or ()) if _valid(name, v)]


def render(rep: dict) -> str:
    lines = []
    if not rep["owner_process"]:
        lines.append("This is not your own part of Tacitus: it shows the assistant's copy "
                     "(user-profile.json) only. Run it as yourself to see your copy.")
    elif rep["refused"]:
        lines.append(f"Your copy cannot be read, so no address counts as yours: {rep['refused']}")
    elif rep["owner"] is None:
        lines.append("Your copy is not made yet, so user-profile.json alone decides. The next "
                     "scheduled run makes it; `owner_identity.py adopt` makes it now.")
    shown = rep["owner"] if rep["owner"] is not None else rep["resident"]
    for n in LISTS:
        lines.append(f"{SAYS[n]}: {', '.join(_shown(n, shown.get(n))) or 'none'}")
    for n in LISTS:
        values = _shown(n, (rep.get("waiting") or {}).get(n))
        if not values:
            continue
        flag = {"addresses": "--address", "domains": "--domain",
                "related_domains": "--related-domain"}[n]
        lines.append(f"In user-profile.json but not in your copy, so not counted as "
                     f"{SAYS[n]}: {', '.join(values)}. If they are yours: owner_identity.py "
                     f"accept " + " ".join(f"{flag} {shlex.quote(v)}" for v in values))
    if rep.get("malformed"):
        lines.append(f"{rep['malformed']} entries in user-profile.json are not an address or a "
                     f"domain. They count for nothing and are not shown.")
    if rep.get("owner_malformed"):
        lines.append(f"{rep['owner_malformed']} entries in your copy are not an address or a "
                     f"domain. They count for nothing and are not shown; `drop` takes one out.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", allow_abbrev=False,
                       help="your copy, the assistant's, and what waits for you")
    s.add_argument("--json", action="store_true")
    ad = sub.add_parser("adopt", allow_abbrev=False,
                        help="make your copy from user-profile.json when there is none")
    ad.add_argument("--quiet", action="store_true")
    for name, text in (("accept", "count an address or a domain as yours (as yourself)"),
                       ("drop", "stop counting one (as yourself)")):
        p = sub.add_parser(name, help=text, allow_abbrev=False)
        p.add_argument("--address", action="append", default=[])
        p.add_argument("--domain", action="append", default=[])
        p.add_argument("--related-domain", action="append", default=[])
        if name == "accept":
            p.add_argument("--all", action="store_true",
                           help="every value user-profile.json names now")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        rep = report()
        print(json.dumps(rep, indent=1, sort_keys=True) if a.json else render(rep))
        return 0
    if a.cmd == "adopt":
        res = adopt()
        if res["written"] or not a.quiet:
            print(f"owner_identity: {'copy made' if res['written'] else 'nothing written'} "
                  f"({res['why']})")
        return 0
    given = {"addresses": a.address, "domains": a.domain, "related_domains": a.related_domain}
    try:
        if a.cmd == "accept" and a.all:
            for n, values in waiting().items():
                given[n] = [*given[n], *values]
        # A drop takes any value out, so a malformed one can leave the copy.
        bad = [v for n in LISTS for v in given[n] if not _valid(n, _clean(n, v))]
        if bad and a.cmd == "accept":
            print(f"Nothing changed: {len(bad)} of the values given are not an address or a "
                  f"domain.")
            return 1
        if not any(given.values()):
            print("Nothing to change.")
            return 0
        changed = change(add=given) if a.cmd == "accept" else change(drop=given)
    except Refused as e:
        print(f"Nothing changed: {e}.")
        return 1
    print(json.dumps({"changed": changed, a.cmd: {n: v for n, v in given.items() if v}},
                     sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
