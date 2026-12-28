#!/usr/bin/env python3
"""remote_sched_prompt: the scheduling lane's prompt for the on-prem arm.

The lane prompt Claude gets is 50 to 60k characters: the operating
instructions, the profile, the whole scheduling-rules skill, the
staged-events guide, the user's rules and the request. A 27B model
loses the request in it. The on-prem arm gets `compose()`: the compact
instructions in prompts/CLAUDE-scheduling-remote.md (the exact commands, the
rules that decide a turn, the staged-event shape, the id handles),
the profile, the user's scheduling rules, and the request. About a
fifth of the length.

`from_lane_prompt()` rebuilds the compact prompt from a recorded lane
prompt (the replay): the profile and the request are taken from their
markers, the user rules from theirs.

The same file is a digest of skills/scheduling-rules.md, and a hosted
scheduling turn may carry it in place of the full rules (`hosted_rules`,
ea-config.json `scheduling_digest`, off by default). The file is written
by hand. Lines between `<!-- on-prem only -->` and `<!-- end on-prem
only -->` go to the arm alone (its role, its tool budget, its ban on the
ledger, its chat format); lines between `<!-- hosted only -->` and
`<!-- end hosted only -->` go to a hosted turn alone (the list of rules
it reads in the full file, which the arm has no tool to open). A stamp line
`<!-- scheduling-rules.md sha256:<16 hex> -->` names the rules text the
digest was last checked against: a hosted turn takes the digest only
while the rules file still has that hash, and the full rules otherwise.
After checking the digest against a changed rules file, `stamp` writes
the new hash.

Coverage: every section heading of the rules file, and every numbered
step under one, is named in the hosted digest, either in a `<!-- covers:
"Section" (steps 1-3) -->` comment beside the text that carries it or in
a line of the hosted list `- "Section" (steps 1-2): ...` that sends the
turn to the full file. A section is named by its heading without
backticks and without a closing parenthesis ("Mode A - Poll response").
A covers comment that names a section without steps covers its prose
only; a list line without steps sends the whole section, steps included.

CLI:
    remote_sched_prompt.py check    the stamp against the rules file, and the
                                    coverage (exit 1: stale or a rule unnamed)
    remote_sched_prompt.py stamp    write the rules file's hash into the digest
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust

REPO = Path(__file__).resolve().parent.parent
REMOTE_FILE = REPO / "prompts/CLAUDE-scheduling-remote.md"
RULES_FILE = REPO / "skills" / "scheduling-rules.md"
ARM_ONLY = re.compile(r"^<!-- on-prem only -->[ \t]*\n.*?^<!-- end on-prem only -->[ \t]*\n?", re.S | re.M)
HOSTED_ONLY = re.compile(r"^<!-- hosted only -->[ \t]*\n.*?^<!-- end hosted only -->[ \t]*\n?", re.S | re.M)
COMMENT_LINES = re.compile(r"^<!--.*?-->[ \t]*(?:\n|\Z)", re.S | re.M)
STAMP = re.compile(r"^<!-- scheduling-rules\.md sha256:([0-9a-f]{16}) -->[ \t]*$", re.M)
PROFILE_START, PROFILE_END = "=== USER PROFILE ===", "=== END USER PROFILE ==="
RULES_HEAD = "## User rules"
REQUEST_MARK = "The user posted"
PROFILE_KEYS = ("name", "email", "role", "department", "timezone", "institution", "title",
                "zoom_link", "calendar_accounts", "preferred_name")


def _profile_short(profile_text: str) -> str:
    """The profile's identity lines only (a JSON profile reduced to the
    keys a scheduling turn uses; other text as it is, capped)."""
    import json
    try:
        d = json.loads(profile_text)
    except (TypeError, ValueError):
        return str(profile_text or "")[:1500]
    if not isinstance(d, dict):
        return str(profile_text or "")[:1500]
    keep = {k: d[k] for k in PROFILE_KEYS if k in d}
    return json.dumps(keep, indent=1)


# Friendly names for the zones the instructions quote times in.
_ZONE_NAMES = {
    "America/Denver": "Mountain time", "America/Boise": "Mountain time",
    "America/Phoenix": "Arizona time", "America/Chicago": "Central time",
    "America/New_York": "Eastern time", "America/Los_Angeles": "Pacific time",
    "America/Anchorage": "Alaska time", "Pacific/Honolulu": "Hawaii time",
    "Europe/London": "UK time",
}


def local_zone_label() -> str:
    """The user's zone as the instructions name it ("Mountain time"), from
    scheduling-preferences.json, else user_tz.py (the profile, then the
    system's zone)."""
    import json
    import os
    ea_dir = _owner_trust.ea_dir()
    try:
        tz = json.loads((ea_dir / "config" / "scheduling-preferences.json").read_text()).get("timezone", "")
    except (OSError, ValueError, AttributeError):
        tz = ""
    if not tz:
        try:
            try:
                import user_tz
            except ImportError:
                from preprocessor import user_tz
            tz = user_tz.name(ea_dir)
        except Exception:
            return "the user's local time"
    return _ZONE_NAMES.get(tz, f"{tz} time")


def video_platform_label() -> str:
    """The institution's video platform ("Zoom"), from the profile."""
    try:
        try:
            import institution
        except ImportError:
            from preprocessor import institution
        return institution.video_platform() or "the user's video platform"
    except Exception:
        return "the user's video platform"


def _fill_names(text: str) -> str:
    """`text` less its whole-line comments, with this install's zone and
    video platform."""
    return (COMMENT_LINES.sub("", text).replace("{local_zone}", local_zone_label())
            .replace("{video_platform}", video_platform_label()))


def fill(instructions: str) -> str:
    """The instructions as the arm reads them: with this install's zone and
    video platform, less the hosted-only lines and the file's whole-line
    comments (the stamp, the markers; the on-prem lines stay)."""
    return _fill_names(HOSTED_ONLY.sub("", instructions))


def instructions_text() -> str:
    """The compact instructions as compose() puts them in the prompt, with
    this install's zone and video platform."""
    return fill(REMOTE_FILE.read_text())


def rules_sha(rules_text: str) -> str:
    """The stamp's hash of a rules text: the first 16 hex digits of its
    SHA-256."""
    return hashlib.sha256((rules_text or "").encode("utf-8")).hexdigest()[:16]


def digest_stamp(digest_text: str) -> str:
    """The rules hash the digest's stamp line names, or ''."""
    m = STAMP.search(digest_text or "")
    return m.group(1) if m else ""


def hosted_digest(digest_text: str) -> str:
    """The digest as a hosted turn reads it: without the on-prem-only
    lines and the comments, with this install's zone and video platform."""
    text = _fill_names(ARM_ONLY.sub("", digest_text or ""))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def hosted_rules(rules_text: str, digest_text: str, *, model_path: str) -> dict:
    """What a hosted scheduling turn carries for the rules when the digest
    setting is on: {"mode": "digest", "text": <the block>, "digest": <the
    digest alone>} while the digest's stamp names the rules text it is
    given, else {"mode": "full", "why": <reason>}: the turn keeps the full
    rules. `model_path` is the full rules file's path as the model reads
    it."""
    stamp = digest_stamp(digest_text)
    if not (digest_text or "").strip():
        return {"mode": "full", "why": "the digest is missing"}
    if not stamp:
        return {"mode": "full", "why": "the digest has no stamp"}
    if stamp != rules_sha(rules_text):
        return {"mode": "full", "why": "the digest is older than the rules file (its stamp names "
                                       "another version)"}
    digest = hosted_digest(digest_text)
    text = ("SCHEDULING RULES (a digest of the full rules; where it differs from your operating "
            "instructions, they win):\n" + digest + "\n\n"
            f"The full scheduling rules are in {model_path}: Read that file when a rule question "
            "comes up that this digest does not settle.")
    return {"mode": "digest", "text": text, "digest": digest}


_HEADING = re.compile(r"^(#{2,3}) (.+?)[ \t]*$")
_STEP = re.compile(r"^(\d+)\. ")
_FENCE = re.compile(r"^[ \t]*```")
_COVERS = re.compile(r"^<!-- covers: (.*?) -->[ \t]*$", re.M)
_NAMED = re.compile(r'"([^"]+)"(?: \(steps? ([\d ,-]+)\))?')
_POINTER = re.compile(r'^- "([^"]+)"(?: \(steps? ([\d ,-]+)\))?:', re.M)


def section_name(heading: str) -> str:
    """A rules-file heading as the digest names it: no backticks, no
    closing parenthesis ("Mode A - Poll response")."""
    name = heading.replace("`", "").strip()
    return re.sub(r"\s*\([^()]*(?:\([^()]*\)[^()]*)*\)\s*$", "", name).strip() or name


def rule_units(rules_text: str) -> dict:
    """{section name: [step numbers]} for every `##` and `###` heading of
    the rules file (code blocks skipped), the numbered steps at the start
    of a line under it, in order."""
    units: dict = {}
    current = None
    fenced = False
    for line in (rules_text or "").splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = _HEADING.match(line)
        if m:
            current = section_name(m.group(2))
            units.setdefault(current, [])
            continue
        s = _STEP.match(line)
        if s and current is not None and int(s.group(1)) not in units[current]:
            units[current].append(int(s.group(1)))
    return units


def _steps(spec: str | None) -> set:
    out: set = set()
    for part in (spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        lo, _, hi = part.partition("-")
        out.update(range(int(lo), int(hi or lo) + 1))
    return out


def digest_names(digest_text: str) -> dict:
    """What the hosted digest names: {"covers": {section: {steps}},
    "pointer": {section: {steps} or None (the whole section)}}. Only the
    hosted view counts: a covers comment or list line inside an on-prem
    block names nothing for a hosted turn."""
    hosted = ARM_ONLY.sub("", digest_text or "")
    covers: dict = {}
    for m in _COVERS.finditer(hosted):
        for n in _NAMED.finditer(m.group(1)):
            covers.setdefault(n.group(1), set()).update(_steps(n.group(2)))
    pointer: dict = {}
    for m in _POINTER.finditer(_fill_names(hosted)):
        name, spec = m.group(1), m.group(2)
        if spec is None:
            pointer[name] = None
        elif pointer.get(name, set()) is not None:
            pointer.setdefault(name, set()).update(_steps(spec))
    return {"covers": covers, "pointer": pointer}


def coverage(rules_text: str, digest_text: str) -> list[dict]:
    """One row per rule unit of the rules file (a section, or a numbered
    step of one): {"section", "step" (None for the section), "where":
    "digest" (a covers comment names it), "full file" (the hosted list
    sends the turn there) or "" (unnamed)}. A unit both carried and sent
    to the full file is "digest"."""
    names = digest_names(digest_text)
    covers, pointer = names["covers"], names["pointer"]
    rows = []
    for section, steps in rule_units(rules_text).items():
        where = "digest" if section in covers else ("full file" if section in pointer else "")
        rows.append({"section": section, "step": None, "where": where})
        for n in steps:
            if n in covers.get(section, set()):
                where = "digest"
            elif section in pointer and (pointer[section] is None or n in pointer[section]):
                where = "full file"
            else:
                where = ""
            rows.append({"section": section, "step": n, "where": where})
    return rows


def unit_label(row: dict) -> str:
    return row["section"] + (f", step {row['step']}" if row.get("step") is not None else "")


def stamp_digest(digest_text: str, rules_text: str) -> str:
    """The digest with its stamp line set to the rules text's hash: the
    old stamp replaced, or a new one as the first line."""
    line = f"<!-- scheduling-rules.md sha256:{rules_sha(rules_text)} -->"
    if STAMP.search(digest_text):
        return STAMP.sub(line, digest_text, count=1)
    return line + "\n" + digest_text


def compose(profile_text: str, user_rules: str, request: str, *, instructions: str | None = None,
            today: str = "") -> str:
    """The compact prompt: instructions, profile, rules, request."""
    instructions = fill(instructions) if instructions is not None else instructions_text()
    parts = [instructions.strip()]
    if today:
        parts.append(f"Today is {today}.")
    parts.append(f"{PROFILE_START}\n{_profile_short(profile_text)}\n{PROFILE_END}")
    if user_rules and user_rules.strip():
        parts.append(user_rules.strip()[:4000])
    parts.append(request.strip())
    return "\n\n".join(parts) + "\n"


def from_lane_prompt(lane_prompt: str, *, instructions: str | None = None) -> str:
    """The compact prompt for a recorded lane prompt."""
    p = lane_prompt or ""
    i, j = p.find(PROFILE_START), p.find(PROFILE_END)
    profile = p[i + len(PROFILE_START):j].strip() if 0 <= i < j else ""
    k = p.rfind(REQUEST_MARK)
    request = p[k:].strip() if k >= 0 else p[-3000:]
    r = p.find(RULES_HEAD)
    rules = ""
    if 0 <= r < (k if k >= 0 else len(p)):
        block = p[r:k if k >= 0 else len(p)]
        # The lane prompt's tools block follows the rules; cut it off.
        for stop in ("\nTools available:", "\n- Bash(", "\nTOOLS"):
            block = block.split(stop, 1)[0]
        rules = block.strip()[:4000]
    m = re.search(r"Today(?:'s date)? is ([A-Za-z]+,? [A-Za-z]+ \d{1,2},? \d{4}|\d{4}-\d{2}-\d{2})", p)
    return compose(profile, rules, request, instructions=instructions, today=m.group(1) if m else "")


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args not in (["check"], ["stamp"]):
        print("usage: remote_sched_prompt.py check | stamp", file=sys.stderr)
        return 2
    digest, rules = REMOTE_FILE.read_text(), RULES_FILE.read_text()
    have, want = digest_stamp(digest), rules_sha(rules)
    unnamed = [unit_label(r) for r in coverage(rules, digest) if not r["where"]]
    if args == ["stamp"]:
        REMOTE_FILE.write_text(stamp_digest(digest, rules))
        print(f"stamped {REMOTE_FILE.name} with sha256:{want}")
        if unnamed:
            print("the digest names none of these rules; carry or list each one: " + "; ".join(unnamed))
            return 1
        return 0
    rc = 0
    if have == want:
        print(f"current: the digest's stamp sha256:{have} is the rules file's")
    else:
        print(f"stale: the digest's stamp is {('sha256:' + have) if have else 'missing'}, the rules file is "
              f"sha256:{want}; check the digest against the rules, then run `stamp`")
        rc = 1
    if unnamed:
        print("unnamed: the digest names none of these rules; carry or list each one: " + "; ".join(unnamed))
        rc = 1
    else:
        print("covered: the digest names every section and numbered step of the rules file")
    return rc


if __name__ == "__main__":
    sys.exit(main())
