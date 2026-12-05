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
ledger, its chat format); a hosted turn gets the rest. A stamp line
`<!-- scheduling-rules.md sha256:<16 hex> -->` names the rules text the
digest was last checked against: a hosted turn takes the digest only
while the rules file still has that hash, and the full rules otherwise.
After checking the digest against a changed rules file, `stamp` writes
the new hash.

CLI:
    remote_sched_prompt.py check    the stamp against the rules file (exit 1: stale)
    remote_sched_prompt.py stamp    write the rules file's hash into the digest
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
REMOTE_FILE = REPO / "prompts/CLAUDE-scheduling-remote.md"
RULES_FILE = REPO / "skills" / "scheduling-rules.md"
ARM_ONLY = re.compile(r"^<!-- on-prem only -->[ \t]*\n.*?^<!-- end on-prem only -->[ \t]*\n?", re.S | re.M)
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
    ea_dir = Path(os.environ.get("EA_DIR", Path.home() / ".ea"))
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


def fill(instructions: str) -> str:
    """The instructions with this install's zone and video platform, less
    the file's whole-line comments (the stamp, the on-prem markers; the
    lines between the markers stay)."""
    return (COMMENT_LINES.sub("", instructions).replace("{local_zone}", local_zone_label())
            .replace("{video_platform}", video_platform_label()))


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
    text = fill(ARM_ONLY.sub("", digest_text or ""))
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
    if args == ["stamp"]:
        REMOTE_FILE.write_text(stamp_digest(digest, rules))
        print(f"stamped {REMOTE_FILE.name} with sha256:{want}")
        return 0
    if have == want:
        print(f"current: the digest's stamp sha256:{have} is the rules file's")
        return 0
    print(f"stale: the digest's stamp is {('sha256:' + have) if have else 'missing'}, the rules file is "
          f"sha256:{want}; check the digest against the rules, then run `stamp`")
    return 1


if __name__ == "__main__":
    sys.exit(main())
