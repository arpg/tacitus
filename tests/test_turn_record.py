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
    seen = []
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
    assert str(bot.EA_BOT_HOME).startswith(str(turn_harness._SCRATCH))
    assert str(bot.EA_DIR).startswith(str(turn_harness._SCRATCH)) or "EA_DIR" in __import__("os").environ
