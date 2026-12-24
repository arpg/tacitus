"""The message turn's recordings (tests/turn_harness.py): every case of
tests/turn_cases.py runs the real handle_message_async with fakes at its
edges, and what it did, in order, must match the case's golden file in
tests/turn_goldens/ byte for byte. The turn's code may move or be cut into
phases (docs/dev/bot-split.md, Part 5); what it does may not change.

A change that means to change what the turn does writes the golden files
again (`python3 tests/turn_harness.py --update`) and the diff is reviewed
with the change.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import turn_harness  # noqa: E402
from turn_cases import CASES  # noqa: E402


TEXTS = turn_harness.read_texts()


def test_every_case_has_a_golden_file():
    names = {p.stem for p in turn_harness.GOLDENS.glob("*.txt") if p != turn_harness.TEXTS}
    assert names == set(CASES), (sorted(set(CASES) - names), sorted(names - set(CASES)))


def test_each_text_is_kept_under_the_hash_of_its_bytes():
    import hashlib
    for key, s in TEXTS.items():
        assert hashlib.sha1(s.encode("utf-8", "surrogatepass")).hexdigest()[:10] == key, key


@pytest.mark.parametrize("name", sorted(CASES))
def test_turn_matches_its_recording(name):
    problem = turn_harness.check_case(name, CASES[name], TEXTS)
    if problem:
        pytest.fail(f"the turn did something else in case {name}:\n{problem[:6000]}")


def test_a_fake_stands_wherever_the_turn_reads_the_name():
    """The recorder replaces a name in the bot and in each part that holds
    the same object, so a phase moved to a part is recorded too."""
    bot = turn_harness.import_bot()
    orig = bot._swap_reaction
    holders = [m for m in turn_harness._modules(bot) if m.__dict__.get("_swap_reaction") is orig]
    assert bot in holders
    case = {"about": "probe", "args": {"user_msg": "usage"}}
    out, _texts = turn_harness.run_case("probe", case)
    seen = [line for line in out.splitlines() if line.startswith("_swap_reaction(")]
    assert seen, out
    assert all(m.__dict__["_swap_reaction"] is orig for m in holders)   # put back after the turn


def test_the_harness_reads_no_real_account():
    """The bot imports with a made-up `ea-bot` entry and a scratch home."""
    bot = turn_harness.import_bot()
    scratch = Path(turn_harness._SCRATCH).resolve()
    assert Path(bot.EA_BOT_HOME).resolve().is_relative_to(scratch)
    assert Path(bot.EA_DIR).resolve().is_relative_to(scratch)


# ── a turn the bot built is never read as a paste of the owner's ──────

def _built_prompt(bot) -> str:
    """A hand-off's item line as the bot writes it, with a mail subject and
    a reason that read as a pairing link and a sign-in address."""
    field = bot._untrusted_field
    subject = field("Re: notes #tp=" + "Nn" * 10, 160)
    why = field("see localhost:8400/?code=made-up&state=x", 300)
    return f"Item: {subject} (from {field('A Sender', 80)})\nWhy it came to you: {why}"


def test_a_turn_the_bot_built_runs_whatever_its_text_holds():
    """A hand-off or scheduler turn quotes mail. Text there that reads as a
    pairing link or a sign-in address is no paste of the owner's: the turn
    runs, no warning is posted, the bot's own post is not rewritten, and
    the model reads the text with each one left out."""
    from preprocessor import signin_addresses as A
    bot = turn_harness.import_bot()
    prompt = _built_prompt(bot)
    assert A.has_pair_link(prompt) and A.has_address(prompt)      # the subject kept its marks
    case = {"about": "probe", "built": True,
            "args": {"user_msg": prompt, "user_id": "remote-escalation", "is_thread_reply": True}}
    out, texts = turn_harness.run_case("probe", case)
    assert "pairing link: pasted" not in out and "FRONTEND.update(" not in out
    assert "'x')" not in "".join(x for x in out.splitlines() if x.startswith("FRONTEND.react("))
    assert "run_claude" in out or "_run_" in out, out[:2000]       # the model turn ran
    seen = out + "".join(texts.values())
    assert A.PAIR_LEFT_OUT in seen and A.LEFT_OUT in seen
    passed_on = [x for x in out.splitlines() if x.startswith("_handle_bot_command(")]
    assert passed_on and "Nn" * 10 not in passed_on[0] and "code=made-up" not in passed_on[0]
    # the same text in a message the owner sent is his paste: the warning, no model turn
    mine = dict(case, built=False)
    out, _ = turn_harness.run_case("probe", mine)
    assert "pairing link: pasted" in out and "_handle_bot_command(" not in out


def test_the_owner_sent_note_is_bounded_and_rides_the_dispatch_record():
    """The gate reads which messages the owner sent from a bounded note; a
    turn's dispatch record carries it, so a turn replayed after a restart
    keeps it."""
    bot = turn_harness.import_bot()
    from preprocessor.chatbot import turns
    assert bot._OWNER_SENT is turns._OWNER_SENT
    saved = dict(turns._OWNER_SENT)
    try:
        turns._OWNER_SENT.clear()
        turns._note_owner_sent("")
        assert turns._OWNER_SENT == {}
        for i in range(turns._TURN_WORDS_MAX + 5):
            turns._note_owner_sent(f"m-{i}")
        assert len(turns._OWNER_SENT) == turns._TURN_WORDS_MAX
        assert "m-0" not in turns._OWNER_SENT and f"m-{turns._TURN_WORDS_MAX + 4}" in turns._OWNER_SENT
        mine, built = f"m-{turns._TURN_WORDS_MAX + 4}", "m-built"
        for rid, ts in (("run-mine", mine), ("run-built", built)):
            turns._register_dispatch(rid, "C-MAIN", "t-1", lane="deferred", msg_ts=ts, user_msg="words")
        with turns._dispatch_lock:
            got = {rid: turns._active_dispatches[rid]["owner_sent"] for rid in ("run-mine", "run-built")}
        assert got == {"run-mine": True, "run-built": False}
    finally:
        for rid in ("run-mine", "run-built"):
            turns._unregister_dispatch(rid)
        turns._OWNER_SENT.clear()
        turns._OWNER_SENT.update(saved)
