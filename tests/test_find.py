"""Find or ask's rule (botcore/chat/find.py; docs/webchat.md, Find or ask):
each word typed must fit the row, a typing error is forgiven in a word of
four letters or more, the title counts for more than the detail, and a state
word at either end of the words is a filter."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "botcore"))

from botcore.chat import find  # noqa: E402

ROWS = [
    {"title": "Re: Lab budget", "detail": "To Pat Example", "state": "open", "rank": 2},
    {"title": "Travel budget estimate", "detail": "Waiting on Pat Example", "state": "waiting", "rank": 1},
    {"title": "Budget revision for year two", "detail": "", "state": "closed", "rank": 0, "at": 200.0},
    {"title": "Parking permit renewal", "detail": "", "state": "closed", "rank": 0, "at": 100.0},
    {"title": "Café visit", "detail": "From Zoë Example", "state": "open", "rank": 2},
]


def titles(query: str, limit: int = 10) -> list[str]:
    terms, states = find.parse(query)
    return [r["title"] for r in find.rank(terms, states, ROWS, limit)["rows"]]


def test_every_word_must_fit_and_the_title_counts_for_more():
    assert titles("budget") == ["Re: Lab budget", "Travel budget estimate", "Budget revision for year two"]
    assert titles("lab budg") == ["Re: Lab budget"]
    assert titles("budget nothing") == []
    assert titles("pat") == ["Re: Lab budget", "Travel budget estimate"]  # the name in the detail
    assert find.score(["budget"], "Budget", "") > find.score(["budget"], "A form", "the budget") > 0
    assert titles("pat example") == ["Re: Lab budget", "Travel budget estimate"]


def test_case_and_accents_do_not_matter():
    assert titles("CAFE") == ["Café visit"]
    assert titles("zoe") == ["Café visit"]


def test_one_typing_error_is_forgiven_in_a_long_word_only():
    assert find.near("bugdet", "budget") and find.near("budge", "budget") and find.near("budgett", "budget")
    assert not find.near("bxdxet", "budget")
    assert titles("bugdet")[0] == "Re: Lab budget"
    assert titles("parkng") == ["Parking permit renewal"]
    assert titles("lzb") == []  # three letters: no guess


def test_a_state_word_at_either_end_is_a_filter():
    assert find.parse("closed budget") == (["budget"], ["closed"])
    assert find.parse("budget done") == (["budget"], ["closed"])
    assert find.parse("an open door") == (["an", "open", "door"], [])
    assert titles("closed budget") == ["Budget revision for year two"]
    assert titles("closed") == ["Budget revision for year two", "Parking permit renewal"]  # the newest first
    assert titles("waiting") == ["Travel budget estimate"]


def test_the_answer_says_how_many_fit():
    terms, states = find.parse("budget")
    got = find.rank(terms, states, ROWS, 2)
    assert len(got["rows"]) == 2 and got["n"] == 3
    assert find.rank([], [], ROWS, 5) == {"rows": [], "n": 0}
