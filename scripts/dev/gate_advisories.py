#!/usr/bin/env python3
"""gate_advisories: known advisories for the packages of the Graph gate on a Mac.

    python3 scripts/dev/gate_advisories.py                     print them
    python3 scripts/dev/gate_advisories.py --issue OWNER/REPO  only say on an issue that there is something (the workflow)

deploy/macos/graph-gate-packages.txt pins each package at one version, for
the one Python version Apple ships. This asks the OSV database
(https://osv.dev), which holds PyPI's and GitHub's advisories, about each of
them. Run by hand, it also asks PyPI whether the version that fixes an advisory
supports the gate's Python.

scripts/dev/gate-advisories-judged.txt names the advisories a person judged
not to affect the gate, each with a date to look again. They are left out
until that date.

"No advisories" counts only when the database answered for every package and
also knows an old version that has some. Everything else is "could not ask".

.github/workflows/gate-advisories.yml runs it each day with `--issue`. The
issue and the workflow's log are public, and an advisory nobody has judged is
not: there it says only that there is something to look at and how to see it.
No package, version, id or number of advisories, also not in an error. The log
shows how long the run took, so it asks nothing that depends on what it found.
Standard library only; `--issue` calls `gh`.

Exit 0: nothing to say, or the issue is as it must be (closed when nothing is
left). 1: advisories printed. 2: could not ask, or could not write the issue.
"""
from __future__ import annotations

import argparse
import http.client
import json
import re
import subprocess
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import pinned_packages as pins  # noqa: E402

PACKAGES = "deploy/macos/graph-gate-packages.txt"
JUDGED = "scripts/dev/gate-advisories-judged.txt"
OSV = "https://api.osv.dev/v1/query"
KNOWN_BAD = ("requests", "2.30.0")  # has advisories: a database that says "none" is not answering
BOT = "github-actions[bot]"
WAITS = (5, 20)  # seconds before the second and the third try
REMIND = timedelta(days=30)

# What the public sees: fixed texts, so nothing the check found can be in them.
TITLE = "The daily check of the Graph gate's packages has something to look at"
SEE = "`python3 scripts/dev/gate_advisories.py`"
BODY = f"""The daily check of the Graph gate's packages on a Mac found something that a person has to look at. This issue is public, so it does not say what.

To see it, run {SEE} on a computer with an up-to-date copy of the repository. It also says what to do.

Do not write here what it shows. The check closes this issue when nothing is left (`.github/workflows/gate-advisories.yml`). Keep the title: the check finds the issue by it.
"""
REMINDER = f"The check still finds something to look at, and it can be new. Run {SEE} again to see it. Do not write here what it shows."


class CannotAsk(RuntimeError):
    """No answer that counts."""


def fetch(url: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    for wait in (*WAITS, None):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=30) as resp:
                doc = json.loads(resp.read())
            if not isinstance(doc, dict):
                raise ValueError("not a JSON object")
            return doc
        except (OSError, ValueError, http.client.HTTPException) as e:
            if wait is None:
                raise CannotAsk(f"{url}: {e}") from None
            time.sleep(wait)
    raise AssertionError("unreachable")


def judged(text: str) -> dict[str, date]:
    """{advisory id: the date to look again} of the judged file."""
    out = {}
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split(None, 2)
        try:
            if len(parts) != 3:
                raise ValueError
            out[parts[0]] = date.fromisoformat(parts[1])
        except ValueError:
            raise CannotAsk(f"{JUDGED} line {n} is not `ID YYYY-MM-DD reason`") from None
    return out


def advisories(name: str, version: str, ask=fetch) -> list[dict]:
    """[{ids, fixed}] for one pinned version. One advisory has a record in
    more than one database; records that share an id are one entry."""
    query = {"version": version, "package": {"name": pins.normalize(name), "ecosystem": "PyPI"}}
    records, token = [], None
    while True:
        doc = ask(OSV, {**query, "page_token": token} if token else query)
        if set(doc) - {"vulns", "next_page_token"}:  # "none" is an empty object, not an error's text
            raise CannotAsk(f"{OSV}: the answer about {name} is not a list of advisories")
        records += doc.get("vulns") or []
        token = doc.get("next_page_token")
        if not token:
            break
    out: list[dict] = []
    for rec in records:
        if rec.get("withdrawn"):
            continue
        ids = {rec["id"], *(rec.get("aliases") or [])}
        fixes = [e["fixed"] for a in rec.get("affected") or []
                 if pins.normalize((a.get("package") or {}).get("name") or "") == pins.normalize(name)
                 for r in a.get("ranges") or [] if r.get("type") == "ECOSYSTEM"
                 for e in r.get("events") or [] if "fixed" in e]
        # The nearest fix above the pin: an older line's fix is not a way forward.
        fixes = [f for f in fixes if pins.below(version, f)]
        entry = {"ids": ids, "fixed": min(fixes, key=pins._vkey, default="")}
        for other in [o for o in out if o["ids"] & ids]:
            out.remove(other)
            entry["ids"] |= other["ids"]
            entry["fixed"] = max(entry["fixed"], other["fixed"], key=pins._vkey)
        out.append(entry)
    return out


def supports(name: str, version: str, python: str, ask=fetch) -> bool | None:
    """Whether PyPI says this version runs on Python X.Y; None: no answer."""
    try:
        info = ask(f"https://pypi.org/pypi/{pins.normalize(name)}/{version}/json").get("info") or {}
    except CannotAsk:
        return None
    if "requires_python" not in info:  # PyPI writes null for a version that names none
        return None
    # Some packages leave out the first patch versions of a Python.
    return any(pins.spec_ok(f"{python}.{n}", info["requires_python"] or "") for n in range(30))


def check(packages: str, judged_text: str, today: date, ask=fetch) -> list[dict]:
    """What a person has to look at: [{name, version, id, fixed, again}]."""
    entries, looked_at = pins.parse(packages), judged(judged_text)
    if not entries:
        raise CannotAsk(f"{PACKAGES} names no package")
    if not advisories(*KNOWN_BAD, ask=ask):
        raise CannotAsk(f"{OSV} knows no advisory for {'=='.join(KNOWN_BAD)}, which has some")
    out = []
    for e in entries:
        for adv in advisories(e.name, e.version, ask):
            dates = [looked_at[i] for i in adv["ids"] if i in looked_at]
            if dates and max(dates) > today:
                continue
            out.append({"name": e.name, "version": e.version, "fixed": adv["fixed"], "again": bool(dates),
                        "id": min(adv["ids"], key=lambda i: (not i.startswith("GHSA-"), i))})
    return sorted(out, key=lambda f: (f["name"], f["id"]))


def line(f: dict, python: str, ask=fetch) -> str:
    if not f["fixed"]:
        fix = "The check found no version that fixes it."
    else:
        ok = supports(f["name"], f["fixed"], python, ask)
        fix = f"Fixed in {f['fixed']}, " + {
            True: f"which supports Python {python}.",
            False: f"which does not support Python {python}.",
            None: f"but PyPI did not say whether that version supports Python {python}."}[ok]
    again = " Judged before; its date to look again has come." if f["again"] else ""
    return f"{f['name']} {f['version']}: https://osv.dev/vulnerability/{f['id']} . {fix}{again}"


def advice(python: str) -> str:
    return f"""
An advisory is about the package. This check does not know whether the gate uses the part it is about.
What to do with each one:
- A fixed version supports Python {python}: change the version and its hashes in {PACKAGES}
  (python3 scripts/pinned_packages.py line NAME==VERSION prints them).
- It does not affect the gate: add one line to {JUDGED}. That file is public.
- It does affect the gate, and no fixed version supports Python {python}: write it only in a private
  advisory (SECURITY.md), never in an issue, a pull request or the judged file. Until {PACKAGES}
  has its fix, add no line for the others either: the public files then show which one is left."""


def gh_api(path: str, method: str = "GET", payload: dict | None = None):
    cmd = ["gh", "api", "--method", method, path] + (["--input", "-"] if payload is not None else [])
    r = subprocess.run(cmd, input=json.dumps(payload) if payload is not None else None,
                       capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise CannotAsk(f"gh api {method} {path}: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout)


def keep_issue(repo: str, something: bool, now: datetime, api=gh_api) -> str:
    """One open issue while there is something to look at, closed when nothing
    is left. A comment, which GitHub sends to people, every 30 days: it does
    not tell the public that the list changed. Only the check's own comments
    count, since anyone can write on the issue."""
    mine = api(f"repos/{repo}/issues?state=open&creator={BOT.replace('[', '%5B').replace(']', '%5D')}&per_page=100")
    issue = next((i for i in mine if i["title"] == TITLE and i["user"]["login"] == BOT), None)
    if issue is None:
        if not something:
            return "No issue is open."
        made = api(f"repos/{repo}/issues", "POST",
                   {"title": TITLE, "body": BODY, "labels": ["security", "platform:macos"]})
        return f"Opened #{made['number']}."
    path = f"repos/{repo}/issues/{issue['number']}"
    if not something:
        api(path, "PATCH", {"state": "closed"})
        return f"Closed #{issue['number']}."
    since = f"{now - REMIND:%Y-%m-%dT%H:%M:%SZ}"
    if issue["created_at"] <= since and not any(
            (c["user"] or {}).get("login") == BOT for c in api(f"{path}/comments?since={since}&per_page=100")):
        api(f"{path}/comments", "POST", {"body": REMINDER})
    return f"#{issue['number']} is open."


def look(now: datetime) -> tuple[list[dict], str]:
    """(what a person has to look at, the gate's Python version)."""
    script = (ROOT / "deploy/macos/graph-gate.sh").read_text(encoding="utf-8")
    python = re.search(r"^PY_FOR=(\d+\.\d+)$", script, re.M).group(1)
    return check((ROOT / PACKAGES).read_text(encoding="utf-8"),
                 (ROOT / JUDGED).read_text(encoding="utf-8"), now.date()), python


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--issue", metavar="OWNER/REPO", help="only say on the one issue there that there is something")
    a = ap.parse_args(argv)
    now = datetime.now(timezone.utc)
    try:
        findings, python = look(now)
    except Exception as e:  # noqa: BLE001 - whatever went wrong, the run is not a clean one
        # The public log does not get the error's text: it can name a package.
        print(f"::error::The check got no answer that counts. To see why, run {SEE}." if a.issue
              else f"Could not check the Graph gate's packages for advisories: {type(e).__name__}: {e}")
        return 2
    if a.issue:
        try:
            print(keep_issue(a.issue, bool(findings), now))
        except Exception as e:  # noqa: BLE001 - it knows only yes or no, so its error can say no more
            print(f"::error::Could not keep the issue: {type(e).__name__}: {e}")
            return 2
        return 0
    if not findings:
        print("No advisory to look at.")
        return 0
    print("\n".join(line(f, python) for f in findings))
    print(advice(python))
    return 1


if __name__ == "__main__":
    sys.exit(main())
