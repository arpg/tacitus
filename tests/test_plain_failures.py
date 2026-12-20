#!/usr/bin/env python3
"""A failure reaches the owner as one plain line: what failed and what to
do, never a request address or an id.

In six weeks of the owner's chat, 54 posts showed a raw Microsoft Graph
error with its full request address ("Could not fetch draft for
confirmation" and "Preflight ... Could not fetch draft"), 36 of them on one
day: a draft read right after it was made got a 404. These tests hold the
bot's answer: the read tries again after short waits, a read that still
misses posts one plain line (or none, for a draft a rewrite deleted), and
the send, schedule, event and edit failure lines carry a plain reason.
"""
from __future__ import annotations

import json
import re
import subprocess
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()

GRAPH_404 = ("Could not fetch draft: 404 Client Error: Not Found for url: "
             "https://graph.microsoft.com/v1.0/me/messages/"
             "AAMkADExampleExampleExampleExampleExample0000AAA=?$select=subject")
PREFLIGHT_404 = ("Could not fetch draft for preflight: 404 Client Error: Not Found for url: "
                 "https://graph.microsoft.com/v1.0/me/messages/"
                 "AAMkADExampleExampleExampleExampleExample0000AAA=")
DRAFT = "AAMkADExampleExampleExampleExampleExample0000AAA="


def _block(start: str, end: str) -> str:
    i = BOT_SRC.index(start)
    return BOT_SRC[i:BOT_SRC.index(end, i)]


def _fn(name: str) -> str:
    i = BOT_SRC.index(f"\ndef {name}(")
    return BOT_SRC[i:BOT_SRC.index("\ndef ", i + 1)]


def _ns(**extra) -> dict:
    sleeps: list = []
    ns = {"json": json, "re": re, "log": types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None, debug=lambda *a, **k: None),
        "time": types.SimpleNamespace(sleep=sleeps.append), "sleeps": sleeps}
    ns.update(extra)
    exec(compile(_fn("_send_error_is_missing"), "bot[missing]", "exec"), ns)
    exec(compile(_fn("_mail_client_name"), "bot[client]", "exec"), ns)
    exec(compile(_block("# An error from Microsoft Graph or Gmail",
                        "\ndef _build_send_confirmation("), "bot[errors]", "exec"), ns)
    return ns


def _plain(text: str) -> bool:
    return "http" not in text and "graph.microsoft" not in text and DRAFT not in text \
        and "AAMk" not in text and "404" not in text


def test_an_error_becomes_a_plain_reason():
    plain = _ns()["_plain_error"]
    assert plain(GRAPH_404) == "Outlook did not find it"
    assert plain("429 Client Error: Too Many Requests for url: https://graph.microsoft.com/x",
                 "Outlook") == "Outlook is limiting requests for now"
    assert plain("401 Client Error: Unauthorized", "Gmail") == "the Gmail sign-in needs you"
    assert plain("the mail mediator timed out") == "Outlook did not answer"
    assert plain("503 Server Error: Service Unavailable") == "Outlook did not answer"
    # any other reason is kept, without its addresses and ids
    kept = plain(f"Mailbox is over quota (see https://example.org/help {DRAFT})")
    assert kept == "Mailbox is over quota (see )" and _plain(kept)
    assert plain("") == "Outlook gave an error"


def test_a_new_draft_is_read_again_before_its_card_gives_up():
    reads = [{"error": GRAPH_404}, {"error": GRAPH_404}, {"to": "pat@example.org", "body": "b"}]
    calls = []

    def fetch(draft_id, email_system="outlook", gmail_email=""):
        calls.append(draft_id)
        return reads[len(calls)]

    ns = _ns(_fetch_draft_body=fetch)
    got = ns["_read_draft_again"](DRAFT, "outlook", "", reads[0])
    assert got == reads[2] and len(calls) == 2 and ns["sleeps"] == [1.0, 2.0]
    # an error that does not say the draft is missing is not read again
    calls.clear()
    ns["sleeps"].clear()
    other = {"error": "503 Server Error"}
    assert ns["_read_draft_again"](DRAFT, "outlook", "", other) == other
    assert calls == [] and ns["sleeps"] == []
    # a draft that stays missing: three more reads, then the last error
    ns2 = _ns(_fetch_draft_body=lambda *a, **k: {"error": GRAPH_404})
    assert ns2["_read_draft_again"](DRAFT, "outlook", "", {"error": GRAPH_404}) == {"error": GRAPH_404}
    assert ns2["sleeps"] == list(ns2["DRAFT_READ_RETRY_S"])
    assert sum(ns2["DRAFT_READ_RETRY_S"]) <= 10
    build = _fn("_build_send_confirmation")
    assert build.index("_read_draft_again(") < build.index('return None, draft["error"]')


def _post_ns(err: str, deleted: set):
    posts = []
    ns = _ns(
        _build_send_confirmation=lambda *a, **k: (None, err),
        _draft_events=types.SimpleNamespace(known_draft_ids=lambda actions=("created",): set(deleted)),
        FRONTEND=types.SimpleNamespace(post=lambda **k: posts.append(k["text"])))
    exec(compile(_fn("_post_send_confirmation"), "bot[post]", "exec"), ns)
    return ns["_post_send_confirmation"], posts


def test_a_draft_its_card_cannot_read_gets_one_plain_line():
    post, posts = _post_ns(GRAPH_404, set())
    post("C1", "T1", DRAFT)
    assert posts == [":warning: Outlook did not find the draft I just made, so it has no Send "
                     "card. Look for it in your Drafts folder, or ask me to try again."]
    post, posts = _post_ns("Could not fetch draft: 503 Server Error for url: https://graph.microsoft.com/x", set())
    post("C1", "T1", DRAFT)
    assert len(posts) == 1 and _plain(posts[0]) and "try again" in posts[0]
    # a draft a rewrite deleted gave its new draft a card of its own: no line
    post, posts = _post_ns(GRAPH_404, {DRAFT})
    post("C1", "T1", DRAFT)
    assert posts == []
    assert "Could not fetch draft for confirmation" not in BOT_SRC


def test_preflight_lines_name_no_address():
    lines = _ns()["_preflight_error_lines"]
    got = lines([PREFLIGHT_404, "Email body is completely empty."])
    assert got == ["Outlook did not find this draft. It may be sent or deleted already.",
                   "Email body is completely empty."]
    got = lines(["Could not fetch draft for preflight: 503 Server Error for url: https://graph.microsoft.com/x"],
                "gmail")
    assert got == ["The draft could not be read: Gmail did not answer."]
    for name in ("_execute_send", "_execute_schedule_send"):
        assert "_preflight_error_lines(errors)" in _fn(name), name


def test_the_post_draft_check_reads_again_and_never_posts_a_raw_read_error(monkeypatch):
    answers = [{"ok": False, "errors": [PREFLIGHT_404], "warnings": []},
               {"ok": True, "errors": [], "warnings": []}]
    runs = []

    def run(cmd, **kw):
        runs.append(cmd)
        out = answers[min(len(runs), len(answers)) - 1]
        return types.SimpleNamespace(stdout=json.dumps(out), stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", run)
    posts = []
    ns = _ns(SCRIPT_DIR=ROOT, FRONTEND=types.SimpleNamespace(post=lambda **k: posts.append(k["text"])),
             _is_emdash_error=lambda e: False,
             _auto_rewrite_remove_dashes=lambda d: (False, ""),
             _refresh_send_confirmation=lambda d: None)
    exec(compile(_fn("_run_post_draft_hook"), "bot[hook]", "exec"), ns)
    ns["_run_post_draft_hook"](DRAFT, "C1", "T1")
    assert len(runs) == 2 and ns["sleeps"] == [1.0] and posts == []
    # a read that keeps failing is logged, not posted: the card's line says it
    answers[1] = answers[0]
    runs.clear()
    ns["sleeps"].clear()
    ns["_run_post_draft_hook"](DRAFT, "C1", "T1")
    assert len(runs) == 4 and posts == []
    # a real finding still posts, with no address in it
    answers[:] = [{"ok": False, "errors": ["No recipients (To field is empty)."], "warnings": []}]
    runs.clear()
    ns["_run_post_draft_hook"](DRAFT, "C1", "T1")
    assert len(posts) == 1 and "No recipients" in posts[0] and _plain(posts[0])


def test_send_schedule_event_and_edit_failures_carry_a_plain_reason():
    for name, verb in (("_execute_send", "Not sent"), ("_execute_schedule_send", "Not scheduled"),
                       ("_execute_event_create", "Not created"),
                       ("_execute_event_update", "Not rescheduled"),
                       ("_execute_event_delete", "Not deleted")):
        body = _fn(name)
        assert ':x: Error: {e}' not in body, name
        assert f":x: {verb}: {{_plain_error(" in body, name
    edit = _fn("_apply_draft_edit")
    assert "was not redrawn: {err}" not in edit
    assert "_plain_error(err, _mail_client_name(system))" in edit


def test_a_turn_that_fails_says_so_in_plain_words():
    bot_source.bind_private_state()
    from preprocessor.chatbot.arms import _hosted_fallback_notice
    ns = _ns()
    turn = bot_source.turn()
    assert "Error: {e}" not in turn
    # _failed_line posts the line, after the hosted model's fallback notice when the turn fell back
    assert '"error", st.hosted_notice + TURN_FAILED_LINE,' in turn
    line = ns["TURN_FAILED_LINE"]
    assert "Ask me again" in line and _plain(line)
    # the notice is empty or a fixed sentence for the harness's error, never the error itself
    assert sorted(re.findall(r"^\s*(?:self|st)\.hosted_notice = ([^\s(]+)", turn, re.M)) == [
        '""', "_hosted_fallback_notice"]
    for raw in (GRAPH_404, "Permission denied: /home/made-up/.claude/projects/x/abc.jsonl",
                "401 Unauthorized for url: https://api.example.test/v1/responses", "codex exec exited 1"):
        notice = _hosted_fallback_notice(raw, "Codex")
        assert _plain(notice) and "/home/" not in notice and "api.example" not in notice, notice
        assert notice.startswith(":warning: ") and "Codex" in notice and "Claude" in notice
