#!/usr/bin/env python3
"""install_check_scheduled: the install check on a test machine, for a scheduler.

    python3 scripts/dev/install_check_scheduled.py --target <name> [--keep 8] [--ref main]

One run: reset the named test machine, run scripts/dev/vm_install_check.py
against it, keep the last N reports, and record the verdict in the owner's
record of scheduled runs (job `install-check`), where the status light reads
it: one warning entry with the failing step ids, cleared by the next green
run. It posts nothing to the chat and pushes nothing.

The target is a name in the owner's private targets file,
`<EA_PRIVATE_DIR>/install-check-targets.json` (default ~/.ea-private):

    {"targets": {"<name>": {"host": "user@address", "mode": "assistant",
                            "ref": "main", "restore": "<command>"}}}

`host` is the only required key. `restore` is a command the owner's shell
runs to put the machine back (a snapshot restore); without it the harness's
own `--reset --disposable` runs. The address lives only in that file: the
log, the reports and the status light carry the target's name and step ids.

It skips quietly, with one line in its log, when the machine does not answer
or other heavy runs hold every slot of the machine's pool (tests/heavy_lock.py). A run
that measured nothing (a refusal, a reset that failed) records nothing.
Exit 0: ran green or skipped; 1: a step failed; 2: not run.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as _dt
import io
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import heavy_lock  # noqa: E402
import owner_trust  # noqa: E402
import scheduled_runs  # noqa: E402
import vm_install_check as vic  # noqa: E402

JOB = "install-check"
TARGETS_FILE = "install-check-targets.json"
REPORTS = Path("install-check") / "reports"
_NAME = re.compile(r"^[A-Za-z0-9._-]{1,40}$")


class Skip(Exception):
    """The run does not happen; the message is its one log line."""


def load_target(private: Path, name: str) -> dict:
    """The named target from the owner's targets file, checked as an owner
    file. Raises SystemExit with a plain reason."""
    if not _NAME.match(name):
        raise SystemExit(f"not a target name: {name!r}")
    try:
        doc = json.loads(owner_trust.read_owner_file(private / TARGETS_FILE).decode("utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"no targets file ({TARGETS_FILE} in the owner's private folder)")
    except (owner_trust.OwnerTrustError, ValueError, OSError) as e:
        raise SystemExit(f"the targets file is not usable: {type(e).__name__}")
    t = (doc.get("targets") or {}).get(name) if isinstance(doc, dict) else None
    if not isinstance(t, dict) or not isinstance(t.get("host"), str) or not t["host"].strip():
        raise SystemExit(f"no target {name} with a host in the targets file")
    mode = t.get("mode", "assistant")
    if mode not in ("reviewer", "assistant", "collaborator"):
        raise SystemExit(f"target {name}: mode {mode!r} is not one of reviewer, assistant, collaborator")
    return {"host": t["host"].strip(), "mode": mode, "ref": str(t.get("ref") or "main"),
            "restore": str(t.get("restore") or "")}


def ssh_probe(host: str) -> bool:
    """True when the machine answers a key sign-in within a few seconds."""
    try:
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, "true"],
                              capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def failed_steps(report: dict) -> list:
    return [s["id"] for s in report.get("steps", []) if s.get("result") == "fail"]


def prune(reports: Path, keep: int) -> list:
    """Remove all but the newest `keep` reports (a .json with its .md);
    the names start with the start time, so they sort by age."""
    stems = sorted({p.stem for p in reports.glob("*.json")})
    gone = stems[:-keep] if keep > 0 else stems
    for stem in gone:
        for ext in (".json", ".md"):
            with contextlib.suppress(OSError):
                (reports / (stem + ext)).unlink()
    return gone


def _quiet_main(argv: list, factory) -> tuple[int, str]:
    """The harness's main, its screen output kept (never shown or logged:
    it names the address)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rc = vic.main(argv, runner_factory=factory)
        except SystemExit as e:
            rc = e.code if isinstance(e.code, int) else 2
    return rc, buf.getvalue()


def run_once(name: str, *, private: Path | None = None, keep: int = 8, ref: str = "",
             factory=None, probe=ssh_probe, restore=None, log=None, now=None, wait=False) -> int:
    private = private or owner_trust.private_dir()
    factory = factory or vic.SshRunner
    say = log or (lambda line: None)
    try:
        t = load_target(private, name)
        if ref:
            t["ref"] = ref
        if not probe(t["host"]):
            raise Skip(f"{name}: not reachable, skipped")
        try:
            lock = heavy_lock.hold("the install check", wait=wait)
            lock.__enter__()
        except heavy_lock.Busy:
            raise Skip(f"{name}: every heavy-run slot is held, skipped")
    except Skip as e:
        say(str(e))
        return 0
    except SystemExit as e:
        say(f"{name}: not run: {e}")
        return 2
    try:
        reports = private / REPORTS
        # Reset: the owner's restore command, else the harness's own.
        if t["restore"]:
            run_restore = restore or (lambda cmd: subprocess.run(cmd, shell=True, capture_output=True,
                                                                 timeout=3600).returncode)
            if run_restore(t["restore"]) != 0:
                say(f"{name}: the restore command failed; nothing recorded")
                return 2
        else:
            rc, _ = _quiet_main(["--host", t["host"], "--reset", "--disposable", "--out", str(private / "install-check" / "reset")],
                                factory)
            if rc != 0:
                say(f"{name}: the reset failed; nothing recorded")
                return 2
        def stamps():
            return {p: p.stat().st_mtime_ns for p in reports.glob("*.json")} if reports.exists() else {}
        before = stamps()
        rc, _ = _quiet_main(["--host", t["host"], "--mode", t["mode"], "--ref", t["ref"], "--disposable",
                             "--out", str(reports)], factory)
        after = stamps()
        new = sorted(p for p, t in after.items() if before.get(p) != t)
        if not new:
            say(f"{name}: no report (the harness refused or stopped, exit {rc}); nothing recorded")
            return 2
        report = json.loads(new[-1].read_text())
        bad = failed_steps(report)
        gone = prune(reports, keep)
        say(f"{name}: {report.get('verdict', '?')}; report {new[-1].name}"
            + (f"; {len(gone)} old report(s) removed" if gone else ""))
        error = ("failed steps: " + ", ".join(bad)) if bad else ""
        try:
            scheduled_runs.record(JOB, 1 if bad else 0, error=error, now=now)
        except (ValueError, OSError, owner_trust.OwnerTrustError) as e:
            say(f"{name}: not recorded: {type(e).__name__}")
        return 1 if bad else 0
    finally:
        lock.__exit__(None, None, None)


def _logger(private: Path):
    d = private / "logs"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"install-check-{_dt.date.today():%Y-%m-%d}.log"

    def say(line: str) -> None:
        with path.open("a") as f:
            f.write(f"[{_dt.datetime.now():%Y-%m-%d %H:%M:%S}] {line}\n")
    return say


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--target", required=True, help="a name in the owner's targets file")
    ap.add_argument("--keep", type=int, default=8, help="how many reports to keep (default 8)")
    ap.add_argument("--ref", default="", help="the branch or tag to check (default: the target's, else main)")
    a = ap.parse_args(argv)
    private = owner_trust.private_dir()
    return run_once(a.target, private=private, keep=a.keep, ref=a.ref, log=_logger(private))


if __name__ == "__main__":
    sys.exit(main())
