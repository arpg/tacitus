"""The OAuth clients the Tacitus project registers once for every install.

An install with no app registration of its own signs in through these: one
multitenant Microsoft Entra application and one Google desktop OAuth client,
both public clients (PKCE, a loopback redirect, no confidential secret). The
design, the scopes, the consent each institution gives and the maintainer's
registration steps are in docs/published-oauth-apps.md.

The identifiers are empty until the maintainer registers the two apps and
commits their ids here. While they are empty, every client behaves exactly
as it does without this module: graph_client falls back to its earlier
default, the Google clients need ~/.ea/auth/google_client_secret.json, and
the setup questions offer no published option.

A client the user configured always wins: GRAPH_CLIENT_ID in ~/.ea/.env for
Microsoft, ~/.ea/auth/google_client_secret.json for Google.

This module imports nothing outside the standard library, so the installer,
the doctor and the clients can all read it.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode

# -- Microsoft --------------------------------------------------------------

# The Application (client) ID of the project's multitenant Entra app
# ("Accounts in any organizational directory"), a public client with the
# "Mobile and desktop applications" redirect http://localhost. Empty until
# the maintainer registers it.
PUBLISHED_GRAPH_CLIENT_ID = ""

# Work and school accounts in any tenant, the audience the app registers.
# Personal Microsoft accounts are out: getSchedule does not support them.
PUBLISHED_GRAPH_AUTHORITY = "https://login.microsoftonline.com/organizations"

# The loopback redirect for the published app's browser sign-in. The app
# registers http://localhost; Entra ignores the port of a localhost
# redirect when it matches one, so any port works; a path would not match.
PUBLISHED_GRAPH_REDIRECT_PORT = 8400

# The page an administrator lands on after the admin-consent link: a
# Microsoft-hosted blank page that the app registers beside http://localhost.
PUBLISHED_GRAPH_CONSENT_REDIRECT = "https://login.microsoftonline.com/common/oauth2/nativeclient"

# The OpenID Connect scopes MSAL adds to every sign-in. A tenant that turned
# user consent off must consent to these too, so the admin-consent link
# names them.
GRAPH_SIGN_IN_SCOPES = ("openid", "profile", "offline_access")

# The delegated Graph permissions each install asks for, the least that
# serves its features:
#   availability  other people's free/busy only (getSchedule), for a Mac
#                 whose mail and calendars are native
#   read-only     the reviewer mode with drafting off: read mail and the
#                 calendar; nothing is written
#   reviewer      drafts, filing and categories; reads the calendar
#   assistant     the above, plus the Send and Create buttons
#   collaborator  the same as assistant (rooms need no Graph permission)
_FULL_SCOPES = ("Mail.ReadWrite", "Mail.Send", "Calendars.ReadWrite", "MailboxSettings.Read")
GRAPH_SCOPES_BY_PROFILE: dict[str, tuple[str, ...]] = {
    "availability": ("Calendars.ReadBasic",),
    "read-only": ("Mail.Read", "Calendars.Read", "MailboxSettings.Read"),
    "reviewer": ("Mail.ReadWrite", "Calendars.Read", "MailboxSettings.Read"),
    "assistant": _FULL_SCOPES,
    "collaborator": _FULL_SCOPES,
}

# What the published app asks for when GRAPH_SCOPES does not narrow it.
PUBLISHED_GRAPH_SCOPES: tuple[str, ...] = GRAPH_SCOPES_BY_PROFILE["assistant"]


def graph_registered_scopes() -> list[str]:
    """The delegated permissions the published registration lists (its
    required permissions): the sign-in scopes and every profile's scopes,
    so one tenant-wide consent covers whichever profile a user installs."""
    out = list(GRAPH_SIGN_IN_SCOPES)
    for scopes in GRAPH_SCOPES_BY_PROFILE.values():
        out += [s for s in scopes if s not in out]
    return out


def graph_scopes(profile: str | None, drafting: bool = True) -> list[str]:
    """The delegated Graph permissions an install of `profile` asks for
    through the published app: a scope set or a mode (an old mode name
    maps through ea_config); a reviewer with drafting off reads only. The
    assistant's for an unknown name."""
    name = profile or ""
    if name not in GRAPH_SCOPES_BY_PROFILE:
        try:
            try:
                import ea_config
            except ModuleNotFoundError:  # imported as preprocessor.<mod>
                from preprocessor import ea_config
            name, implied = ea_config.profile_name(name)
            drafting = drafting and implied.get("drafting") is not False
        except (ImportError, ValueError):
            pass
    if name == "reviewer" and not drafting:
        name = "read-only"
    return list(GRAPH_SCOPES_BY_PROFILE.get(name, PUBLISHED_GRAPH_SCOPES))


def graph_client_id(configured: str = "") -> tuple[str, str]:
    """(path, client id) for an install whose GRAPH_CLIENT_ID is
    `configured`: "custom" for the user's own registration, "published" for
    the project's app, ("", "") when there is neither."""
    if configured:
        return "custom", configured
    if PUBLISHED_GRAPH_CLIENT_ID:
        return "published", PUBLISHED_GRAPH_CLIENT_ID
    return "", ""


# The scope set the admin-consent link asks for when none is named: the
# reviewer's drafts, filing and calendar reads, no Send and no Create.
CONSENT_DEFAULT_PROFILE = "reviewer"


def admin_consent_url(profile: str | None = None, tenant: str = "organizations") -> str:
    """The link an institution's administrator opens once to consent to the
    published app for the whole tenant (Microsoft's v2 admin-consent
    endpoint): the sign-in scopes and one scope set's, the reviewer's
    unless `profile` names another. "all" asks for every scope
    the registration lists. "" while the app is not registered."""
    if not PUBLISHED_GRAPH_CLIENT_ID:
        return ""
    if profile == "all":
        names = graph_registered_scopes()
    else:
        names = list(GRAPH_SIGN_IN_SCOPES) + graph_scopes(profile or CONSENT_DEFAULT_PROFILE)
    scope = " ".join(n if n in GRAPH_SIGN_IN_SCOPES else f"https://graph.microsoft.com/{n}"
                     for n in names)
    query = urlencode({"client_id": PUBLISHED_GRAPH_CLIENT_ID, "scope": scope,
                       "redirect_uri": PUBLISHED_GRAPH_CONSENT_REDIRECT, "state": "tacitus"})
    return f"https://login.microsoftonline.com/{tenant}/v2.0/adminconsent?{query}"


# -- Google -----------------------------------------------------------------

# The project's OAuth client of the "Desktop app" type. Google issues a
# desktop client a client secret, says a desktop app cannot keep it
# confidential, and lists it as optional in the token request; the Python
# libraries send whatever value is here. Empty until the maintainer
# registers the client (docs/published-oauth-apps.md, "Maintainer steps").
PUBLISHED_GOOGLE_CLIENT_ID = ""
PUBLISHED_GOOGLE_CLIENT_SECRET = ""

GOOGLE_AUTH_URI = "https://accounts.google.com/o/oauth2/auth"
GOOGLE_TOKEN_URI = "https://oauth2.googleapis.com/token"


def google_client_config() -> dict | None:
    """The published desktop client in Google's client-secrets format (the
    `installed` type), or None while it is not registered."""
    if not PUBLISHED_GOOGLE_CLIENT_ID:
        return None
    return {"installed": {
        "client_id": PUBLISHED_GOOGLE_CLIENT_ID,
        "client_secret": PUBLISHED_GOOGLE_CLIENT_SECRET,
        "auth_uri": GOOGLE_AUTH_URI,
        "token_uri": GOOGLE_TOKEN_URI,
        "redirect_uris": ["http://localhost"],
    }}


def google_client_source(secret_file: Path) -> str:
    """Which Google client signs a new account in: "file" for the user's
    own client secret, "published" for the project's client, "" when there
    is neither."""
    if secret_file.exists():
        return "file"
    return "published" if PUBLISHED_GOOGLE_CLIENT_ID else ""


# Whether a new Gmail install asks for label changes (gmail.modify) at its
# first sign-in through the published client. gmail.modify is a restricted
# scope: until Google's review approves it for the published client, a
# sign-in that asks for it meets the unverified-app screen and counts
# toward the 100-user cap. So it stays False until the maintainer flips it
# here, after the approval (docs/published-oauth-apps.md, "Maintainer
# steps"). It lives in the code, not in a config file: the resident can
# write ~/.ea, and an owner process takes no scope request from there.
# A sign-in through the person's own client asks whatever this says, and
# an install that has signed in already is never asked again.
GMAIL_LABELS_AT_NEW_SIGN_IN = False


def gmail_labels_offered(secret_file: Path) -> bool:
    """Whether a new Gmail install's setup asks for label changes at its
    first sign-in: always through the person's own Google client (or with
    no client yet and none published, when the person makes their own),
    through the published client only once GMAIL_LABELS_AT_NEW_SIGN_IN is
    on."""
    return google_client_source(secret_file) != "published" or GMAIL_LABELS_AT_NEW_SIGN_IN


def gmail_labels_line(secret_file: Path) -> str:
    """One line for the setup skill and the maintainer: "asked: <why>"
    when a new Gmail install's first sign-in asks for label changes, else
    "not asked: <why>"."""
    source = google_client_source(secret_file)
    if source == "file":
        return "asked: a new Gmail sign-in goes through your own Google client"
    if source == "":
        return "asked: a new Gmail sign-in goes through the Google client you make"
    if GMAIL_LABELS_AT_NEW_SIGN_IN:
        return "asked: the Tacitus client is approved for label changes"
    return ("not asked: the Tacitus client is not approved for label changes yet "
            "(GMAIL_LABELS_AT_NEW_SIGN_IN in preprocessor/published_apps.py)")


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(
        description="The project's published OAuth clients (docs/published-oauth-apps.md).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    url = sub.add_parser("admin-consent-url",
                         help="print the link an institution's administrator opens once")
    url.add_argument("--profile", choices=sorted(GRAPH_SCOPES_BY_PROFILE) + ["all"],
                     default=CONSENT_DEFAULT_PROFILE,
                     help="ask for this scope set (default: reviewer; assistant and "
                          "collaborator add Send and calendar writes; read-only writes "
                          "nothing; all: every scope the registration lists)")
    url.add_argument("--tenant", default="organizations",
                     help="the tenant id or domain (default: organizations)")
    sub.add_parser("gmail-labels",
                   help="say whether a new Gmail install's first sign-in asks for label changes")
    args = ap.parse_args()
    if args.cmd == "gmail-labels":
        import os
        ea = Path(os.environ.get("EA_DIR") or Path.home() / ".ea")
        print(gmail_labels_line(ea / "auth" / "google_client_secret.json"))
        raise SystemExit(0)
    link = admin_consent_url(args.profile, args.tenant)
    if not link:
        raise SystemExit("The Tacitus app is not registered yet: PUBLISHED_GRAPH_CLIENT_ID "
                         "is empty (docs/published-oauth-apps.md, 'Maintainer steps').")
    print(link)
