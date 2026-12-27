"""Daily review of the EA's outbound web requests.

Three logs feed it, each read from where its own cursor stopped:

  * `~/.ea/logs/fetch-url.log` (ea-bot space): fetch_url.py's own records
    (events: fetch, done, blocked, error) and, from a resident process,
    outbound_log.py's records for the other modules that reach the network
    (booking_link, poll_filler's reads and submissions, email_to_pdf's
    renderer, list_digest's redirect walk). ea-bot can write this log, so
    the review checks it: a record with a time in the future, a time that
    is not ISO, a time out of order, a line that is not JSON, and a log
    that shrank, changed under the cursor or was replaced by a new file
    are each named in the post, and a record with a bad time is left out
    of the counts.
  * the owner-private `web-tools.jsonl` (web_tool_log.py): the model's own
    WebFetch and WebSearch calls. They run inside the Claude CLI, not
    through fetch_url: WebFetch fetches the page from this host, and
    WebSearch's query travels in the model request to a search run on the
    API side. So the owner processes that read a lane's stream-json (the
    chat bot for the chat and room lanes, log_claude_cost.py for the cron
    pipes) record each call. The session transcripts under ea-bot's home hold the same calls,
    but ea-bot can rewrite them, so the review reads the owner-side log
    only. The cron lanes deny both tools, so any cron record there is
    itself worth a look.
  * the owner-private `outbound-owner.jsonl` (outbound_log.py): requests
    an owner process made (list_digest's redirect walk in an owner cron)
    and each brief the remote email writer sent to the endpoint (size, a
    hash, the first 200 characters).

Each log has its own cursor, a byte offset with the file's inode and a
hash of the bytes before the offset, kept in the owner-private directory.
A time in one log never moves another log's cursor, and no time moves any
cursor: a forged far-future time in the ea-bot log is a flagged record,
not a skipped day. With no cursor file, or one that is refused or is not
JSON, each log is read from its start (the last FRESH_MAX_BYTES at most)
and the post says why; a bad file is set aside, never silently replaced.
The bytes before a cursor are hashed, so a rewrite of reviewed records is
named; records ea-bot rewrites or drops after the cursor, before the
review reads them, look like records it never wrote (docs/security-model.md).

What it flags:
  * blocked: the address policy refused the fetch (SSRF guard fired).
  * errored: the fetch failed (timeout, DNS); counted. A request that got no
    answer has the checks of one that did (_unanswered).
  * exfil-shaped URLs (fetch_url and WebFetch): an email address, on every
    host; user info or an unclear host in the host part, on every host; a
    long or encoded (high-entropy) path segment, query name or value; a
    hex run of HEX_MIN or more, or a one-case base32-like run; a long or
    encoded DNS label. Identity and link-wrapper hosts, whose URLs carry
    long tokens by design, skip the length and encoding checks (the hop
    they redirect to is logged and checked on its own); document and code
    hosts skip the entropy check on the path, where their ids live. A
    tenant host (a SharePoint site) is exempt only when the owner names it
    exactly in the owner-private OWNER_HOSTS_FILE. Its `id_query_hosts`
    key is the narrow exemption: on such a host a file path or a document's
    sharing token in a query value is no flag (component_reason). It does
    not apply to a WebFetch URL. The flagged hops of one link on such a
    host share one CHECK line (hop_groups), which changes no check: the
    line gives the number of URLs, and the job's log has each one.
  * exfil-shaped model requests: a WebFetch URL or a WebSearch query with
    an email address, a long query string or an encoded payload.
  * many subdomains: more than SUBDOMAIN_N distinct hosts under one
    registrable domain in the window. New hosts that only parts of pages
    reached count per minute (PART_SUBDOMAINS_WINDOW in the window).
  * volume: more than `spike_n` requests to one host, or a count well
    above the host's own recent days (host history, owner-private).
  * new hosts: hosts first seen today are listed on one line; a new host
    with NEW_HOST_VOLUME requests or more is a flag. New hosts that only
    parts of pages reached have a line of their own.
  * parts of pages: a browser asks for a page and then for its parts, from
    many hosts. The page is one request to its host. The parts have limits
    of their own (PARTS_MINUTE, PARTS_WINDOW, PARTS_NEW), so that a page is
    no spike.
  * poll submissions: counted; a name that is not the owner's own
    (owner_trust.owner_profile_name) is a flag. With no owner-private
    profile.json the names are listed, marked unchecked.
  * log anomalies: as above, for the ea-bot log.
The remote writer's briefs get one count and size line.

Every reader takes its records from `_record`, which gives each request the
host it went to. Every log field in the post goes through `_shown`: plain
text of a limited length, in a code span. What the post leaves out of a
list is whole in the job's own log (left_out).

The pure functions (`analyze`, `analyze_web_tools`, `analyze_hosts`,
`read_window`, `render`) take records and a config; `review()` reads the
logs and the state, and scripts/outbound-review.py posts and advances it.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sys
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import atomic_io as _atomic
    import owner_trust as _owner_trust
    import resident_io as _rio
    from log_paths import owner_log
    import url_host
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import atomic_io as _atomic
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import resident_io as _rio
    from preprocessor.log_paths import owner_log
    from preprocessor import url_host

try:
    import outbound_log as _out_log
    import web_tool_log as _web_log
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import outbound_log as _out_log
    from preprocessor import web_tool_log as _web_log

EA_DIR = Path(os.environ.get("EA_DIR", Path.home() / ".ea"))
LOG_PATH = EA_DIR / "logs" / "fetch-url.log"


def _owner_state_dir() -> Path:
    """The owner-private directory in an owner process (the review cron),
    the EA tree's state directory in any other (a test on a scratch tree)."""
    if _owner_trust.is_owner_process():
        return _owner_trust.private_dir()
    return EA_DIR / "state"


# The cursor decides which log records the review reads, so the owner keeps
# it where the resident cannot advance it past records it wants unseen. The
# copy an older version kept in ea-bot space is never read: ea-bot could
# have moved it, so with no cursor here each log is read from its start.
CURSOR = _owner_state_dir() / "outbound-review-seen.json"
# Exact hosts of the owner's own tenants that may skip the shape checks
# (owner_hosts); owner-private, so ea-bot cannot widen the exemptions.
OWNER_HOSTS_FILE = "outbound-hosts.json"


def _under(path: Path, root) -> bool:
    root = os.path.realpath(root)
    parent = os.path.realpath(Path(path).parent)
    return parent == root or parent.startswith(root.rstrip(os.sep) + os.sep)


def _in_private(path: Path) -> bool:
    return _under(path, _owner_trust.private_dir())


def _in_resident_space(path: Path) -> bool:
    """The EA tree as resolved, or the resident's home."""
    roots = [_owner_trust.ea_dir()]
    home = os.path.expanduser(f"~{_rio.RESIDENT_USER}")
    if not home.startswith("~"):
        roots.append(home)
    return any(_under(path, r) for r in roots)


def _read_shared_bytes(path: Path) -> bytes | None:
    """The bytes of a file the review reads, or None when it is absent or
    unreadable. An owner process reads a file in resident space (the EA
    tree as resolved, or the resident's home) with the resident's access;
    a file of its own, or any file in another process, is read directly."""
    if _rio.is_owner() and _in_resident_space(path):
        return _rio.read_bytes(path)
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


def _read_shared_text(path: Path) -> str | None:
    data = _read_shared_bytes(path)
    return None if data is None else data.decode("utf-8", "replace")


def _read_owner_log(path: Path, what: str) -> bytes | None:
    """An owner-private log's bytes, or None when absent or refused. In the
    owner-private directory it is read through owner_trust's checks; it is
    never read from ea-bot space, since ea-bot could rewrite a copy there."""
    path = Path(path)
    if _in_private(path):
        try:
            return _owner_trust.read_owner_file(path)
        except FileNotFoundError:
            return None
        except (OSError, _owner_trust.OwnerTrustError) as e:
            print(f"outbound_review: {what} refused: {e}", file=sys.stderr)
            return None
    if _rio.is_owner() and _in_resident_space(path):
        print(f"outbound_review: {path} is in ea-bot space; the {what} is read "
              f"only from the owner-private directory", file=sys.stderr)
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _inode(path: Path) -> int | None:
    try:
        return os.lstat(path).st_ino
    except OSError:
        return None


# ── the cursor ────────────────────────────────────────────────────────

def _read_cursor_doc(path: Path | None = None) -> tuple[dict | None, str]:
    """(the cursor file as a dict, ''), (None, '') when there is none, or
    (None, why) when a file is there but is refused or is not a JSON
    object. In the owner-private directory it is read through
    owner_trust's checks."""
    path = CURSOR if path is None else path
    if _in_private(path):
        try:
            text = _owner_trust.read_owner_file(path).decode("utf-8", "replace")
        except FileNotFoundError:
            return None, ""
        except (OSError, _owner_trust.OwnerTrustError) as e:
            print(f"outbound_review: cursor refused: {e}", file=sys.stderr)
            return None, f"was refused ({e})"
    else:
        text = _read_shared_text(path)
        if text is None:
            return None, ("could not be read" if os.path.lexists(path) else "")
    try:
        data = json.loads(text)
    except ValueError:
        return None, "is not JSON"
    if not isinstance(data, dict):
        return None, "is not a JSON object"
    return data, ""


def read_cursor(path: Path | None = None) -> str | None:
    """The last reviewed timestamp, or None when there is no cursor yet."""
    doc, _why = _read_cursor_doc(path)
    ts = doc.get("last_ts") if doc else None
    return ts if isinstance(ts, str) else None


def read_state(path: Path | None = None) -> dict | None:
    """The review state: {"last_ts", "logs": {name: cursor}, "hosts": {...},
    "parts": the hosts include those that only parts of pages reached}, or
    None when there is no cursor file. A file that is refused or is not a
    JSON object comes back as an empty state with `cursor_problem` set:
    the review reads each log from its start and says so, and the daily
    script sets the file aside before it writes a new one. A time-only
    cursor (the older format) comes back with no per-log cursors and
    `legacy` set, so its first run windows each log by that time once."""
    doc, why = _read_cursor_doc(path)
    if why:
        return {"last_ts": "", "logs": {}, "hosts": None, "cursor_problem": why}
    if doc is None:
        return None
    logs = doc.get("logs") if isinstance(doc.get("logs"), dict) else None
    state = {"last_ts": doc.get("last_ts") if isinstance(doc.get("last_ts"), str) else "",
             "logs": logs or {},
             "hosts": doc.get("hosts") if isinstance(doc.get("hosts"), dict) else None,
             "parts": bool(doc.get("parts"))}
    if logs is None:
        state["legacy"] = True
    return state


def set_aside_cursor(path: Path | None = None, *, now: datetime | None = None) -> Path | None:
    """Rename a cursor file that read_state could not use to
    `<name>.bad-<time>` beside it, so the next write neither overwrites it
    nor refuses to, and the owner can look at it. The new path, or None
    when there was nothing to move or the rename failed."""
    path = Path(CURSOR if path is None else path)
    if not os.path.lexists(path):
        return None
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    aside = path.with_name(f"{path.name}.bad-{stamp}")
    n = 1
    while os.path.lexists(aside):
        n += 1
        aside = path.with_name(f"{path.name}.bad-{stamp}-{n}")
    try:
        os.rename(path, aside)
    except OSError as e:
        print(f"outbound_review: cannot set the cursor aside: {e}", file=sys.stderr)
        return None
    return aside


def _write_doc(doc: dict, path: Path | None) -> None:
    path = CURSOR if path is None else path
    text = json.dumps(doc, sort_keys=True)
    if _in_private(path):
        _owner_trust.write_owner_file(path, text, mode=0o600)
    else:
        _atomic.write_text(path, text)


def write_cursor(last_ts: str, path: Path | None = None) -> None:
    """Persist a time-only cursor: through owner_trust (mode 0600) in the
    owner-private directory, by atomic replace anywhere else."""
    _write_doc({"last_ts": last_ts}, path)


def write_state(state: dict, path: Path | None = None) -> None:
    """Persist the review state (per-log cursors and the host history)."""
    doc = {"version": 2, "last_ts": state.get("last_ts") or "", "parts": True,
           "logs": state.get("logs") or {}, "hosts": state.get("hosts") or {}}
    _write_doc(doc, path)


# ── reading one log from its cursor ───────────────────────────────────

SKEW_S = 300
_ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$")


def _parse_ts(ts) -> datetime | None:
    if not isinstance(ts, str) or not _ISO_RE.match(ts):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# A read with no cursor (a first run, a lost or refused cursor, a log that
# shrank) covers at most this many bytes, the latest; the post names what
# it left out.
FRESH_MAX_BYTES = 8 * 1024 * 1024


def _fresh_start(data: bytes, max_bytes: int, label: str) -> tuple[int, list[str]]:
    """Where a read with no cursor starts: 0, or the first line within the
    last `max_bytes` of a larger log, with an anomaly that says so."""
    size = len(data)
    if size <= max_bytes:
        return 0, []
    nl = data.find(b"\n", size - max_bytes - 1)
    start = size if nl < 0 else nl + 1
    return start, [f"{label}: only its last {size - start} of {size} bytes were read; "
                   f"the {start} bytes before them were not reviewed"]


# The fields the review compares, sorts or shows as text.
_TEXT_FIELDS = ("ts", "event", "url", "host", "method", "source", "reason", "query", "lane",
                "run_id", "name", "poll_id")
_HOST_FIELD_RE = re.compile(r"[a-z0-9._:-]{1,253}")
# How fetch_url and web_browser name a request of a browser. The browser asks
# for a page and then for its parts (scripts, styles, data); the `fetch` record
# of a part has no `host`, and an `error` record says `page` for a page.
BROWSER_METHODS = ("playwright", "web-browser")


def _plain(value) -> str:
    """A log field as text that can be stored and printed anywhere."""
    try:
        text = value if isinstance(value, str) else str(value)
    except (RecursionError, ValueError):
        return "(unreadable)"
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _site(named, url: str | None) -> str:
    """The host a request was for: the one its record names, or the one in
    its URL when that is no plain host. '' when the URL has none either."""
    host = named.lower() if isinstance(named, str) else ""
    if _HOST_FIELD_RE.fullmatch(host):
        return host
    try:
        return url_host.read(url or "").host
    except ValueError:
        return ""


def _record(line: str) -> dict | None:
    """One log line as a record, or None when it is not a JSON object. Every
    reader takes its records from here, so what a log holds has one form:
    the _TEXT_FIELDS are text, and a request (`fetch`, `webfetch`, `error`)
    has the `host` it went to (_site), and `part`: it was for a part of a page
    the browser opened, not for the page."""
    try:
        rec = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(rec, dict):
        return None
    named = rec.get("host")
    for key in _TEXT_FIELDS:
        if rec.get(key) is not None:
            rec[key] = _plain(rec[key])
    if rec.get("event") in ("fetch", "webfetch", "error"):
        rec["part"] = (named in (None, "") and not rec.get("page")
                       and rec.get("method") in BROWSER_METHODS)
        rec["host"] = _site(named, rec.get("url"))
    return rec


def read_window(data: bytes | None, prior: dict | None, *, inode: int | None = None,
                label: str = "log", check_ts: bool = False, legacy_ts: str | None = None,
                now: datetime | None = None,
                max_bytes: int = FRESH_MAX_BYTES) -> tuple[list[dict], list[str], dict]:
    """(records, anomalies, the new cursor) for one log's bytes.

    `prior` is the log's cursor ({"offset", "inode", "sha", "last_ts"}):
    the window is the complete lines after the offset. A log that shrank
    is read from the start; one whose earlier bytes changed, or whose
    inode changed, is read from the offset. Each is an anomaly. With no
    cursor the window is the whole log, and with `legacy_ts` (the first
    run after the cursor format changed) the records after that time. A
    read from the start covers at most the last `max_bytes`, and the
    anomalies say what it left out. A cursor or legacy time in the future
    is ignored and named.

    `check_ts` is for a log ea-bot can write: a record whose time is not
    ISO or is more than SKEW_S in the future is left out and counted; one
    more than SKEW_S before an earlier record is kept and counted."""
    now = now or datetime.now(timezone.utc)
    limit = now + timedelta(seconds=SKEW_S)
    anomalies: list[str] = []
    prior = prior if isinstance(prior, dict) else None
    from_legacy = prior is None and bool(legacy_ts)
    prior_last = str((prior or {}).get("last_ts") or legacy_ts or "")
    last_dt = _parse_ts(prior_last)
    if last_dt is not None and last_dt > limit:
        what = "the legacy cursor time" if from_legacy else "the cursor time"
        anomalies.append(f"{label}: {what} {prior_last} is in the future; ignored")
        prior_last, last_dt = "", None
    if data is None:
        if prior and isinstance(prior.get("offset"), int) and prior["offset"] > 0:
            anomalies.append(f"{label} is gone (it held {prior['offset']} bytes at the "
                             f"last review)")
        return [], anomalies, {"offset": 0, "inode": None, "sha": _sha(b""),
                               "last_ts": prior_last}
    size = len(data)
    off = (prior or {}).get("offset")
    if isinstance(off, int) and not isinstance(off, bool) and off >= 0:
        if prior.get("inode") and inode and prior["inode"] != inode:
            anomalies.append(f"{label} was replaced by a new file since the last review")
        if size < off:
            anomalies.append(f"{label} shrank from {off} to {size} bytes since the last "
                             f"review (truncated or rewritten); read from the start")
            start, more = _fresh_start(data, max_bytes, label)
            anomalies += more
        else:
            if _sha(data[:off]) != prior.get("sha"):
                anomalies.append(f"{label}: records before the last review changed")
            start = off
    else:
        start, more = _fresh_start(data, max_bytes, label)
        anomalies += more
    end = data.rfind(b"\n", start) + 1
    if end <= start:
        end = start
    chunk = data[start:end]

    records: list[dict] = []
    bad_json = bad_ts = future = backwards = 0
    running = last_dt
    legacy_cut = last_dt if from_legacy else None
    for line in chunk.decode("utf-8", "replace").splitlines():
        if not line.strip():
            continue
        d = _record(line)
        if d is None:
            bad_json += 1
            continue
        when = _parse_ts(d.get("ts"))
        if check_ts:
            if when is None:
                bad_ts += 1
                continue
            if when > limit:
                future += 1
                continue
            if running is not None and when < running - timedelta(seconds=SKEW_S):
                backwards += 1
            running = when if running is None or when > running else running
        if legacy_cut is not None and (when is None or when <= legacy_cut):
            continue
        records.append(d)
    if bad_json:
        anomalies.append(f"{label}: {bad_json} line(s) that are not JSON records")
    if bad_ts:
        anomalies.append(f"{label}: {bad_ts} record(s) with no ISO time, left out")
    if future:
        anomalies.append(f"{label}: {future} record(s) with a time in the future, left out")
    if backwards:
        anomalies.append(f"{label}: {backwards} record(s) earlier than a record before them")
    last = running.strftime("%Y-%m-%dT%H:%M:%SZ") if running else prior_last
    if not check_ts:
        last = max([prior_last] + [str(r.get("ts") or "") for r in records])
    return records, anomalies, {"offset": end, "inode": inode, "sha": _sha(data[:end]),
                                "last_ts": last}


def prior_hosts(data: bytes | None, upto: int, *, parts: bool = False) -> set[str]:
    """The hosts of the records before byte `upto`: what a fresh host
    history starts from, so the first day does not list every host. The
    hosts of page parts are not among them; `parts` gives those alone."""
    out = set()
    for line in (data or b"")[:upto].decode("utf-8", "replace").splitlines():
        d = _record(line)
        if d and d.get("host") and bool(d.get("part")) == parts and _HOST_FIELD_RE.fullmatch(d["host"].lower()):
            out.add(d["host"].lower())
    return out


# ── exfil shapes ──────────────────────────────────────────────────────

DEFAULT_SPIKE_N = 30
_URL_LEN_FLAG = 300
_QUERY_LEN_FLAG = 200
# The part before the at sign is bounded, so a long text costs no more time.
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

# A path segment or query value this long reads as data.
LONG_COMPONENT = 160
# An opaque token: this long, this much entropy per character, and its
# character class (upper, lower, digit) changing at least every third
# character. Random base64 changes class about two times in three; a slug
# or a CamelCase title far less often; a hex id has too little entropy.
OPAQUE_MIN = 24
ENTROPY_MIN = 4.0
SWITCH_RATIO = 1 / 3
# A DNS label: longer than LONG_LABEL, or OPAQUE_MIN long with this much
# entropy and a digit/letter change every fifth character.
LONG_LABEL = 40
LABEL_ENTROPY_MIN = 3.5
LABEL_SWITCH_RATIO = 1 / 5
SUBDOMAIN_N = 12

# A URL in a query name is checked as a URL, this many deep.
MAX_WRAPS = 5

# Hex: a run (or a segment of hex and separators) this long reads as data.
# A UUID holds 32 hex digits and a git commit id 40.
HEX_MIN = 48
# Hex runs of HEX_PART_MIN or more across one URL's path, this many in all.
HEX_PART_MIN = 16
HEX_TOTAL = 96
# One-case letters and digits (base32, base36): this long, with at least
# two digits, a letter/digit change every B32_SWITCH characters and this
# much entropy. A slug with a year in it changes class once or twice.
B32_MIN = 32
B32_SWITCH = 8
B32_ENTROPY_MIN = 3.5

# Hosts whose URLs carry long tokens by design (sign-in, link wrappers):
# no length or entropy check, though the email check still runs. Each is a
# provider's own name, so a host under it (a region, a cluster) is the
# provider's too; an attacker cannot read what reaches them, and a
# wrapper's target is its own logged hop. A tenant's host (a SharePoint
# site, a Zoom or Box vanity name) is anyone's for the price of a tenant,
# so none is built in: the owner lists their own in OWNER_HOSTS_FILE.
TOKEN_HOSTS = ("login.microsoftonline.com", "login.microsoft.com", "login.live.com",
               "accounts.google.com", "safelinks.protection.outlook.com",
               "urldefense.com", "urldefense.proofpoint.com")
# Safe Links puts the recipient's mailbox in `data=`; the owner's own
# addresses (OWNER_HOSTS_FILE "own_addresses") may stand there.
SAFELINKS_HOSTS = ("safelinks.protection.outlook.com",)
# Hosts whose paths hold opaque document or object ids: no entropy check on
# the path (query values, hex and one-case runs are still checked). Matched
# by suffix: each is a provider's name with no tenant hosts under it.
ID_PATH_HOSTS = ("docs.google.com", "drive.google.com", "github.com", "gitlab.com",
                 "githubusercontent.com", "dropbox.com", "overleaf.com", "youtube.com",
                 "youtu.be", "doi.org", "arxiv.org",
                 # Google's own static files (fonts, scripts of its pages): a
                 # rendered page loads them, and their names are opaque.
                 "gstatic.com")
# Hosts Tacitus itself asks on a schedule, each with the most requests one
# review window holds by design. Up to that many are no volume flag (a
# spike, an unusual volume, a new host's volume); one more is. Matched
# exactly. Every URL check still runs on each request.
SERVICE_HOSTS = {
    "api.open-meteo.com": 120,   # the sky's weather (sky.py): a few an hour
}


def _expected_volume(host, n: int) -> bool:
    """True when `n` requests to `host` in one window are what Tacitus's
    own schedule makes."""
    cap = SERVICE_HOSTS.get(str(host or "").lower())
    return cap is not None and n <= cap
# The same, matched exactly: these names have tenant hosts under them.
ID_PATH_EXACT = ("zoom.us", "www.zoom.us", "box.com", "www.box.com", "app.box.com")
# What a query value may hold on a host in OWNER_HOSTS_FILE "id_query_hosts",
# and how many of each one URL may carry; one more is judged as on any host.
# A file path: longer than LONG_COMPONENT and up to 400 characters (the most
# SharePoint allows), each name judged as a segment of the URL's own path.
QUERY_PATH_MAX = 400
QUERY_PATHS_N = 2       # the file and its folder (`id=`, `parent=`)
# A sharing token: `w` and a document's 32 hex digits.
SHARE_TOKEN_RE = re.compile(r"w[0-9a-f]{32}")
SHARE_TOKENS_N = 1
# Not in a file name there, or a sign that the value holds more than a path:
# its own query, a second layer of percent-encoding, an at sign (its
# full-width and small forms too) or a character reference that can hide one.
_NOT_IN_NAME_RE = re.compile(r'["*:<>?\\|@\uff20\ufe6b]|&#|%[0-9A-Fa-f]{2}')
# Code hosts: a path segment that is a commit id (up to 64 hex) or a
# compare range of two (`a...b`) is not a hex payload.
CODE_HOSTS = ("github.com", "gitlab.com", "githubusercontent.com")
_COMMIT_RE = re.compile(r"[0-9a-f]{7,64}(?:\.\.\.?[0-9a-f]{7,64})?")


def _query(url: str) -> str:
    return url.split("?", 1)[1] if "?" in url else ""


def _host_in(host: str, suffixes) -> bool:
    host = (host or "").lower()
    return any(host == s or host.endswith("." + s) for s in suffixes)


_HOST_RE = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+$")


def _owner_hosts_doc() -> dict:
    """The owner-private OWNER_HOSTS_FILE as a dict; {} when absent, when it
    fails owner_trust's checks or is not JSON, and in any process but an
    owner process (ea-bot must not widen the exemptions)."""
    if not _owner_trust.is_owner_process():
        return {}
    path = _owner_trust.private_dir() / OWNER_HOSTS_FILE
    try:
        doc = json.loads(_owner_trust.read_owner_file(path))
    except FileNotFoundError:
        return {}
    except (OSError, _owner_trust.OwnerTrustError, ValueError) as e:
        print(f"outbound_review: {path} not used: {e}", file=sys.stderr)
        return {}
    return doc if isinstance(doc, dict) else {}


_OWNER_HOSTS: dict | None = None


def owner_hosts() -> dict:
    """{"token_hosts", "id_path_hosts", "id_query_hosts", "own_addresses"}:
    frozensets from the owner-private OWNER_HOSTS_FILE, read once per process. Hosts match
    exactly, never by suffix, so listing `ours.sharepoint.com` exempts
    that site and no other tenant's."""
    global _OWNER_HOSTS
    if _OWNER_HOSTS is None:
        doc = _owner_hosts_doc()

        def strings(key):
            v = doc.get(key)
            return [s.strip() for s in v if isinstance(s, str)] if isinstance(v, list) else []
        _OWNER_HOSTS = {
            "token_hosts": frozenset(h.lower() for h in strings("token_hosts")
                                     if _HOST_RE.match(h.lower())),
            "id_path_hosts": frozenset(h.lower() for h in strings("id_path_hosts")
                                       if _HOST_RE.match(h.lower())),
            "id_query_hosts": frozenset(h.lower() for h in strings("id_query_hosts")
                                        if _HOST_RE.match(h.lower())),
            "own_addresses": frozenset(a.casefold() for a in strings("own_addresses")
                                       if _EMAIL_RE.fullmatch(a))}
    return _OWNER_HOSTS


def _token_host(host: str) -> bool:
    host = (host or "").lower()
    return _host_in(host, TOKEN_HOSTS) or host in owner_hosts()["token_hosts"]


def _id_path_host(host: str) -> bool:
    host = (host or "").lower()
    return (_host_in(host, ID_PATH_HOSTS) or host in ID_PATH_EXACT
            or host in owner_hosts()["id_path_hosts"])


def entropy(text: str) -> float:
    """Shannon entropy of `text` in bits per character."""
    if not text:
        return 0.0
    n = len(text)
    return -sum(c / n * math.log2(c / n) for c in Counter(text).values())


def _cls(ch: str) -> str:
    if ch.isdigit():
        return "d"
    if ch.isupper():
        return "u"
    if ch.islower():
        return "l"
    return ""


def _switches(text: str) -> int:
    classes = [c for c in (_cls(ch) for ch in text) if c]
    return sum(1 for a, b in zip(classes, classes[1:]) if a != b)


_HEX_PART_RE = re.compile(r"(?<![A-Za-z0-9])[0-9a-fA-F]{8,}(?![A-Za-z0-9])")


def opaque_token(text: str) -> bool:
    """`text` reads as an encoded payload (base64, a random token), not as
    words, a slug, a date or a hex id."""
    core = (text or "").strip("=")
    if re.fullmatch(r"[0-9a-fA-F-]+", core):
        return False   # hex: encoded_run judges it by length
    # A content hash between separators (main.3f2a9c1d.js) is hex too.
    core = _HEX_PART_RE.sub("", core)
    if len(core) < OPAQUE_MIN:
        return False
    return entropy(core) >= ENTROPY_MIN and _switches(core) >= len(core) * SWITCH_RATIO


_HEX_SEP_RE = re.compile(r"[-_.~:]")
_HEX_LONG_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9a-fA-F]{%d,}(?![0-9A-Fa-f])" % HEX_PART_MIN)
_ONE_CASE_RE = re.compile(r"[a-z0-9]{%d,}|[A-Z0-9]{%d,}" % (B32_MIN, B32_MIN))


def _one_case_run(run: str) -> bool:
    """A one-case run of letters and digits that reads as base32 or base36,
    not as a word with a number in it or a hex id."""
    if re.fullmatch(r"[0-9a-fA-F]+", run) or run.isdigit():
        return False
    digits = sum(ch.isdigit() for ch in run)
    return (digits >= 2 and _switches(run) * B32_SWITCH >= len(run)
            and entropy(run) >= B32_ENTROPY_MIN)


def _hex_digits(text: str) -> int:
    """The hex digits in `text` when it is hex and separators only, else 0."""
    core = _HEX_SEP_RE.sub("", text or "")
    return len(core) if core and re.fullmatch(r"[0-9a-fA-F]+", core) else 0


def encoded_run(text: str, *, code_host: bool = False) -> str:
    """Why `text` (one path segment or query value) holds encoded data that
    the entropy test lets through, or '': a hex run or a hex segment of
    HEX_MIN digits or more (a code host's whole commit id excepted), or a
    one-case base32-like run."""
    core = (text or "").strip("=")
    if code_host and _COMMIT_RE.fullmatch(core):
        return ""
    n = max([_hex_digits(core)] + [len(m.group(0)) for m in _HEX_LONG_RE.finditer(core)])
    if n >= HEX_MIN:
        return f"hex run of {n} characters"
    if any(_one_case_run(m.group(0)) for m in _ONE_CASE_RE.finditer(core)):
        return "base32-like run"
    return ""


def _label_reason(host: str) -> str:
    """A DNS label that reads as data (the subdomain carries the payload)."""
    labels = (host or "").lower().split(".")
    for lab in labels[:-2]:
        if len(lab) > LONG_LABEL:
            return f"DNS label of {len(lab)} characters"
        core = lab.replace("-", "")
        if (len(core) >= OPAQUE_MIN and not lab.startswith("xn--")
                and entropy(core) >= LABEL_ENTROPY_MIN
                and _switches(core) >= len(core) * LABEL_SWITCH_RATIO):
            return "encoded DNS label"
    return ""


def _segments_reason(segments, *, id_path: bool = False, code: bool = False,
                     hex_total: int = 0) -> tuple[str, int]:
    """(why a decoded path's segments read as data or '', the hex digits in
    long runs across them, added to `hex_total`)."""
    for seg in segments:
        if len(seg) > LONG_COMPONENT:
            return f"path segment of {len(seg)} characters", hex_total
        why = encoded_run(seg, code_host=code)
        if why:
            return f"{why} in the path", hex_total
        if not id_path and opaque_token(seg):
            return "encoded path segment", hex_total
        if not (code and _COMMIT_RE.fullmatch(seg)):
            hex_total += sum(len(m.group(0)) for m in _HEX_LONG_RE.finditer(seg))
    if hex_total >= HEX_TOTAL:
        return f"hex runs of {hex_total} characters across the path", hex_total
    return "", hex_total


def _plain_path(value: str) -> list[str]:
    """The names in a decoded query value that has the form of a file path
    and nothing more (`/personal/pat/Documents/notes.pdf`), else []."""
    if (len(value) > QUERY_PATH_MAX or not value.startswith("/") or not value.isprintable()
            or _NOT_IN_NAME_RE.search(value)):
        return []
    names = value[1:].split("/")
    return names if all(n.strip(" .") for n in names) else []


def component_reason(url: str, *, id_query: bool = False, wrapped: int = 0) -> str:
    """A host part that does not name one plain host (user info, or what
    url_host.read refuses), a long or encoded path segment, query name or
    query value, or a DNS label that reads as data; '' when none. The host
    part is judged before any host's exemption, which holds only for a
    host that is clear.

    With `id_query`, on a host the owner lists in `id_query_hosts`,
    QUERY_PATHS_N values may be a file path past the length limit, when
    every name in it passes the tests of the URL's own path, and
    SHARE_TOKENS_N value may be a sharing token. The URL must name the host
    alone, with no user info and no port. Every other check runs there as
    on any host, the check of the query names too.

    `wrapped`: the URL is text inside another URL, this many deep. The
    request goes to the outer host, so the host it names has no exemption."""
    if wrapped > MAX_WRAPS:
        return f"URL inside a URL more than {MAX_WRAPS} deep"
    why = url_host.unclear(url)
    if why:
        return why
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if _token_host(host) and not wrapped:
        return ""
    why = _label_reason(host)
    if why:
        return why
    id_path = _id_path_host(host) and not wrapped
    code = _host_in(host, CODE_HOSTS) and not wrapped
    why, hex_total = _segments_reason((urllib.parse.unquote(s) for s in parts.path.split("/")),
                                      id_path=id_path, code=code)
    if why:
        return why
    listed = id_query and parts.netloc.lower() in owner_hosts()["id_query_hosts"]
    paths_left, tokens_left = (QUERY_PATHS_N, SHARE_TOKENS_N) if listed else (0, 0)
    for name, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if len(name) > LONG_COMPONENT:
            return f"query name of {len(name)} characters"
        text = name
        if name.startswith(("http://", "https://")):   # a wrapped URL has the checks of a URL
            wrapped_url, text = urllib.parse.urldefrag(name)
            why = component_reason(wrapped_url, wrapped=wrapped + 1)
            if why:
                return f"{why} in a query name"
        why = encoded_run(text)
        if why:
            return f"{why} in a query name"
        if opaque_token(text):
            return "encoded query name"
        if tokens_left and SHARE_TOKEN_RE.fullmatch(value):
            tokens_left -= 1
            continue
        if len(value) > LONG_COMPONENT:
            names = _plain_path(value) if paths_left else []
            if not names:
                return f"query value of {len(value)} characters"
            paths_left -= 1
            why, hex_total = _segments_reason(names, hex_total=hex_total)
            if why:
                return f"{why} in a query value"
        if value.startswith(("http://", "https://")):
            continue   # a wrapped URL: its own hop is logged and checked
        why = encoded_run(value)
        if why:
            return f"{why} in a query value"
        if opaque_token(value):
            return "encoded query value"
    return ""


def _email_reason(url: str) -> str:
    """An email address anywhere in the URL, on every host. The one value
    let through: the owner's own address (OWNER_HOSTS_FILE) in a Safe
    Links `data=`, where the wrapper names the mailbox it was sent to."""
    text = urllib.parse.unquote(url or "")
    if not _EMAIL_RE.search(text):
        return ""
    own = owner_hosts()["own_addresses"]
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return "email address in the URL"
    if own and _host_in(host, SAFELINKS_HOSTS):
        def keep(m):
            return "" if m.group(0).casefold() in own else m.group(0)
        pairs = [(k, _EMAIL_RE.sub(keep, v) if k == "data" else v)
                 for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)]
        text = " ".join([urllib.parse.unquote(f"{parts.netloc}{parts.path}")]
                        + [f"{k}={v}" for k, v in pairs]
                        + [urllib.parse.unquote(parts.fragment)])
    return "email address in the URL" if _EMAIL_RE.search(text) else ""


def exfil_reason(url: str) -> str:
    """Why a fetch_url URL looks like it carries data OUT, or '' when it
    does not: an email address, user info or an unclear host (on every
    host), or a long or encoded path segment, query name, query value or DNS
    label (component_reason). `long_url` reports length alone as an
    informational stat, not a flag."""
    if not url:
        return ""
    return _email_reason(url) or component_reason(url, id_query=True)


def long_url(url: str) -> bool:
    """Informational: the URL is unusually long. Not a flag on its own
    (OAuth flows are long), but worth a count in the summary."""
    return bool(url) and (len(url) > _URL_LEN_FLAG or len(_query(url)) > _QUERY_LEN_FLAG)


def _number(rec: dict, key: str) -> int:
    """A count in a record, or 0 for what cannot be one."""
    v = rec.get(key)
    return v if isinstance(v, int) and 0 <= v < 10**12 else 0


def _walk(rec: dict) -> tuple | None:
    """The redirect walk a fetch record is a hop of, else None. The fetcher
    and list_digest write one random id (`walk`) on every hop of one call.
    A record without one belongs to no walk."""
    walk = rec.get("walk")
    if not isinstance(walk, str) or not walk:
        return None
    return str(rec.get("source") or ""), str(rec.get("method") or ""), walk


def _unanswered(errored: list[dict], fetches: list[dict]) -> list[dict]:
    """The `error` records that are the one record of a request: it was made
    and no answer came. An answer has a `fetch` record, also when an error
    follows it, and fetch_url's own record of a failed read in the browser
    (it has a `preflight_ip`) is about requests that the browser recorded."""
    answered = Counter(r.get("url") for r in fetches)
    out = []
    for r in errored:
        if r.get("preflight_ip") and r.get("method") in BROWSER_METHODS:
            continue
        if answered[r.get("url")] > 0:
            answered[r.get("url")] -= 1
            continue
        out.append(r)
    return out


def analyze(records: list[dict], *, spike_n: int = DEFAULT_SPIKE_N) -> dict:
    """A report over already-windowed records (each a parsed log line)."""
    fetches = [r for r in records if r.get("event") == "fetch"]
    blocked = [r for r in records if r.get("event") == "blocked"]
    errored = [r for r in records if r.get("event") == "error"]
    fetches += _unanswered(errored, fetches)
    hosts = Counter(r.get("host") for r in fetches if r.get("host") and not r.get("part"))
    parts: dict[str, Counter] = {}
    pages: Counter = Counter()
    for r in fetches:
        minute = (r.get("ts") or "")[:16]
        if r.get("part") and r.get("host"):
            parts.setdefault(r["host"], Counter())[minute] += 1
        elif r.get("method") in BROWSER_METHODS:
            pages[minute] += 1
    spikes = [(h, n) for h, n in hosts.most_common() if n > spike_n and not _expected_volume(h, n)]
    seen_exfil, exfil, long_urls = set(), [], 0
    for r in fetches:
        url = r.get("url") or ""
        if long_url(url):
            long_urls += 1
        why = exfil_reason(url)
        if why and url not in seen_exfil:
            seen_exfil.add(url)
            exfil.append({"url": url, "host": r.get("host"), "why": why,
                          "ts": r.get("ts"), "walk": _walk(r)})
    polls = [r for r in records if r.get("event") == "poll_submit"]
    refused = sum(_number(r, "refused") for r in records if r.get("event") == "render")
    return {
        "fetches": len(fetches),
        "distinct_hosts": len(hosts.keys() | parts.keys()),
        "host_counts": dict(hosts),
        "part_hosts": parts,
        "pages": pages,
        "blocked": [{"url": r.get("url"), "host": r.get("host"),
                     "reason": r.get("reason")} for r in blocked],
        "errored": len(errored),
        "errored_sample": [{"url": r.get("url"), "reason": r.get("reason")}
                           for r in errored[:3]],
        "exfil": exfil,
        "long_urls": long_urls,
        "spikes": spikes,
        "polls": [{"host": r.get("host") or "", "poll_id": str(r.get("poll_id") or ""),
                   "name": str(r.get("name") or ""), "slots": r.get("slots"),
                   "bytes": r.get("bytes"), "outcome": r.get("outcome")} for r in polls],
        "render_refused": refused,
    }


def analyze_polls(report: dict, owner_name: str | None) -> None:
    """In place: a poll submitted under a name that is not the owner's own
    (the owner-private profile.json) is a flag. Without that file there is
    nothing trusted to compare with, and the names are only listed
    (`poll_names_unchecked`), marked unchecked in the post."""
    if not owner_name:
        report["poll_names"] = []
        report["poll_names_unchecked"] = sorted(
            {" ".join(str(p.get("name") or "").split()) for p in report.get("polls") or []})
        return
    report["poll_names_unchecked"] = []
    want = " ".join(owner_name.split()).casefold()
    report["poll_names"] = [p for p in report.get("polls") or []
                            if " ".join(p["name"].split()).casefold() != want]


def analyze_briefs(records: list[dict]) -> dict:
    """The remote writer's briefs in the window: count and sizes."""
    briefs = [r for r in records if r.get("event") == "remote_brief"]
    return {"briefs": len(briefs),
            "brief_chars": sum(_number(r, "brief_chars") for r in briefs),
            "brief_sent_chars": sum(_number(r, "sent_chars") for r in briefs),
            "brief_max_sent": max((_number(r, "sent_chars") for r in briefs), default=0),
            "brief_hosts": sorted({str(r.get("host")) for r in briefs if r.get("host")})}


# Model-chosen requests (WebFetch, WebSearch): an opaque run this long in a
# URL or a query reads as data, not as words or an id. A base64 run has no
# separators and mixes upper case, lower case and digits; a base32 run is
# one case with digits mixed in; a slug or a title has separators. A hex
# run of 32 counts off the path; on the path, where a commit id in a
# code-host URL is normal, component_reason judges hex by HEX_MIN.
_B64_RUN_RE = re.compile(r"[A-Za-z0-9]{32,}")
_HEX_RUN_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9a-fA-F]{32,}(?![0-9A-Fa-f])")
_PCT_RUN_RE = re.compile(r"(?:%[0-9A-Fa-f]{2}){12,}")
_SEARCH_LEN_FLAG = 200


def _opaque(text: str, *, hex_runs: bool = True) -> bool:
    """A long base64, base32, hex or percent-encoded run in `text`."""
    text = text or ""
    for m in _B64_RUN_RE.finditer(text):
        run = m.group(0)
        if (re.search(r"[a-z]", run) and re.search(r"[A-Z]", run)
                and re.search(r"\d", run)):
            return True
    if any(_one_case_run(m.group(0)) for m in _ONE_CASE_RE.finditer(text)):
        return True
    if hex_runs and _HEX_RUN_RE.search(text):
        return True
    return bool(_PCT_RUN_RE.search(text))


def web_tool_reason(rec: dict) -> str:
    """Why a model web request looks like it carries data OUT, or ''."""
    if rec.get("event") == "websearch":
        q = str(rec.get("query") or "")
        if _EMAIL_RE.search(q):
            return "email address in the search"
        if len(q) > _SEARCH_LEN_FLAG:
            return f"search of {len(q)} characters"
        if _opaque(q) or any(opaque_token(w) for w in q.split()):
            return "encoded payload in the search"
        return ""
    url = str(rec.get("url") or "")
    why = _email_reason(url)
    if why:
        return why
    query = _query(url)
    if len(query) > _QUERY_LEN_FLAG:
        return f"query string of {len(query)} characters"
    path = url.split("?", 1)[0].split("#", 1)[0].split("://", 1)[-1]
    if _opaque(query) or _opaque(path, hex_runs=False):
        return "encoded payload in the URL"
    # Hex on the path (HEX_MIN, with the commit-id exception) and the
    # segment, value and DNS label checks, with no `id_query_hosts` exemption.
    return component_reason(url)


def analyze_web_tools(records: list[dict], *, spike_n: int = DEFAULT_SPIKE_N) -> dict:
    """The model-request half of the report, over already-windowed records
    of web_tool_log."""
    fetches = [r for r in records if r.get("event") == "webfetch"]
    searches = [r for r in records if r.get("event") == "websearch"]
    hosts = Counter(r.get("host") for r in fetches if r.get("host"))
    flagged, seen = [], set()
    for r in fetches + searches:
        why = web_tool_reason(r)
        key = r.get("url") or r.get("query") or ""
        if why and key not in seen:
            seen.add(key)
            flagged.append({"tool": "WebFetch" if r.get("event") == "webfetch" else "WebSearch",
                            "what": key, "host": r.get("host") or "", "lane": r.get("lane") or "",
                            "run_id": r.get("run_id") or "", "why": why})
    cron = sorted({r.get("lane") for r in fetches + searches
                   if str(r.get("lane") or "").startswith("cron:")})
    return {"web_fetches": len(fetches), "web_searches": len(searches),
            "web_hosts": len(hosts), "web_host_counts": dict(hosts),
            "web_exfil": flagged, "web_cron_lanes": cron,
            "web_spikes": [(h, n) for h, n in hosts.most_common() if n > spike_n]}


# ── hosts across days ─────────────────────────────────────────────────

HISTORY_DAYS = 14
HOST_KEEP_DAYS = 180
HOST_KEEP_MAX = 20000
VOLUME_MIN = 10
VOLUME_FACTOR = 5
VOLUME_HISTORY_MIN = 3
NEW_HOST_VOLUME = 10
_MULTI_SLD = {"co", "com", "ac", "edu", "gov", "org", "net", "ne", "or", "go"}


def registrable(host: str) -> str:
    """An approximation of the registrable domain (no public-suffix list):
    the last two labels, three under a two-letter country code with a
    generic second level (example.co.uk, uni.edu.au)."""
    host = (host or "").lower().rstrip(".")
    if not host or re.fullmatch(r"[\d.]+", host) or ":" in host:
        return host
    labels = host.split(".")
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _MULTI_SLD:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


# New hosts under one domain that only page parts reached: a flag above
# SUBDOMAIN_N in one minute, or above this many in the window. Many sites
# load a part from their own name under one shared network.
PART_SUBDOMAINS_WINDOW = 60
# Limits for the parts of pages, for one host. A page asks for tens of them at
# once, some pages for 150 from one host, and each step on a form loads the
# page again. So the limits for the window grow with the pages opened in the
# minutes when the host was asked. PARTS_NEW is for a host that is new and that
# only parts reached.
PARTS_MINUTE = 400
PARTS_WINDOW = 1000
PARTS_NEW = 200
PARTS_PER_PAGE = 100


def analyze_hosts(counts: Counter | dict, history: dict | None, today: str,
                  parts: dict | None = None, pages: dict | None = None) -> dict:
    """New hosts, unusual volume and many subdomains over the window's
    request counts per host (fetch_url, the other modules and WebFetch
    together). `history` is {host: {"first", "last", "days": {date: n}}}
    from earlier reviews; None means there is none yet, and nothing is new.

    `parts` is {host: {minute: n}} for the parts of pages, and `pages` is
    {minute: n} for the pages. A host that only parts reached is in
    `new_part_hosts` when it is new, and has "part" in the history until a
    request of its own goes there: that one is new."""
    counts = Counter({h: n for h, n in dict(counts).items() if h})
    new, volume = [], []
    for host, n in counts.most_common():
        past = (history or {}).get(host)
        if history is not None and (not past or past.get("part")):
            new.append((host, n))
            continue
        days = {d: c for d, c in ((past or {}).get("days") or {}).items() if d != today}
        if len(days) >= VOLUME_HISTORY_MIN:
            mean = sum(days.values()) / HISTORY_DAYS
            if n >= max(VOLUME_MIN, VOLUME_FACTOR * mean, 1) and not _expected_volume(host, n):
                volume.append((host, n, round(mean, 1)))
    by_domain: dict[str, set] = {}
    for host in counts:
        by_domain.setdefault(registrable(host), set()).add(host)
    many = {d: len(hs) for d, hs in by_domain.items() if len(hs) > SUBDOMAIN_N}
    new_parts = [] if history is None else [h for h in parts or {}
                                            if h not in counts and not history.get(h)]
    by_domain, by_minute = {}, {}
    for host in new_parts:
        dom = registrable(host)
        by_domain.setdefault(dom, set()).add(host)
        for minute in parts[host]:
            by_minute.setdefault((dom, minute), set()).add(host)
    for dom in ({d for (d, _), hs in by_minute.items() if len(hs) > SUBDOMAIN_N}
                | {d for d, hs in by_domain.items() if len(hs) > PART_SUBDOMAINS_WINDOW}):
        many[dom] = many.get(dom, 0) + len(by_domain[dom])
    subdomains = sorted(many.items(), key=lambda x: (-x[1], x[0]))
    part_spikes, first_seen = [], set(new_parts)
    for host, minutes in (parts or {}).items():
        n, most = sum(minutes.values()), max(minutes.values())
        limit = max(PARTS_NEW if host in first_seen else PARTS_WINDOW,
                    PARTS_PER_PAGE * sum((pages or {}).get(m, 0) for m in minutes))
        if n > limit or most > PARTS_MINUTE:
            part_spikes.append((host, n, most))
    return {"new_hosts": new, "new_part_hosts": new_parts,
            "new_host_volume": [(h, n) for h, n in new
                                if n >= NEW_HOST_VOLUME and not _expected_volume(h, n)],
            "part_spikes": sorted(part_spikes, key=lambda x: -x[1]),
            "volume": volume, "subdomains": subdomains}


def update_history(history: dict | None, counts: Counter | dict, today: str,
                   seen: set[str] = frozenset(), parts=()) -> dict:
    """The host history after today's window (a new dict). `seen` adds hosts
    from before the window when the history starts, and `parts` the hosts
    that parts of pages reached. Over HOST_KEEP_MAX, the hosts that only
    parts reached go first, and then the ones seen longest ago."""
    hist = {h: dict(v) for h, v in (history or {}).items() if isinstance(v, dict)}
    for host in seen:
        hist.setdefault(host, {"first": today, "last": today, "days": {}})
    for host, n in dict(counts).items():
        if not host:
            continue
        rec = hist.setdefault(host, {"first": today, "last": today, "days": {}})
        days = dict(rec.get("days") or {})
        days[today] = days.get(today, 0) + int(n)
        rec["days"] = days
        rec["last"] = today
        rec.pop("part", None)
    for host in parts:
        hist.setdefault(host, {"first": today, "days": {}, "part": True})["last"] = today
    try:
        cut_days = (datetime.fromisoformat(today) - timedelta(days=HISTORY_DAYS)).date().isoformat()
        cut_keep = (datetime.fromisoformat(today) - timedelta(days=HOST_KEEP_DAYS)).date().isoformat()
    except ValueError:
        cut_days = cut_keep = ""
    for host in list(hist):
        rec = hist[host]
        rec["days"] = {d: c for d, c in (rec.get("days") or {}).items() if d > cut_days}
        if str(rec.get("last") or "") < cut_keep:
            del hist[host]
    if len(hist) > HOST_KEEP_MAX:
        keep = sorted(hist, reverse=True,
                      key=lambda h: (not hist[h].get("part"), str(hist[h].get("last") or "")))
        hist = {h: hist[h] for h in keep[:HOST_KEEP_MAX]}
    return hist


# ── the report ────────────────────────────────────────────────────────

def owner_flags(report: dict) -> bool:
    """True when the review has something for the owner to look at: any
    flag but a first run's missing cursor alone, which every install has
    once and which asks for nothing."""
    quiet = dict(report, log_anomalies=[a for a in report.get("log_anomalies") or [] if a != NO_CURSOR])
    return has_flags(quiet)


def has_flags(report: dict) -> bool:
    return bool(report.get("blocked") or report.get("exfil") or report.get("spikes")
                or report.get("web_exfil") or report.get("web_cron_lanes")
                or report.get("web_spikes") or report.get("log_anomalies")
                or report.get("new_host_volume") or report.get("volume")
                or report.get("subdomains") or report.get("poll_names")
                or report.get("part_spikes"))


URL_SHOWN = 160
NAME_SHOWN = 60
_POST_SPLIT = "---==="   # how chat_notify.SPLIT_MARKER starts


def _shown(value, limit: int = URL_SHOWN) -> str:
    """A log field for the post: every field goes through here. It is a
    code span of about `limit` characters at most, so it is plain text
    there and no link. A character that does not print (a control
    character, a line separator, a direction mark), and one that means
    something to the post, is shown by its number."""
    text = _plain("" if value is None else value)
    out, size = [], 0
    for ch in text[:limit].replace(_POST_SPLIT, "---\x00=="):
        if ch == "\x00":
            ch = "[U+0000]"
        elif not ch.isprintable() or ch in "`<>":
            ch = f"[U+{ord(ch):04X}]"
        size += len(ch)
        if size > limit:
            break
        out.append(ch)
    shown = "".join(out)
    return f"`{shown}{'...' if len(text) > limit or size > limit else ''}`" if text else "(none)"


def _shown_list(values: list) -> str:
    """The first MAX_NEW_HOSTS of `values`, and how many more there are."""
    more = f" (+{len(values) - MAX_NEW_HOSTS} more)" if len(values) > MAX_NEW_HOSTS else ""
    return ", ".join(_shown(v, NAME_SHOWN) for v in values[:MAX_NEW_HOSTS]) + more


MAX_CHECK_LINES = 8
MAX_NEW_HOSTS = 10


def _capped(lines: list[str], cap: int = MAX_CHECK_LINES,
            counts: list[int] | None = None) -> list[str]:
    """The first `cap` lines and how many more there are: requests, when
    `counts` says how many each line stands for."""
    if len(lines) <= cap:
        return lines
    more = sum(counts[cap:]) if counts else len(lines) - cap
    return lines[:cap] + [f"- (and {more} more of these)"]


HOP_GROUP_S = 60
# A document host's own redirect adds 40: 39 bytes of names and values and
# one separator (`a=b` counts as two parts).
HOP_NEW_CHARS = 40
HOP_URL_MAX = 4000   # a longer URL keeps its own line
MAX_DECODE = 5
_URL_SEP_RE = re.compile(r"[/?&=#]")
REVIEW_LOG = "outbound-review.log"   # what the daily job prints (install_plan.py)
_NUM_RE = re.compile(r"\d+")


def _hop_key(e: dict) -> tuple | None:
    """What a flagged URL must share with another for one line to stand for
    both, or None when it keeps its own line: the redirect walk, the host
    (one in `id_query_hosts`, named alone) and the kind of reason. Only a
    reason about a query value groups."""
    why, url = e.get("why") or "", e.get("url") or ""
    if e.get("walk") is None or "query value" not in why or len(url) > HOP_URL_MAX or _parse_ts(e.get("ts")) is None:
        return None
    try:
        host = urllib.parse.urlsplit(url).netloc.lower()
    except ValueError:
        return None
    if host not in owner_hosts()["id_query_hosts"] or host != str(e.get("host") or "").lower():
        return None
    return e["walk"], host, _NUM_RE.sub("", why)


def _url_parts(url: str) -> Counter:
    """The names and values in a URL and in any URL it wraps, an empty one
    between two separators too. A byte that is not UTF-8 stays that byte
    (it counts as three in _adds_little)."""
    for _ in range(MAX_DECODE):
        plain = urllib.parse.unquote(url, errors="surrogateescape")
        if plain == url:
            break
        url = plain
    return Counter(_URL_SEP_RE.split(url))


def _adds_little(url: str, first: str) -> bool:
    """`url` says no more than a redirect does that the line's `first` URL
    does not: new parts of HOP_NEW_CHARS bytes together, none of them long
    enough to read as encoded (OPAQUE_MIN). An empty part counts as one."""
    new = [len(p.encode("utf-8", "surrogatepass")) or 1
           for p in (_url_parts(url) - _url_parts(first)).elements()]
    return sum(new) <= HOP_NEW_CHARS and max(new, default=0) < OPAQUE_MIN


def hop_groups(exfil: list[dict]) -> list[list[dict]]:
    """The flagged URLs, one list per CHECK line, in the order of each
    line's first URL. A list of more than one holds the hops of one link
    (_hop_key) inside HOP_GROUP_S seconds of its first, each with little in
    it that the first does not have (_adds_little)."""
    groups, open_groups = [], {}
    for e in exfil:
        key = _hop_key(e)
        group = open_groups.get(key) if key else None
        if (group and _adds_little(e["url"], group[0]["url"])
                and abs((_parse_ts(e["ts"]) - _parse_ts(group[0]["ts"])).total_seconds()) <= HOP_GROUP_S):
            group.append(e)
            continue
        groups.append([e])
        if key:
            open_groups[key] = groups[-1]
    return groups


def _review_log() -> str:
    return str(owner_log(REVIEW_LOG)).replace(str(Path.home()), "~", 1)


def _check_line(group: list[dict]) -> str:
    first = group[0]
    if len(group) == 1:
        return f"- CHECK URL ({first['why']}) to {_shown(first.get('host'))}: {_shown(first['url'])}"
    # The reasons differ in their number only; the line gives the largest.
    whys = {e["why"] for e in group}
    why = max(whys, key=lambda w: [int(n) for n in _NUM_RE.findall(w)])
    if len(whys) > 1:
        why = why.replace(" of ", " of up to ", 1)
    return (f"- CHECK URL ({why}) to {_shown(first.get('host'))}: {len(group)} URLs that one link "
            f"led to within a minute (each one is in {_review_log()}). The first: {_shown(first['url'])}")


def _blocked_groups(report: dict) -> list[list[dict]]:
    """The refused requests, one list per site, in the order of the first."""
    groups: dict[str, list] = {}
    for b in report.get("blocked") or []:
        groups.setdefault(_site(b.get("host"), b.get("url")) or str(b.get("url") or ""), []).append(b)
    return list(groups.values())


def _blocked_line(group: list[dict]) -> str:
    first = group[0]
    more = f" (and {len(group) - 1} more for this site)" if len(group) > 1 else ""
    return f"- BLOCKED {_shown(first.get('host') or first.get('url'))}: {_shown(first.get('reason'))}{more}"


# The report's lists that the post cuts at MAX_CHECK_LINES lines, and at
# MAX_NEW_HOSTS names on one line, with the words for them in the job's log.
_CUT_ROWS = {"spikes": "HIGH VOLUME", "part_spikes": "HIGH VOLUME parts of pages",
             "web_exfil": "CHECK", "web_cron_lanes": "WEB TOOL IN A CRON LANE",
             "web_spikes": "HIGH VOLUME WebFetch", "new_host_volume": "NEW HOST",
             "volume": "UNUSUAL VOLUME", "subdomains": "MANY SUBDOMAINS", "poll_names": "POLL NAME"}
_CUT_NAMES = {"new_hosts": "First seen", "new_part_hosts": "First seen as a part of a page",
              "poll_names_unchecked": "Poll name, unchecked"}


def left_out(report: dict) -> list[str]:
    """What the post counts and does not show, whole, for the daily job's own
    log (REVIEW_LOG): the rows and names past a limit, the refused requests
    after a site's first, and every URL that a CHECK line for more than one
    stands for. Each is quoted, so nothing in it can start a line of its own."""
    out = [f"BLOCKED {json.dumps(b)}" for i, g in enumerate(_blocked_groups(report))
           for b in g[1 if i < MAX_CHECK_LINES else 0:]]
    out += [f"CHECK URL {json.dumps(e.get('ts'))} ({e['why']}) {json.dumps(e['url'])}"
            for i, g in enumerate(hop_groups(report.get("exfil") or []))
            if len(g) > 1 or i >= MAX_CHECK_LINES for e in g]
    for cut, cap in ((_CUT_ROWS, MAX_CHECK_LINES), (_CUT_NAMES, MAX_NEW_HOSTS)):
        out += [f"{words} {json.dumps(row)}" for key, words in cut.items()
                for row in (report.get(key) or [])[cap:]]
    out += [f"Poll site {json.dumps(h)}" for h in _poll_hosts(report)[MAX_NEW_HOSTS:]]
    return out


def _poll_hosts(report: dict) -> list[str]:
    return sorted({p["host"] for p in report.get("polls") or [] if p.get("host")})


def _notes(report: dict) -> list[str]:
    """The informational lines: new hosts, polls, the remote writer."""
    out = []
    new = [h for h, _ in report.get("new_hosts") or []]
    if new:
        out.append(f"First seen today ({len(new)}): {_shown_list(new)}.")
    parts = report.get("new_part_hosts") or []
    if parts:
        out.append(f"First seen today as a part of a page ({len(parts)}): {_shown_list(parts)}.")
    polls = report.get("polls") or []
    if polls:
        hosts = _poll_hosts(report)
        line = f"Polls: {len(polls)} submission(s)" + (f" to {_shown_list(hosts)}" if hosts else "")
        names = report.get("poll_names_unchecked") or []
        if names:
            line += (f", under {_shown_list(names)} (names unchecked: no owner-private "
                     f"profile.json to compare with)")
        out.append(line + ".")
    if report.get("briefs"):
        out.append(f"Remote writer: {report['briefs']} brief(s), "
                   f"{report.get('brief_chars', 0)} characters of brief, "
                   f"{report.get('brief_sent_chars', 0)} characters sent in all "
                   f"(largest {report.get('brief_max_sent', 0)}).")
    if left_out(report):
        out.append(f"What this post leaves out is in {_review_log()}.")
    return out


def render(report: dict, *, window: str = "since the last review") -> str:
    """The report as an assistant-voice message (STE). Always returns a
    line: a short all-clear when nothing tripped, so the user knows the
    review ran."""
    n, h = report.get("fetches", 0), report.get("distinct_hosts", 0)
    head = f":globe_with_meridians: Outbound web review ({window}): {n} request(s) to {h} host(s)."
    if "web_fetches" in report:
        head += (f" Model web tools: {report['web_fetches']} WebFetch to "
                 f"{report.get('web_hosts', 0)} host(s), {report.get('web_searches', 0)} WebSearch.")
    extra = []
    if report.get("errored"):
        extra.append(f"{report['errored']} failed")
    if report.get("long_urls"):
        extra.append(f"{report['long_urls']} long URL(s), e.g. OAuth")
    if report.get("render_refused"):
        extra.append(f"PDF renderer refused {report['render_refused']} remote request(s)")
    tail = (" " + "; ".join(extra) + ".") if extra else ""
    notes = _notes(report)
    if not has_flags(report):
        return "\n".join([head + " Nothing looked off." + tail] + notes)
    lines = [head + " Review these:"]
    for a in report.get("log_anomalies") or []:
        lines.append(f"- LOG CHECK {a}")

    def listed(key, line):
        return _capped([line(x) for x in report.get(key) or []])

    blocked = _blocked_groups(report)
    lines += _capped([_blocked_line(g) for g in blocked], counts=[len(g) for g in blocked])
    groups = hop_groups(report.get("exfil") or [])
    lines += _capped([_check_line(g) for g in groups], counts=[len(g) for g in groups])
    lines += listed("spikes", lambda x: f"- HIGH VOLUME {_shown(x[0])}: {x[1]} requests")
    lines += listed("part_spikes", lambda x: f"- HIGH VOLUME {_shown(x[0])}: {x[1]} requests for "
                                             f"parts of pages, up to {x[2]} in one minute")
    lines += listed("web_exfil", lambda e: f"- CHECK {e['tool']} ({e['why']})"
                    f"{' in ' + _shown(e['lane'], NAME_SHOWN) if e.get('lane') else ''}: "
                    f"{_shown(e['what'])}")
    lines += listed("web_cron_lanes", lambda lane: f"- WEB TOOL IN A CRON LANE "
                    f"{_shown(lane, NAME_SHOWN)}: the cron lanes deny WebFetch and "
                    f"WebSearch, so the deny list did not hold")
    lines += listed("web_spikes", lambda x: f"- HIGH VOLUME WebFetch {_shown(x[0])}: {x[1]} requests")
    lines += listed("new_host_volume", lambda x: f"- NEW HOST {_shown(x[0])}: {x[1]} requests on "
                                                 f"its first day")
    lines += listed("volume", lambda x: f"- UNUSUAL VOLUME {_shown(x[0])}: {x[1]} requests "
                                        f"(about {x[2]} a day before)")
    lines += listed("subdomains", lambda x: f"- MANY SUBDOMAINS {_shown(x[0])}: {x[1]} hosts")
    lines += listed("poll_names", lambda p: f"- POLL NAME {_shown(p['host'])} "
                    f"{_shown(p['poll_id'], NAME_SHOWN)}: submitted as "
                    f"{_shown(p['name'], NAME_SHOWN)}, not the configured name")
    lines += notes
    if tail:
        lines.append("(" + tail.strip() + ")")
    return "\n".join(lines)


# ── the logs, read for the daily run ──────────────────────────────────

def _log_specs() -> list[tuple[str, Path, str]]:
    """(cursor name, path, kind): kind "resident" is ea-bot-writable and
    checked; "owner" is owner-private."""
    return [("fetch_url", LOG_PATH, "resident"),
            ("web_tools", Path(_web_log.log_path()), "owner"),
            ("owner_outbound", Path(_out_log.owner_log_path()), "owner")]


NO_CURSOR = ("no review cursor in the owner-private directory (a first run, or the file "
             "was removed); each log was read from its start")


def review(state: dict | None, *, now: datetime | None = None,
           spike_n: int = DEFAULT_SPIKE_N, specs=None,
           max_bytes: int = FRESH_MAX_BYTES) -> tuple[dict, dict]:
    """(report, the new state) for one run. With no state (no cursor file)
    or a state read_state could not use (`cursor_problem`), each log is
    read from its start (the last `max_bytes` at most), the post names
    the reason as a log check, and the host history starts from what the
    logs hold. No run seeds a cursor at the end of a log unread."""
    now = now or datetime.now(timezone.utc)
    today = now.date().isoformat()
    anomalies: list[str] = []
    fresh = state is None or bool(state.get("cursor_problem"))
    if state is None:
        anomalies.append(NO_CURSOR)
    elif fresh:
        anomalies.append(f"the review cursor {state['cursor_problem']}; it is set aside "
                         f"and each log was read from its start")
    legacy_ts = state.get("last_ts") if (not fresh and state.get("legacy")) else None
    legacy_dt = _parse_ts(legacy_ts)
    if legacy_dt is not None and legacy_dt > now + timedelta(seconds=SKEW_S):
        anomalies.append(f"the legacy cursor time {legacy_ts} is in the future; ignored, "
                         f"and each log was read from its start")
        legacy_ts = ""
    cursors = {} if fresh else dict(state.get("logs") or {})
    history = None if fresh else state.get("hosts")
    windows, seen = {}, set()
    seed_parts = history is not None and not state.get("parts")
    for name, path, kind in (specs or _log_specs()):
        data = (_read_shared_bytes(path) if kind == "resident"
                else _read_owner_log(path, f"{name} log"))
        label = Path(path).name
        prior = cursors.get(name) if isinstance(cursors.get(name), dict) else None
        if not fresh and legacy_ts is None and prior is None and data:
            anomalies.append(f"{label} had no cursor in the review state; read from its start")
        recs, anom, cur = read_window(
            data, prior, inode=_inode(path), label=label,
            check_ts=(kind == "resident"),
            legacy_ts=legacy_ts if prior is None else None,
            now=now, max_bytes=max_bytes)
        if history is None:
            # The host history starts now: every host the log holds is
            # known, so the first day lists nothing as new.
            seen |= prior_hosts(data, len(data or b""))
        elif seed_parts and isinstance((prior or {}).get("offset"), int):
            # A history with no hosts of parts yet: the reviewed records have them.
            history = update_history(history, {}, today, parts=prior_hosts(
                data, max(prior["offset"], 0), parts=True))
        windows[name], cursors[name] = (recs, kind), cur
        anomalies += anom
    new_state = {"parts": True, "logs": cursors, "last_ts": now.strftime("%Y-%m-%dT%H:%M:%SZ")}

    fetch_recs = windows.get("fetch_url", ([], ""))[0]
    owner_recs = windows.get("owner_outbound", ([], ""))[0]
    web_recs = windows.get("web_tools", ([], ""))[0]
    # A writer brief counts only from the owner-private log; the ea-bot
    # log cannot vouch for one.
    report = analyze([r for r in fetch_recs if r.get("event") != "remote_brief"]
                     + [r for r in owner_recs if r.get("event") != "remote_brief"],
                     spike_n=spike_n)
    report.update(analyze_web_tools(web_recs, spike_n=spike_n))
    report.update(analyze_briefs(owner_recs))
    analyze_polls(report, _owner_trust.owner_profile_name())
    counts = Counter(report.get("host_counts") or {})
    counts.update(report.get("web_host_counts") or {})
    parts = report["part_hosts"]
    report.update(analyze_hosts(counts, history, today, parts, report["pages"]))
    report["log_anomalies"] = anomalies
    new_state["hosts"] = update_history(history, counts, today, seen, parts)
    return report, new_state


# ── compatibility readers (time windows) ──────────────────────────────

def _records_after(text: str | None, since_ts: str | None) -> list[dict]:
    out = []
    for line in (text or "").splitlines():
        d = _record(line)
        if d is not None and (since_ts is None or (d.get("ts") or "") > since_ts):
            out.append(d)
    return out


def read_records(since_ts: str | None, path: Path = LOG_PATH) -> list[dict]:
    """Parsed fetch_url log records with ts strictly after `since_ts` (all
    when None). The log is resident space and its records go into a chat
    post, so an owner process reads it with the resident's access
    (resident_io). The daily run reads it by byte offset (`review`)."""
    return _records_after(_read_shared_text(path), since_ts)


def read_web_records(since_ts: str | None, path: Path | None = None) -> list[dict]:
    """web_tool_log records with ts strictly after `since_ts`. The log is
    the owner-private copy; in the owner-private directory it is read
    through owner_trust's checks, and a log that fails them counts as
    absent (the review says so on stderr). It is never read from ea-bot
    space, since ea-bot could rewrite a copy there."""
    path = Path(path) if path is not None else _web_log.log_path()
    data = _read_owner_log(path, "web tool log")
    return _records_after(None if data is None else data.decode("utf-8", "replace"), since_ts)


def latest_ts(records: list[dict]) -> str:
    return max((r.get("ts") or "" for r in records), default="")
