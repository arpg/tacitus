#!/usr/bin/env python3
"""What an install gets for its mode and its chat platform: the scheduled
jobs both installers write, and the Python requirement files it installs.

Requirement files: requirements.txt always, and requirements-slack.txt
(Slack's two packages, which the web chat never imports) only for a chat
mode whose chat runs on Slack. install.sh and setup.sh install the files
`requirement_files` names; setup's chat question installs the Slack file
when Slack is the answer (`ensure`); the doctor names a Slack package a
Slack install lacks. The chat platform is read where the bot reads it:
the owner's chat.json once the seed step wrote it, else the chat block of
ea-config.json, else (no ea-config.json yet) the template's, the web chat.
No step removes a package, so an install that had the Slack packages
keeps them. The updater (scripts/update.py) never runs this pip: before
it stages a release it checks the release's lists against its own
interpreter (`requirement_lines`, `unmet`: a package absent or below its
`>=` floor; a line marked `# optional` never counts). What it lacks
installs only from the release's signed pinned list, into that release's
own folder (scripts/pinned_packages.py); else the release is held with
the one command to run (`install_words`), the line setup.sh runs.

scripts/install/setup.sh prints its fenced crontab block from `setup_block`,
and deploy/docker/crontab.py writes the same jobs from `wanted_jobs` in its
own line format, so a mode gets the same lines on a host and in the
container. docs/SETUP.md "Cron schedule" lists them by mode, and
tests/test_setup_crontab_schedule.py holds setup.sh, the Docker schedule
and the docs to this table.

Which jobs a mode gets:

  - every mode: the report agents (on reports.schedule), the ledger sync,
    the closure scrubber, the calendar reconciler (its [auto] mirrors feed
    the solver that proposes meeting times in any mode, and it moves the
    ledger rows tied to a meeting), the persistence and preferences
    digests, the outbound review, the nightly closure labels, the
    quiet-hours flush (the digests and the review post in any mode, and a
    post held in the quiet hours goes out only with the flush) and the
    health check, which is left out where a line of the owner's own
    already runs it;
  - with drafting on: the weekly style sync and the monthly style run (the
    monthly run also purges the draft copies it reads, and a reviewer's
    drafts are copied too);
  - the chat modes: the scheduling and priority checks, the intraday
    intake (it stages invites and fills the bot's scheduling queue) and
    the deferred sends (the Schedule button);
  - the chat modes where the web chat runs (frontend or shadow web): its
    nightly backup;
  - with mail sorting on (mail_tagger.enabled, setup's question): the mail
    tagger, which is left out where a line of the owner's own already
    runs it;
  - the admissions filter and digest: the Docker schedule writes them
    while the switch is on; setup.sh leaves them to a hand (docs/SETUP.md),
    since an install that has them keeps them outside its fenced block.

    python3 scripts/install/install_plan.py cron --profile P --code DIR --log-dir DIR
        [--reports weekdays|daily|none] [--chat 0|1] [--drafting 0|1] [--webchat 0|1]
        [--sorting 0|1] [--crontab -]
    python3 scripts/install/install_plan.py webchat --private-dir DIR < ea-config.json
    python3 scripts/install/install_plan.py sorting < ea-config.json
    python3 scripts/install/install_plan.py requirements --private-dir DIR
        [--profile P] [--config FILE|-]
    python3 scripts/install/install_plan.py missing FILE...

`cron` prints setup.sh's block, without the plugins and the fence
(`--crontab -` reads the crontab there is now on stdin, so a job that a
line outside the fence runs is not written twice);
`webchat` prints 1 when the web chat runs, else 0; `sorting` prints 1 when
mail sorting is on, else 0; `requirements` prints the requirement files to
install, one path a line (`--config -` reads
ea-config.json on stdin); `missing` prints each package the files name
that is not installed, and exits 1 when one is. Standard library only
(ea_config from preprocessor/ for the mode), so install.sh can run it
before the packages are there.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
import re
import stat
import subprocess
import sys
import sysconfig
from pathlib import Path
from typing import NamedTuple

REPO = Path(__file__).resolve().parents[2]
BASE_FILE = "requirements.txt"
SLACK_FILE = "requirements-slack.txt"

# What a job needs to be written.
EVERY = "every mode"
CHAT = "the chat modes"
DRAFTING = "drafting on"
WEBCHAT = "the web chat"
SORTING = "the mail sorting switch"
ADMISSIONS = "the admissions switch"
NEEDS = (EVERY, CHAT, DRAFTING, WEBCHAT, SORTING, ADMISSIONS)

# setup.sh's block headings, in its order.
CHECKS = "checks"
AGENTS = "agents"
MAINTENANCE = "maintenance"

REPORT_SCHEDULES = ("weekdays", "daily", "none")
# The days field of the report agents by reports.schedule; none writes them
# not at all.
REPORT_DAYS = {"weekdays": "1-5", "daily": "*", "none": ""}


class Job(NamedTuple):
    """One scheduled job. `schedule` holds {days} for a report agent;
    `command` holds {code} for the code directory; `log` is the file's
    name in the owner-private log directory; `note` is the comment setup.sh
    writes above the line."""
    schedule: str
    command: str
    log: str
    needs: str
    section: str
    note: str = ""


# Each line starts off minute 0 and 30 where its exact minute does not
# matter: many jobs that start together on the hour draw Microsoft's
# throttling of mail reads (tests/test_cron_minutes.py). The deferred-send
# check keeps */5, since a send goes out at the minute the owner chose.
REPORTS = (
    Job("8 * * * {days}", "{code}/run-agent.sh morning-briefing", "morning.log", EVERY, AGENTS,
        "Morning briefing: hourly ({reports}); run-agent.sh runs it once, at 4 AM local\n"
        "(quiet_hours.py local-due), on the briefing model (EA_MODEL, else opus)."),
    Job("6 15 * * {days}", "{code}/run-agent.sh afternoon-catchup", "afternoon.log", EVERY, AGENTS,
        "Afternoon catch-up: 3 PM ({reports}), on the same model"),
    Job("9 20 * * 0", "{code}/run-agent.sh weekly-audit --model opus", "weekly.log", EVERY, AGENTS,
        "Weekly deep audit: Sunday 8 PM (Opus)"),
)

JOBS = (
    Job("2 8-20 * * 1-5", "{code}/run-agent.sh scheduling-check", "scheduling-check.log",
        CHAT, CHECKS, "Scheduling check: hourly during business hours (posts to chat)"),
    Job("11,41 8-18 * * 1-5", "{code}/run-agent.sh priority-check", "priority-check.log",
        CHAT, CHECKS, "Priority check: every 30 min during business hours (posts to chat)"),
    Job("3-59/10 7-19 * * 1-5", "{code}/run-agent.sh intake-check", "intake-check.log",
        CHAT, CHECKS,
        "Intraday ledger capture of needs-response mail (silent; the items\n"
        "surface on the desk and in the rooms, not as posts). It also stages the\n"
        "invites and fills the scheduling queue the chat bot works through."),
    Job("4-59/15 * * * *", "python3 {code}/preprocessor/ledger_sync.py check", "ledger-sync.log",
        EVERY, MAINTENANCE,
        "Ledger sync: closes rows on sent mail and archive actions between briefings"),
    Job("20 7-14,16-21 * * *", "python3 {code}/preprocessor/closure_scrubber.py check --json",
        "closure-scrubber-cron.log", EVERY, MAINTENANCE,
        "Closure evidence between briefings (the briefing hours run it already)"),
    Job("7,37 * * * *", "python3 {code}/preprocessor/calendar_reconciler.py --apply",
        "calendar-reconciler.log", EVERY, MAINTENANCE,
        "Calendar protection reconciler: standing attendee-less commitments become\n"
        "p0 [auto] holds on the EA-Managed calendar, which the solver reads when it\n"
        "proposes times, and a ledger row tied to a meeting moves with it\n"
        "(docs/SETUP.md, 'The EA-Managed calendar')"),
    Job("40 6 * * *", "python3 {code}/scripts/persistence-digest.py", "persistence-digest.log",
        EVERY, MAINTENANCE,
        "Persistence digest: each change to the ea-bot files that steer later\n"
        "sessions (settings, memory, config, plugins, shell and Python start-up\n"
        "files) goes to the health channel; ea-doctor.py fails after 36 hours without a run.\n"
        "The same tick rotates the logs in {log_dir} (preprocessor/log_rotate.py)"),
    Job("32 6 * * *", "python3 {code}/scripts/preferences-digest.py", "preferences-digest.log",
        EVERY, MAINTENANCE, "Standing-rule digest: each new or changed rule in preferences.json"),
    Job("45 6 * * *", "python3 {code}/scripts/outbound-review.py", "outbound-review.log",
        EVERY, MAINTENANCE,
        "Outbound review: web requests and model web-tool calls that could carry mail out"),
    Job("45 1 * * *", "python3 {code}/preprocessor/closure_labels.py collect --report",
        "closure-labels.log", EVERY, MAINTENANCE,
        "Closure labels: nightly, after the 01:30 ledger reconcile, every Done marker\n"
        "into the owner-private label store, its evaluation and the closure hill\n"
        "climb's step, which picks the closure signals to trust (docs/ea/closure-signals.md)"),
    Job("1-59/15 * * * *", "python3 {code}/preprocessor/quiet_hours.py flush", "quiet-hours.log",
        EVERY, MAINTENANCE,
        "Quiet hours: deliver posts held during the local night once the window ends\n"
        "(the digests and the outbound review above post in every mode)"),
    Job("9-59/10 * * * *", "python3 {code}/preprocessor/sentinel.py check", "sentinel.log",
        EVERY, MAINTENANCE,
        "Health check: every 10 min, looks for a stopped bot, a job that did not run\n"
        "and an ended sign-in, and says so (docs/RUNBOOK.md)"),
    Job("*/5 * * * *", "python3 {code}/preprocessor/scheduled_sends.py check", "scheduled-sends.log",
        CHAT, MAINTENANCE,
        "Deferred sends (the Schedule button). Needs the signing key from docs/SETUP.md\n"
        "'Cron schedule'; without it the pass refuses and sends nothing."),
    Job("33 3 * * *", "{code}/scripts/webchat-backup.sh", "webchat-backup.log", WEBCHAT, MAINTENANCE,
        "The web chat's own data (the store, its uploads, the relay key, the pairing\n"
        "token, the closure labels): a snapshot each night in ~/.ea-private/backups/webchat,\n"
        "seven days kept (docs/SETUP.md, 'Web chat', Backups)"),
    Job("1-59/2 * * * *", "python3 {code}/preprocessor/mail_tagger.py tick", "mail-tagger.log",
        SORTING, MAINTENANCE,
        "Mail sorting: every 2 minutes, puts Outlook categories or Gmail labels on new\n"
        "mail (mail_tagger.enabled in ea-config.json; docs/ea/outlook-categories.md)"),
    Job("20 4 * * 1", "python3 {code}/preprocessor/style_profiles.py sync --days 21",
        "style-profiles.log", DRAFTING, MAINTENANCE,
        "Weekly: refresh the per-contact writing-style profiles from sent mail"),
    Job("40 4 1 * *", "python3 {code}/preprocessor/style_analysis.py run --dispatch",
        "style-analysis.log", DRAFTING, MAINTENANCE,
        "Monthly: re-measure the writing-style corpus from sent mail, and purge the\n"
        "draft copies it pairs with what was sent (docs/SETUP.md, 'Cron schedule')"),
    Job("1-59/5 * * * *", "python3 {code}/preprocessor/admissions_filter.py sweep",
        "admissions-filter.log", ADMISSIONS, MAINTENANCE),
    Job("12 8 * * 1", "{code}/run-agent.sh admissions-digest", "admissions-digest.log",
        ADMISSIONS, MAINTENANCE),
)


def wanted(needs: str, *, chat: bool, drafting: bool, webchat: bool,
           sorting: bool = False, admissions: bool = False) -> bool:
    """Whether a job that needs `needs` is written for an install with
    these features."""
    if needs not in NEEDS:
        raise ValueError(f"unknown need {needs!r}")
    return {EVERY: True, CHAT: chat, DRAFTING: drafting, WEBCHAT: chat and webchat,
            SORTING: sorting, ADMISSIONS: admissions}[needs]


def report_jobs(reports: str) -> list[Job]:
    """The report agents for reports.schedule, their days filled in; none
    for `none`."""
    days = REPORT_DAYS[reports]
    if not days:
        return []
    return [j._replace(schedule=j.schedule.format(days=days)) for j in REPORTS]


# setup.sh's fence lines, as it writes them.
CRON_BEGIN = "# >>> EA System setup.sh (begin: setup.sh replaces everything to the end line)"
CRON_END = "# <<< EA System setup.sh (end)"

def _runs(module: str, verb: str) -> re.Pattern:
    """A schedule line that runs preprocessor/`module`.py with `verb`,
    wherever its code is: not a comment, not a line that runs it only when
    the computer starts, and not another program or another verb with a
    name like it."""
    return re.compile(
        rf"""^(?![ \t]*(?:\#|@reboot\b))(?:(?![ \t]\#).)*?
            (?:[ \t/"']{module}\.py["']?|[ \t]-m[ \t]+(?:preprocessor\.)?{module})
            [ \t]+{verb}(?![\w.-])""", re.M | re.X)


HEALTH_CHECK = _runs("sentinel", "check")
MAIL_SORTING = _runs("mail_tagger", "tick")
# The table's jobs that a line of the owner's own can already run.
OWN_LINE = (HEALTH_CHECK, MAIL_SORTING)


def outside_block(crontab: str) -> str:
    """The lines of `crontab` that setup.sh keeps: all but its own fenced
    block, and every line when the fence is not whole."""
    lines = crontab.splitlines()
    if CRON_BEGIN not in lines or CRON_END not in lines:
        return crontab
    out, skip = [], False
    for ln in lines:
        if ln == CRON_BEGIN:
            skip = True
        elif skip and ln == CRON_END:
            skip = False
        elif not skip:
            out.append(ln)
    return "\n".join(out)


def wanted_jobs(*, reports: str, chat: bool, drafting: bool, webchat: bool,
                sorting: bool = False, admissions: bool = False, own_lines: str = "") -> list[Job]:
    """Every job an install with these features gets, reports first, in
    the table's order. `own_lines` are the owner's own cron lines,
    outside the installer's: when one runs the health check or the mail
    sorting, the table's is left out."""
    own = [runs for runs in OWN_LINE if runs.search(own_lines)]
    return report_jobs(reports) + [
        j for j in JOBS if wanted(j.needs, chat=chat, drafting=drafting, webchat=webchat,
                                  sorting=sorting, admissions=admissions)
        and not any(runs.search(j.command) for runs in own)]


def command(job: Job, code) -> str:
    return job.command.format(code=str(code).rstrip("/") or "/")


def _comment(text: str) -> list[str]:
    return [f"# {ln}" if ln else "#" for ln in text.splitlines()]


def _line(job: Job, code, log_dir) -> str:
    """setup.sh's form of a line: the schedule padded to one column."""
    return f"{job.schedule:<18} {command(job, code)} >> {log_dir}/{job.log} 2>&1"


RULE = "# " + "=" * 54


def setup_block(*, profile: str, code, log_dir, reports: str, chat: bool, drafting: bool,
                webchat: bool, sorting: bool = False, own_lines: str = "") -> str:
    """The lines setup.sh installs between its fence lines, before the
    plugins: a heading per part, a comment above each line. Admissions
    lines are never among them."""
    fill = {"reports": reports, "log_dir": str(log_dir)}

    def block(jobs) -> list[str]:
        out = []
        for j in jobs:
            out += _comment(j.note.format(**fill)) + [_line(j, code, log_dir), ""]
        return out

    mine = wanted_jobs(reports=reports, chat=chat, drafting=drafting, webchat=webchat,
                       sorting=sorting, own_lines=own_lines)
    out = ["", RULE, f"# EA System -- Preprocessor (zero Claude tokens), profile: {profile}", RULE]
    out += block(j for j in mine if j.section == CHECKS)
    out += ["# The preprocessor runs inside each run-agent.sh job below, so it has no",
            "# line of its own.", "", RULE,
            "# EA System -- Claude Code agents (Max subscription quota)", RULE]
    if REPORT_DAYS[reports]:
        out += block(j for j in mine if j.section == AGENTS)
    else:
        out += ["# Reports on demand (reports.schedule none): no briefing runs from cron.",
                f"# A briefing now: {str(code).rstrip('/')}/run-agent.sh morning-briefing --now", ""]
    out += [RULE, "# EA System -- Background maintenance", RULE]
    out += block(j for j in mine if j.section == MAINTENANCE)
    return "\n".join(out)


# ── the chat block, as an owner process takes it ──────────────────────

CHAT_FILE = "chat.json"


def _owner_chat(private_dir) -> dict | None:
    """The owner-private chat.json when it is a regular file this user
    owns that no one else can write and it holds a JSON object; else None."""
    path = Path(private_dir) / CHAT_FILE
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022:
            return None
        with open(path, encoding="utf-8") as f:
            block = json.load(f)
    except (OSError, ValueError):
        return None
    return block if isinstance(block, dict) else None


def chat_source(private_dir, resident_text: str | None) -> tuple[dict | None, str]:
    """(the chat block, where it came from) where the bot and the backup
    script read it: the owner-private chat.json once the owner seed step
    has written it ("owner"), else the chat block of the resident's
    ea-config.json, whose text is `resident_text` ("config"; None when
    the file has no chat block). After the seed the copy in ea-config.json
    need not name the web chat at all, so the owner's file decides while
    it is there. (None, "none") when neither file is there to read."""
    own = _owner_chat(private_dir)
    if own is not None:
        return own, "owner"
    try:
        doc = json.loads(resident_text) if resident_text and resident_text.strip() else None
    except ValueError:
        doc = None
    if not isinstance(doc, dict):
        return None, "none"
    block = doc.get("chat")
    return (block if isinstance(block, dict) else None), "config"


def webchat_runs(block) -> bool:
    """The web chat runs: the chat block names it as the frontend or as the
    shadow beside it."""
    return isinstance(block, dict) and "web" in (block.get("frontend"), block.get("shadow"))


def sorting_on(cfg) -> bool:
    """Mail sorting is on in this ea-config.json (a dict): only a literal
    true turns it on, as the tagger itself reads it
    (ea_config.mail_tagger_enabled)."""
    block = cfg.get("mail_tagger") if isinstance(cfg, dict) else None
    return isinstance(block, dict) and block.get("enabled") is True


# ── the Python packages ──────────────────────────────────────────────

def _template_chat(repo) -> dict | None:
    """The chat block of the config template setup.sh copies."""
    try:
        doc = json.loads((Path(repo) / "config" / "ea-config.json").read_text())
    except (OSError, ValueError):
        return None
    block = doc.get("chat") if isinstance(doc, dict) else None
    return block if isinstance(block, dict) else None


def chat_frontend(block, where: str, repo=REPO) -> str:
    """The chat platform an install runs, from chat_source's answer: the
    block's frontend; Slack for an ea-config.json with no chat block (the
    code's default, which an older Slack install relies on); with no
    ea-config.json yet, the template's (the web chat, a new install's)."""
    if where == "none":
        block = _template_chat(repo)
        if not isinstance(block, dict):
            return "web"
    if not isinstance(block, dict):
        return "slack"
    return str(block.get("frontend") or "slack")


def mode_has_chat(profile: str | None, resident_text: str | None, repo=REPO) -> bool:
    """Whether the mode runs a chat: `profile` (a mode or an old name) when
    given, else the one ea-config.json records (ea_config.resolve_profile:
    none recorded is the default mode, which has a chat)."""
    pre = str(Path(repo) / "preprocessor")
    if pre not in sys.path:
        sys.path.insert(0, pre)
    try:
        import ea_config
    except Exception:
        return True
    if profile:
        mode, _implied = ea_config.profile_name(profile)
    else:
        try:
            stored = json.loads(resident_text) if resident_text and resident_text.strip() else {}
        except ValueError:
            stored = {}
        mode, _implied, _legacy = ea_config.resolve_profile(stored if isinstance(stored, dict) else {})
    return bool(ea_config.PROFILE_FEATURES[mode]["chat"])


def uses_slack(private_dir, resident_text: str | None, profile: str | None = None,
               repo=REPO) -> bool:
    """A chat mode whose chat runs on Slack: the install that needs Slack's
    packages."""
    block, where = chat_source(private_dir, resident_text)
    return chat_frontend(block, where, repo) == "slack" and mode_has_chat(profile, resident_text, repo)


def requirement_files(private_dir, resident_text: str | None, profile: str | None = None,
                      repo=REPO) -> list[Path]:
    """requirements.txt, and requirements-slack.txt for an install that
    uses Slack (when the checkout has the file)."""
    files = [Path(repo) / BASE_FILE]
    slack = Path(repo) / SLACK_FILE
    if slack.is_file() and uses_slack(private_dir, resident_text, profile, repo):
        files.append(slack)
    return files


_NAME = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def package_names(path) -> list[str]:
    """The package each line of a requirement file names."""
    names = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        m = _NAME.match(line.split("#", 1)[0])
        if m:
            names.append(m.group(1))
    return names


def missing(files) -> list[str]:
    """The packages `files` name that this interpreter does not have
    (installed at any version, as install.sh's probe asks)."""
    out = []
    for f in files:
        for name in package_names(f):
            try:
                importlib.metadata.version(name)
            except importlib.metadata.PackageNotFoundError:
                out.append(name)
    return out


def externally_managed() -> bool:
    """This interpreter refuses a plain pip install (PEP 668)."""
    return os.path.exists(os.path.join(sysconfig.get_path("stdlib"), "EXTERNALLY-MANAGED"))


def pip_command(files) -> list[str]:
    """The pip install of `files` into this interpreter, with the flag an
    externally managed one needs (setup.sh passes the same)."""
    cmd = [sys.executable, "-m", "pip", "install"]
    if externally_managed():
        cmd.append("--break-system-packages")
    for f in files:
        cmd += ["-r", str(f)]
    return cmd


def pip_run(cmd: list[str]) -> int:
    """Run pip; its own output is what the person sees."""
    return subprocess.call(cmd, stdin=subprocess.DEVNULL)


# A requirement line: the name, extras, and a `>=` floor when it has one.
_REQ = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(?:>=\s*([0-9][^,;\s]*))?")
# A line that ends in this comment names a package the code runs without
# (pypdf: pdf_utils falls back to pdftotext); the updater never holds a
# release for it.
OPTIONAL = re.compile(r"#\s*optional\b", re.I)


def requirement_lines(text: str) -> list[tuple[str, str, bool]]:
    """(name, floor, optional) for each requirement in a requirement file's
    text: `floor` is the version after `>=` ('' when there is none)."""
    out = []
    for line in text.splitlines():
        body, hash_, comment = line.partition("#")
        m = _REQ.match(body)
        if m:
            out.append((m.group(1), m.group(2) or "", bool(hash_ and OPTIONAL.match("#" + comment))))
    return out


def _vkey(version: str) -> tuple[int, ...]:
    """The leading numbers of a version ('2.34.2' -> (2, 34, 2); '9.15rc1'
    -> (9, 15)), for a `>=` floor only."""
    parts = []
    for piece in version.split("."):
        m = re.match(r"\d+", piece)
        if not m:
            break
        parts.append(int(m.group()))
        if m.end() != len(piece):
            break
    return tuple(parts)


def below(have: str, floor: str) -> bool:
    """`have` is a lower version than `floor`."""
    a, b = _vkey(have), _vkey(floor)
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) < b + (0,) * (n - len(b))


def unmet(requirements, version=None) -> list[tuple[str, str, str]]:
    """(name, floor, the installed version or '') for each requirement of
    `requirements` (requirement_lines' rows) that this interpreter does not
    meet: absent, or below its floor. Optional lines never count."""
    version = version or importlib.metadata.version
    out = []
    for name, floor, optional in requirements:
        if optional:
            continue
        try:
            have = version(name)
        except importlib.metadata.PackageNotFoundError:
            out.append((name, floor, ""))
            continue
        if floor and below(have, floor):
            out.append((name, floor, have))
    return out


def install_words(specs: list[str]) -> list[str]:
    """The pip install of `specs` ('name>=floor') into this interpreter,
    with the flags setup.sh passes: the one command a held update names."""
    cmd = [sys.executable, "-m", "pip", "install"]
    if externally_managed():
        cmd.append("--break-system-packages")
    return cmd + ["--no-warn-script-location", *specs]


def owner_uses_slack(private_dir) -> bool:
    """The owner-private chat.json names Slack: an owner-side fact only, for
    the updater, which takes nothing from the resident's ea-config.json."""
    own = _owner_chat(private_dir)
    return own is not None and chat_frontend(own, "owner") == "slack"


def ensure(files, out=print) -> bool:
    """Install `files` unless this interpreter has every package they name.
    True when none is missing afterwards; on a failure, the command to run
    by hand."""
    gone = missing(files)
    if not gone:
        return True
    cmd = pip_command(files)
    out(f"  Installing {', '.join(gone)} ({', '.join(Path(f).name for f in files)}) "
        f"into {sys.executable}.")
    ok = pip_run(cmd) == 0
    importlib.invalidate_caches()
    if ok and not missing(files):
        return True
    out("  pip could not install them (its message is above). Run it yourself:")
    out("    " + " ".join(cmd))
    out("  The doctor's `slack: packages` row fails until then.")
    return False


def ensure_slack(out=print, repo=REPO) -> bool:
    """Setup's chat question answered Slack: Slack's packages now, so the
    bot the root step starts can import them."""
    slack = Path(repo) / SLACK_FILE
    if not slack.is_file():
        return True
    return ensure([slack], out=out)


def _flag(value: str) -> bool:
    if value not in ("0", "1"):
        raise argparse.ArgumentTypeError("0 or 1")
    return value == "1"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("cron", help="setup.sh's crontab block, without the plugins and the fence")
    c.add_argument("--profile", required=True)
    c.add_argument("--code", required=True)
    c.add_argument("--log-dir", required=True)
    c.add_argument("--reports", choices=REPORT_SCHEDULES, default="weekdays")
    c.add_argument("--chat", type=_flag, default=False)
    c.add_argument("--drafting", type=_flag, default=True)
    c.add_argument("--webchat", type=_flag, default=False)
    c.add_argument("--sorting", type=_flag, default=False)
    c.add_argument("--crontab", choices=["-"], help="read the crontab there is now on stdin")
    w = sub.add_parser("webchat", help="1 when the web chat runs (ea-config.json on stdin)")
    w.add_argument("--private-dir", required=True)
    sub.add_parser("sorting", help="1 when mail sorting is on (ea-config.json on stdin)")
    r = sub.add_parser("requirements", help="the requirement files to install, one a line")
    r.add_argument("--private-dir", required=True)
    r.add_argument("--profile", default=None)
    r.add_argument("--config", default=None,
                   help="ea-config.json to read (- for stdin); missing or unreadable is none yet")
    m = sub.add_parser("missing", help="the packages the files name that are not installed")
    m.add_argument("files", nargs="+")
    a = ap.parse_args(argv)
    if a.cmd == "cron":
        print(setup_block(profile=a.profile, code=a.code, log_dir=a.log_dir, reports=a.reports,
                          chat=a.chat, drafting=a.drafting, webchat=a.webchat,
                          sorting=a.sorting,
                          own_lines=outside_block(sys.stdin.read()) if a.crontab else ""))
        return 0
    if a.cmd == "sorting":
        try:
            cfg = json.loads(sys.stdin.read())
        except (ValueError, RecursionError):
            cfg = None
        print(1 if sorting_on(cfg) else 0)
        return 0
    if a.cmd == "requirements":
        text = None
        if a.config == "-":
            text = sys.stdin.read()
        elif a.config:
            try:
                text = Path(a.config).read_text()
            except OSError:
                text = None
        for f in requirement_files(a.private_dir, text, a.profile):
            print(f)
        return 0
    if a.cmd == "missing":
        gone = missing(a.files)
        for name in gone:
            print(name)
        return 1 if gone else 0
    block, _where = chat_source(a.private_dir, sys.stdin.read())
    print(1 if webchat_runs(block) else 0)
    return 0


if __name__ == "__main__":
    sys.exit(main())
