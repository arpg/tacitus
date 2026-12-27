#!/usr/bin/env python3
"""gate_advisories: known advisories for the packages of the Graph gate on a Mac.

    python3 scripts/dev/gate_advisories.py                     print them
    python3 scripts/dev/gate_advisories.py --issue OWNER/REPO  keep one issue on them (the workflow)

deploy/macos/graph-gate-packages.txt pins each package at one version, for
the one Python version Apple ships. This asks the OSV database
(https://osv.dev), which holds PyPI's and GitHub's advisories, about each of
them. For the version that fixes an advisory it asks PyPI whether that version
supports the gate's Python.

scripts/dev/gate-advisories-judged.txt names the advisories a person judged
not to affect the gate, each with a date to look again. They are left out
until that date.

"No advisories" counts only when the database answered for every package and
also knows an old version that has some. Everything else is "could not ask".

.github/workflows/gate-advisories.yml runs it each day. Standard library only;
`--issue` calls `gh`.

Exit 0: nothing to say, or the issue is up to date (closed when nothing is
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
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import pinned_packages as pins  # noqa: E402

PACKAGES = "deploy/macos/graph-gate-packages.txt"
JUDGED = "scripts/dev/gate-advisories-judged.txt"
OSV = "https://api.osv.dev/v1/query"
KNOWN_BAD = ("requests", "2.30.0")  # has advisories: a database that says "none" is not answering
TITLE = "The Graph gate on a Mac uses packages with known advisories"
BOT = "github-actions[bot]"
WAITS = (5, 20)  # seconds before the second and the third try
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{3,60}")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+!-]{0,40}")
_LINK = re.compile(r"osv\.dev/vulnerability/([A-Za-z0-9-]+)")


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
            if len(parts) != 3 or not _ID.fullmatch(parts[0]):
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
        if not all(_ID.fullmatch(i) for i in ids):
            raise CannotAsk(f"{OSV}: an advisory id of {name} is not readable")
        fixes = [e["fixed"] for a in rec.get("affected") or []
                 if pins.normalize((a.get("package") or {}).get("name") or "") == pins.normalize(name)
                 for r in a.get("ranges") or [] if r.get("type") == "ECOSYSTEM"
                 for e in r.get("events") or [] if "fixed" in e]
        # The nearest fix above the pin: an older line's fix is not a way forward.
        fixes = [f for f in fixes if _VERSION.fullmatch(f) and pins.below(version, f)]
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


def check(packages: str, judged_text: str, python: str, today: date, ask=fetch) -> list[dict]:
    """What a person has to look at: [{name, version, id, fixed, supported, again}]."""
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
                        "id": min(adv["ids"], key=lambda i: (not i.startswith("GHSA-"), i)),
                        "supported": supports(e.name, adv["fixed"], python, ask) if adv["fixed"] else None})
    return sorted(out, key=lambda f: (f["name"], f["id"]))


def line(f: dict, python: str) -> str:
    if not f["fixed"]:
        fix = "The check found no version that fixes it."
    else:
        fix = f"Fixed in {f['fixed']}, " + {
            True: f"which supports Python {python}.",
            False: f"which does not support Python {python}.",
            None: f"but PyPI did not say whether that version supports Python {python}."}[f["supported"]]
    again = " Judged before; its date to look again has come." if f["again"] else ""
    return f"- **{f['name']} {f['version']}**: [{f['id']}](https://osv.dev/vulnerability/{f['id']}). {fix}{again}"


def body(findings: list[dict], python: str) -> str:
    return f"""The Graph gate on a Mac runs on Apple's Python {python} with packages at fixed versions (`{PACKAGES}`). These versions have a known advisory:

{chr(10).join(line(f, python) for f in findings)}

An advisory is about the package. This check does not know whether the gate uses the part it is about.

**What to do with each one**

- A fixed version supports Python {python}: change the version and its hashes in `{PACKAGES}` (`python3 scripts/pinned_packages.py line NAME==VERSION` prints them).
- It does not affect the gate: add one line to `{JUDGED}` with the id, a date to look again and the reason.
- It does affect the gate, and no fixed version supports Python {python}: do not write here how. Use a private advisory (`SECURITY.md`).

A daily check writes over this text, and closes the issue when nothing is left (`.github/workflows/gate-advisories.yml`). Put notes in a comment, and keep the title.
"""


def gh_api(path: str, method: str = "GET", payload: dict | None = None):
    cmd = ["gh", "api", "--method", method, path] + (["--input", "-"] if payload is not None else [])
    r = subprocess.run(cmd, input=json.dumps(payload) if payload is not None else None,
                       capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise CannotAsk(f"gh api {method} {path}: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout)


def keep_issue(repo: str, text: str, api=gh_api) -> str:
    """Open the issue, or bring the open one up to date; with no text, close
    it, so an advisory that comes back gets a new one. A comment, which GitHub
    sends to people, only for an advisory the issue does not name."""
    mine = api(f"repos/{repo}/issues?state=open&creator={BOT.replace('[', '%5B').replace(']', '%5D')}&per_page=100")
    issue = next((i for i in mine if i["title"] == TITLE and i["user"]["login"] == BOT), None)
    if not text:
        if issue is None:
            return "no issue is open"
        api(f"repos/{repo}/issues/{issue['number']}", "PATCH", {"state": "closed"})
        return f"closed #{issue['number']}"
    if issue is None:
        made = api(f"repos/{repo}/issues", "POST",
                   {"title": TITLE, "body": text, "labels": ["security", "platform:macos"]})
        return f"opened #{made['number']}"
    number, old = issue["number"], (issue.get("body") or "").replace("\r\n", "\n")
    if old.strip() == text.strip():
        return f"#{number} is up to date"
    new = sorted(set(_LINK.findall(text)) - set(_LINK.findall(old)))
    if new:  # first: a body that has the id already would hide a comment that failed
        api(f"repos/{repo}/issues/{number}/comments", "POST", {"body": "New in the list: " + ", ".join(new) + "."})
    api(f"repos/{repo}/issues/{number}", "PATCH", {"body": text})
    return f"updated #{number}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--issue", metavar="OWNER/REPO", help="open or update the one issue there")
    a = ap.parse_args(argv)
    try:
        script = (ROOT / "deploy/macos/graph-gate.sh").read_text(encoding="utf-8")
        python = re.search(r"^PY_FOR=(\d+\.\d+)$", script, re.M).group(1)
        findings = check((ROOT / PACKAGES).read_text(encoding="utf-8"),
                         (ROOT / JUDGED).read_text(encoding="utf-8"),
                         python, datetime.now(timezone.utc).date())
        if not findings:
            print("No advisory to look at.")
        if a.issue:
            print(keep_issue(a.issue, body(findings, python) if findings else ""))
            return 0
        if findings:
            print("\n".join(line(f, python) for f in findings))
        return 1 if findings else 0
    except Exception as e:  # noqa: BLE001 - whatever went wrong, the run is not a clean one
        print(f"::error::Could not check the Graph gate's packages for advisories: {type(e).__name__}: {e}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
