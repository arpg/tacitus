#!/usr/bin/env python3
"""Write the container's crontab for supercronic.

The scheduler service runs this at start, as the owner, and hands the
output to supercronic. The fixed jobs come from the one table
scripts/install/setup.sh writes on a host (scripts/install/install_plan.py;
docs/SETUP.md "Cron schedule" lists it by mode), for the mode in
ea-config.json (preprocessor/ea_config.py reads it: an old name counts as
its mode):

  - every mode: the report agents (the briefings and the weekly audit) on
    reports.schedule (weekdays, daily, or none, which leaves them to a run
    by hand), the ledger sync, the closure scrubber, the calendar
    reconciler, the persistence digest, the preferences digest, the
    outbound review, the nightly closure labels, the quiet-hours flush and
    the health check (left out when the owner's own extra lines run it);
  - while drafting is on: the weekly style sync and the monthly style run;
  - assistant and collaborator: the chat checks, the intraday intake and
    deferred sends, which need the chat platform, and the web chat's
    nightly backup where the web chat runs (the owner's chat.json in the
    private directory says so);
  - with mail sorting on (mail_tagger.enabled in ea-config.json): the mail
    tagger (left out when the owner's own extra lines run it);
  - the admissions filter and digest, when ea-config.json enables them
    (a host install adds these two by hand);
  - one line per schedule of each plugin in ~/.ea/plugins: a v1 plugin
    from its own plugin.json when that says enabled; a v2 plugin from the
    owner's lock (plugins.lock.json in the private directory), the way
    scripts/install/setup.sh and plugin_registry.get_plugin read it, so a v2 manifest
    without an accepted, enabled lock entry schedules nothing;
  - the owner plugins' cron jobs, the lines `ea-plugin.py cron-lines`
    prints;
  - the owner's own extra lines (~/.ea-private/crontab.extra), verbatim.

Left out on purpose: the nightly evals (they read git history, which the
image does not hold) and the browser token harvests (host installs only).

  python3 crontab.py [--profile P] [--code-dir D] [--ea-dir E] [--private-dir P]
                     [--log-dir L] [--extra F]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

# The checkout this file is in: the lock readers come from its preprocessor
# directory, the same tree the scheduler runs this script from.
TREE = Path(__file__).resolve().parent.parent.parent

for _sub in ("preprocessor", "scripts/install"):
    if str(TREE / _sub) not in sys.path:
        sys.path.insert(0, str(TREE / _sub))
import ea_config  # noqa: E402
import install_plan  # noqa: E402

PROFILES = ea_config.PROFILES

# Plugin manifests are ea-bot space and their fields become cron lines that
# run as the owner, so a field is used only when it has its shape. These are
# the checks scripts/install/setup.sh applies to the same manifests.
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
SCHEDULE = re.compile(r"@(?:reboot|yearly|annually|monthly|weekly|daily|hourly)"
                      r"|[0-9A-Za-z*/,-]+(?:[ \t]+[0-9A-Za-z*/,-]+){4}")
ARGS = re.compile(r"(?:[A-Za-z0-9_=.,:+/-]+(?:[ \t]+[A-Za-z0-9_=.,:+/-]+)*)?")


def shaped(pattern: re.Pattern, value) -> str | None:
    """`value` with single spaces, or None when it is not a string that
    `pattern` matches in full."""
    if not isinstance(value, str) or not pattern.fullmatch(value.strip()):
        return None
    return " ".join(value.split())


def comment(value) -> str:
    """`value` as one line of printable text, for a comment line."""
    return re.sub(r"[^\x20-\x7e]", "?", str(value))[:200]


def config_text(ea_dir: Path) -> str:
    try:
        return (ea_dir / "config" / "ea-config.json").read_text()
    except OSError:
        return ""


def read_config(ea_dir: Path) -> dict:
    try:
        data = json.loads(config_text(ea_dir) or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def job(j: install_plan.Job, code: Path, log_dir: Path) -> str:
    return f"{j.schedule}  {install_plan.command(j, code)} >> {log_dir}/{j.log} 2>&1"


def _registry():
    """plugin_registry and plugin_install from this checkout, or None when
    the tree lacks them (a trimmed image); the caller says so in a comment."""
    if str(TREE / "preprocessor") not in sys.path:
        sys.path.insert(0, str(TREE / "preprocessor"))
    try:
        import plugin_install
        import plugin_registry
    except Exception:
        return None
    return plugin_registry, plugin_install


def _plugin_log(log_dir: Path, name: str) -> str:
    plugin_log = log_dir / "plugins" / name
    plugin_log.mkdir(parents=True, exist_ok=True)
    return f"{plugin_log}/plugin.log"


def v2_lines(name: str, lock: dict, private: Path, code: Path, log_dir: Path,
             registry) -> list[str]:
    """The lines of one v2 plugin, from the owner's lock. The live manifest
    decides nothing: a plugin without an enabled, accepted entry in the
    lock gets no line."""
    try:
        lp = registry.get_plugin(name, lock=lock, private=private)
    except Exception as e:
        return [f"# WARN: plugin '{name}' (manifest v2): the owner's lock is unreadable: "
                f"{comment(e)}"]
    if lp is None:
        return [f"# plugin '{name}' (manifest v2): no enabled, accepted entry in the "
                "owner's lock; skipping"]
    lines = []
    log = _plugin_log(log_dir, name)
    for sched in lp.manifest["capabilities"]["schedules"]:
        label = comment(sched.get("label", "default"))
        cron = shaped(SCHEDULE, sched.get("cron"))
        args = shaped(ARGS, " ".join(str(a) for a in sched.get("args") or []))
        if not cron or args is None:
            lines.append(f"# WARN: plugin '{name}' ({label}) has a schedule or arguments "
                         "that are not plain; skipping")
            continue
        tail = f" -- {args}" if args else ""
        lines.append(f"# plugin {name} ({label})")
        lines.append(f"{cron}  {code}/run-plugin.sh {name}{tail} >> {log} 2>&1")
    return lines


def plugin_lines(ea_dir: Path, code: Path, log_dir: Path, private: Path) -> list[str]:
    plugins = ea_dir / "plugins"
    if not plugins.is_dir():
        return []
    lines = ["", "# Plugins (~/.ea/plugins/*/plugin.json; v2 from the owner's lock)"]
    registry = lock = None
    for manifest in sorted(plugins.glob("*/plugin.json")):
        try:
            m = json.loads(manifest.read_text())
            if not isinstance(m, dict):
                raise ValueError("not a JSON object")
        except (OSError, ValueError) as e:
            lines.append(f"# WARN: bad manifest {comment(manifest)}: {comment(e)}")
            continue
        name = shaped(NAME, m.get("name") or manifest.parent.name)
        if not name:
            lines.append(f"# WARN: plugin in {comment(manifest.parent.name)} has a name "
                         "that is not a plain word; skipping")
            continue
        if m.get("manifest_version") == 2:
            if registry is None:
                mods = _registry()
                if mods is None:
                    lines.append(f"# WARN: plugin '{name}' (manifest v2): plugin_registry is "
                                 "not in this tree; skipping")
                    continue
                registry = mods[0]
                lock = registry.read_lock(registry.lock_path(private))
            lines += v2_lines(name, lock, private, code, log_dir, registry)
            continue
        if not m.get("enabled"):
            continue
        schedule = shaped(SCHEDULE, m.get("schedule"))
        if not schedule:
            lines.append(f"# WARN: plugin '{name}' has no schedule of cron fields; skipping")
            continue
        log = _plugin_log(log_dir, name)
        lines.append(f"{schedule}  {code}/run-plugin.sh {name} >> {log} 2>&1")
        extras = m.get("extra_schedules")
        for ex in extras if isinstance(extras, list) else []:
            if not isinstance(ex, dict) or not ex.get("cron"):
                continue
            cron = shaped(SCHEDULE, ex.get("cron"))
            args = shaped(ARGS, ex.get("args") or "")
            if not cron or args is None:
                lines.append(f"# WARN: plugin '{name}' ({comment(ex.get('label', 'extra'))}) "
                             "has a schedule or arguments that are not plain; skipping")
                continue
            tail = f" -- {args}" if args else ""
            lines.append(f"{cron}  {code}/run-plugin.sh {name}{tail} >> {log} 2>&1")
    return lines


def owner_lines(ea_dir: Path, code: Path, log_dir: Path, private: Path) -> list[str]:
    """The owner plugins' cron jobs, the lines `scripts/ea-plugin.py
    cron-lines` prints, from the same function."""
    mods = _registry()
    if mods is None:
        return []
    _registry_mod, install = mods
    try:
        ctx = install.Context(private=private, agent_dir=ea_dir / "plugins", ea_dir=ea_dir,
                              local_copy=True, out=lambda _line: None)
        lines = install.cron_lines(ctx, code / "scripts" / "ea-plugin.py", log_dir)
    except Exception as e:
        return ["", f"# WARN: owner plugin cron jobs skipped: {comment(e)}"]
    if not lines:
        return []
    return ["", "# Owner plugins (ea-plugin.py cron-lines)", *lines]


def extra_lines(path: Path) -> list[str]:
    """The owner's own lines, used only from a file the owner alone can
    change (owned by this user, not writable by group or others)."""
    try:
        st = path.lstat()
    except OSError:
        return []
    if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
            or st.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
        return ["", f"# WARN: {comment(path)} skipped: it must be a regular file "
                    "owned by this user and writable by no one else"]
    return ["", f"# Owner extras ({comment(path)})", path.read_text().rstrip("\n")]


def render(profile: str | None, code: Path, ea_dir: Path, log_dir: Path, extra: Path,
           private: Path) -> str:
    """The crontab for `profile`, a mode or an old name (mapped, with the
    drafting switch it implied), else the mode the copied config holds,
    with the config's drafting switch and reports.schedule. The web chat
    runs where the owner's chat.json in `private` (else the config's chat
    block) names it."""
    text = config_text(ea_dir)
    cfg = read_config(ea_dir)
    if profile:
        mode, implied = ea_config.profile_name(profile)
    else:
        mode, implied, _ = ea_config.resolve_profile(cfg)
    drafting = ea_config.drafting_on(cfg, implied)
    schedule = ea_config.get_report_schedule(ea_dir / "config" / "ea-config.json")
    block, _where = install_plan.chat_source(private, text)
    admissions = cfg.get("admissions_filter")
    own = extra_lines(extra)
    jobs = install_plan.wanted_jobs(
        reports=schedule, chat=ea_config.PROFILE_FEATURES[mode]["chat"], drafting=drafting,
        webchat=install_plan.webchat_runs(block),
        sorting=install_plan.sorting_on(cfg),
        admissions=isinstance(admissions, dict) and bool(admissions.get("enabled")),
        own_lines="\n".join(own))
    lines = [f"# EA cron jobs for the {mode} mode. Written by deploy/docker/crontab.py",
             "# at scheduler start; edit ~/.ea-private/crontab.extra to add lines."]
    if not install_plan.REPORT_DAYS[schedule]:
        lines.append(f"# Reports on demand (reports.schedule none): {code}/run-agent.sh "
                     "morning-briefing --now")
    lines += [job(j, code, log_dir) for j in jobs]
    lines += plugin_lines(ea_dir, code, log_dir, private)
    lines += owner_lines(ea_dir, code, log_dir, private)
    lines += own
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    home = Path.home()
    private_default = Path(os.environ.get("EA_PRIVATE_DIR") or home / ".ea-private")
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--profile", choices=[*PROFILES, *ea_config.LEGACY_PROFILES])
    ap.add_argument("--code-dir", type=Path, default=Path("/opt/ea-system"))
    ap.add_argument("--ea-dir", type=Path, default=Path(os.environ.get("EA_DIR") or home / ".ea"))
    ap.add_argument("--private-dir", type=Path, default=private_default,
                    help="the owner-private directory: the plugin lock, the logs, the extras")
    ap.add_argument("--log-dir", type=Path, default=None)
    ap.add_argument("--extra", type=Path, default=None)
    a = ap.parse_args(argv)
    stored = read_config(a.ea_dir).get("profile")
    if not a.profile and stored and stored not in (*PROFILES, *ea_config.LEGACY_PROFILES):
        print(f"crontab.py: unknown profile {stored!r} in ea-config.json", file=sys.stderr)
        return 2
    log_dir = a.log_dir or a.private_dir / "logs"
    extra = a.extra or a.private_dir / "crontab.extra"
    sys.stdout.write(render(a.profile, a.code_dir, a.ea_dir, log_dir, extra, a.private_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
