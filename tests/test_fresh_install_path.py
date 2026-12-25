"""The fresh-install path for a user who follows the README quick start
in the reviewer mode: no chat server, no remote model.

Each test runs the real shell out of scripts/install/setup.sh or run-agent.sh in a scratch
directory with stubs on PATH, or reads the scripts and docs the install
skill points at. Nothing here touches ~/.ea, sudo or a service.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SETUP = (REPO / "scripts/install/setup.sh").read_text()
RUN_AGENT = (REPO / "run-agent.sh").read_text()


def _segment(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i:text.index(end, i)]


# ── scripts/install/setup.sh: the config copy and the profile record ─────────────────

def _run_config_block(ea_dir: Path, profile: str) -> subprocess.CompletedProcess:
    block = _segment(SETUP, 'OWNER_IO="$SCRIPT_DIR/scripts/owner-io.sh"', "# Make scripts executable")
    script = ("set -euo pipefail\n"
              f"SCRIPT_DIR={shlex.quote(str(REPO))}\nEA_DIR={shlex.quote(str(ea_dir))}\n"
              f"PROFILE={profile}\nPROFILE_ACTION=record\nPROFILE_DRAFTING=\nREPORTS=\n"
              "HAS_CHAT=0\n" + block)
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120,
                          env={**os.environ, "EA_DIR": str(ea_dir)})


def test_setup_copies_every_regular_template_and_skips_the_examples_dir(tmp_path):
    ea_dir = tmp_path / ".ea"
    (ea_dir / "config").mkdir(parents=True)
    r = _run_config_block(ea_dir, "reviewer")
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    templates = sorted(p.name for p in (REPO / "config").iterdir() if p.is_file())
    assert templates, "config/ holds the templates"
    assert (REPO / "config" / "examples").is_dir(), "the case this guards: a directory in config/"
    for name in templates:
        if name != "ea-config.json":
            assert (ea_dir / "config" / name).read_bytes() == (REPO / "config" / name).read_bytes(), name
    assert not (ea_dir / "config" / "examples").exists()
    # ea-config.json is the template plus the recorded profile
    cfg = json.loads((ea_dir / "config" / "ea-config.json").read_text())
    template = json.loads((REPO / "config" / "ea-config.json").read_text())
    assert cfg == {**template, "profile": "reviewer", "profile_version": 2}
    assert "Profile recorded: reviewer" in r.stdout
    # a second run rewrites nothing and says so
    before = {p.name: p.stat().st_mtime_ns for p in (ea_dir / "config").iterdir()}
    r2 = _run_config_block(ea_dir, "reviewer")
    assert r2.returncode == 0, r2.stderr[-800:]
    assert "Profile already recorded: reviewer" in r2.stdout
    assert {p.name: p.stat().st_mtime_ns for p in (ea_dir / "config").iterdir()} == before
    # a profile change rewrites only ea-config.json, keeping its other keys
    (ea_dir / "config" / "ea-config.json").write_text(json.dumps({"profile": "reviewer", "log_level": "DEBUG"}))
    r3 = _run_config_block(ea_dir, "assistant")
    assert r3.returncode == 0, r3.stderr[-800:]
    assert json.loads((ea_dir / "config" / "ea-config.json").read_text()) == {
        "profile": "assistant", "log_level": "DEBUG", "profile_version": 2}


@pytest.mark.parametrize("asked, mode", [("", "reviewer"), ("assistant", "assistant")])
def test_setup_keeps_a_damaged_ea_config_and_stays_paused(tmp_path, asked, mode):
    """setup.sh reads the mode after a damaged file is replaced by its
    closed switches, so a run that names no mode takes the narrowest."""
    ea_dir = tmp_path / ".ea"
    (ea_dir / "config").mkdir(parents=True)
    path = ea_dir / "config" / "ea-config.json"
    path.write_text('{"ea_enabled": false, "profile": "reviewer"')
    # the package install between the two parts is not run
    block = _segment(SETUP, "# A damaged ea-config.json is kept", "# 1. Python deps") \
        + _segment(SETUP, "# 2. Directory structure", "# Make scripts executable")
    assert "-m pip" not in block
    script = ("set -euo pipefail\n"
              f"SCRIPT_DIR={shlex.quote(str(REPO))}\nEA_DIR={shlex.quote(str(ea_dir))}\n"
              f"PROFILE={asked}\nREPORTS=\nNONINTERACTIVE=1\nNONINTERACTIVE_WHY=test\nACKNOWLEDGED=1\n" + block)
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=120,
                       env={**os.environ, "EA_DIR": str(ea_dir), "EA_PRIVATE_DIR": str(tmp_path / "private")})
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    [kept] = path.parent.glob("ea-config.json.damaged-*")
    assert kept.read_text() == '{"ea_enabled": false, "profile": "reviewer"'
    now = json.loads(path.read_text())
    assert now["profile"] == mode and now["ea_enabled"] is False and now["drafting"] is False
    assert "ea-config.json was damaged" in r.stdout
    # A mode the run records is the one it names: no line gives another.
    assert ("The mode in it is reviewer" in r.stdout) is (not asked)
    assert ("Profile recorded: assistant" in r.stdout) is bool(asked)


def test_setup_names_the_fix_when_the_config_dir_is_not_writable(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root writes anywhere")
    ea_dir = tmp_path / ".ea"
    (ea_dir / "config").mkdir(parents=True)
    os.chmod(ea_dir / "config", 0o500)
    try:
        r = _run_config_block(ea_dir, "reviewer")
    finally:
        os.chmod(ea_dir / "config", 0o700)
    assert r.returncode != 0
    assert "Traceback" not in r.stderr
    assert "scripts/install/setup.sh: cannot write" in r.stderr and "scripts/install/setup-ea-user.sh" in r.stderr
    assert "./scripts/install/setup.sh --profile reviewer" in r.stderr


def test_setup_no_longer_links_the_code_into_ea_dir():
    for stale in ('"$EA_DIR/preprocessor"', '"$EA_DIR/skills"', '"$EA_DIR/CLAUDE.md"'):
        assert stale not in SETUP, stale
    assert 'for link in "$EA_BOT_EA_DIR/preprocessor"' not in (REPO / "scripts/install/setup-ea-user.sh").read_text()


# ── run-agent.sh: the install overlay and the no-chat block ──────────

def _skill_content(tmp_path: Path, has_chat: str, facts: str | None) -> str:
    code = tmp_path / "code"
    (code / "scripts").mkdir(parents=True)
    (code / "preprocessor").mkdir()
    # owner-io.sh read, as a stub: the owner path case is a plain cat
    (code / "scripts" / "owner-io.sh").write_text('#!/bin/sh\n[ "$1" = read ] && exec cat -- "$2"\nexit 2\n')
    (code / "scripts" / "owner-io.sh").chmod(0o755)
    (code / "preprocessor" / "preferences.py").write_text(
        'print("## User rules\\n\\n- Never show me newsletters.")\n')
    ea_dir = tmp_path / "ea"
    (ea_dir / "config").mkdir(parents=True)
    if facts is not None:
        (ea_dir / "config" / "CLAUDE.install.md").write_text(facts)
    skill = tmp_path / "skill.md"
    skill.write_text("# Skill: Demo\n\nDo the demo thing.\n")
    block = _segment(RUN_AGENT, 'SKILL_CONTENT=$(cat "$SKILL_FILE")', 'PROMPT="You are running as the EA agent')
    script = ("set -euo pipefail\n"
              f"PYTHON3={shlex.quote(sys.executable)}\nSCRIPT_DIR={shlex.quote(str(code))}\n"
              f"EA_DIR={shlex.quote(str(ea_dir))}\nSKILL_FILE={shlex.quote(str(skill))}\n"
              f"LOG_FILE={shlex.quote(str(tmp_path / 'run.log'))}\nHAS_CHAT={has_chat}\n"
              "PROFILE=email\nAGENT=morning-briefing\nEA_BOT_SCRIPT_DIR=/srv/ea\n"
              'log() { echo "[t] $*" >> "$LOG_FILE"; }\n'
              + block + '\nprintf "%s" "$SKILL_CONTENT"\n')
    r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    return r.stdout


def test_cron_prompt_carries_the_install_overlay_after_the_skill_and_before_the_rules(tmp_path):
    facts = "# Install facts\n\nGenerated by install_overlay.py.\n\n## The user\n\n- Name: Ana Lopez\n"
    out = _skill_content(tmp_path, "1", facts)
    assert out.startswith("# Skill: Demo")
    assert "## Install facts (CLAUDE.local.md)" in out and "- Name: Ana Lopez" in out
    assert out.count("Install facts") == 1, "the overlay's own title line is dropped under the heading"
    assert out.index("Do the demo thing.") < out.index("## Install facts") < out.index("## User rules")
    assert "## No chat channel" not in out
    # no rendered overlay: the prompt is the skill and the rules, and the log says why
    out2 = _skill_content(tmp_path / "none", "1", None)
    assert "Install facts" not in out2 and "## User rules" in out2
    assert "No install overlay" in (tmp_path / "none" / "run.log").read_text()


def test_cron_prompt_says_there_are_no_buttons_without_a_chat_channel(tmp_path):
    out = _skill_content(tmp_path, "0", "# Install facts\n\n- Install profile: `email`.\n")
    assert "## No chat channel" in out
    block = out[out.index("## No chat channel"):out.index("## User rules")]
    for must in ("pending-event.json", "pending-schedule-send.json", "Drafts folder",
                 "recent_chat_messages", "morning-briefing-latest.md", "profile email"):
        assert must in block, must
    assert "click Send" in block
    assert out.index("## Install facts") < out.index("## No chat channel") < out.index("## User rules")
    # the whole prompt string still evaluates with every agent's real skill
    # (tests/test_run_agent_prompt_assembly.py); the blocks ride in SKILL_CONTENT
    assert "${SKILL_CONTENT}" in _segment(RUN_AGENT, 'PROMPT="You are running', 'Begin now."')


def test_run_agent_reads_the_profile_feature_by_its_neutral_name():
    assert 'ea_config.py" feature chat' in RUN_AGENT
    r = subprocess.run([sys.executable, str(REPO / "preprocessor" / "ea_config.py"), "feature", "chat"],
                       env={**os.environ, "EA_DIR": tempfile.mkdtemp(prefix="ea-feature-")},
                       capture_output=True)
    assert r.returncode == 0, "the default profile has chat"


def test_now_flag_skips_the_morning_gate_and_the_nothing_new_skip():
    assert "--now) NOW=true; shift ;;" in RUN_AGENT
    gate = _segment(RUN_AGENT, "# Local-time gate for the morning briefing", "TIMESTAMP=$(date")
    assert 'if [[ "$AGENT" == "morning-briefing" && "$NOW" != true ]]; then' in gate
    assert "Mountain" not in RUN_AGENT, "the comment names no author's timezone"
    assert '"$DELTA_SIZE" -eq 0 && "$NOW" != true' in RUN_AGENT
    for doc in (".claude/skills/setup/SKILL.md", "docs/SETUP.md", "scripts/install/setup.sh"):
        assert "run-agent.sh morning-briefing --now" in (REPO / doc).read_text(), doc


def test_briefing_model_follows_the_installs_pin():
    line = next(l for l in RUN_AGENT.splitlines() if "morning-briefing|afternoon-catchup" in l
                and "MODEL=" in l)
    pick = line.split(")", 1)[1].split(";;")[0].strip()

    def model(**env):
        return subprocess.run(["bash", "-c", f'{pick}; printf %s "$MODEL"'], capture_output=True,
                              text=True, env={"PATH": os.environ["PATH"], **env}).stdout

    assert model() == "claude-opus-5-5"
    assert model(EA_MODEL="m-chat") == "m-chat"
    assert model(EA_MODEL="m-chat", EA_BRIEFING_MODEL="m-brief") == "m-brief"



def _literal_rule(**env) -> tuple[str, str]:
    """(RULE_COUNT, LITERAL_RULE) from run-agent.sh's own gate block."""
    start = RUN_AGENT.index("RULE_COUNT=four")
    gate = RUN_AGENT[start:RUN_AGENT.index("\nfi\n", start) + 4]
    out = subprocess.run(["bash", "-c", "set -euo pipefail\n" + gate
                          + 'printf "%s|%s" "$RULE_COUNT" "$LITERAL_RULE"'],
                         capture_output=True, text=True,
                         env={"PATH": os.environ["PATH"], "EA_BOT_SCRIPT_DIR": "/srv/ea", **env})
    assert out.returncode == 0, out.stderr
    count, rule = out.stdout.split("|", 1)
    return count, rule


def test_the_literal_command_rule_is_on_by_default():
    """Unset, the cron prompt says five rules and carries rule 5;
    EA_LITERAL_COMMANDS=0 turns it off, and a Codex lane never gets it."""
    count, rule = _literal_rule()
    assert count == "five" and rule.startswith("5. EVERY Bash CALL")
    assert "/srv/ea/preprocessor/<script>.py" in rule and "$(...)" in rule
    # mail goes through the unified CLI the lane grants, threads through the provider's
    assert "mail_actions.py --provider" in rule and "never retry it" in rule
    assert _literal_rule(EA_LITERAL_COMMANDS="1") == (count, rule)
    assert _literal_rule(EA_LITERAL_COMMANDS="0") == ("four", "")
    # Codex runs in its sandbox with no allowlist: the rule would not be true there
    assert _literal_rule(CODEX_LANE="1") == ("four", "")
    assert "${RULE_COUNT:-four} rules from CLAUDE.md" in RUN_AGENT and "${LITERAL_RULE:-}" in RUN_AGENT
    # the harness is chosen before the prompt that depends on it is built
    assert RUN_AGENT.index("\nCODEX_LANE=0\n") < RUN_AGENT.index("RULE_COUNT=four")
    assert RUN_AGENT.index("RULE_COUNT=four") < RUN_AGENT.index('PROMPT="You are running as the EA agent')


def _rule_pattern_matches(pattern: str, command: str) -> bool:
    """A Bash(<pattern>) permission rule: `*` matches any text."""
    import re
    return re.fullmatch(".*".join(re.escape(p) for p in pattern.split("*")), command, re.S) is not None


def _bash_rules(lines) -> list[str]:
    return [ln[len("Bash("):-1] for ln in (l.strip() for l in lines)
            if ln.startswith("Bash(") and ln.endswith(")")]


def _rule_commands(rule: str) -> list[str]:
    """One sample command line for each command the rule tells the lane to run."""
    import re
    flat = " ".join(rule.split())
    prefix = re.search(r"python3 (\S+)/preprocessor/<script>\.py", flat).group(1)
    cmds = [f"python3 {prefix}/preprocessor/ledger.py list --status open"]
    plain = {"jq '<filter>' <file>": "jq .items /tmp/b.json", "cat <file>": "cat /tmp/b.json",
             "ls <dir>": "ls /tmp"}
    for shape, sample in plain.items():
        assert shape in flat, shape
        cmds.append(sample)
    verbs = re.search(r"mail_actions\.py --provider outlook\|gmail \(([^)]*)\)", flat).group(1)
    for verb in verbs.split(";")[0].split(","):
        for provider in ("outlook", "gmail"):
            cmds.append(f"python3 {prefix}/preprocessor/mail_actions.py {verb.strip()} "
                        f"--provider {provider} --message-id m1")
    for script, verb in re.findall(r"(graph_actions\.py|gmail_client\.py) (get-\w+)", flat):
        cmds.append(f"python3 {prefix}/preprocessor/{script} {verb} --conversation-id c1")
    return cmds


def test_the_literal_command_rule_names_only_what_the_lane_grants():
    """Every command rule 5 names matches a grant of the cron lane's
    ALLOWED_TOOLS and no deny rule; with drafting off it names no verb the
    no-drafting list denies. A rule that named a refused command would
    cause the refusals it exists to stop."""
    sys.path.insert(0, str(REPO / "tests"))
    from test_allowed_tools import parse_run_agent_allowed_tools
    grants, problems = parse_run_agent_allowed_tools()
    assert not problems, problems
    allow = _bash_rules(grants)
    deny = _bash_rules((REPO / "scripts/disallowed-tools.txt").read_text().splitlines())
    no_drafting = _bash_rules((REPO / "scripts/disallowed-tools.no-drafting.txt").read_text().splitlines())
    script_dir = "/home/ea-bot/ea-system"  # the parse's own stand-in for EA_BOT_SCRIPT_DIR
    for drafting, denied in (("1", deny), ("0", deny + no_drafting)):
        _, rule = _literal_rule(EA_BOT_SCRIPT_DIR=script_dir, HAS_DRAFTING=drafting)
        cmds = _rule_commands(rule)
        assert len(cmds) >= 9, cmds
        for cmd in cmds:
            assert any(_rule_pattern_matches(g, cmd) for g in allow), f"not granted: {cmd}"
            hit = [d for d in denied if _rule_pattern_matches(d, cmd)]
            assert not hit, f"drafting={drafting}: the rule names {cmd!r}, denied by {hit}"
    # with drafting on the draft verbs are named; off, they are gone and the rule says why
    on, off = _literal_rule()[1], _literal_rule(HAS_DRAFTING="0")[1]
    assert "create-reply" in on.split("Threads:")[0]
    assert "create-reply" not in off.split("Threads:")[0] and "drafting is off" in off


def test_the_plugin_lane_carries_the_shell_rule():
    """run-plugin.sh's allowlist is literal too, and its grants differ per
    plugin, so its rule names no command; EA_LITERAL_COMMANDS=0 removes it."""
    src = (REPO / "run-plugin.sh").read_text()
    start = src.index('SHELL_RULE=""')
    gate = src[start:src.index("\nfi\n", start) + 4]

    def shell_rule(**env):
        r = subprocess.run(["bash", "-c", "set -euo pipefail\n" + gate + 'printf "%s" "$SHELL_RULE"'],
                           capture_output=True, text=True, env={"PATH": os.environ["PATH"], **env})
        assert r.returncode == 0, r.stderr
        return r.stdout

    rule = shell_rule()
    assert rule.startswith("SHELL RULE: every Bash call is one command") and "no $(...)" in rule
    assert rule.endswith("\n\n") and "jq" not in rule and "Bash(" not in rule
    assert shell_rule(EA_LITERAL_COMMANDS="0") == ""
    assert "${SHELL_RULE}CRITICAL OUTPUT RULE:" in src
    assert src.index('SHELL_RULE=""') < src.index('PROMPT="You are running as the EA plugin')


# ── the doctor in the reviewer mode ──────────────────────────────────

def _doctor(ea_dir: Path, profile: str) -> dict:
    env = dict(os.environ, EA_DIR=str(ea_dir), EA_PRIVATE_DIR=tempfile.mkdtemp(prefix="ea-doctor-private-"))
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "ea-doctor.py"), "--ea-dir", str(ea_dir),
                        "--profile", profile, "--json"], capture_output=True, text=True, env=env, timeout=120)
    return {x["name"]: x for x in json.loads(r.stdout)["results"]}


def test_doctor_warns_not_fails_on_the_calendar_when_the_profile_has_no_buttons(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "scheduling-preferences.json").write_text(json.dumps({"ea_managed_calendar": {}}))
    reviewer = _doctor(tmp_path, "reviewer")
    full = _doctor(tmp_path, "assistant")
    assert reviewer["EA-Managed calendar"]["status"] == "WARN"
    assert "optional on this profile" in reviewer["EA-Managed calendar"]["detail"]
    assert full["EA-Managed calendar"]["status"] == "FAIL"
    assert "The EA-Managed calendar" in full["EA-Managed calendar"]["fix"]


def test_doctor_fix_texts_name_sections_that_exist():
    doctor = (REPO / "scripts" / "ea-doctor.py").read_text()
    setup_md = (REPO / "docs/SETUP.md").read_text()
    for stale in ("3c/3d", "3a/3b", "step 3d", "docs/SETUP.md 3a)", "docs/SETUP.md 3c)", "project dashboard"):
        assert stale not in doctor, stale
    headings = {ln.lstrip("#").strip() for ln in setup_md.splitlines() if ln.startswith("#")}
    for heading in ("The Slack app", "The app-level token", "The private channel",
                    "The Slack environment files", "The EA-Managed calendar",
                    "The deferred-send signing key", "The service account", "Config files", "Services"):
        assert f"'{heading}'" in doctor and heading in headings, heading
    # the overlay fix is the owner's own render until the ea-bot user exists
    assert "the ea-bot user does not exist yet" in doctor
    assert 'f"sudo -u ea-bot /usr/bin/python3 {code}/preprocessor/install_overlay.py render"' in doctor


def _shipped_docs(repo: Path) -> list[Path]:
    """The Markdown files under docs/ the repository ships: the ones git
    tracks, never an untracked or ignored file beside them (the owner's
    private notes in docs/_local/). A tree with no git (an unpacked
    release) has no notes folder of its own; docs/_local is left out there
    too."""
    try:
        out = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--", "docs"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        out = None
    if out is not None and out.returncode == 0:
        return sorted(repo / n for n in out.stdout.split("\0") if n.endswith(".md"))
    return sorted(f for f in (repo / "docs").rglob("*.md") if "_local" not in f.relative_to(repo).parts)


def test_the_docs_read_for_file_names_are_the_shipped_ones_alone(tmp_path):
    """A note of the owner's under docs/_local (gitignored) that names a
    file the repository no longer ships fails nothing: the check reads
    only what git tracks, and a tree without git leaves docs/_local out."""
    (tmp_path / "docs" / "_local").mkdir(parents=True)
    (tmp_path / "docs" / "guide.md").write_text("Run scripts/install/setup.sh.\n")
    (tmp_path / "docs" / "_local" / "notes.md").write_text("Run scripts/removed-long-ago.sh.\n")
    assert _shipped_docs(tmp_path) == [tmp_path / "docs" / "guide.md"]
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "docs" / "untracked.md").write_text("Nothing yet.\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "docs/guide.md", "docs/_local/notes.md"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "rm", "-q", "--cached", "docs/_local/notes.md"], check=True)
    assert _shipped_docs(tmp_path) == [tmp_path / "docs" / "guide.md"]
    assert REPO / "docs" / "SETUP.md" in _shipped_docs(REPO)


def test_every_deploy_or_scripts_file_the_doctor_and_docs_name_exists():
    """A fix text that names a file the repository does not ship sends an
    installer looking for it (the doctor named a dashboard unit file that
    was never committed). Only the docs the repository ships are read
    (_shipped_docs), never the owner's untracked notes."""
    import re
    pat = re.compile(r"(?<![\w/.~-])((?:deploy|scripts)/[\w./-]*\w\."
                     r"(?:sh|py|service|timer|plist|conf)(?:\.in)?)(?![\w-])")
    texts = [REPO / "scripts/ea-doctor.py", REPO / "CLAUDE.md", *_shipped_docs(REPO)]
    named, missing = 0, []
    for path in texts:
        for rel in sorted(set(pat.findall(path.read_text()))):
            named += 1
            if not (REPO / rel).exists():
                missing.append(f"{path.relative_to(REPO)}: {rel}")
    assert named > 50, named
    assert not missing, missing
    doctor = (REPO / "scripts/ea-doctor.py").read_text()
    assert "deploy/enable-dashboard.sh" in doctor and '"ea-dashboard",)' in doctor


# ── harden-permissions.sh without a bot unit ─────────────────────────

def test_harden_skips_the_bot_unit_steps_when_there_is_no_unit():
    harden = (REPO / "deploy" / "harden-permissions.sh").read_text()
    assert "unit_installed ea-chat-bot && HAS_BOT=1" in harden
    assert 'if [ "$HAS_BOT" = 1 ]; then\necho "[harden] 5/7' in harden
    assert "skipped (no unit)" in harden
    assert '"$EA_TREE/.env"' not in _segment(harden, "for p in", "done"), "the bot's .env is not required"
    assert 'for svc in $UNITS; do' in harden
    assert "no unit to restart" in harden


def test_macos_runs_the_services_and_mediation_in_every_mode():
    """macOS has no harden-permissions.sh and scripts/install/setup-ea-user-macos.sh leaves
    mediation alone, so the one root step's macOS order runs
    install-services.sh (the mediator always, the bot only with chat) and
    then enable-mail-mediation.sh in every mode, and the skill says so in
    section 8, not in the chat-only section 6."""
    skill = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
    sec8 = _segment(skill, "## 8. Acceptance", "## 9. First week")
    assert "On macOS the same command" in sec8
    assert sec8.index("`deploy/macos/install-services.sh`") \
        < sec8.index("`deploy/enable-mail-mediation.sh`")
    order = (REPO / "deploy" / "apply-host-macos.sh").read_text()
    units = re.search(r'^MAC_UNITS="([^"]+)"', order, re.M).group(1).split()
    assert units.index("services") < units.index("mediation") < units.index("cron")
    assert "already did this" not in skill
    services = (REPO / "deploy" / "macos" / "install-services.sh").read_text()
    assert 'ea_config.py" feature chat' in services and 'JOBS="$MED $BOT"' in services
    assert 'for j in $JOBS; do' in services and '"$EA_TREE/.env" \\' not in services
    assert "deploy/apply-host.sh" in (REPO / "scripts/install/setup-ea-user-macos.sh").read_text()


def test_the_reviewer_mode_promises_no_holds():
    """With no chat platform nothing reads pending-event.json (the no-chat
    block in run-agent.sh forbids staging it), so no doc says the reviewer
    mode holds time on a calendar."""
    assert "Do not write pending-event.json" in RUN_AGENT
    for doc in ("README.md", "docs/SETUP.md"):
        text = (REPO / doc).read_text()
        row = next(ln for ln in text.splitlines() if ln.startswith("| `reviewer`"))
        assert "no holds" in row and "EA holds on your Outlook calendar" not in row, doc
    skill = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
    assert "holds time on its own calendar" not in skill


def test_one_bot_unit_path_the_system_unit_harden_writes():
    """scripts/install/setup.sh writes no unit; harden-permissions.sh says which unit it
    found, writes the system unit on a chat profile with none, reports a
    user unit with the step that retires it (never a second bot beside it),
    and the docs describe that one path."""
    setup = SETUP
    harden = (REPO / "deploy" / "harden-permissions.sh").read_text()
    assert "systemd/user" not in setup and "systemctl --user" not in setup
    assert "deploy/harden-permissions.sh" in _segment(setup, "# 8. The chat bot service", "# 9. Next steps")
    assert "found the system unit ea-chat-bot.service" in harden
    assert 'elif [ -e "$USER_UNIT" ]; then' in harden and "systemctl --user disable --now ea-chat-bot" in harden
    user_branch = _segment(harden, 'elif [ -e "$USER_UNIT" ]; then', "elif as_owner")
    assert "HAS_BOT=1" not in user_branch, "no system unit beside a user unit"
    assert 'ea_config.py" feature chat' in harden
    assert "cat > /etc/systemd/system/ea-chat-bot.service <<EOF" in harden
    assert "SupplementaryGroups=ea" in harden and "systemctl enable ea-chat-bot.service" in harden
    assert "/etc/sudoers.d/ea-chat-bot" in harden
    setup_md = (REPO / "docs/SETUP.md").read_text()
    services = _segment(setup_md, "## Services", "## Cron schedule")
    assert "Prefer a **system** unit" not in services and ".venv/bin/python3" not in services
    assert "harden-permissions.sh` writes it" in services
    skill = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
    assert "installs the bot unit" not in skill and "`deploy/harden-permissions.sh`" in skill


SKILL_MD = REPO / ".claude" / "skills" / "setup" / "SKILL.md"

# Runs one script of the checkout as a person whose passwd home is $HOME, so
# the owner checks see the made-up home and never this account's own.
AS_HOME = """
import os, pwd, runpy, sys
real = pwd.getpwuid
def getpwuid(uid):
    e = list(real(uid))
    if uid == os.geteuid():
        e[5] = os.environ["HOME"]
    return pwd.struct_passwd(e)
pwd.getpwuid = getpwuid
sys.argv = sys.argv[1:]
sys.path.insert(0, os.path.dirname(os.path.abspath(sys.argv[0])))
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def _skill_section(start: str, end: str) -> str:
    return _segment(SKILL_MD.read_text(), start, end)


def _spans(text: str, start: str) -> list[str]:
    """The commands in backticks that begin with `start`, in order."""
    return [" ".join(c.split()) for c in re.findall(r"`([^`]+)`", text) if c.startswith(start)]


def _as_home(home: Path, command: str) -> subprocess.CompletedProcess:
    argv = shlex.split(command)
    assert argv[0] == "python3"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EA_", "REMOTE_LLM", "PYTEST"))}
    return subprocess.run([sys.executable, "-c", AS_HOME, str(REPO / argv[1]), *argv[2:]],
                          capture_output=True, text=True, timeout=120, cwd=home,
                          env={**env, "HOME": str(home)})


def test_the_regulated_data_commands_run_where_the_skill_puts_them(tmp_path):
    """The commands of section 7b, run for real in the two states of a new
    install. In section 3 the assistant's files are still in the person's
    own home: each command refuses, says why and names the step to do
    first, and writes nothing. After the root step of section 8 (the files
    in the assistant's home, a link in the person's) each one works."""
    sec7b = _skill_section("## 7b. Advanced", "## 8. Acceptance")
    commands = [c.replace("<https URL>", "https://llm.example.org/v1").replace("<name>", "made-up")
                for c in _spans(sec7b, "python3 preprocessor/remote_llm.py ") if not c.endswith(" ping")]
    assert [c.split()[2:4] for c in commands] == [["init", "--endpoint"], ["set", "mail"],
                                                  ["set", "chat_reads"]]
    home = tmp_path / "person"
    (home / ".ea" / "config").mkdir(parents=True)
    (home / ".ea-private").mkdir(mode=0o700)
    root_step = _spans(_skill_section("## 8. Acceptance", "## 9. First week"), "sudo bash ")[0]
    for command in commands:
        r = _as_home(home, command)
        assert r.returncode == 2, (command, r.stdout, r.stderr)
        assert "Setup is not finished" in r.stderr and f"First type `{root_step}`" in r.stderr
    assert list((home / ".ea-private").iterdir()) == []

    assistant = tmp_path / "assistant"
    assistant.mkdir()
    (home / ".ea").rename(assistant / ".ea")
    (home / ".ea").symlink_to(assistant / ".ea")
    for command in commands:
        r = _as_home(home, command)
        assert r.returncode == 0, (command, r.stdout, r.stderr)
    written = json.loads((home / ".ea-private" / "remote-llm.json").read_text())
    assert (written["mail"], written["chat_reads"]) == ("enforce", "off")
    assert written["endpoint"] == "https://llm.example.org/v1"


def test_the_skill_holds_a_regulated_mailbox_until_after_the_root_step():
    """Section 3 asks ahead of the first sign-in and leaves the mailbox out;
    section 8 has the root step, does not sign the mailbox in, and sends the
    person to section 7b at its end; 7b has the steps before the
    connection."""
    skill = SKILL_MD.read_text()
    sec3 = _segment(skill, "## 3. Your accounts", "## 4. Google Calendar and Drive")
    ask = sec3.index("**Regulated data, asked before any sign-in**")
    for later in ("answers-auth.json", "graph_client.py", "outlook-web-auth", "**Gmail holds the mail.**"):
        assert ask < sec3.index(later), later
    para = " ".join(sec3[ask:].split("\n\n")[0].split())
    assert "leave that mailbox out for now" in para and "no sign-in to it" in para
    assert "After section 8, section 7b does the steps and then connects it" in para
    assert "run section 7b now" not in para, "its commands refuse before the root step"
    sec8 = " ".join(_segment(skill, "## 8. Acceptance", "## 9. First week").split())
    assert sec8.index("sudo bash deploy/apply-host.sh") < sec8.index("do not sign in to it here") \
        < sec8.index("When section 3 left a mailbox out, do section 7b now")
    sec7b = " ".join(_segment(skill, "## 7b. Advanced", "## 8. Acceptance").split())
    assert "only after the root step of section 8" in sec7b
    assert sec7b.index("set mail enforce") < sec7b.index("set chat_reads off") < sec7b.index("the keep list") \
        < sec7b.index("no Gmail connector") < sec7b.index("When each step is done, connect it")
    connected = sec7b[sec7b.index("If that mailbox is already connected, stop"):]
    after, before = connected.index("- After the root step: do the same steps now"), \
        connected.index("- Before the root step: take the sign-in away first")
    away = connected.index('**Take a sign-in away** as docs/remote-llm.md "A mailbox with regulated data"')
    assert after < before < away and "the plugin stops before its file goes" in connected[away:]
    assert "the steps, then connect it as above" in connected[before:away]
    doc = _segment((REPO / "docs" / "remote-llm.md").read_text(), "### A mailbox with regulated data",
                   "### The privacy trade-off")
    assert doc.index("take its sign-in away before you run it") < doc.index("`msal_token_cache.json`") \
        < doc.index("disable outlook-web-auth") < doc.index("`manual_token.txt`"), \
        "the plugin that writes the file stops first"
    assert "### A mailbox with regulated data" in (REPO / "docs" / "remote-llm.md").read_text()
    sec7 = " ".join(_segment(skill, "## 7. Claude Code connectors", "## 7b. Advanced").split())
    assert "Do not enable the Gmail connector for a mailbox with regulated data" in sec7


def test_a_stopped_option_c_plugin_is_connected_again_with_enable(tmp_path):
    """`disable` stops outlook-web-auth when its mailbox's sign-in is taken
    away, and an install of a plugin that is there refuses. The place of the
    skill that connects a mailbox names `enable`, ahead of the sign-in, and
    so does the doc. The command parses and turns the plugin on."""
    sec7b = _skill_section("## 7b. Advanced", "## 8. Acceptance")
    [command] = _spans(sec7b, "python3 scripts/ea-plugin.py enable")
    flat = " ".join(sec7b.split())
    assert flat.index("When each step is done, connect it") < flat.index("do not install it again") \
        < flat.index(command) < flat.index("then they type its `login`") \
        < flat.index("sudo bash deploy/harden-permissions.sh") \
        < flat.index("If that mailbox is already connected, stop")
    doc = " ".join(_segment((REPO / "docs" / "remote-llm.md").read_text(), "### A mailbox with regulated data",
                            "### The privacy trade-off").split())
    assert doc.index("ea-plugin.py disable outlook-web-auth") < doc.index(f"`{command}`, then its `login`")

    home = tmp_path / "home"
    (home / ".ea" / "state").mkdir(parents=True)
    (home / ".ea-private" / "plugins").mkdir(mode=0o700, parents=True)
    (home / ".ea-private").chmod(0o700)
    plugin = home / ".ea-private" / "plugins" / "outlook-web-auth"
    shutil.copytree(REPO / "tests/fixtures/plugins/example-chat-reader", plugin)
    manifest = json.loads((plugin / "plugin.json").read_text())
    (plugin / "plugin.json").write_text(json.dumps({**manifest, "name": "outlook-web-auth"}))
    tool = "python3 scripts/ea-plugin.py"
    for step, enabled in ((f"{tool} adopt outlook-web-auth --zone owner --accept-capabilities", True),
                          (f"{tool} disable outlook-web-auth", False), (command, True)):
        r = _as_home(home, step)
        assert r.returncode == 0, (step, r.stdout, r.stderr)
        [row] = json.loads(_as_home(home, f"{tool} list --json").stdout)
        assert row["name"] == "outlook-web-auth" and row["enabled"] is enabled, step


OPTION_C_TOKENS = """
import os, pwd, sys
from types import SimpleNamespace
sys.path.insert(0, os.path.join(sys.argv[1], "preprocessor"))
real = pwd.getpwuid
def getpwuid(uid):
    e = list(real(uid))
    if uid == os.geteuid():
        e[5] = os.environ["HOME"]
    return pwd.struct_passwd(e)
pwd.getpwuid = getpwuid
import plugin_registry
source = {"kind": "graph", "name": "made-up", "module": "m", "function": "token"}
plugin = SimpleNamespace(name="made-up", manifest={
    "capabilities": {"owner_hooks": {"auth_sources": [source]}}})
plugin_registry.managed_plugins = lambda lock=None: [plugin]
plugin_registry._load_module = lambda lp, module: SimpleNamespace(token=lambda: "made-up-token")
print(list(plugin_registry.owner_auth_tokens()))
"""


def test_option_c_connects_only_after_the_root_step(tmp_path):
    """No plugin's sign-in is used before the root step, so section 3 records
    the choice, section 8 has the steps and the check between "Log in again"
    and the first briefing, and section 0 finds the record. The record and
    the sign-in are read here in the two states of a new install."""
    sec3 = " ".join(_skill_section("## 3. Your accounts", "## 4. Google Calendar and Drive").split())
    choice = sec3[sec3.index("**IT will not register one**"):sec3.index("**Gmail holds the mail.**")]
    [record] = _spans(choice, "mkdir -m 700 -p ~/.ea-private && touch ")
    assert "its sign-in comes after the step that asks for their computer's password" in choice
    assert "list-mail" not in choice, "no check that cannot pass yet"
    sec8 = " ".join(_skill_section("## 8. Acceptance", "## 9. First week").split())
    steps = sec8.index("**Option C.**")
    assert sec8.index("**Log in again**") < steps < sec8.index("Then run `python3 scripts/ea-doctor.py") \
        < sec8.index("morning-briefing --now")
    assert "that mailbox was not left out" in sec8[steps:], "a regulated mailbox waits for section 7b"
    assert steps < sec8.index("step 5, which asks for their password, in the second terminal") \
        < sec8.index("the `list-mail` line of section 0 prints `connected`")
    verified = "can no longer send mail or read the raw tokens"
    assert verified in sec8 and verified in (REPO / "deploy/enable-mail-mediation.sh").read_text()
    [found] = _spans(_skill_section("## 0. Resume", "## 1. Mode"), "test -f ~/.ea-private/")
    [forget] = _spans(_skill_section("## 7b. Advanced", "## 8. Acceptance"), "rm -f ~/.ea-private/")
    doc = " ".join(_segment((REPO / "docs/SETUP.md").read_text(), "### Option C", "### Option D").split())
    assert doc.index("Do these steps after the root step (`sudo bash deploy/apply-host.sh`)") \
        < doc.index("1. Install Playwright") \
        < doc.index("5. Run `sudo bash deploy/enable-mail-mediation.sh` again.")

    home, assistant = tmp_path / "person", tmp_path / "assistant"
    (home / ".ea" / "config").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EA_", "PYTEST"))}

    def run(*argv: str) -> str:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=home,
                           env={**env, "HOME": str(home)})
        assert r.stderr == ""
        return r.stdout.strip()

    def tokens() -> str:
        return run(sys.executable, "-c", OPTION_C_TOKENS, str(REPO))

    assert run("bash", "-c", found) == ""
    run("bash", "-c", record)
    assert (home / ".ea-private").stat().st_mode & 0o777 == 0o700
    assert tokens() == "[]", "before the root step"
    assistant.mkdir()
    (home / ".ea").rename(assistant / ".ea")
    (home / ".ea").symlink_to(assistant / ".ea")
    assert run("bash", "-c", found) == "option c", "a resumed setup finds the choice"
    assert tokens() == "['made-up-token']", "after the root step"
    run("bash", "-c", forget)
    assert run("bash", "-c", found) == ""


def test_the_sign_in_files_the_doc_names_are_the_ones_the_clients_write():
    """The Google file names of docs/remote-llm.md are the ones each client
    gives an account."""
    r = subprocess.run([sys.executable, "-c", """
import os, sys
sys.path.insert(0, os.path.join(sys.argv[1], "preprocessor"))
import drive_client, gmail_client, google_calendar_client
for client in (gmail_client, google_calendar_client, drive_client):
    print(client._token_path("you@example.com").name)
""", str(REPO)], capture_output=True, text=True, timeout=120, check=True)
    doc = _segment((REPO / "docs" / "remote-llm.md").read_text(), "### A mailbox with regulated data",
                   "### The privacy trade-off")
    names = [c.replace("<account>", "you_at_example_com") for c in _spans(doc, "google_token_")]
    assert names == r.stdout.split() and "`you_at_example_com`" in doc


def test_setup_goes_on_only_in_a_login_that_can_read_the_settings(tmp_path):
    """The root step gives the settings to a group a login has only when it
    was made later. Section 8 checks that ahead of the doctor, the briefing,
    the Codex step and section 7b, and section 0 ahead of each other check.
    Both checks run here in the three states."""
    sec8 = " ".join(_skill_section("## 8. Acceptance", "## 9. First week").split())
    step = sec8.index("**Log in again**")
    assert sec8.index("sudo bash deploy/apply-host.sh") < step
    for later in ("Then run `python3 scripts/ea-doctor.py", "morning-briefing --now", "do section 7b now"):
        assert step < sec8.index(later), later
    assert "log out of this computer and log in again" in sec8[step:]
    linux, mac = sec8[:step].split("On macOS the same command")
    assert linux.index('Then "Log in again" below') < linux.index("boundary-audit.py --dry-run") \
        < linux.index("the Codex step")
    assert mac.index('Then "Log in again" below') < mac.index("the doctor's `service:` line")
    sec0 = _skill_section("## 0. Resume", "## 1. Mode")
    [resume] = _spans(sec0, "test ! -L ~/.ea")
    assert sec0.index("test ! -L ~/.ea") < sec0.index("`~/.ea/config/ea-config.json` has")
    [go_on] = _spans(_skill_section("## 8. Acceptance", "## 9. First week"), "test -r ~/.ea/config")

    home, assistant = tmp_path / "person", tmp_path / "assistant"
    (home / ".ea" / "config").mkdir(parents=True)

    def run(command: str) -> str:
        r = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=30,
                           env={**os.environ, "HOME": str(home)})
        assert r.stderr == ""
        return r.stdout.strip()

    assert run(resume) == "", "before the root step"
    assistant.mkdir()
    (home / ".ea").rename(assistant / ".ea")
    (home / ".ea").symlink_to(assistant / ".ea")
    assert (run(resume), run(go_on)) == ("", "readable"), "a login made after it"
    if os.geteuid() == 0:
        pytest.skip("root reads every file")
    assistant.chmod(0)
    try:
        assert (run(resume), run(go_on)) == ("log in again", ""), "a login made before it"
    finally:
        assistant.chmod(0o700)


def test_a_resumed_setup_asks_about_a_connected_mailbox_and_prints_no_mail(tmp_path):
    """Section 0 asks section 3's question for a mailbox that is already
    connected. Its check runs the real verb over made-up mail and prints
    `connected` alone; a mailbox that does not answer prints nothing. The
    sign-in library is a stand-in, so nothing here needs the internet."""
    sec0 = _skill_section("## 0. Resume", "## 1. Mode")
    bullet = " ".join(_segment(sec0, "- A mailbox is connected", "\n- `~/.ea/config/scheduling").split())
    assert "ask its question about regulated data for each connected mailbox now" in bullet
    assert "already connected" in bullet and "section 7b" in bullet
    [check] = _spans(sec0, "python3 preprocessor/graph_actions.py")
    assert "graph_actions.py calendar-view" not in SKILL_MD.read_text(), "it prints the events"

    shim = tmp_path / "bin" / "python3"
    shim.parent.mkdir()
    fake = tmp_path / "fake.py"
    fake.write_text("""
import os, sys
sys.path.insert(0, os.path.join(os.environ["REPO"], "preprocessor"))
import socket
def offline(*a, **k):
    print("the test opened a network connection")
    raise OSError("offline")
socket.create_connection = socket.getaddrinfo = offline
import msal
class SignIn:
    def __init__(self, *a, **k):
        pass
msal.PublicClientApplication = msal.ConfidentialClientApplication = SignIn
import graph_actions
def rows(*a, **k):
    if os.environ["MAILBOX"] == "down":
        raise RuntimeError("no sign-in")
    if os.environ["MAILBOX"] == "empty":
        return [], False
    return [{"id": "1", "subject": "MADE UP SUBJECT", "bodyPreview": "MADE UP TEXT",
             "from": {"emailAddress": {"address": "sender@example.org"}}}], False
graph_actions.graph.list_folder_messages = rows
graph_actions._user_addresses = lambda: set()
graph_actions.cmd_list_mail(__import__("argparse").Namespace(folder="inbox", top=1, since=None))
""")
    shim.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(fake))} "$@"\n')
    shim.chmod(0o755)

    def run(mailbox: str) -> str:
        r = subprocess.run(["bash", "-c", check], capture_output=True, text=True, timeout=120, cwd=REPO,
                           env={**os.environ, "PATH": f"{shim.parent}:{os.environ['PATH']}",
                                "REPO": str(REPO), "MAILBOX": mailbox})
        assert "Traceback" not in r.stderr, r.stderr
        return r.stdout + r.stderr

    assert [run(m).strip() for m in ("full", "empty", "down")] == ["connected", "connected", ""]


# ── the docs the quick start reads ───────────────────────────────────

def test_docs_put_setup_sh_before_the_service_account_and_name_the_report_file():
    skill = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
    setup_md = (REPO / "docs/SETUP.md").read_text()
    readme = (REPO / "README.md").read_text()
    sec5 = _segment(skill, "## 5. Service account", "## 6. Chat platform")
    assert sec5.index("./scripts/install/setup.sh --profile <name>") \
        < sec5.index("`scripts/install/setup-ea-user-macos.sh`")
    assert "one root step (section 8)" in " ".join(sec5.split())
    assert "## 0. Resume" in skill and "picks up at this section" not in skill
    for text, name in ((skill, "SKILL.md"), (setup_md, "docs/SETUP.md"), (readme, "README.md")):
        assert "web board" not in text, name
        assert "reports/<agent>-latest.md" in text, name
    assert "holds on the EA-Managed calendar" not in setup_md
    assert "opik/docker-compose.yml" not in setup_md
    assert "GRAPH_AUTH_METHOD=device_code" in setup_md and "scripts/install/user_init.py --phase auth" in setup_md
    assert "`scripts/install/setup.sh` writes these entries for you" not in setup_md
    assert "ALL=(ea-bot) NOPASSWD: ALL" in setup_md
    assert "assistant and collaborator modes it also checks new mail every 10 minutes" in readme
    # the text this change added carries no em-dash
    added = (sec5, _segment(skill, "## 0. Resume", "## 1. Mode"),
             _segment(setup_md, "## Cron schedule", "### The deferred-send signing key"),
             _segment(RUN_AGENT, 'SKILL_CONTENT=$(cat "$SKILL_FILE")', 'PROMPT="You are running'),
             _segment(SETUP, 'OWNER_IO="$SCRIPT_DIR/scripts/owner-io.sh"', "# Make scripts executable"))
    for text in added:
        assert chr(0x2014) not in text
