"""Guides and skills load on whole words, not on substrings.

prompt_logic.MODULE_KEYWORDS picks the topic guides a chat turn carries and
SKILL_SIGNALS its skills. Matched as substrings, a keyword fired inside
another word ("letter" in "newsletter", "move my" in "remove my") and
pulled in kilobytes the turn did not need, or sent a turn to the wrong
prompt. has_keyword matches whole words and phrases, with a plural and an
explicit stem ("reschedul*"). The messages here are made up.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from preprocessor.prompt_logic import (  # noqa: E402
    MODULE_KEYWORDS,
    SKILL_SIGNALS,
    detect_needed_modules,
    detect_skills,
    has_keyword,
    names_teams,
)


@pytest.mark.parametrize("kw,text,hit", [
    ("draft", "draft it today", True),
    ("draft", "Draft: two lines".lower(), True),
    ("draft", "the overdraft fee", False),
    ("draft*", "keep drafting it", True),
    ("draft*", "an overdraft", False),
    ("receipt", "the receipts from the trip", True),
    ("inbox", "both inboxes", True),
    ("letter", "the newsletter", False),
    ("letter", "two letters", True),
    ("move my", "remove my name", False),
    ("move the", "move them", False),
    ("reschedul*", "it got rescheduled", True),
    ("lor", "upload the lor.", True),
    ("lor", "the color scheme", False),
    (".tex", "compile paper.tex now", True),
    (".tex", "a .texture file", False),
    ("@gmail.com", "write to sam@gmail.com", True),
    ("@gmail.com", "sam@gmail.company.example", False),
    ("http://", "see http://example.org", True),
    ("1:1", "move the 1:1 to friday", True),
    ("what's new", "so, what's new?", True),
])
def test_has_keyword(kw, text, hit):
    assert has_keyword(kw, text) is hit


# Messages that loaded a guide or a skill through a substring, each with
# the module or skill it must no longer load.
FALSE_MATCHES = [
    # "move my" inside "remove my": the scheduling module, and with no
    # other module the whole scheduling prompt (38 KB of rules).
    ("Remove my name from the mailing list", "module", "scheduling"),
    ("Please remove the attachment from that thread", "module", "scheduling"),
    # "respond to" inside "correspond to": drafting and the reply skill,
    # which together take the slim reply prompt.
    ("The figures correspond to the budget lines", "module", "drafting"),
    ("The figures correspond to the budget lines", "skill", "reply"),
    # "letter" inside "newsletter": the letter-writing skill.
    ("Unsubscribe me from the department newsletter", "skill", "compose-letter"),
    # "letter for" inside "newsletter for": the letters guide.
    ("Send the newsletter for December to the list", "module", "lor"),
    # "reference for" inside "preference for": the letters guide and skill.
    ("I have a preference for Tuesday mornings", "module", "lor"),
    ("I have a preference for Tuesday mornings", "skill", "compose-letter"),
    # "lor " and "lor for" inside "color": the letters guide and skill.
    ("Change the color scheme on the chart", "module", "lor"),
    ("Pick a color for the slides", "skill", "compose-letter"),
    # "email to" inside "email too": drafting and the reply skill.
    ("Archive the old budget email too", "module", "drafting"),
    ("Archive the old budget email too", "skill", "reply"),
    # "the pack" inside "the package": the project store guide.
    ("Where is the package from the vendor?", "module", "projects"),
    # "doc for" inside "postdoc for": the doc-review guide.
    ("We are hiring a postdoc for the lab", "module", "docreview"),
    # "the doc" inside "the doctor": the doc-review guide.
    ("Did the doctor's office call back?", "module", "docreview"),
    # "memo" inside "memory": the doc-review guide.
    ("My memory of that call is vague", "module", "docreview"),
    # "draft" inside "overdraft": the drafting guide.
    ("The overdraft fee hit my account", "module", "drafting"),
    # "bridge" inside "Cambridge": the calendar-bridge skill.
    ("My flight connects through Cambridge", "skill", "calendar-bridge"),
    # "in for" inside "login for": the RSVP skill.
    ("Check the login for the vendor portal", "skill", "rsvp-handler"),
    # "journal" inside "journalist", "horizon" inside "horizontal".
    ("The journalist wants a quote", "module", "projects"),
    ("Make the chart horizontal", "module", "projects"),
]


@pytest.mark.parametrize("msg,kind,name", FALSE_MATCHES)
def test_a_word_inside_another_word_loads_nothing(msg, kind, name):
    got = detect_needed_modules(msg) if kind == "module" else detect_skills(msg, False)
    assert name not in got, (msg, got)


def test_a_false_match_no_longer_picks_the_scheduling_or_reply_prompt():
    assert detect_needed_modules("Remove my name from the mailing list") == set()
    assert detect_needed_modules("The figures correspond to the budget lines") == set()
    assert detect_skills("The figures correspond to the budget lines", False) == []


# Messages that must keep loading what they load, with the module or skill.
TRUE_MATCHES = [
    ("Draft a reply to Sam about the budget", "module", "drafting"),
    ("Draft a reply to Sam about the budget", "skill", "reply"),
    ("Keep drafting the summary for the chair", "module", "drafting"),
    ("Respond to the dean's note", "module", "drafting"),
    ("Upload the receipts from the conference trip", "module", "reimbursement"),
    ("Submit my reimbursement for the workshop", "module", "reimbursement"),
    ("I expensed the hotel already", "module", "reimbursement"),
    ("Please reschedule our weekly sync", "module", "scheduling"),
    ("The review got rescheduled, find a new slot", "module", "scheduling"),
    ("Schedule an intro call for next week", "module", "scheduling"),
    ("Move them to Thursday afternoon", "module", "scheduling"),
    ("Cancel these meetings on Friday", "module", "scheduling"),
    ("Accept the invite from the committee", "module", "scheduling"),
    ("Write the LOR for Sam.", "module", "lor"),
    ("Upload the LOR.", "module", "lor"),
    ("She needs a letter of recommendation by Friday", "module", "lor"),
    ("Write a letter of support for the center", "skill", "compose-letter"),
    ("Archive these two", "module", "triage"),
    ("I archived the old thread", "skill", "triage"),
    ("Clean up both inboxes", "module", "triage"),
    ("Snooze this until Monday", "module", "snooze"),
    ("I snoozed it yesterday", "module", "snooze"),
    ("Read https://example.org/agenda and summarize it", "module", "webfetch"),
    ("The notes are in the shared Google Docs", "module", "webfetch"),
    ("My other address is sam@gmail.com", "module", "gmail"),
    ("Compile paper.tex and push it", "module", "overleaf"),
    ("Who is on the project?", "module", "projects"),
    ("Put the documents in the review repo", "module", "docreview"),
    ("Write up the notes from the retreat", "module", "docreview"),
    ("Review a manuscript for the journal editor", "module", "reviews"),
    ("I'm refereeing a paper this month", "module", "reviews"),
    ("What did I miss?", "module", "scan"),
    ("I'm in for the faculty lunch", "skill", "rsvp-handler"),
    ("Faculty lunch: I'm interested, what's the date?", "skill", "rsvp-handler"),
    ("We need a babysitter Friday night", "skill", "family-sync"),
    ("The refunded charge came back", "skill", "dispute-tracker"),
    ("Interviewing with the recruiter on Monday", "skill", "recruiter-pipeline"),
    ("Give me a tl;dr of the group thread", "skill", "thread-digest"),
    ("Sync calendar entries across both", "skill", "calendar-bridge"),
]


@pytest.mark.parametrize("msg,kind,name", TRUE_MATCHES)
def test_a_whole_word_still_loads_its_guide_or_skill(msg, kind, name):
    got = detect_needed_modules(msg) if kind == "module" else detect_skills(msg, False)
    assert name in got, (msg, got)


def test_the_thread_still_counts_by_whole_words():
    letter_thread = "[User] Please write a letter of recommendation for Ana.\n[EA] I opened her letter case."
    assert "lor" in detect_needed_modules("yes, ask her for the CV", letter_thread)
    news_thread = "[User] Who sends the department newsletter for December?"
    assert "lor" not in detect_needed_modules("yes, ask her for the CV", news_thread)
    meeting_thread = "[User] Find a time to meet with Ana next week."
    assert "scheduling" in detect_needed_modules("draft the reply", meeting_thread)
    removal_thread = "[User] Remove my name from the list."
    assert "scheduling" not in detect_needed_modules("draft the reply", removal_thread)


def test_every_keyword_matches_itself():
    """Each keyword, as written in a sentence, still finds itself: no
    keyword is lost to the boundaries."""
    words = [kw for kws in MODULE_KEYWORDS.values() for kw in kws]
    words += [kw for _name, kws in SKILL_SIGNALS for kw in kws]
    for kw in words:
        plain = kw.rstrip("*")
        assert has_keyword(kw, f"so {plain} now"), kw


# Microsoft Teams, the product, loads the drafting module (the Teams guide
# rides on it); "teams" and "team's" as ordinary words load nothing.
TEAMS_PRODUCT = [
    "Send a team's message to Ana",            # the reported phrasing
    "Send a team’s message to Ana",
    "Send a Teams message to Ana about the review",
    "What did Sam say in the Teams chat?",
    "Ping Ana on Teams",
    "Anything new in Teams today?",
    "message sam on teams that I'm running late",
    "Read my Teams DMs from this morning",
    "Is the seminar on Microsoft Teams?",
    "send ana a teams message",
    "TEAMS MESSAGE TO ANA: CALL ME",
    "Check Teams for the link Sam sent",
]
TEAMS_ORDINARY = [
    "The two teams are meeting Friday",
    "What is my team's budget for next year?",
    "Both teams chat about the results every Monday",
    "Teams of four will present at the retreat",
    "Split the students in teams of three",
    "Our team's message to the dean was clear",
    "Which teams made the final round?",
    "Put the team's slides in the shared folder",
    "In Teams A and B the leads rotate weekly",
    "Send the roster to the players on teams of two",
    "The teams chat on Fridays",
    "Ask the students to work in teams",
]


@pytest.mark.parametrize("msg", TEAMS_PRODUCT)
def test_the_teams_product_loads_the_drafting_guides(msg):
    assert names_teams(msg), msg
    assert "drafting" in detect_needed_modules(msg), msg


@pytest.mark.parametrize("msg", TEAMS_ORDINARY)
def test_teams_as_an_ordinary_word_loads_nothing(msg):
    assert not names_teams(msg), msg
    assert detect_needed_modules(msg) == set(), msg
