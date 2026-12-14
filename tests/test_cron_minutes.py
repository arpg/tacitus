"""The cron lines an install gets do not all start at minute 0 or 30.

In the owner-private logs, 27 of the 37 runs that Microsoft throttled
(HTTP 429, MailboxConcurrency) between 2026-10-24 and 2026-12-05 started at
minute :00, when ten or more entries start together. Every line the
installer writes (scripts/install/setup.sh), the Docker image's schedule
(deploy/docker/crontab.py) and the copy in docs/SETUP.md starts off the
hour and the half hour, except a job whose minute is the point."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

# A deferred send goes out at the minute the owner chose.
EXACT = ("scheduled_sends.py check",)
_LINE = re.compile(r"^(?P<min>[0-9*/,-]+) (?P<hour>[0-9*/,-]+) [0-9*/,-]+ [0-9*/,-]+ "
                   r"(?:[0-9*/,-]+|\$REPORT_DAYS)\s+(?P<cmd>\S.*)$")


def fires_at(field: str) -> set[int]:
    """The minutes a cron minute field fires at."""
    out: set[int] = set()
    for part in field.split(","):
        rng, _, step = part.partition("/")
        if rng == "*":
            lo, hi = 0, 59
        elif "-" in rng:
            lo, hi = (int(x) for x in rng.split("-"))
        else:
            lo = hi = int(rng)
            if step:
                hi = 59
        out.update(range(lo, hi + 1, int(step or 1)))
    return out


def _lines(text: str) -> list[tuple[str, str]]:
    return [(m.group("min"), m.group("cmd")) for m in map(_LINE.match, text.splitlines()) if m]


def _check(lines: list[tuple[str, str]], where: str) -> None:
    assert len(lines) >= 8, where
    for minute, cmd in lines:
        if any(e in cmd for e in EXACT):
            continue
        assert not fires_at(minute) & {0, 30}, f"{where}: {minute} {cmd}"


def test_fires_at_reads_the_cron_minute_forms():
    assert fires_at("*/15") == {0, 15, 30, 45}
    assert fires_at("4-59/15") == {4, 19, 34, 49}
    assert fires_at("11,41") == {11, 41}
    assert fires_at("3-59/10") == {3, 13, 23, 33, 43, 53}
    assert fires_at("7") == {7}


def test_the_installers_lines_start_off_the_hour_and_the_half_hour():
    """setup.sh and the Docker schedule both write install_plan.py's table."""
    spec = importlib.util.spec_from_file_location("ea_install_plan_minutes",
                                                  REPO / "scripts" / "install" / "install_plan.py")
    plan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plan)
    rows = [*plan.REPORTS, *plan.JOBS]
    _check([(j.schedule.split()[0], j.command) for j in rows], "scripts/install/install_plan.py")
    text = plan.setup_block(profile="collaborator", code="/opt/ea-system", log_dir="/x/logs",
                            reports="weekdays", chat=True, drafting=True, webchat=True)
    _check(_lines(text), "setup.sh's block")


def test_the_setup_doc_shows_the_same_minutes():
    _check(_lines((REPO / "docs" / "SETUP.md").read_text()), "docs/SETUP.md")
