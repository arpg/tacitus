#!/usr/bin/env python3
"""Print, as JSON, every prompt and word list the role vocabulary feeds,
built by the code of one tree for the EA tree in EA_DIR.

    EA_DIR=<tree> python3 tests/role_vocabulary_snapshot.py --tree <repo> [--owner]

tests/test_role_vocabulary.py runs it on a made-up academic install and
compares the result with tests/fixtures/role_vocabulary_academic_before.json,
which is this script's output for the same install from the code before the
role vocabulary existed. It reads only module attributes and functions both
codes have, so the one script serves both.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("--tree", required=True)
ap.add_argument("--owner", action="store_true",
                help="build as an owner process does (the role vocabulary from the "
                     "owner-private directory, EA_PRIVATE_DIR)")
args = ap.parse_args()
sys.path.insert(0, str(Path(args.tree).resolve() / "preprocessor"))
if args.owner:
    import role_vocabulary  # noqa: E402
    role_vocabulary._owner = lambda: True

import closure_scrubber  # noqa: E402
import mail_privacy  # noqa: E402
import mail_tagger  # noqa: E402
import mail_tuning  # noqa: E402
import plugin_manifest  # noqa: E402
import preprocess  # noqa: E402
import project_store  # noqa: E402
import prompt_logic  # noqa: E402

BATCH = [
    {"i": 0, "from": "lee.marsh@fenwick.example", "from_is_user": False,
     "to": ["pat.quill@hollowmere.edu"], "cc": [], "subject": "Thursday agenda",
     "received": "2030-03-04T09:15", "has_attachments": False,
     "preview": "Could you send the two slides before Thursday?"},
    {"i": 1, "from": "pat.quill@hollowmere.edu", "from_is_user": True,
     "to": ["robin.vale@ostrava.example"], "cc": [], "subject": "Re: site visit",
     "received": "2030-03-04T10:02", "has_attachments": True, "preview": "Attached."},
]
PROJECTS = [
    {"id": "river-gauge", "name": "River gauge network", "domain": "research",
     "status": "active", "parent": "", "aliases": "gauges",
     "people": ["robin.vale@ostrava.example"], "about": "Sensors on three rivers."},
    {"id": "old-survey", "name": "Old survey", "domain": "service",
     "status": "closed", "parent": "", "aliases": "", "people": [], "about": ""},
]
SENDERS = {"lee.marsh@fenwick.example": {"cats": ["auto-tagged", "fyi", "purchasing"],
                                         "at": "2030-03-01T00:00:00Z"}}


def needs_response_fingerprint() -> list[str]:
    """Which of a fixed set of messages detect_needs_response keeps: one
    per sender domain and subject phrase either code may treat as
    automated, and a plain one."""
    domains = ["mdpi.com", "mail.wandb.ai", "papercept.net", "aimgroup.eu", "wiley.com",
               "elsevier.com", "springer.com", "ieee.org", "acm.org", "mail.google.com",
               "facebookmail.com", "linkedin.com", "indeed.com", "fenwick.example"]
    subjects = ["invitation to review", "manuscript id: 42", "out of office", "your trial",
                "has been approved", "budget question"]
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


out = {
    "tagger_prompt": mail_tagger.build_prompt(BATCH, PROJECTS, SENDERS),
    "tagger_domains": list(mail_tagger.DOMAINS),
    "tagger_topics": list(mail_tagger.TOPICS),
    "style_rules": prompt_logic.STYLE_RULES,
    "grant_keywords": list(preprocess.GRANT_KEYWORDS),
    "grant_pattern": preprocess.GRANT_PATTERN.pattern if preprocess.GRANT_PATTERN else None,
    "confirmation_senders": sorted(closure_scrubber.CONFIRMATION_SENDER_SUBSTRINGS),
    "needs_response_kept": needs_response_fingerprint(),
    "mail_privacy_domains": list(mail_privacy.DOMAINS),
    "mail_privacy_schema": json.dumps(mail_privacy.SCHEMA, sort_keys=True),
    "mail_tuning_domains": list(mail_tuning.DOMAINS),
    "mail_tuning_schema": json.dumps(mail_tuning.SCHEMA, sort_keys=True),
    "project_domains": sorted(project_store.DOMAINS),
    "plugin_mail_topics": list(plugin_manifest.MAIL_TOPICS),
}
print(json.dumps(out, indent=1, ensure_ascii=False))
