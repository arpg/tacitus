#!/usr/bin/env python3
"""A reply's footer shows the plan of the provider that ran its turn.

What must hold: a Codex turn shows Codex's windows (the 5-hour one as
"session", the weekly one as "weekly") with their reset times, from the
saved reading, with no call while the reply waits; a stale Codex reading
shows its age and starts one refresh in the background, at most once per
gap; a Codex turn with no reading, a bad one or a failing reader shows the
elapsed time alone; a Claude turn's footer is what claude_usage built
before; the local model and a provider with no reader show the time
alone; one provider's percent never appears under another's label. The
`usage` command's Codex part reads the same windows. Every clock is
pinned; no test starts a thread, a CLI or a network call.
"""
from __future__ import annotations

import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "preprocessor"))

tempfile.tempdir = os.path.realpath(tempfile.gettempdir())
if not os.environ.get("EA_PRIVATE_DIR"):
    os.environ["EA_PRIVATE_DIR"] = tempfile.mkdtemp(prefix="turn-usage-private-")

import claude_usage as cu  # noqa: E402
import rate_limits as rl  # noqa: E402
import turn_usage as tu  # noqa: E402

NOW = datetime(2030, 3, 4, 15, 0, tzinfo=timezone.utc)
GAP = 600


def _no_call(*a, **k):
    raise AssertionError("no call is expected here")


def _reading(*, age_s=180, session=27, weekly=41, session_in=timedelta(hours=2, minutes=10, seconds=30),
             weekly_in=timedelta(days=4, hours=5, seconds=30)):
    """A Codex reading in codex_harness.read_limits' shape, taken `age_s`
    before NOW; reset times in Unix seconds, as codex app-server gives them."""
    return {"plan": "plus",
            "primary": {"used_percent": session, "window_minutes": 300,
                        "resets_at": int((NOW + session_in).timestamp())},
            "secondary": {"used_percent": weekly, "window_minutes": 10080,
                          "resets_at": int((NOW + weekly_in).timestamp())},
            "read_at": (NOW - timedelta(seconds=age_s)).isoformat(timespec="seconds")}


class Spawned:
    """A spawn that keeps the refresh instead of starting a thread."""

    def __init__(self):
        self.fns = []

    def __call__(self, fn):
        self.fns.append(fn)


def _codex(load, *, spawn=None, refresh=_no_call, memo=None):
    return lambda: tu.codex_footer_usage(load=load, refresh=refresh, spawn=spawn or Spawned(),
                                         now=NOW, memo={} if memo is None else memo, gap_s=GAP)


def test_a_codex_turn_shows_codex_windows_and_their_resets():
    spawn = Spawned()
    footer = tu.turn_footer("codex", 27.4, label="EA · codex", now=NOW, claude_reader=_no_call,
                            codex_reader=_codex(lambda: _reading(), spawn=spawn))
    assert footer == ("\n\n---\n_EA · codex: 27s · 27% session (resets in 2h 10m) "
                      "· 41% weekly (resets in 4d 5h)_")
    # A fresh reading starts no refresh.
    assert spawn.fns == []
    # Reset times as ISO strings read the same.
    r = _reading()
    for slot in ("primary", "secondary"):
        r[slot]["resets_at"] = datetime.fromtimestamp(r[slot]["resets_at"], tz=timezone.utc).isoformat()
    assert tu.turn_footer("codex", 27.4, label="EA · codex", now=NOW, claude_reader=_no_call,
                          codex_reader=_codex(lambda: r)) == footer


def test_a_codex_turn_with_no_reading_or_an_error_shows_the_time_alone():
    plain = "\n\n---\n_EA · codex: 12s_"

    def raising():
        raise OSError("store unreadable")
    no_windows = {"plan": "plus", "read_at": NOW.isoformat()}
    bad_windows = {**_reading(), "primary": {"used_percent": "27"}, "secondary": None}
    odd_numbers = {**_reading(), "primary": {"used_percent": float("nan")}, "secondary": {"used_percent": -5}}
    for load in (lambda: {}, lambda: None, lambda: {"last_error": "no answer"},
                 lambda: {"error": "could not start"}, raising, lambda: no_windows,
                 lambda: bad_windows, lambda: odd_numbers, lambda: {**_reading(), "read_at": "not a time"}):
        assert tu.turn_footer("codex", 12.0, label="EA · codex", now=NOW, claude_reader=_no_call,
                              codex_reader=_codex(load)) == plain
    # A reader that raises, and one that returns no dict, are the same.
    assert tu.turn_footer("codex", 12.0, label="EA · codex", now=NOW, claude_reader=_no_call,
                          codex_reader=_no_call) == plain
    assert tu.turn_footer("codex", 12.0, label="EA · codex", now=NOW, claude_reader=_no_call,
                          codex_reader=lambda: ["x"]) == plain
    # With no reading, one refresh starts, and no second one inside the gap.
    spawn, memo = Spawned(), {}
    reader = _codex(lambda: {}, spawn=spawn, memo=memo)
    tu.turn_footer("codex", 12.0, now=NOW, codex_reader=reader)
    tu.turn_footer("codex", 12.0, now=NOW, codex_reader=reader)
    assert len(spawn.fns) == 1
    # A refresh that raises is kept from the reply.
    spawn.fns[0]()


def test_a_stale_codex_reading_shows_its_age_and_refreshes_once_in_the_background():
    store = {"reading": _reading(age_s=2 * 3600 + 120)}
    refreshed = []

    def refresh():
        refreshed.append(1)
        store["reading"] = _reading(age_s=0, session=31, weekly=44)
    spawn, memo = Spawned(), {}
    reader = _codex(lambda: store["reading"], spawn=spawn, refresh=refresh, memo=memo)
    footer = tu.turn_footer("codex", 9.0, label="EA · codex", now=NOW, codex_reader=reader)
    # This reply is built from the reading it had: the refresh has not run.
    assert footer.startswith("\n\n---\n_EA · codex: 9s · 27% session")
    assert footer.endswith("· 41% weekly (resets in 4d 5h) · checked 2h 2m ago_")
    assert refreshed == [] and len(spawn.fns) == 1
    # A second reply in the gap starts nothing more.
    tu.turn_footer("codex", 9.0, now=NOW, codex_reader=reader)
    assert len(spawn.fns) == 1
    # The refresh saves a new reading; the next reply shows it, with no age.
    spawn.fns[0]()
    assert refreshed == [1]
    after = tu.turn_footer("codex", 9.0, label="EA · codex", now=NOW, codex_reader=reader)
    assert "31% session" in after and "44% weekly" in after and "checked" not in after
    # Under SHOW_AGE_AFTER_S no age shows; the gap starts no refresh either.
    young = tu.codex_footer_usage(load=lambda: _reading(age_s=cu.SHOW_AGE_AFTER_S - 60), refresh=_no_call,
                                  spawn=_no_call, now=NOW, memo={}, gap_s=GAP)
    assert "checked" not in cu.format_usage_footer(young, 3.0, now=NOW)


def test_a_codex_window_that_reset_since_the_reading_shows_no_percent():
    r = _reading(age_s=7200, session_in=timedelta(minutes=-20))
    usage = tu.codex_footer_usage(load=lambda: r, refresh=_no_call, spawn=Spawned(), now=NOW,
                                  memo={}, gap_s=GAP)
    assert usage["session_percent_used"] is None and usage["ended"] == ["primary"]
    footer = cu.format_usage_footer(usage, 5.0, label="EA · codex", now=NOW)
    assert "session" not in footer and "41% weekly (resets in 4d 5h)" in footer
    assert footer.endswith("· checked 2h ago_")
    # Both windows reset: the time alone.
    both = _reading(age_s=86400 * 3, session_in=timedelta(hours=-1), weekly_in=timedelta(hours=-1))
    usage = tu.codex_footer_usage(load=lambda: both, refresh=_no_call, spawn=Spawned(), now=NOW,
                                  memo={}, gap_s=GAP)
    assert cu.format_usage_footer(usage, 5.0, label="EA · codex", now=NOW) == "\n\n---\n_EA · codex: 5s_"


def _claude_snapshot(d: Path, *, age_s: int) -> Path:
    """A saved Claude reading taken `age_s` before NOW (rate_limits)."""
    event = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "unifiedWindows": {
        "five_hour": {"utilization": 0.12, "resetsAt": (NOW + timedelta(hours=3)).timestamp(),
                      "status": "allowed"},
        "seven_day": {"utilization": 0.29, "resetsAt": (NOW + timedelta(days=4, hours=5)).timestamp(),
                      "status": "allowed"}}}}
    path = d / rl.FILE_NAME
    assert rl.save(rl.parse_event(event), source="chat:mono", path=path, now=NOW - timedelta(seconds=age_s))
    return path


def test_a_claude_turn_is_unchanged():
    path = _claude_snapshot(Path(tempfile.mkdtemp()), age_s=60)

    def claude():
        return cu.footer_usage(fetch=_no_call, path=path, now=NOW, memo={})
    footer = tu.turn_footer("claude", 45.2, label="EA · opus", now=NOW, claude_reader=claude,
                            codex_reader=_no_call)
    assert footer == cu.format_usage_footer(claude(), 45.2, label="EA · opus", now=NOW)
    assert footer == "\n\n---\n_EA · opus: 45s · 12% session (resets in 3h 0m) · 29% weekly (resets in 4d 5h)_"
    # A stale Claude reading keeps its age note, as before.
    old = _claude_snapshot(Path(tempfile.mkdtemp()), age_s=2 * 86400)
    stale = tu.turn_footer("claude", 3.0, label="EA resident", now=NOW, codex_reader=_no_call,
                           claude_reader=lambda: cu.footer_usage(fetch=lambda: {"error": "refused"},
                                                                 path=old, now=NOW, memo={}))
    assert stale.endswith("· checked 2d ago_")
    # A Claude reader that fails gives the time alone, as before.
    assert tu.turn_footer("claude", 3.0, label="EA resident", now=NOW, claude_reader=_no_call) == \
        "\n\n---\n_EA resident: 3s_"


def test_the_local_model_and_an_unknown_provider_show_the_time_alone():
    claude = {"session_percent_used": 10.0, "daily_percent_used": 29.0}
    for provider in ("", None, "local", "gemini"):
        assert tu.turn_footer(provider, 8.0, label="EA · local", now=NOW, claude_reader=lambda: claude,
                              codex_reader=_no_call) == "\n\n---\n_EA · local: 8s_"
    # The bot names the provider by the tier's harness (model_routing).
    import model_routing
    assert [model_routing.harness_of(t) for t in ("opus", "fable", "codex", "local", "")] == \
        ["claude", "claude", "codex", "", ""]


def test_one_providers_percent_never_shows_under_another_label():
    claude = {"session_percent_used": 3.0, "daily_percent_used": 29.0,
              "daily_reset": (NOW + timedelta(days=4)).isoformat(), "age_s": 2 * 86400}
    footer = tu.turn_footer("codex", 27.0, label="EA · codex", now=NOW, claude_reader=lambda: claude,
                            codex_reader=lambda: {"error": "no Codex reading yet"})
    assert footer == "\n\n---\n_EA · codex: 27s_" and "29%" not in footer
    footer = tu.turn_footer("claude", 27.0, label="EA · opus", now=NOW, claude_reader=lambda: {"error": "x"},
                            codex_reader=_codex(lambda: _reading()))
    assert footer == "\n\n---\n_EA · opus: 27s_"


def test_the_usage_command_reports_codex_windows():
    report = tu.codex_report(fetch=lambda: _reading(age_s=180), now=NOW)
    assert report.startswith(":bar_chart: *Codex Usage*")
    assert "*Plan:* plus" in report
    assert "*Session (5h rolling):* 27% used" in report and "(in 2h 10m)" in report
    assert "*Weekly (7d rolling):* 41% used" in report and "(in 4d 5h)" in report
    assert report.endswith("_Checked 3m ago_")
    ended = tu.codex_report(fetch=lambda: _reading(session_in=timedelta(minutes=-5)), now=NOW)
    assert "*Session (5h rolling):* it reset at" in ended and "No newer reading yet." in ended
    # The plan's name shows only as a plain token: no text of the reading reaches a reply.
    odd = tu.codex_report(fetch=lambda: {**_reading(), "plan": "plus <b>see https://x.example</b>"}, now=NOW)
    assert "*Plan:*" not in odd and "example" not in odd and "27% used" in odd
    for fetch in (lambda: {"last_error": "no answer"}, _no_call):
        assert tu.codex_report(fetch=fetch, now=NOW) == ":warning: I could not read the Codex usage just now."
    # Codex's part is added only where some task runs on Codex.
    parts = {"codex": lambda: "CODEX PART"}
    for routing, tiers, want in (({"hosted_default": "codex"}, {"lanes": {}}, ["CODEX PART"]),
                                 ({"hosted_default": "claude"}, {"lanes": {}}, []),
                                 ({}, {"lanes": {"main": "codex"}}, ["CODEX PART"]),
                                 ({"hosted": {"chat": "codex"}}, {"lanes": {}}, ["CODEX PART"])):
        assert tu.more_reports(routing=routing, tiers=tiers, reports=parts) == want, routing
    assert tu.harnesses_in_use(routing={"hosted_default": "claude"}, tiers={"lanes": {}}) == {"claude"}
    # A part that fails is left out; the reports the bot uses are by harness.
    assert tu.more_reports(routing={"hosted_default": "codex"}, tiers={"lanes": {}},
                           reports={"codex": _no_call}) == []
    assert tu.REPORTS == {"codex": tu.codex_report}


def test_a_footer_with_no_label_opens_with_the_assistants_name():
    import brand
    real = brand.assistant
    brand.assistant = lambda: "Atlas"
    try:
        footer = tu.turn_footer("codex", 9.0, now=NOW, codex_reader=lambda: {"error": "none"})
    finally:
        brand.assistant = real
    assert footer == "\n\n---\n_Atlas: 9s_"
    assert "EA" not in footer


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok  {name}")
            except Exception as e:  # noqa: BLE001
                failed += 1
                import traceback
                traceback.print_exc()
                print(f"FAIL  {name}: {e!r}")
    print(f"{'OVERALL: [FAIL]' if failed else 'OVERALL: [PASS]'} ({failed} failed)")
    sys.exit(1 if failed else 0)
