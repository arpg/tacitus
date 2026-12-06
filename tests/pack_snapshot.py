#!/usr/bin/env python3
"""Print, as JSON, the prompt text every lane builds and the keyword and
sender decisions on a fixed set of made-up mail, from the code of one
tree for the EA tree in EA_DIR.

    EA_DIR=<tree> python3 tests/pack_snapshot.py --tree <repo> [--owner]

tests/test_packs.py runs it on a made-up academic install and compares
the result with tests/fixtures/pack_academic_before.json, which is this
script's output for the same install from the code before packs existed:
an academic install builds the same prompts byte for byte. It runs it on
a made-up install of another kind of work too and looks for academic
words in what that install builds.

The lanes, and what each records:
  chat         for each message: the modules and skills it loads, the
               operating instructions (CLAUDE.md, the install overlay
               left empty, the topic guides) and the text of each skill;
               the house style
  scheduling   the scheduling prompt files and the rules skill
  briefing     the text of each cron skill as run-agent.sh finds it, and
               the remote planner's, the weekly audit's, the pre-send
               review's and the nightly reconcile's prompts
  tagger       the tagger prompt and its words
  intake       the mail record prompt, its profile line and schema
  remote       the list and admissions digest prompts, the mail question
               prompt, the commute reading prompt
  decisions    which mail detect_needs_response keeps, the grant pattern
               on fixed subjects, the confirmation senders on fixed
               addresses, the reply rail on fixed items, the deadline
               categories, the first-week questions

Without --full a text longer than LONG characters, and any text of more
than 200 assembled from files read whole (FILE_TEXTS), is printed as its
sha256 and length (the recording is committed); --full prints it whole.

It reads module attributes and functions both codes have, with a
fallback where the newer code moved a file (the admissions skill), so
the one script serves both.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--tree", required=True)
ap.add_argument("--full", action="store_true",
                help="print every text whole; without it a long text is printed as its "
                     "sha256 and length")
ap.add_argument("--owner", action="store_true",
                help="build as an owner process does (the install's files from the "
                     "owner-private directory, EA_PRIVATE_DIR)")
args = ap.parse_args()
TREE = Path(args.tree).resolve()
sys.path.insert(0, str(TREE / "preprocessor"))
try:
    import packs  # noqa: E402  (the newer code only)
except ImportError:
    packs = None
if args.owner:
    import role_vocabulary  # noqa: E402
    role_vocabulary._owner = lambda: True
    if packs is not None:
        packs._owner = lambda: True

import briefing_review  # noqa: E402
import closure_scrubber  # noqa: E402
import commute  # noqa: E402
import ledger_reconcile  # noqa: E402
import mail_ask  # noqa: E402
import mail_privacy  # noqa: E402
import mail_tagger  # noqa: E402
import onboarding  # noqa: E402
import preprocess  # noqa: E402
import prompt_logic  # noqa: E402
import remote_audit  # noqa: E402
import remote_briefing  # noqa: E402
import remote_digests  # noqa: E402

CORE = (TREE / "CLAUDE.md").read_text()

# (message, the thread it answers): together they load every module and
# skill the chat lane has.
MESSAGES = {
    "letter": ("Rowan Vale asked me for a recommendation letter for two programs.", ""),
    "letter-thread": ("Yes, ask her for the CV.",
                      "Rowan Vale asks for a recommendation letter. Will you write it?"),
    "review": ("The journal invited me to review a manuscript, due in three weeks.", ""),
    "report": ("The annual report for the river project is due Friday.", ""),
    "form": ("Please fill out the form for the travel office.", ""),
    "overleaf": ("Push the latex fixes to overleaf.", ""),
    "site": ("Update the workshop page with the new agenda.", ""),
    "schedule": ("Find a time to meet with Sam next week.", ""),
    "calendar": ("Am I free Thursday at 2?", ""),
    "poll": ("Fill out the when2meet poll for the committee.", ""),
    "receipt": ("Here is the receipt for the lodging, file the reimbursement.", ""),
    "triage": ("Catch me up on the inbox.", ""),
    "draft": ("Draft a reply to Lee about the agenda.", ""),
    "link": ("What is this link https://example.org/notes about?", ""),
    "snooze": ("Remind me about this on Monday.", ""),
    "project": ("Which project is the river gauge work under?", ""),
    "memo": ("Write a one-pager memo for the proposal section.", ""),
    "gmail": ("Draft it from my gmail.", ""),
    "letterhead": ("Write a letter of support on my letterhead.", ""),
    "rsvp": ("Any pending invite I should accept?", ""),
    "plain": ("Thanks, that is all.", ""),
}
CRON_SKILLS = ("morning-briefing", "afternoon-catchup", "weekly-audit", "list-digest",
               "admissions-digest")
BATCH = [
    {"i": 0, "from": "lee.marsh@fenwick.example", "from_is_user": False,
     "to": ["pat.quill@hollowmere.edu"], "cc": [], "subject": "Thursday agenda",
     "received": "2030-03-04T09:15", "has_attachments": False,
     "preview": "Could you send the two slides before Thursday?"},
]
PROJECTS = [
    {"id": "river-gauge", "name": "River gauge network", "domain": "research",
     "status": "active", "parent": "", "aliases": "gauges",
     "people": ["robin.vale@ostrava.example"], "about": "Sensors on three rivers."},
]
SUBJECTS = ["No-cost extension request", "NSF annual report due", "Program officer call",
            "Lunch on Friday", "Award notice", "Renewal of the lease", "DARPA kickoff"]
ADDRESSES = ["noreply@nsf.gov", "alerts@easychair.org", "noreply@hotcrp.com",
             "lee.marsh@fenwick.example", "billing@shop.example.com", "no-reply@acm.org"]
RAIL_ITEMS = {
    "dean": {"title": "Budget hearing", "people": [{"name": "Morgan Hale", "role": "dean"}]},
    "program-officer": {"title": "Site visit", "who": "Sam Ortiz, program officer"},
    "provost": {"title": "Space", "people": [{"name": "Jo Park", "role": "provost"}]},
    "board": {"title": "Quarterly", "people": [{"name": "Ana Ruiz", "role": "board member"}]},
    "money": {"title": "Invoice 42", "summary": "The invoice for $300 is attached."},
    "plain": {"title": "Slides", "from": "lee.marsh@hollowmere.edu"},
}


def needs_response_fingerprint() -> list[str]:
    domains = ["mdpi.com", "mail.wandb.ai", "papercept.net", "aimgroup.eu", "wiley.com",
               "elsevier.com", "springer.com", "ieee.org", "acm.org", "linkedin.com",
               "fenwick.example"]
    subjects = ["invitation to review", "manuscript id: 42", "out of office",
                "budget question"]
    inbox = []
    for n, dom in enumerate(domains):
        inbox.append({"id": f"d{n}", "conversationId": f"cd{n}",
                      "from": {"emailAddress": {"address": f"sam@{dom}", "name": "Sam"}},
                      "toRecipients": [{"emailAddress": {"address": "pat.quill@hollowmere.edu"}}],
                      "ccRecipients": [], "subject": "Hello", "bodyPreview": "Hello there",
                      "receivedDateTime": "2030-03-04T09:00:00Z"})
    for n, subj in enumerate(subjects):
        inbox.append({"id": f"s{n}", "conversationId": f"cs{n}",
                      "from": {"emailAddress": {"address": "sam@fenwick.example", "name": "Sam"}},
                      "toRecipients": [{"emailAddress": {"address": "pat.quill@hollowmere.edu"}}],
                      "ccRecipients": [], "subject": subj, "bodyPreview": "Hello there",
                      "receivedDateTime": "2030-03-04T09:00:00Z"})
    kept = preprocess.detect_needs_response(inbox, [])
    return sorted(m.get("message_id") or m.get("id") for m in kept)


def chat_skill_text(name: str) -> str | None:
    """A chat skill as the bot reads it."""
    path = packs.skill_path(name) if packs is not None else TREE / "skills" / f"{name}.md"
    return path.read_text() if path is not None and path.exists() else None


def cron_skill_text(name: str) -> str | None:
    """A cron skill as run-agent.sh finds it."""
    return chat_skill_text(name)


def chat() -> dict:
    out = {}
    for key, (msg, thread) in MESSAGES.items():
        modules = prompt_logic.detect_needed_modules(msg, thread)
        skills = prompt_logic.detect_skills(msg, bool(thread))
        out[key] = {
            "modules": sorted(modules),
            "skills": skills,
            "instructions": prompt_logic.build_claude_md(modules, CORE, overlay=""),
            "guides_only": prompt_logic.build_claude_md(
                modules, CORE, discovered=("CLAUDE.md", "CLAUDE.local.md")),
            "skill_texts": {s: chat_skill_text(s) for s in skills},
        }
    return out


def rail_decisions() -> dict:
    return {k: remote_briefing.rail_kind(c, "", wrote_before=lambda a: True)
            for k, c in RAIL_ITEMS.items()}


PROFILE = {"name": "Pat Quill", "role_description": "Studies rivers.",
           "department": "Hydrology", "university": "Quill Studio",
           "bio_blurb": "River sensing."}

out = {
    "chat": chat(),
    "house_style": prompt_logic.STYLE_RULES,
    "scheduling": {name: (TREE / name).read_text() for name in (
        "prompts/CLAUDE-scheduling.md", "prompts/CLAUDE-scheduling-remote.md",
        "skills/scheduling-rules.md")},
    "briefing_skills": {s: cron_skill_text(s) for s in CRON_SKILLS},
    "admissions_skill": (remote_digests.ADMISSIONS_SKILL.read_text()
                         if remote_digests.ADMISSIONS_SKILL.exists() else None),
    "remote_briefing": {"morning": remote_briefing.MORNING_PROMPT,
                        "afternoon": remote_briefing.AFTERNOON_PROMPT,
                        "backlog": remote_briefing.BACKLOG_PROMPT,
                        "audit": remote_briefing.AUDIT_SYSTEM,
                        "profile": remote_briefing._profile(),
                        "rail_words": remote_briefing.RAIL_WORDS},
    "weekly_audit": remote_audit.AUDIT_PROMPT,
    "presend_review": briefing_review.PROMPT,
    "reconcile": {"system": ledger_reconcile.SYSTEM, "profile": ledger_reconcile._profile()},
    "tagger": {"prompt": mail_tagger.build_prompt(BATCH, PROJECTS, {}),
               "domains": list(mail_tagger.DOMAINS), "topics": list(mail_tagger.TOPICS)},
    "intake": {"prompt": mail_privacy.PROMPT, "profile": mail_privacy._profile_line(),
               "schema": json.dumps(mail_privacy.SCHEMA, sort_keys=True)},
    "list_digest": {"base": remote_digests._LIST_BASE, "filter": remote_digests._FILTER_TASK,
                    "screen": remote_digests._SCREEN_TASK, "rank": remote_digests._RANK_TASK,
                    "pages_on": remote_digests._PAGES_ON, "pages_off": remote_digests._PAGES_OFF,
                    "profile_empty": remote_digests.profile_text({}),
                    "profile": remote_digests.profile_text(PROFILE)},
    "admissions_digest": {"prompt": remote_digests._ADMISSIONS_PROMPT,
                          "program": remote_digests._institution_program(),
                          "profile_empty": remote_digests.profile_text({}, "The professor")},
    "mail_question": mail_ask.PROMPT,
    "commute_read": commute.READ_PROMPT,
    "decisions": {
        "needs_response_kept": needs_response_fingerprint(),
        "grant_matches": {s: bool(preprocess.GRANT_PATTERN and preprocess.GRANT_PATTERN.search(s))
                          for s in SUBJECTS},
        "confirmation_senders": {a: closure_scrubber.is_confirmation_sender(a, {})
                                 for a in ADDRESSES},
        "rail": rail_decisions(),
        "deadline_categories": dict(sorted(preprocess.DEADLINE_SENDERS.items())),
        "first_week_questions": onboarding.load_bank(),
    },
}
LONG = 8000
# Assembled from files read whole (CLAUDE.md, the guides, the skills): every
# text in these is recorded as its hash, whatever its length.
FILE_TEXTS = ("chat", "scheduling", "briefing_skills", "admissions_skill")


def compact(v, long: int = LONG):
    """Long texts as their hash and length, so the committed recording stays
    small; equal hashes are equal bytes."""
    if isinstance(v, str) and len(v) > long:
        return {"chars": len(v), "sha256": hashlib.sha256(v.encode()).hexdigest()}
    if isinstance(v, dict):
        return {k: compact(x, long) for k, x in v.items()}
    if isinstance(v, list):
        return [compact(x, long) for x in v]
    return v


if not args.full:
    out = {k: compact(v, 200 if k in FILE_TEXTS else LONG) for k, v in out.items()}
print(json.dumps(out, indent=1, ensure_ascii=False, sort_keys=True))
