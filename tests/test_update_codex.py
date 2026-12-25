"""scripts/update.py keeps ea-bot's Codex as new as the owner's
(docs/updates.md "Codex"): what a run asks of deploy/enable-codex.sh, and
what it keeps of the answer. The step is a stub that says one line
(tests/test_enable_codex_refresh.py runs the real one); no real Codex."""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "preprocessor"))
import codex_login  # noqa: E402
import hosted_text  # noqa: E402
import model_routing  # noqa: E402
import update  # noqa: E402


@pytest.fixture
def keep(tmp_path, monkeypatch):
    """run(st, *lines) is one `_keep_codex` on `st`, where the step's runs
    say `lines`; it returns the arguments of each run."""
    live = tmp_path / "live"
    (live / "deploy").mkdir(parents=True)
    (live / "deploy" / "enable-codex.sh").write_text("made up\n")
    paths = update.Paths(live=live, private=tmp_path / "priv", ea=tmp_path / "ea", lanes=False, repo_url="unused")
    at = {"up": True, "busy": [], "failed": None, "owner": "/opt/made-up/bin/codex"}
    watched = model_routing.watched
    monkeypatch.setattr(model_routing, "watched", lambda: ["codex"] if at["up"] else ["claude"])
    monkeypatch.setattr(update, "busy_reasons", lambda paths: at["busy"])
    monkeypatch.setattr(codex_login, "not_started_at", lambda: at["failed"])
    monkeypatch.setattr(hosted_text, "owner_binary", lambda: at["owner"])

    def run(st, *lines):
        asked, left = [], list(lines)

        def step(cmd, **kw):
            assert cmd[:2] == ["/bin/bash", str(live / "deploy" / "enable-codex.sh")]
            assert kw["env"]["EA_CODEX_BIN"] == at["owner"] and kw["stdin"] == subprocess.DEVNULL
            asked.append(cmd[2:])
            line = left.pop(0)
            rc = 0 if line.startswith("refresh: ") else 1
            return subprocess.CompletedProcess(cmd, rc, "" if rc else f"[codex] source: x\n{line}\n", line if rc else "")
        monkeypatch.setattr(update.subprocess, "run", step)
        st.setdefault("installed", "v1.0.0")
        update._keep_codex(paths, st)
        assert not left
        return asked
    run.at, run.paths, run.watched = at, paths, watched
    return run


def test_a_newer_codex_is_put_in_and_the_status_says_which(keep, capsys):
    st = {}
    assert keep(st, "refresh: updated 0.50.0 0.51.0") == [["--refresh", ""]]
    assert st["codex"]["version"] == "0.51.0" and st["codex"]["at"] <= time.time()
    at = st["codex"]["at"]
    keep(st, "refresh: current 0.51.0")
    assert st["codex"] == {"version": "0.51.0", "at": at}, "the time it was put in stays"
    assert "ea-bot's copy is now 0.51.0 (it was 0.50.0)" in capsys.readouterr().out


def test_a_codex_that_is_signed_out_is_kept_current_while_a_setting_asks_for_it(keep, monkeypatch, tmp_path):
    """With Claude there too, model_routing.set_up leaves the signed-out
    Codex out; what the update did last stays on the status page."""
    monkeypatch.setattr(model_routing, "watched", keep.watched)
    monkeypatch.setattr(model_routing, "_resident_home", lambda: tmp_path)
    monkeypatch.setattr(model_routing, "RESIDENT_PATH", (".local/bin",))
    monkeypatch.setattr(model_routing, "set_up_marks", lambda: {})
    monkeypatch.setattr(model_routing, "_asked_for", lambda: {"codex"})
    for name in ("claude", "codex"):
        (tmp_path / ".local" / "bin").mkdir(parents=True, exist_ok=True)
        (tmp_path / ".local" / "bin" / name).write_text("")
    st = {"codex": {"version": "0.50.0"}}
    assert keep(st, "refresh: current 0.50.0") == [["--refresh", ""]] and st["codex"]["version"] == "0.50.0"
    monkeypatch.setattr(model_routing, "_asked_for", lambda: set())
    assert keep(st) == [] and "codex" not in st


def test_a_codex_that_no_run_could_start_goes_back_and_is_not_tried_again_before_a_release(keep):
    st = {"codex": {"version": "0.51.0", "at": 1000.0}}
    keep.at["failed"] = 900.0
    assert keep(st, "refresh: current 0.51.0") == [["--refresh", ""]], "a failure from before says nothing"
    keep.at["failed"] = 1100.0
    assert keep(st, "refresh: back 0.50.0") == [["--go-back"]]
    assert st["codex"]["version"] == "0.50.0" and "0.51.0 did not start a run" in st["codex"]["why"]
    was = dict(st["codex"])
    assert keep(st, "refresh: held 0.51.0") == [["--refresh", "0.51.0"]] and st["codex"] == was
    st["installed"] = "v1.1.0"
    assert keep(st, "refresh: updated 0.50.0 0.51.0") == [["--refresh", ""]] and "why" not in st["codex"]


def test_a_codex_that_is_refused_is_named_once_and_the_one_in_use_stays(keep, capsys):
    st = {"codex": {"version": "0.50.0"}}
    keep(st, "refresh: refused 0.51.0 it does not know the options of a turn")
    assert st["codex"]["version"] == "0.50.0"
    assert st["codex"]["why"] == "Codex 0.51.0 was not put in: it does not know the options of a turn"
    capsys.readouterr()
    keep(st, "refresh: held 0.51.0")
    assert capsys.readouterr().out == "" and "why" in st["codex"]
    keep(st, "refresh: updated 0.50.0 0.52.0")
    assert st["codex"]["version"] == "0.52.0" and "why" not in st["codex"]


def test_a_step_that_cannot_work_says_why_and_fails_no_run(keep):
    st = {}
    keep(st, "your account cannot act as ea-bot without a password")
    assert st["codex"]["why"].endswith("cannot act as ea-bot without a password")
    keep.at["owner"] = ""
    assert keep(st) == [] and "your own account has no Codex to copy" in st["codex"]["why"]
    keep.at["owner"] = "/opt/made-up/bin/codex"
    keep(st, "refresh: current 0.50.0")
    assert st["codex"] == {"version": "0.50.0"}


def test_an_answer_that_is_not_the_steps_own_words_is_not_kept(keep):
    st = {}
    keep(st, "refresh: updated 0.50.0 <b>x</b>")
    assert "version" not in st["codex"] and "<" not in st["codex"]["why"]


def test_nothing_is_asked_where_codex_is_not_set_up_or_work_runs(keep):
    st = {"codex": {"version": "0.50.0"}}
    keep.at["busy"] = ["1 chat turn(s) in flight"]
    assert keep(st) == [] and st["codex"] == {"version": "0.50.0"}
    keep.at.update(busy=[], up=False)
    assert keep(st) == [] and "codex" not in st


def test_the_status_names_the_copy(capsys):
    update._print_status({"codex": {"version": "0.50.0", "why": "made up"}}, False)
    assert "Codex:      0.50.0 (made up)" in capsys.readouterr().out


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
