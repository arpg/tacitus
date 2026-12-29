#!/usr/bin/env python3
"""The accounts this machine can name, for setup's accounts list (#617).

Setup asks which of the person's accounts the assistant uses, and offers
the ones this machine already knows, instead of asking which service holds
the mail. This file is the one source of that list: the terminal wizard and
the setup page read it through setup_questions.py, and the /setup skill
prints it with this script:

    python3 scripts/install/setup_accounts.py [--json] [--ea-dir DIR] [--ask-mac]

A row is an address and the kinds of account that can hold it (KINDS): one
kind when the source says which service it is, both Outlook and Gmail when
the machine cannot tell (a work address at the organization's own domain).
A pick is "kind:address". Nothing here signs in or writes a file, and the
only thing that goes over the network is one MX query for the domain of a
work address (see "A work address" below). Standard library only: owner_steps.py, which install.sh runs
before the Python packages exist, imports setup_questions.py, which imports
this file.

Where the rows come from, each read only, each failure an empty answer:

  install   the choice an earlier setup recorded (the owner's accounts.json,
            else ea-config.json's mail block), the work address, the Gmail
            accounts and the other addresses in user-profile.json
  sign-ins  the Microsoft account in auth/msal_token_cache.json (only a file
            this user owns that no one else can write), and each address
            above with a Gmail or a Google Calendar token file
  machine   on Linux, GNOME Online Accounts (Settings > Online Accounts) and
            Thunderbird's identities; on a Mac, the accounts in Mail and the
            calendar accounts in Calendar (setup_accounts_mac.js, run by
            osascript)

A work address. Which service holds an organization's mail is a fact the
domain's MX records often name: *.mail.protection.outlook.com is Microsoft
365, aspmx.l.google.com and *.google.com is Google Workspace. For a work
address at a domain that is not webmail, work_kind() asks the resolver in
/etc/resolv.conf, once, for that domain's MX records (one UDP packet that
carries the domain name and nothing else, two seconds at most). When every
record names the same service, the address is offered once, in that kind,
and its row says where the answer came from and how to pick the other kind.
A filter in front of the mail (a gateway's host name), a mixed answer, an
error, no network and no resolver are all "cannot tell": both kinds are
offered, as before. EA_SETUP_MX=off skips the lookup.

The rows are offers. The default picks (`default_picks`) are only the
choice an earlier setup recorded, else the work address, so a machine's
other accounts never change what an answers file or Enter writes.

On a Mac, macOS asks before a program reads Mail or Calendar. By default
the script asks macOS only for the permission state, which shows no prompt,
and reads Mail and Calendar only where the permission is already given.
With --ask-mac (ask_mac=True) macOS shows its question on the Mac's screen,
naming the app setup runs in, and that app keeps the answer (System
Settings > Privacy & Security changes it). The person is told which app
and why before macOS asks (mac_before), and after setup where to remove
the permission (mac_removal). Mail is never opened: with Mail
closed, nothing is read from it.

The kind "mac" is this Mac's own Mail and Calendar: the only way to an
account such as iCloud, and a second way to an Exchange or Google account
that Mail has. It cannot be picked while it is in NOT_YET, and its rows say
why; a person can switch it on by hand (docs/macos-native-accounts.md, "Read
the mail on this Mac"). What a pick of it lets the assistant read goes into
that Mac's scope file (user_init.write_mac_scope).
"""
from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
MAC_SCRIPT = HERE / "setup_accounts_mac.js"
OSASCRIPT = "/usr/bin/osascript"
# Seconds a read of Mail and Calendar may take: with ask_mac it waits for the
# person's answer to macOS's questions.
MAC_TIMEOUT = {False: 30, True: 300}
# A Mac's answer is kept this long, so each screen of the setup page does
# not ask osascript again.
MAC_CACHE_S = 120
DISCUSSIONS = "github.com/arpg/tacitus/discussions"

# The kinds of account, in the order the list shows them. `mail` and
# `calendar` are the backends (preprocessor/accounts.py KNOWN) an account of
# the kind is read through.
KINDS: dict[str, dict] = {
    "outlook": {"label": "Outlook or Microsoft 365", "short": "Outlook",
                "hint": "a work or school Microsoft account",
                "mail": "graph", "calendar": "graph"},
    "gmail": {"label": "Gmail or Google Workspace", "short": "Gmail",
              "hint": "a Google account", "mail": "gmail", "calendar": "google"},
    "mac": {"label": "This Mac's Mail and Calendar", "short": "this Mac's Mail",
            "hint": "an account only this Mac's Mail and Calendar read, such as iCloud",
            "note": "Reads your mail and calendar. It cannot write or send mail yet.",
            "mail": "macos", "calendar": "macos", "platforms": ("darwin",)},
}
NOT_YET = {"mac": "Not yet: reading mail through this Mac's Mail is being tested."}

# Webmail domains, by the kind that holds them.
DOMAIN_KIND = {
    **{d: "gmail" for d in ("gmail.com", "googlemail.com")},
    **{d: "outlook" for d in ("outlook.com", "hotmail.com", "live.com", "msn.com")},
}
# An MX host name, by the kind of service that holds the mail: Microsoft 365's
# mail protection hosts, and Google's mail hosts (aspmx.l.google.com and its
# alternates, smtp.google.com, googlemail.com).
MX_KIND = ((re.compile(r"\.mail\.protection\.outlook\.com$"), "outlook"),
           (re.compile(r"(^|\.)(google|googlemail)\.com$"), "gmail"))
MX_TIMEOUT_S = 2.0
RESOLV_CONF = "/etc/resolv.conf"
# GNOME Online Accounts providers, by kind.
GOA_KIND = {"google": "gmail", "ms365": "outlook", "exchange": "outlook",
            "windows_live": "outlook"}
# A mail server's host name, by kind.
HOST_KIND = ((re.compile(r"(^|\.)(office365|outlook)\.com$|(^|\.)outlook\.office\.com$"), "outlook"),
             (re.compile(r"(^|\.)(gmail|googlemail|google)\.com$"), "gmail"))
_EMAIL = re.compile(r"^[^@\s,;<>:]+@[^@\s,;<>:]+\.[^@\s,;<>:]+$")

WHERE = {
    "recorded": "chosen at an earlier setup",
    "work": "your work address",
    "gmail_accounts": "one of your Gmail accounts",
    "alt_emails": "one of your other addresses",
    "msal": "signed in to Microsoft on this machine",
    "gmail_token": "signed in to Gmail on this machine",
    "calendar_token": "signed in to Google Calendar on this machine",
    "goa": "in this computer's Online Accounts",
    "thunderbird": "in Thunderbird",
    "mac_mail": "in this Mac's Mail",
    "mac_icloud": "iCloud, in this Mac's Mail",
    "mac_calendar": "in this Mac's Calendar",
}


# -- the kinds --------------------------------------------------------------

def _accounts_module():
    path = str(REPO / "preprocessor")
    if path not in sys.path:
        sys.path.append(path)  # appended: never shadows a module the caller has
    import accounts
    return accounts


def on_platform(kind: str, platform: str | None = None) -> bool:
    plats = KINDS.get(kind, {}).get("platforms")
    return not plats or (platform or sys.platform) in plats


def pickable(kind: str, platform: str | None = None) -> bool:
    """True when an account of this kind can be picked: the kind is known,
    belongs on this platform, setup offers it (NOT_YET), and
    preprocessor/accounts.py reads its mail backend (WIRED)."""
    if kind not in KINDS or kind in NOT_YET or not on_platform(kind, platform):
        return False
    try:
        return bool(_accounts_module().is_wired("mail", KINDS[kind]["mail"]))
    except Exception:  # noqa: BLE001 - without the seam, the two kinds it always had
        return kind in ("outlook", "gmail")


def is_address(text) -> bool:
    return isinstance(text, str) and bool(_EMAIL.match(text.strip()))


def classify(address: str) -> str:
    """The kind a webmail address is ("" for any other domain)."""
    domain = str(address or "").rsplit("@", 1)[-1].strip().lower().rstrip(".")
    return DOMAIN_KIND.get(domain, "")


def host_kind(host: str) -> str:
    host = str(host or "").strip().lower().rstrip(".")
    for pattern, kind in HOST_KIND:
        if pattern.search(host):
            return kind
    return ""

# -- a work address's MX records ----------------------------------------------

def mx_enabled(environ=None) -> bool:
    """False when EA_SETUP_MX says off: setup then never asks the resolver."""
    value = str((environ if environ is not None else os.environ).get("EA_SETUP_MX", "")).strip().lower()
    return value not in ("off", "0", "no", "false")


def nameservers(path: str = RESOLV_CONF, limit: int = 2) -> list[str]:
    """The first resolvers in a resolv.conf; [] when there is no file."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        parts = line.split("#", 1)[0].split()
        if len(parts) >= 2 and parts[0] == "nameserver" and parts[1] not in out:
            out.append(parts[1].split("%", 1)[0])
    return out[:limit]


def mx_query(domain: str, qid: int) -> bytes | None:
    """The DNS packet that asks for a domain's MX records (RFC 1035), or
    None when the name is not a plain host name."""
    try:
        name = domain.strip().rstrip(".").encode("idna").decode("ascii")
    except UnicodeError:
        return None
    labels = name.split(".")
    if len(name) > 253 or not all(re.fullmatch(r"[A-Za-z0-9_](?:[A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?", x)
                                  for x in labels):
        return None
    body = b"".join(bytes([len(x)]) + x.encode("ascii") for x in labels) + b"\0"
    return struct.pack(">HHHHHH", qid, 0x0100, 1, 0, 0, 0) + body + struct.pack(">HH", 15, 1)


def _dns_name(data: bytes, pos: int) -> tuple[str, int]:
    """(the name at pos, the position after it in the record), following
    compression pointers at most 20 times."""
    labels, end, jumps = [], None, 0
    while True:
        n = data[pos]
        if n & 0xC0 == 0xC0:
            if end is None:
                end = pos + 2
            pos = ((n & 0x3F) << 8) | data[pos + 1]
            jumps += 1
            if jumps > 20:
                raise ValueError("a name that loops")
        elif n == 0:
            return ".".join(labels).lower(), (end if end is not None else pos + 1)
        else:
            labels.append(data[pos + 1:pos + 1 + n].decode("ascii", "replace"))
            pos += 1 + n


def parse_mx(reply: bytes, qid: int) -> list[str] | None:
    """The MX host names of a DNS answer, nearest first; None when the
    answer is not a complete, successful reply to query `qid` (a wrong id,
    an error code, a truncated packet, bytes that do not parse)."""
    try:
        rid, flags, qd, an, _ns, _ar = struct.unpack(">HHHHHH", reply[:12])
        if rid != qid or not flags & 0x8000 or flags & 0x0200 or flags & 0x000F:
            return None
        pos = 12
        for _ in range(qd):
            _name, pos = _dns_name(reply, pos)
            pos += 4
        found = []
        for _ in range(an):
            _name, pos = _dns_name(reply, pos)
            rtype, rclass, _ttl, rdlen = struct.unpack(">HHIH", reply[pos:pos + 10])
            pos += 10
            if rtype == 15 and rclass == 1:
                pref = struct.unpack(">H", reply[pos:pos + 2])[0]
                host, _ = _dns_name(reply, pos + 2)
                found.append((pref, host))
            pos += rdlen
        return [h for _p, h in sorted(found)]
    except (IndexError, struct.error, ValueError):
        return None


def mx_kind(hosts) -> str:
    """The kind every MX host names: "outlook" or "gmail", else "" (no
    host, a host this does not know such as a mail filter, or hosts of two
    services)."""
    kinds = set()
    for host in hosts or []:
        host = str(host).strip().lower().rstrip(".")
        kinds.add(next((k for pattern, k in MX_KIND if pattern.search(host)), ""))
    return kinds.pop() if len(kinds) == 1 else ""


def lookup_mx(domain: str, *, servers=None, timeout: float = MX_TIMEOUT_S, query=None) -> list[str]:
    """The MX host names of a domain from the system resolvers, [] on any
    failure: no resolver, no network, a timeout, an error answer. One UDP
    packet per resolver, the domain name in it and nothing else; `timeout`
    seconds in all. `query(server, packet, seconds)` stands in for the
    socket in a test."""
    servers = nameservers() if servers is None else servers
    qid = struct.unpack(">H", os.urandom(2))[0]
    packet = mx_query(domain, qid)
    if not servers or packet is None:
        return []
    deadline = time.monotonic() + timeout
    for server in servers:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        try:
            reply = (query or _udp_query)(server, packet, left)
        except (OSError, ValueError):
            continue
        hosts = parse_mx(reply, qid) if reply else None
        if hosts is not None:
            return hosts
    return []


def _udp_query(server: str, packet: bytes, seconds: float) -> bytes:
    family = socket.AF_INET6 if ":" in server else socket.AF_INET
    with socket.socket(family, socket.SOCK_DGRAM) as sock:
        sock.settimeout(seconds)
        sock.sendto(packet, (server, 53))
        return sock.recv(4096)


_MX_CACHE: dict[str, str] = {}


def work_kind(address: str, lookup=None) -> tuple[str, str]:
    """(the kind the work address's MX records name, the domain), or ("", "")
    when they do not name one. A webmail domain is classify()'s; `lookup(domain)`
    returns the MX host names, and None means the system resolver, which is
    not asked when EA_SETUP_MX is off and whose answer is kept for the run."""
    domain = str(address or "").rsplit("@", 1)[-1].strip().lower().rstrip(".")
    if classify(address) or "." not in domain:
        return "", ""
    if lookup is None:
        if not mx_enabled():
            return "", ""
        if domain not in _MX_CACHE:
            _MX_CACHE[domain] = mx_kind(lookup_mx(domain))
        return _MX_CACHE[domain], domain
    try:
        return mx_kind(lookup(domain)), domain
    except Exception:  # noqa: BLE001 - a lookup that fails cannot tell
        return "", ""


# -- the rows ---------------------------------------------------------------

class Rows:
    """Rows merged by address, in the order each address was first seen."""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}

    def add(self, address, kinds, where: str, *, signed_in: bool = False, work: bool = False) -> None:
        if not is_address(address):
            return
        addr = address.strip().lower()
        row = self.rows.setdefault(addr, {"address": addr, "kinds": [], "where": [],
                                          "signed_in": False, "work": False})
        for k in kinds:
            if k in KINDS and k not in row["kinds"]:
                row["kinds"].append(k)
        text = WHERE.get(where, where)
        if text and text not in row["where"]:
            row["where"].append(text)
        row["signed_in"] = row["signed_in"] or signed_in
        row["work"] = row["work"] or work

    def done(self) -> list[dict]:
        """The rows: a kind a source named wins over a guess (a work address
        that Mail lists as Exchange is not offered as Gmail), and Outlook or
        Gmail wins over this Mac's own Mail unless Mail has the account; the
        work address first, then the signed-in ones, then the rest as found."""
        out = []
        for row in self.rows.values():
            kinds = row["kinds"]
            if row.get("_named"):
                kinds = [k for k in kinds if k in row["_named"]] or kinds
            if any(k in ("outlook", "gmail") for k in kinds) and "mac" not in row.get("_named", ()):
                kinds = [k for k in kinds if k != "mac"]
            row = {k: v for k, v in row.items() if not k.startswith("_")}
            row["kinds"] = [k for k in KINDS if k in kinds]
            if row["kinds"]:
                out.append(row)
        out.sort(key=lambda r: (not r["work"], not r["signed_in"]))
        return out

    def name(self, address, kind: str) -> None:
        """Record that a source named the kind (not a guess)."""
        if is_address(address):
            row = self.rows.get(address.strip().lower())
            if row is not None:
                row.setdefault("_named", set()).add(kind)


def _json(path: Path):
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _strings(value) -> list[str]:
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [i for i in items if isinstance(i, str)]


def recorded(ea_dir: Path) -> dict:
    """The choice an earlier setup recorded, {kind: {"backend", "account"}}:
    the owner's accounts.json when there is one, else ea-config.json's mail
    and calendar blocks; {} when neither names anything but the defaults."""
    try:
        doc, _err = _accounts_module().owner_choice()
    except Exception:  # noqa: BLE001 - no owner copy to read
        doc = None
    if not doc:
        cfg = _json(Path(ea_dir) / "config" / "ea-config.json")
        doc = {k: cfg.get(k) for k in ("mail", "calendar") if isinstance(cfg.get(k), dict)}
    out = {}
    for kind in ("mail", "calendar"):
        block = doc.get(kind) if isinstance(doc.get(kind), dict) else {}
        backend, acct = block.get("backend"), block.get("account")
        if isinstance(backend, str) and backend:
            out[kind] = {"backend": backend,
                         "account": acct.strip().lower() if isinstance(acct, str) else ""}
    return out


def work_address(ea_dir: Path) -> str:
    email = _json(Path(ea_dir) / "config" / "user-profile.json").get("email")
    if not is_address(email) or email.strip().lower() in PLACEHOLDERS:
        return ""
    return email.strip().lower()


# The templates' example addresses: a profile that still holds one was never answered.
PLACEHOLDERS = {"you@example.edu", "you@example.com", "you@gmail.com"}


def install_rows(rows: Rows, ea_dir: Path, mx=None) -> None:
    rec = recorded(ea_dir)
    mail = rec.get("mail") or {}
    if mail.get("backend") == "gmail" and mail.get("account"):
        rows.add(mail["account"], ["gmail"], "recorded")
        rows.name(mail["account"], "gmail")
    work = work_address(ea_dir)
    if work:
        kind = classify(work)
        by_mx, domain = ("", "") if kind else work_kind(work, mx)
        if by_mx:
            other = "gmail" if by_mx == "outlook" else "outlook"
            rows.add(work, [by_mx], "work", work=True)
            rows.add(work, [], f"the mail records of {domain} name {KINDS[by_mx]['short']}. "
                               f"If that is wrong, add {other}:{work} below")
        else:
            rows.add(work, [kind] if kind else ["outlook", "gmail"], "work", work=True)
    prof = _json(Path(ea_dir) / "config" / "user-profile.json")
    for addr in _strings(prof.get("gmail_accounts")):
        rows.add(addr, ["gmail"], "gmail_accounts")
        rows.name(addr, "gmail")
    for addr in _strings(prof.get("alt_emails")):
        if classify(addr):
            rows.add(addr, [classify(addr)], "alt_emails")


def _google_token(auth: Path, address: str, suffix: str) -> Path:
    """gmail_client's (suffix "_gmail") or google_calendar_client's token
    file for one account."""
    safe = address.replace("@", "_at_").replace(".", "_")
    return auth / f"google_token_{safe}{suffix}.json"


def _owned(path: Path) -> bool:
    """A file this user owns that no other user can write."""
    try:
        st = path.lstat()
    except OSError:
        return False
    import stat
    return stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o022


def sign_in_rows(rows: Rows, ea_dir: Path) -> None:
    auth = Path(ea_dir) / "auth"
    cache = auth / "msal_token_cache.json"
    if _owned(cache):
        for entry in (_json(cache).get("Account") or {}).values():
            name = entry.get("username") if isinstance(entry, dict) else None
            if is_address(name):
                rows.add(name, ["outlook"], "msal", signed_in=True)
                rows.name(name, "outlook")
    for addr in list(rows.rows):
        if _google_token(auth, addr, "_gmail").exists():
            rows.add(addr, ["gmail"], "gmail_token", signed_in=True)
            rows.name(addr, "gmail")
        elif _google_token(auth, addr, "").exists():
            rows.add(addr, ["gmail"], "calendar_token", signed_in=True)
            rows.name(addr, "gmail")


def goa_rows(rows: Rows, home: Path, xdg: str | None = None) -> None:
    """GNOME Online Accounts: one section per account, with its provider."""
    path = Path(xdg or home / ".config") / "goa-1.0" / "accounts.conf"
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read_string(path.read_text(encoding="utf-8"))
    except (OSError, configparser.Error, UnicodeDecodeError):
        return
    for name in cp.sections():
        sec = cp[name]
        kind = GOA_KIND.get(sec.get("Provider", "").strip().lower())
        addr = sec.get("PresentationIdentity", "") or sec.get("Identity", "")
        if kind and sec.get("MailEnabled", "true").strip().lower() != "false":
            rows.add(addr, [kind], "goa")
            rows.name(addr, kind)


_PREF = re.compile(r'^\s*user_pref\("([^"]+)",\s*"([^"]*)"\);', re.M)


def thunderbird_rows(rows: Rows, home: Path) -> None:
    """Thunderbird's identities, each with the kind its server's host name
    says (Microsoft's or Google's), else its address's domain."""
    for root in (home / ".thunderbird", home / "snap" / "thunderbird" / "common" / ".thunderbird",
                 home / ".var" / "app" / "org.mozilla.Thunderbird" / ".thunderbird",
                 home / "Library" / "Thunderbird"):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read_string((root / "profiles.ini").read_text(encoding="utf-8"))
        except (OSError, configparser.Error, UnicodeDecodeError):
            continue
        for name in cp.sections():
            rel = cp[name].get("Path", "")
            if not rel:
                continue
            profile = root / rel if cp[name].get("IsRelative", "1") == "1" else Path(rel)
            try:
                prefs = dict(_PREF.findall((profile / "prefs.js").read_text(encoding="utf-8",
                                                                             errors="replace")))
            except OSError:
                continue
            _thunderbird_identities(rows, prefs)


def _thunderbird_identities(rows: Rows, prefs: dict) -> None:
    hosts = {}
    for key, value in prefs.items():
        m = re.fullmatch(r"mail\.account\.([^.]+)\.identities", key)
        if m:
            server = prefs.get(f"mail.account.{m.group(1)}.server", "")
            host = prefs.get(f"mail.server.{server}.hostname", "")
            for ident in value.split(","):
                hosts[ident.strip()] = host
    for key, value in prefs.items():
        m = re.fullmatch(r"mail\.identity\.([^.]+)\.useremail", key)
        if not m:
            continue
        kind = host_kind(hosts.get(m.group(1), "")) or classify(value)
        if kind:
            rows.add(value, [kind], "thunderbird")
            rows.name(value, kind)


# -- a Mac ----------------------------------------------------------------------

_MAC_CACHE: dict = {}
# True once this run let macOS ask: setup then ends by saying where to remove
# the permission (mac_removal).
MAC_ASKED = False
# The app macOS names in its question: the one setup runs in. TERM_PROGRAM
# says which; any other app is "the app you run setup in".
TERM_APPS = {"Apple_Terminal": "Terminal", "iTerm.app": "iTerm", "vscode": "Visual Studio Code",
             "WezTerm": "WezTerm", "ghostty": "Ghostty", "Hyper": "Hyper", "WarpTerminal": "Warp"}


def mac_app(environ=None) -> str:
    """The name of the app macOS will name when it asks, or "" when setup
    cannot tell which app it runs in."""
    return TERM_APPS.get(str((environ if environ is not None else os.environ).get("TERM_PROGRAM", "")), "")


def mac_before(environ=None) -> str:
    """What to tell the person before macOS asks: which app it names, why,
    and what a yes lets that app do."""
    app = mac_app(environ)
    named = app or "the app you run setup in (usually Terminal)"
    return (f"macOS will ask whether {named} may control Mail and read your calendars. It names "
            f"{app or 'that app'} because setup runs in it. A yes stays with {app or 'that app'}: any "
            f"program you run in it may then do the same, until you remove it. Setup uses it once, "
            f"to list your accounts.")


def mac_removal(environ=None) -> str:
    """The one place to remove the permission setup's question gave."""
    app = mac_app(environ) or "the app you ran setup in (usually Terminal)"
    return (f"To remove the Mail and Calendar permission: open System Settings, Privacy & Security. "
            f"Under Automation, switch Mail off for {app}. Under Calendars, switch {app} off.")


def _run_osascript(opts: dict, timeout: float):
    """(exit code or None, output, error text) of the Mac script."""
    try:
        p = subprocess.run([OSASCRIPT, "-l", "JavaScript", str(MAC_SCRIPT), json.dumps(opts)],
                           capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "", f"no answer in {timeout:.0f} s"
    except OSError as e:
        return None, "", f"{type(e).__name__}: {e}"
    return p.returncode, p.stdout, p.stderr


def mac_read(ask: bool = False, run=None, now=None) -> dict:
    """What this Mac's Mail and Calendar say: {"mail": {"state", "accounts"},
    "calendar": {"state", "sources"}}, or {"error": text}. `run(opts,
    timeout)` stands in for osascript in a test. An answer is kept for
    MAC_CACHE_S seconds: a read that asked serves both kinds of read, one
    that did not serves only another that does not ask."""
    now = time.monotonic() if now is None else now
    kept = _MAC_CACHE if run is None else {}
    if kept.get("at") is not None and now - kept["at"] < MAC_CACHE_S \
            and (kept["asked"] or not ask):
        return kept["doc"]
    rc, out, err = (run or _run_osascript)({"ask": bool(ask)}, MAC_TIMEOUT[bool(ask)])
    if ask and rc is not None:
        global MAC_ASKED
        MAC_ASKED = True
    try:
        doc = json.loads(out) if rc == 0 else None
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        doc = {"error": (err or out or "no answer").strip().splitlines()[-1][:300]
               if (err or out) else "no answer"}
    if run is None:
        _MAC_CACHE.update(at=now, doc=doc, asked=bool(ask))
    return doc


def mac_rows(rows: Rows, doc: dict) -> None:
    """Each Mail account and each calendar account, with the kind that reads
    it: Exchange is Outlook, a Google server is Gmail, and an account only
    the Mac's own apps read (iCloud, another mail server) is this Mac's. An
    account in Mail can be read through this Mac's Mail too."""
    mail = doc.get("mail") if isinstance(doc.get("mail"), dict) else {}
    for acct in mail.get("accounts") or []:
        if not isinstance(acct, dict) or acct.get("enabled") is False:
            continue
        kind, where = _mail_kind(str(acct.get("type") or ""), str(acct.get("server") or ""))
        for addr in _strings(acct.get("addresses")):
            rows.add(addr, [kind, "mac"], where)
            rows.name(addr, kind)
            rows.name(addr, "mac")
    cal = doc.get("calendar") if isinstance(doc.get("calendar"), dict) else {}
    for src in cal.get("sources") or []:
        title = str(src.get("title") or "") if isinstance(src, dict) else ""
        if not is_address(title):
            continue
        kind = "outlook" if src.get("type") == "exchange" else (classify(title) or "mac")
        rows.add(title, [kind], "mac_calendar")
        if kind != "mac":
            rows.name(title, kind)


def _mail_kind(type_: str, server: str) -> tuple[str, str]:
    t, s = type_.lower(), server.lower().rstrip(".")
    if "icloud" in t or re.search(r"(^|\.)mail\.me\.com$", s):
        return "mac", "mac_icloud"
    if "ews" in t or "exchange" in t or host_kind(s) == "outlook":
        return "outlook", "mac_mail"
    if host_kind(s) == "gmail":
        return "gmail", "mac_mail"
    return "mac", "mac_mail"


MAC_STATES = {"allowed", "not asked yet", "refused", "Mail is not open", "restricted",
              "add-only", "timed out"}


def mac_note(doc: dict, asked: bool) -> dict:
    """{"read": bool, "say": text}: whether Mail or Calendar was read, and a
    sentence for the person when one was not."""
    if "error" in doc:
        return {"read": False, "say": f"This Mac's Mail and Calendar could not be read: {doc['error']}"}
    mail = (doc.get("mail") or {}).get("state", "")
    cal = (doc.get("calendar") or {}).get("state", "")
    read = mail == "allowed" or cal == "allowed"
    parts = []
    if mail == "Mail is not open":
        parts.append("Mail is not open, so its accounts were not read; open Mail and look again")
    elif mail == "refused":
        parts.append("macOS refused to let setup read Mail's accounts (System Settings > "
                     "Privacy & Security > Automation changes that)")
    elif mail == "not asked yet" and not asked:
        parts.append("Mail's accounts were not read: macOS asks you first")
    elif mail in ("not asked yet", "timed out"):
        parts.append("macOS's question about Mail got no answer in time: answer it on this "
                     "Mac's screen, then look again")
    if cal == "refused":
        parts.append("macOS refused to let setup read Calendar (System Settings > Privacy & "
                     "Security > Calendars changes that)")
    elif cal == "not asked yet" and not asked:
        parts.append("Calendar's accounts were not read: macOS asks you first")
    elif cal == "not asked yet":
        parts.append("macOS's question about Calendar got no answer in time: answer it on "
                     "this Mac's screen, then look again")
    return {"read": read, "say": "; ".join(parts) + "." if parts else ""}


# -- all of it --------------------------------------------------------------

def found(ea_dir=None, *, home=None, platform: str | None = None, ask_mac: bool = False,
          mac_run=None, xdg: str | None = None, mx=None) -> dict:
    """{"rows": [...], "mac": None or {"read", "say", "can_ask"}}: every
    account this machine can name, merged by address."""
    ea_dir = Path(ea_dir or os.environ.get("EA_DIR") or Path.home() / ".ea")
    home = Path(home) if home is not None else Path.home()
    if xdg is None and home == Path.home():
        xdg = os.environ.get("XDG_CONFIG_HOME") or None
    platform = platform or sys.platform
    rows = Rows()
    install_rows(rows, ea_dir, mx)
    mac = None
    if platform == "darwin":
        doc = mac_read(ask_mac, run=mac_run)
        mac_rows(rows, doc)
        # Looking again can still read something: a question never asked or
        # never answered, or Mail opened since.
        states = {(doc.get(k) or {}).get("state") for k in ("mail", "calendar")}
        can_ask = bool(states & {"not asked yet", "timed out", "Mail is not open"})
        mac = {**mac_note(doc, ask_mac), "can_ask": can_ask,
               **({"before": mac_before()} if can_ask else {}),
               **({"removal": mac_removal()} if MAC_ASKED else {})}
    else:
        goa_rows(rows, home, xdg)
    thunderbird_rows(rows, home)
    sign_in_rows(rows, ea_dir)
    return {"rows": rows.done(), "mac": mac}


def options(found_doc: dict, platform: str | None = None) -> list[dict]:
    """The list's options, one per address and kind: {"value": "kind:address",
    "kind", "address", "label", "where", "pickable", "note"}. This Mac's
    Mail is named as a second way where the address has another kind too."""
    out = []
    for row in found_doc.get("rows") or []:
        for kind in row["kinds"]:
            ok = pickable(kind, platform)
            label = "Read it through this Mac's Mail" if kind == "mac" and len(row["kinds"]) > 1 \
                else KINDS[kind]["label"]
            out.append({"value": f"{kind}:{row['address']}", "kind": kind, "address": row["address"],
                        "label": f"{label}: {row['address']}",
                        "where": ", ".join(row["where"]), "pickable": ok,
                        "note": KINDS[kind].get("note", "") if ok else NOT_YET.get(kind, "Not read on this computer.")})
    return out


def option_text(o: dict) -> str:
    """One option on one line at the terminal."""
    return o["label"] + (f" ({o['where']})" if o["where"] else "") + (f". {o['note']}" if o["note"] else "")


def mac_scope():
    """What the assistant may read through this Mac's Mail and Calendar
    (native_accounts.NativeScope), while the owner's copy of the choice says
    the mail comes from there; None when it does not or cannot be read."""
    try:
        doc, _err = _accounts_module().owner_choice()
        if ((doc or {}).get("mail") or {}).get("backend") != "macos":
            return None
        import native_accounts
        return native_accounts.load_scope()
    except Exception:  # noqa: BLE001 - the doctor says what is wrong with either file
        return None


def default_picks(ea_dir=None, mx=None) -> list[str]:
    """What Enter takes: the choice an earlier setup recorded (its mail
    account first, then Outlook when the calendar is Outlook's), else the
    work address in the kind its domain or its MX records say (work_kind),
    Outlook when they cannot tell, as setup's mail question did before the
    list."""
    ea_dir = Path(ea_dir or os.environ.get("EA_DIR") or Path.home() / ".ea")
    rec = recorded(ea_dir)
    work = work_address(ea_dir)
    mail, cal = rec.get("mail") or {}, rec.get("calendar") or {}
    if mail.get("backend") == "gmail" and mail.get("account"):
        picks = [f"gmail:{mail['account']}"]
        if cal.get("backend") == "graph":
            picks.append(f"outlook:{work}")
        return picks
    scope = mac_scope() if pickable("mac") else None
    if scope and scope.accounts:
        return [f"mac:{a.addresses[0].lower()}" for a in scope.accounts] + \
            ([f"outlook:{work}"] if cal.get("backend") == "graph" else [])
    kind = classify(work) or (work_kind(work, mx)[0] if work else "")
    return [f"{kind or 'outlook'}:{work}"]


# -- picks ------------------------------------------------------------------

def parse_pick(text) -> tuple[str, str] | None:
    """(kind, address) of "kind:address" (Outlook's address may be empty: its
    sign-in names the account), or of a bare webmail address; None for
    anything else."""
    text = str(text or "").strip()
    if ":" in text:
        kind, _, addr = text.partition(":")
        kind, addr = kind.strip().lower(), addr.strip().lower()
        if kind in KINDS and (is_address(addr) or (kind == "outlook" and not addr)):
            return kind, addr
        return None
    if is_address(text) and classify(text):
        return classify(text), text.lower()
    return None


def pick_text(kind: str, address: str) -> str:
    return f"{kind}:{address}"


def picks_problem(items: list, platform: str | None = None) -> str | None:
    """What is wrong with a list of picks, or None."""
    if not items:
        return ("Pick the account that holds your mail. Not listed? Add it as kind:address, "
                "such as outlook:you@example.edu or gmail:you@gmail.com.")
    seen: dict[str, str] = {}
    outlook = 0
    for item in items:
        got = parse_pick(item)
        if got is None:
            return (f"{item} is not an account: write it as kind:address, such as "
                    "outlook:you@example.edu or gmail:you@gmail.com.")
        kind, addr = got
        if not pickable(kind, platform):
            return NOT_YET.get(kind, f"{KINDS[kind]['label']} is not read on this computer.")
        if addr and seen.get(addr, kind) != kind:
            return (f"{addr} is in one place: pick it as {KINDS[seen[addr]]['short']} or as "
                    f"{KINDS[kind]['short']}, not both.")
        if addr:
            seen[addr] = kind
        outlook += kind == "outlook"
    if outlook > 1:
        return "The assistant reads one Microsoft account: pick one Outlook account."
    return None


def picks_of(items) -> list[tuple[str, str]]:
    """The (kind, address) of each pick that parses, in order, once each."""
    out = []
    for item in items or []:
        got = parse_pick(item)
        if got and got not in out:
            out.append(got)
    return out


def mail_pick(items, chosen=None) -> tuple[str, str] | None:
    """The pick whose mail the assistant reads: `chosen` when it is one of
    the picks, else the first pick."""
    picks = picks_of(items)
    want = parse_pick(chosen) if chosen else None
    if want in picks:
        return want
    return picks[0] if picks else None


# -- the command ------------------------------------------------------------

def render(doc: dict, defaults: list[str]) -> str:
    """The list as text: the options with their numbers, the ones that
    cannot be picked after them, and what Enter takes."""
    opts = options(doc)
    lines = ["Accounts this machine knows:"]
    n = 0
    for o in opts:
        if o["pickable"]:
            n += 1
            lines.append(f"  {n}) {option_text(o)}")
    for o in opts:
        if not o["pickable"]:
            lines.append(f"  -  {option_text(o)}")
    if n == 0:
        lines.append("  (none found)")
    lines.append("Default: " + ", ".join(defaults))
    mac = doc.get("mac")
    if mac and mac.get("say"):
        lines.append(mac["say"] + (" To look in Mail and Calendar: add --ask-mac (macOS asks on "
                                   "this Mac's screen)." if mac.get("can_ask") else ""))
        if mac.get("can_ask"):
            lines.append(mac_before())
    if mac and mac.get("removal"):
        lines.append(mac["removal"])
    lines.append(f"Not listed? Add it as kind:address. Something else? Ask in {DISCUSSIONS}.")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The accounts this machine can name, for setup.",
                                 allow_abbrev=False)
    ap.add_argument("--json", action="store_true", help="the rows, options and defaults as JSON")
    ap.add_argument("--ea-dir", default=os.environ.get("EA_DIR", str(Path.home() / ".ea")))
    ap.add_argument("--ask-mac", action="store_true",
                    help="on a Mac, let macOS ask once to read Mail's and Calendar's accounts")
    a = ap.parse_args(argv)
    doc = found(a.ea_dir, ask_mac=a.ask_mac)
    defaults = default_picks(a.ea_dir)
    if a.json:
        print(json.dumps({**doc, "options": options(doc), "defaults": defaults}, indent=1))
    else:
        print(render(doc, defaults))
    return 0


if __name__ == "__main__":
    sys.exit(main())
