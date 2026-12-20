#!/usr/bin/env python3
"""The web app's browser tests under stress (CONTRIBUTING.md, Browser
tests): each browser file runs RUNS times with WEBUI_STRESS set, a seed of
its own per run, JOBS files at once, and the end is a table of every test
that ever failed, with how often and its first words.

In the stress mode the stub answers each request, and sends each event,
after a random wait (webui_stub_server.stress_spec), and Chromium runs
each page's CPU slower (webui_browser.throttled): a test that reads the
page before the page has drawn what it checks fails here, and so does a
page that draws from a late answer.

    python3 tests/webui_stress.py                  every browser file, 15 runs
    python3 tests/webui_stress.py --runs 30 --jobs 10 tests/test_webui_home.py
    python3 tests/webui_stress.py --files tests/test_webui_home.py tests/test_webui_status.py
    python3 tests/webui_stress.py --changed [<base>]   the browser files the change can affect

--changed takes the rule of `run_wall.py --changed` (tests/wall_select.py):
a change to the web app, its server, the stub server or a browser file
stresses the browser files it can affect, and a change with no web effect
stresses nothing and says so. The run takes one slot of a small pool per
machine (tests/heavy_lock.py): it waits for a slot (--max-wait seconds,
default 1200, then exit 75), or with --no-wait fails.

Each file runs as the wall runs it (run_wall.check_file: a temporary tree
of its own, the live-path check); a failing run's output is kept under
--logs. Exit 0 only when no run failed.
"""
import argparse
import os
import re
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
import run_wall  # noqa: E402

# A stressed file runs several times slower than on the wall.
run_wall.TIMEOUT = 900


def browser_files(names: list) -> list:
    if names:
        return [Path(n).resolve() for n in names]
    return sorted(p for p in TESTS.glob("test_*.py") if p.match(run_wall.BROWSER))


def failures(out: str) -> dict:
    """{test id: its first line of failure} from pytest's short summary;
    a run that ended with no summary (a timeout, a crash) as the file."""
    got = {}
    for m in re.finditer(r"^(?:FAILED|ERROR) (\S+)(?: - (.*))?$", out, re.M):
        got.setdefault(m.group(1), (m.group(2) or "").strip()[:160])
    return got


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="*", help="browser files (default: every tests/test_webui*.py)")
    ap.add_argument("--files", dest="more_files", nargs="+", default=[], metavar="FILE", help="browser files, as the positional ones")
    ap.add_argument("--changed", nargs="?", const="origin/main", default=None, metavar="BASE",
                    help="only the browser files the change from BASE (default origin/main) can affect")
    ap.add_argument("--no-wait", action="store_true", help="fail at once when another heavy run holds the machine")
    ap.add_argument("--max-wait", type=float, default=1200, metavar="S",
                    help="give up waiting for a heavy-run slot after S seconds (exit 75)")
    ap.add_argument("--runs", type=int, default=15)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--ms", type=int, default=250, help="the longest wait before a request, an answer or an event")
    ap.add_argument("--cpu", type=float, default=4, help="how many times slower each page's CPU runs")
    ap.add_argument("--seed", type=int, default=1, help="the first run's seed; run i takes seed + i")
    ap.add_argument("--logs", default=os.path.join(tempfile.gettempdir(), f"tacitus-stress-{os.getuid()}"))
    args = ap.parse_args(argv)
    names = args.files + args.more_files
    if args.changed is not None and names:
        ap.error("--changed and file names do not go together")
    if args.changed is not None:
        import wall_select
        sel, _ = wall_select.choose(["--changed", args.changed], TESTS.parent)
        for line in sel.lines:
            print(f"  {line}", flush=True)
        files = [TESTS.parent / t for t in sel.tests if Path(t).match(run_wall.BROWSER)]
        if not files:
            print("  no browser file is affected by this change: nothing to stress", flush=True)
            return 0
    else:
        files = browser_files(names)
    import heavy_lock
    try:
        with heavy_lock.hold("the stress run", wait=not args.no_wait, max_wait=args.max_wait):
            return stress(args, files)
    except heavy_lock.Busy as e:
        print(f"  not run: {e}", file=sys.stderr)
        return 75


def stress(args, files: list) -> int:
    logs = Path(args.logs)
    logs.mkdir(parents=True, exist_ok=True)
    env = run_wall._test_env()
    failed = defaultdict(list)   # test id -> [(run, first line)]
    bad_runs = defaultdict(int)  # file -> runs that failed
    lock = __import__("threading").Lock()
    done = [0]
    total = len(files) * args.runs

    def one(path: Path, run: int) -> None:
        seed = args.seed + run
        t = time.monotonic()
        # Many runs: a failing one's output is kept under --logs, never its sandbox (/tmp has a fixed number of inodes).
        ok, label, out = run_wall.check_file(path, {**env, "WEBUI_STRESS": f"{args.ms}:{args.cpu:g}:{seed}"}, keep=False)
        took = time.monotonic() - t
        with lock:
            done[0] += 1
            if not ok:
                bad_runs[path.name] += 1
                log = logs / f"{path.stem}.seed{seed}.log"
                log.write_text(out)
                found = failures(out) or {path.name: label}
                for test, line in found.items():
                    failed[test].append((seed, line))
                print(f"  [{done[0]}/{total}] FAIL {path.name} seed {seed} ({took:.0f} s): "
                      f"{', '.join(found)}  log: {log}", flush=True)
                if run_wall.VERBOSE:  # a CI runner: the output's tail, since no one reads its files
                    print("\n".join(f"      | {line}" for line in out.splitlines()[-run_wall.TAIL_LINES:]), flush=True)
            elif done[0] % 25 == 0:
                print(f"  [{done[0]}/{total}] ...", flush=True)

    t0 = time.monotonic()
    print(f"  {len(files)} browser files x {args.runs} runs, {args.jobs} at a time, "
          f"waits up to {args.ms} ms, CPU {args.cpu:g}x slower, seeds {args.seed + 0}..{args.seed + args.runs - 1}",
          flush=True)
    # Run by run, so an early stop still covers every file.
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for f in [pool.submit(one, p, r) for r in range(args.runs) for p in files]:
            f.result()
    print(f"\n  {total - sum(bad_runs.values())}/{total} runs clean in {time.monotonic() - t0:.0f} s")
    for test, hits in sorted(failed.items(), key=lambda kv: -len(kv[1])):
        print(f"  {len(hits):3d}/{args.runs}  {test}\n          seeds {[s for s, _ in hits]}: {hits[0][1]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
