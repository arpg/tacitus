#!/usr/bin/env python3
"""The nightly self-test's verdict (tests/evals/run_full_if_changed.sh).

A model answer can miss once. run_evals.py runs a failed case again
(--rerun-failed 1): a case whose rerun passes is a FLAKE, one that fails
its rerun too a FAIL. This module compares the run with the one before,
from the owner's record of scheduled runs (preprocessor/scheduled_runs.py,
job nightly-eval, its `cases`), and says which of three it is:

  regression  a case failed and failed its rerun, or a case failed on
              this run (once or twice) and on the run before: exit 1, and
              a failed run in the record that names the case, which the
              status light shows at once
  flake       a case failed once and passed when run again, and did not
              fail on the run before: exit 0, a clean run in the record
              that keeps the case for the next run's comparison; the
              report is a diagnostic only
  pass        every case passed: exit 0, a clean run

A run with a case that could not be measured (a harness error) and no
regression records nothing: it did not measure the whole suite. A run
that stopped at a usage limit, or that the harness failed, never reaches
here (the wrapper's own paths).

    python3 tests/evals/nightly.py verdict [--no-record] < run_evals.json
prints one JSON object: {"status", "rc", "line", "cases", "regressions",
"flaked"}.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

JOB = "nightly-eval"
TWICE = "failed twice the same night"
AGAIN = "failed on this run and on the run before"


def _failed(r: dict) -> bool:
    status = str(r.get("status") or "")
    return status == "FAIL" or status.startswith("FLAKY")


def verdict(result: dict, previous: dict | None) -> dict:
    """The verdict of one run (`result`: run_evals.py's JSON) against the
    record's entry for the run before (`previous`, or None)."""
    before = set((previous or {}).get("cases") or [])
    rows = [r for r in result.get("results") or [] if isinstance(r, dict) and isinstance(r.get("fixture"), dict)]
    failed = [r for r in rows if _failed(r)]
    flaked = [r for r in rows if r.get("status") == "FLAKE"]
    regressions = []
    for r in failed:
        f = r["fixture"]
        why = TWICE if r.get("reruns") else ("failed on this run and on the run before"
                                             if f.get("id") in before else "failed")
        regressions.append({"id": f.get("id", ""), "name": f.get("name", ""), "why": why})
    for r in flaked:
        f = r["fixture"]
        if f.get("id") in before:
            regressions.append({"id": f.get("id", ""), "name": f.get("name", ""), "why": AGAIN})
    cases = sorted({str(r["fixture"].get("id") or "") for r in failed + flaked} - {""})
    total = int(result.get("total") or len(rows))
    if regressions:
        first = regressions[0]
        status, rc = "regression", 1
        line = (f"{len(regressions)} of {total} cases failed; the first: {first['name']} "
                f"({first['why']})")
    elif flaked:
        status, rc = "flake", 0
        line = (f"{len(flaked)} of {total} cases failed once and passed when run again: "
                + ", ".join(str(r["fixture"].get("name") or "") for r in flaked))
    else:
        status, rc = "pass", 0
        line = f"all {total} cases passed"
    return {"status": status, "rc": rc, "line": line, "cases": cases, "regressions": regressions,
            "flaked": [str(r["fixture"].get("name") or "") for r in flaked]}


def record(v: dict, result: dict) -> bool:
    """Write the verdict to the record of scheduled runs: a regression as a
    failed run naming its case, a flake or a pass as a clean run with the
    cases that failed once. A run with an unmeasured case and no regression
    records nothing. True when written."""
    import scheduled_runs
    if v["status"] != "regression" and int(result.get("errors") or 0):
        return False
    first = (v["regressions"] or [{}])[0]
    scheduled_runs.record(JOB, v["rc"], error=v["line"] if v["rc"] else "", cases=v["cases"],
                          case=first.get("name", ""))
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verdict", help="read run_evals.py's JSON on stdin, print the verdict")
    v.add_argument("--no-record", action="store_true", help="print only; write nothing")
    a = ap.parse_args(argv)
    try:
        result = json.load(sys.stdin)
    except ValueError as e:
        print(f"nightly: not run_evals.py's JSON ({e})", file=sys.stderr)
        return 2
    import scheduled_runs
    previous = scheduled_runs.load().get(JOB)
    out = verdict(result, previous if isinstance(previous, dict) else None)
    if not a.no_record:
        try:
            out["recorded"] = record(out, result)
        except Exception as e:  # the verdict still stands; the record is the light's
            print(f"nightly: not recorded ({type(e).__name__}: {e})", file=sys.stderr)
            out["recorded"] = False
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
