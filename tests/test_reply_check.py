"""reply_check: the named triggers match what the combined patterns
matched, the retired ones are off, the check runs on a Claude or a Codex
turn in a project room, the read test reads either harness's trace, and
the record carries numbers, not the reply."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import reply_check as rc  # noqa: E402

# The combined patterns as they stood before the triggers were named, and
# their exclusions: the split set plus the retired patterns must match
# exactly what these matched.
OLD = {
    "ledger": re.compile(
        r"\b(?:already (?:submitted|done|handled|filed|registered|paid)"
        r"|not yet (?:submitted|in|filed|done|paid|sent)|still (?:open|pending|due|outstanding)"
        r"|(?:is|was|are|were|remains) (?:due|closed|overdue)|(?:is|was|remains) (?:still )?open(?! ?-?(?:access|source|question|problem|ended|ing| for review))|deadline (?:is|was)"
        r"|due (?:on |by )?(?:mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? ?\d"
        r"|closed (?:on|as|it)|marked (?:done|closed))", re.I),
    "mail": re.compile(
        r"\b(?:has(?:n'?t| not) (?:replied|responded|answered|written back)|no (?:reply|answer|response) (?:yet|so far)"
        r"|still (?:waiting|unanswered|silent)|you (?:still )?owe [^.;\n]{0,40}(?:reply|answer|response)|awaiting (?:a |his |her |their )?(?:reply|answer|response)"
        r"|(?:already|you) (?:sent|replied|wrote|answered)|went unanswered|no (?:reply|answer|response) (?:to|from|in)\b|(?:last|latest) (?:reply|message) (?:was|came))\b",
        re.I),
    "negative": re.compile(
        r"\b(?:could ?n(?:o|')t find|did ?n(?:o|')t find|(?:there|it) (?:is|was|are|were) no\b|no such\b"
        r"|does ?n(?:o|')t exist|do ?n(?:o|')t exist|nothing (?:else |more )?(?:exists|turned up|came up|found|to find)"
        r"|no (?:other|new|public|published|direct|period|primary|listed|known|named|second) [a-z]+"
        r"|(?:every|all) [^.;\n]{0,50}?(?:tried|exhausted|(?:address|inbox|channel|contact|route|avenue)[^.;\n]{0,30}?(?:used|taken))"
        r"|not (?:listed|available|reachable|findable|published|public) anywhere|(?:is|are) not (?:public|listed|online|reachable))\b",
        re.I),
}

SENTENCES = [
    "The poster form is already submitted.", "The travel claim is not yet filed.",
    "The review is still open.", "That item is still pending with the department.",
    "The abstract is due Oct 9.", "The deadline is Friday.", "The request was closed on Monday.",
    "I replied on the review and closed it.", "The row is marked done.", "The page is open-access.",
    "The page is open for review.", "The office remains open until five.", "The form is opened again.",
    "Dana hasn't replied since the 10th.", "No reply yet from the vendor.", "We are still waiting on the bursar.",
    "You still owe Sam a short reply.", "Awaiting their response.", "You already sent the reply.",
    "That note went unanswered.", "No reply to the second note.", "The last reply was on Tuesday.",
    "I could not find a second address.", "I didn't find the license notice.",
    "There is no completion notice.", "No such page exists.", "The project does not exist on the site yet.",
    "Nothing else turned up in the mailbox.", "There are no other contacts listed.",
    "Every inbox you have is already used.", "The talk is not listed anywhere.", "The slides are not public.",
    "A 50% deposit ($900) is due now.", "If there is no surcharge, use the card.",
    "Gus said there is no meeting.", "The students' homework is due Oct 13.",
    "Draft is staged; the Send button is in your inbox.", "Lunch was good.",
]


def test_the_named_triggers_match_what_the_combined_patterns_matched():
    for s in SENTENCES:
        for kind, old in OLD.items():
            ex = rc._EXCLUDE.get(kind)
            before = bool(old.search(s)) and not (ex is not None and ex.search(s))
            assert bool(rc.patterns_in(s, kind, retired=True)) == before, (kind, s)


def test_the_retired_patterns_no_longer_trigger():
    assert {(k, n) for k, n, _, _ in rc.RETIRED} == {("ledger", "closed-on"), ("mail", "no-reply-to")}
    assert not rc.check("I replied on the review and closed it.", [])["bounce"]
    assert not rc.check("No reply to the second note.", [])["bounce"]
    assert rc.patterns_in("I replied on the review and closed it.", "ledger", retired=True) == ["closed-on"]
    # a sentence another trigger matches still bounces
    c = rc.check("The request is closed, and I closed it.", [])
    assert c["bounce"] and c["patterns"] == ["ledger:is-due-or-closed"]
    # every retired pattern says what the log showed
    assert all(len(row) == 4 and row[3] for row in rc.RETIRED)


def test_check_names_the_patterns_and_respects_the_reads():
    mail = ("Bash", 1.0, "graph_actions.py search-mail --query X", "",
            {"command": "python3 /x/graph_actions.py search-mail --query X"})
    ledger = ("Bash", 0.4, "ledger.py get --id x", "", {"command": "python3 /x/ledger.py get --id poster-gonogo"})
    web = ("WebSearch", 3.0, "q", "", {"query": "q"})
    reply = ("Abstracts due Oct 9, and two reviews are still open. Dana hasn't replied. "
             "I could not find a second address.")
    c = rc.check(reply, [web, web])
    assert c["reads"] == {"ledger": 0, "mail": 0, "web": 2}
    assert c["reasons"] == ["ledger-status-without-read", "mail-status-without-read", "negative-claim"]
    assert c["patterns"] == ["ledger:due-date", "ledger:still-open", "mail:has-not-replied",
                             "negative:could-not-find"]
    after = rc.check(reply, [mail, ledger])
    assert after["reasons"] == ["negative-claim"] and after["ledger"] == [] and after["mail"] == []
    assert not rc.check("Draft is staged.", [])["bounce"]


def test_claims_keep_the_limit_and_the_length():
    reply = " ".join(f"Items {i} are still open." for i in range(9))
    got = rc.claims(reply, "ledger")
    assert len(got) == rc.CLAIMS_PER_KIND and all(names == ["still-open"] for _, names in got)
    assert rc.claims("The form is still open.", "ledger")[0][1] == ["still-open", "is-open"]
    long = rc.claims(("y" * 300) + " are still open.", "ledger")
    assert len(long[0][0]) == rc.CLAIM_CHARS


def test_the_check_applies_to_a_claude_or_codex_turn_with_every_kind_in_a_project_room():
    assert rc.applies("project", harness="claude", enabled=True)
    assert rc.applies("project", harness="codex", enabled=True)
    assert not rc.applies("project", harness="local", enabled=True)       # the on-prem model
    assert not rc.applies("project", harness="", enabled=True)
    assert not rc.applies("project", harness="codex", enabled=False)
    # elsewhere it applies with the inability kind alone
    assert rc.applies("tmp", harness="claude", enabled=True)
    assert rc.applies("main", harness="codex", enabled=True)
    assert rc.kinds_for("project") == rc.KINDS and rc.kinds_for("main") == ("inability",)
    # the harness of a turn: a Claude run, else the Codex arm's, else local
    assert rc.harness_of(claude=True) == "claude"
    assert rc.harness_of(claude=True, hosted="codex") == "claude"        # Codex fell back to Claude
    assert rc.harness_of(claude=False, hosted="codex") == "codex"
    assert rc.harness_of(claude=False) == "local"
    assert rc.harness_of(claude=False, hosted="antigravity") == "antigravity"
    # Antigravity gets what Codex gets: every kind in a project room, the
    # inability kind elsewhere
    assert rc.applies("project", harness="antigravity", enabled=True)
    assert rc.applies("main", harness="antigravity", enabled=True)
    assert not rc.applies("main", harness="local", enabled=True)


def _codex_row(cmd):
    """A Codex command as codex_turn._shape gives it to the bot."""
    return ("Bash", 1.2, cmd[:600], "tail", {"command": cmd})


def test_the_read_test_reads_a_codex_trace_with_the_same_triggers():
    tree = "/opt/bot-tree/preprocessor"
    ledger = _codex_row(f"/usr/bin/bash -c 'python3 {tree}/ledger.py get --id poster-gonogo | head -40'")
    search = _codex_row(f"/usr/bin/bash -lc \"python3 {tree}/ledger.py search --text 'poster'\"")
    thread = _codex_row(f"/usr/bin/bash -c 'python3 {tree}/graph_actions.py get-conversation "
                        f"--conversation-id AAQk-example'")
    ask = _codex_row(f"/usr/bin/bash -c 'python3 {tree}/mail_actions.py ask --provider outlook "
                     f"--conversation-id AAQk-example --question \"did they answer\"'")
    page = _codex_row(f"/usr/bin/bash -c 'python3 {tree}/web_browser.py read --url https://example.org/x'")
    db = _codex_row("/usr/bin/bash -c \"sqlite3 /srv/ea/state/obligations-ledger.db "
                    "'select status from entries where id=1'\"")
    search_web = ("WebSearch", 0.0, "example energy contact", "", {"query": "example energy contact"})
    assert rc.tool_reads([ledger, search, db]) == {"ledger": 3, "mail": 0, "web": 0}
    assert rc.tool_reads([thread, ask]) == {"ledger": 0, "mail": 2, "web": 0}
    assert rc.tool_reads([page, search_web]) == {"ledger": 0, "mail": 0, "web": 2}
    # a write or an unrelated command is no read
    write = _codex_row(f"/usr/bin/bash -c 'python3 {tree}/ledger.py update --id x --last-action y'")
    other = _codex_row("/usr/bin/bash -c 'cat /srv/ea/state/briefing-latest.json | jq .today_top'")
    assert rc.tool_reads([write, other]) == {"ledger": 0, "mail": 0, "web": 0}
    reply = "The poster form is still open. Dana hasn't replied."
    assert rc.check(reply, [write, other])["reasons"] == ["ledger-status-without-read", "mail-status-without-read"]
    assert not rc.check(reply, [ledger, thread])["bounce"]


def test_codex_tokens_weigh_cached_input_and_output():
    assert rc.token_units({"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50}) == \
        200 + 800 * rc.TOKEN_CACHED_WEIGHT + 50 * rc.TOKEN_OUTPUT_WEIGHT
    assert rc.token_units({"input_tokens": 10, "cached_input_tokens": 99}) == 10 * rc.TOKEN_CACHED_WEIGHT
    assert rc.token_units(None) == rc.token_units({}) == rc.token_units({"input_tokens": "x"}) == 0.0


def test_claim_change_counts_kept_and_rewritten_sentences():
    flagged = ["The review is still open.", "The abstract is due Oct 9."]
    same = rc.claim_change(flagged, "Here is where things stand. The review is still open. The abstract is due Oct 9.")
    assert same == {"claims_total": 2, "claims_kept": 2, "claim_similarity": 1.0}
    light = rc.claim_change(flagged, "The review is still open. The abstract is due on Oct 9.")
    assert light["claims_kept"] == 1 and light["claim_similarity"] >= rc.REWRITTEN_BELOW
    gone = rc.claim_change(flagged, "The review closed last week; the abstract went in on Monday.")
    assert gone["claims_kept"] == 0 and gone["claim_similarity"] < rc.REWRITTEN_BELOW
    assert rc.claim_change([], "anything")["claim_similarity"] is None


def test_the_record_carries_numbers_and_the_flagged_sentences_only():
    first = "Two reviews are still open. Lunch plans follow in a long paragraph."
    final = "Both reviews closed on Monday. Lunch plans follow in a long paragraph."
    c = rc.check(first, [])
    rec = rc.record(ts="2026-01-05T10:00:00+00:00", room="ea-lab", thread_ts="t1", model="m", effort="",
                    session="0123456789abcdef", check_result=c, turn_s=41.26, turn_total_usd=3.21)
    rec.update(rc.pass_fields(check_result=c, first=first, final=final, ok=True, changed=True,
                              reads_after={"ledger": 1, "mail": 0, "web": 0}, second_s=12.34,
                              pass_cost=0.2, session_total_usd=3.41, verified_by="claude"))
    assert rec["session"] == "01234567" and rec["bounce"] and rec["patterns"] == ["ledger:still-open"]
    assert rec["read_made"] and rec["cost_is_delta"] and rec["second_pass_s"] == 12.3
    assert (rec["first_chars"], rec["final_chars"]) == (len(first), len(final))
    assert rec["claims_kept"] == 0 and rec["claim_similarity"] < rc.REWRITTEN_BELOW
    text = repr(rec)
    assert "Lunch plans" not in text and "closed on Monday" not in text   # never the reply itself
    held = rc.record(ts="t", room="ea-lab", thread_ts="t2", model="m", effort="", session="ab",
                     check_result=rc.check("Lunch was good.", []), turn_s=9, turn_total_usd=1.5)
    assert held["bounce"] is False and "claims" not in held and "reasons" not in held
    assert held["session_total_usd"] == held["turn_total_usd"] == 1.5


def test_a_codex_record_names_its_harness_and_its_token_cost():
    c = rc.check("Two reviews are still open.", [])
    rec = rc.record(ts="t", room="ea-lab", thread_ts="t3", model="codex", effort="", session="thread-0123456789",
                    check_result=c, turn_s=30, turn_total_usd=0.0, harness="codex", turn_units=1234.56)
    assert rec["harness"] == "codex" and rec["turn_units"] == 1234.6 and rec["session"] == "thread-0"
    rec.update(rc.pass_fields(check_result=c, first="a", final="a", ok=False, changed=False,
                              reads_after={"ledger": 0, "mail": 0, "web": 0}, second_s=300.0, pass_cost=0.0,
                              session_total_usd=0.0, verified_by="codex", pass_units=88.0,
                              failure="codex timed out after 300s", held=2, writes=0, drafts_lost=0))
    assert rec["second_pass_units"] == 88.0 and rec["failure"].startswith("codex timed out")
    assert rec["held"] == 2 and "writes" not in rec and "drafts_lost" not in rec
    claude = rc.record(ts="t", room="r", thread_ts="t4", model="m", effort="", session="s",
                       check_result=c, turn_s=1, turn_total_usd=1.0)
    assert claude["harness"] == "claude" and "turn_units" not in claude


def test_an_inability_claim_bounces_anywhere_and_a_conditional_does_not():
    reply = ("I still can't open the spreadsheet. I have no tool that downloads an Outlook "
             "attachment. The project is still open.")
    c = rc.check(reply, [], rc.kinds_for("main"))
    assert c["bounce"] and c["reasons"] == ["inability-claim"] and len(c["inability"]) == 2
    assert c["ledger"] == [] and c["negative"] == []          # the room kinds stay off here
    for fine in ("If you can't open it, tell me.", "She said she cannot open the file.",
                 "I cannot send it: the Send button is yours."):
        assert not rc.check(fine, [], ("inability",))["bounce"], fine


def test_a_typographic_apostrophe_gives_the_same_result_as_a_straight_one():
    for kind, sentence in (("inability", "I couldn't read your calendars."),
                           ("inability", "She said she can't open the file."),
                           ("negative", "There isn't a reply from them."),
                           ("ledger", "That row isn't open any more.")):
        curly = sentence.replace("'", "\u2019")
        assert rc.patterns_in(curly, kind) == rc.patterns_in(sentence, kind), sentence
    assert rc.check("I couldn\u2019t read your calendars.", [], ("inability",))["bounce"]
    flagged = rc.claims("I couldn\u2019t read your calendars.", "inability")
    assert flagged and "\u2019" in flagged[0][0]
