"""The nightly self-test tells a flake from a regression, and stops at a
usage limit (tests/evals/run_evals.py --rerun-failed, tests/evals/nightly.py,
tests/evals/run_full_if_changed.sh), and the status light follows.

Three nights each failed one case of 20, a different one on two of them,
and the light said the job "keeps failing". A case that fails once and
passes when run again is a model's variance: it is recorded and nothing
lights. A case that fails its rerun, or fails on two runs in a row, is a
regression: it lights at once and names the case. A usage limit stops the
suite at the first case that meets it and is one quiet line. Every model
call is replaced; made-up data only."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests" / "evals"))
sys.path.insert(0, str(REPO / "tests"))

import host_tools  # noqa: E402
import nightly  # noqa: E402
import scheduled_runs as R  # noqa: E402
import status_light as L  # noqa: E402

NOW = 1_800_000_000.0
LIMIT = {"kind": "usage", "window": "five_hour", "resets_at": None, "resets": "11am", "how": "line"}


@pytest.fixture
def private(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    return d


def _ctx(private, tmp_path):
    return L.Ctx(now=NOW, private=private, logs=tmp_path / "logs", sentinel_dir=tmp_path / "sentinel",
                 boundary_file=tmp_path / "audit" / "state.json", ea=tmp_path / "ea",
                 live=tmp_path / "live")


# ── run_evals.py: a failed case runs again; a limit stops the suite ───

FIXTURES = [{"path": f"/made/up/{i}.json", "name": f"Case {i}", "id": f"case-{i}", "category": "hard-success",
             "description": "", "bug_ref": ""} for i in range(4)]


def _run_main(monkeypatch, answers: dict, argv: list[str]) -> tuple[int, dict]:
    """run_evals.main over FIXTURES, each run_eval answering from
    `answers[id]` in turn ("pass", "fail" or "limit")."""
    import run_evals
    seen: dict[str, int] = {}

    def run_eval(fixture, mode, model, timeout, harness="claude"):
        k = seen.get(fixture["id"], 0)
        seen[fixture["id"]] = k + 1
        what = answers[fixture["id"]][k]
        if what == "limit":
            return {"fixture": fixture, "pass": False, "error": "claude CLI stopped at a limit", "limit": LIMIT,
                    "score": 0.0, "assertions": [], "output_length": 0, "duration_s": 0}
        ok = what == "pass"
        return {"fixture": fixture, "pass": ok, "score": 1.0 if ok else 0.0, "output_length": 10,
                "assertions": [{"assertion": "made_up", "pass": ok, "score": 1.0 if ok else 0.0,
                                "reason": "made up"}], "duration_s": 1}
    monkeypatch.setattr(run_evals, "run_eval", run_eval)
    monkeypatch.setattr(run_evals, "load_fixtures", lambda category=None, only=None: list(FIXTURES))
    monkeypatch.setattr(sys, "argv", ["run_evals.py", "--mode", "full", "--json"] + argv)
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit) as e:
        run_evals.main()
    return e.value.code, json.loads(out.getvalue())


def test_a_failed_case_runs_again_and_a_pass_then_is_a_flake(monkeypatch):
    rc, d = _run_main(monkeypatch, {"case-0": ["pass"], "case-1": ["fail", "pass"], "case-2": ["fail", "fail"],
                                    "case-3": ["pass"]}, ["--rerun-failed", "1"])
    status = {r["fixture"]["id"]: r["status"] for r in d["results"]}
    assert status == {"case-0": "PASS", "case-1": "FLAKE", "case-2": "FAIL", "case-3": "PASS"}
    assert (d["passed"], d["flaked"], d["failed"], rc) == (2, 1, 1, 1)
    flake = next(r for r in d["results"] if r["fixture"]["id"] == "case-1")
    assert flake["reruns"] == 1 and [bool(r.get("rerun")) for r in flake["runs"]] == [False, True]


def test_a_flake_alone_exits_clean_and_without_reruns_a_failure_is_a_failure(monkeypatch):
    rc, d = _run_main(monkeypatch, {"case-0": ["pass"], "case-1": ["fail", "pass"], "case-2": ["pass"],
                                    "case-3": ["pass"]}, ["--rerun-failed", "1"])
    assert rc == 0 and d["flaked"] == 1 and d["failed"] == 0
    rc, d = _run_main(monkeypatch, {"case-0": ["pass"], "case-1": ["fail"], "case-2": ["pass"],
                                    "case-3": ["pass"]}, [])
    assert rc == 1 and d["failed"] == 1 and d["flaked"] == 0


def test_a_limit_stops_the_suite_at_the_first_case_that_meets_it(monkeypatch):
    rc, d = _run_main(monkeypatch, {"case-0": ["pass"], "case-1": ["limit"], "case-2": ["pass"],
                                    "case-3": ["pass"]}, ["--rerun-failed", "1"])
    assert rc == 3 and d["limit"]["window"] == "five_hour"
    assert d["not_run"] == ["case-1", "case-2", "case-3"] and d["errors"] == 0
    assert [r["fixture"]["id"] for r in d["results"]] == ["case-0"]
    # a rerun that meets the limit leaves its case unjudged, not failed
    rc, d = _run_main(monkeypatch, {"case-0": ["fail", "limit"], "case-1": ["pass"], "case-2": ["pass"],
                                    "case-3": ["pass"]}, ["--rerun-failed", "1"])
    assert rc == 3 and d["failed"] == 0 and d["not_run"] == ["case-0", "case-1", "case-2", "case-3"]


# ── nightly.py: the verdict against the run before ───────────────────

def _result(**status) -> dict:
    rows = [{"fixture": {"id": cid, "name": f"Case {cid}"}, "status": st,
             "reruns": 1 if st in ("FAIL", "FLAKE") else 0} for cid, st in status.items()]
    return {"total": len(rows), "errors": 0, "results": rows}


def test_the_verdict_tells_a_flake_from_a_regression():
    v = nightly.verdict(_result(a="PASS", b="FLAKE"), None)
    assert (v["status"], v["rc"], v["cases"]) == ("flake", 0, ["b"])
    v = nightly.verdict(_result(a="PASS", b="FAIL"), None)
    assert (v["status"], v["rc"]) == ("regression", 1)
    assert v["line"] == "1 of 2 cases failed; the first: Case b (failed twice the same night)"
    # the same case on the run before: a flake now is a regression
    v = nightly.verdict(_result(a="PASS", b="FLAKE"), {"cases": ["b"]})
    assert (v["status"], v["regressions"][0]["why"]) == ("regression", nightly.AGAIN)
    # a different case on the run before: still a flake
    assert nightly.verdict(_result(a="FLAKE", b="PASS"), {"cases": ["b"]})["status"] == "flake"
    assert nightly.verdict(_result(a="PASS", b="PASS"), {"cases": ["a"]})["status"] == "pass"


def test_three_nights_of_different_flakes_never_light_and_a_repeat_does(private, tmp_path):
    """The shape of the three nights in the issue: a flake, a different
    flake, then the first case again on the run after."""
    ctx = _ctx(private, tmp_path)
    for night in (_result(a="FLAKE", b="PASS"), _result(a="PASS", b="FLAKE")):
        v = nightly.verdict(night, R.load().get("nightly-eval"))
        assert v["status"] == "flake" and nightly.record(v, night)
        assert L.src_scheduled(ctx) == []
    assert R.load()["nightly-eval"]["cases"] == ["b"] and R.load()["nightly-eval"]["fails"] == 0
    night = _result(a="PASS", b="FLAKE")
    v = nightly.verdict(night, R.load()["nightly-eval"])
    assert v["status"] == "regression" and nightly.record(v, night)
    (c,) = L.src_scheduled(ctx)
    assert (c.id, c.level, c.title) == ("scheduled:nightly-eval", "warn", "Nightly self-test failed")
    assert c.line == ("Tacitus's nightly test of its own answers failed on the last run: one of its answers "
                      "is not the one the test expects. The case: Case b.")
    assert "Case b (failed on this run and on the run before)" in c.detail
    # a clean run clears it and forgets the case
    night = _result(a="PASS", b="PASS")
    nightly.record(nightly.verdict(night, R.load()["nightly-eval"]), night)
    assert L.src_scheduled(ctx) == [] and "case" not in R.load()["nightly-eval"]


def test_a_run_with_an_unmeasured_case_and_no_regression_records_nothing(private):
    night = _result(a="PASS", b="FLAKE") | {"errors": 1}
    assert nightly.record(nightly.verdict(night, None), night) is False and R.load() == {}
    night = _result(a="PASS", b="FAIL") | {"errors": 1}
    assert nightly.record(nightly.verdict(night, None), night) and R.load()["nightly-eval"]["fails"] == 1


# ── the nightly script, end to end with a stand-in suite ─────────────

GATES = """import os, sys
from pathlib import Path
state = Path(os.environ["EA_PRIVATE_DIR"]) / "last-commit-stub"
args = sys.argv[1:]
if args == ["enabled", "full"]:
    print("True")
elif args == ["last-commit"]:
    print(state.read_text() if state.exists() else "")
elif args[:1] == ["set-last-commit"]:
    state.write_text(args[1])
elif args == ["clear-last-commit"]:
    state.unlink(missing_ok=True)
"""
# A stand-in run_evals.py: prints the JSON FAKE_RESULT names.
SUITE = """import json, os, sys
print(open(os.environ["FAKE_RESULT"]).read())
sys.exit(int(os.environ.get("FAKE_RC", "0")))
"""


def _tree(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "tests" / "evals").mkdir(parents=True)
    for name in ("run_full_if_changed.sh", "nightly.py"):
        shutil.copy(REPO / "tests" / "evals" / name, root / "tests" / "evals")
    (root / "tests" / "evals" / "eval_gates.py").write_text(GATES)
    (root / "tests" / "evals" / "run_evals.py").write_text(SUITE)
    (root / "preprocessor").symlink_to(REPO / "preprocessor")
    return root / "tests" / "evals" / "run_full_if_changed.sh"


def test_the_nightly_script_records_a_flake_clean_a_regression_failed_and_a_limit_not_at_all(private, tmp_path):
    script = _tree(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "python3").write_text(host_tools.python_stub())
    (bin_dir / "python3").chmod(0o755)
    ctx = _ctx(private, tmp_path)

    def run(result: dict, rc: int = 0) -> subprocess.CompletedProcess:
        f = tmp_path / "result.json"
        f.write_text(json.dumps(result))
        env = {"PATH": host_tools.stub_path(bin_dir), "HOME": str(home), "EA_PRIVATE_DIR": str(private),
               "EA_DIR": str(tmp_path / "ea"), "EA_BOT_HOME": str(tmp_path / "bot"),
               "FAKE_RESULT": str(f), "FAKE_RC": str(rc)}
        return subprocess.run(["bash", str(script), "--force"], env=env, capture_output=True, text=True,
                              timeout=120)

    def counts(rows: dict, **extra) -> dict:
        r = _result(**rows)
        st = [x["status"] for x in r["results"]]
        return r | {"passed": st.count("PASS"), "failed": st.count("FAIL"), "flaked": st.count("FLAKE"),
                    "limit": None, "not_run": []} | extra

    p = run(counts({"a": "PASS", "b": "FLAKE"}))
    assert p.returncode == 0, p.stdout + p.stderr
    assert R.load()["nightly-eval"]["fails"] == 0 and L.src_scheduled(ctx) == []
    p = run(counts({"a": "PASS", "b": "FAIL"}), rc=1)
    assert p.returncode == 1, p.stdout + p.stderr
    (c,) = L.src_scheduled(ctx)
    assert c.title == "Nightly self-test failed" and c.line.endswith("The case: Case b.")
    before = R.load()
    p = run(counts({"a": "PASS"}, limit=LIMIT, not_run=["b"]), rc=3)
    assert p.returncode == 3, p.stdout + p.stderr
    assert R.load() == before  # a run a limit stopped records nothing
    assert "Could not run: the five-hour usage limit was reached, resets 11am" in p.stdout
    logs = "".join(f.read_text() for f in (private / "logs").glob("eval-full-*.log"))
    assert "rotating_light" not in logs.split("Could not run")[-1]
