#!/usr/bin/env python3
"""Codex in the containers (Dockerfile, compose.codex.yaml, deploy/docker/).

- compose.codex.yaml is compose.yaml plus deploy/docker/codex.yaml: the
  settings Codex's own sandbox needs, on the services that can run a turn
  and on no other. No service is privileged and none gets a capability.
- The seccomp list is Docker's own plus five calls.
- The entrypoint's setup role asks which AI does the work, in install.sh's
  words. With Codex alone it asks for no Claude sign-in; with a sandbox that
  does not hold it stops and records nothing; with no record it is Claude.
  Its functions run here with the accounts stubbed.
- It offers the owner a second sign-in, to the AI that sorts the mail or
  else the one that does the work. That one is in a volume of its own, 0700, which no
  service of ea-bot's has.
- At each start the sandbox check's answer is kept for codex_cli.run, which
  starts nothing in a container without one that passed.
No Codex runs, and no container starts: tests/install/docker-smoke.sh codex
does both.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOCKER = ROOT / "deploy" / "docker"
sys.path.insert(0, str(ROOT / "preprocessor"))

import claude_login  # noqa: E402
import codex_cli  # noqa: E402
import codex_confined as cc  # noqa: E402
import codex_harness  # noqa: E402
import codex_login  # noqa: E402
import hosted_failure as hf  # noqa: E402
import model_routing as mr  # noqa: E402

ENTRY = (DOCKER / "entrypoint.sh").read_text()
TURN_SERVICES = {"scheduler", "bot", "setup", "agent", "owner"}
MAIL_SERVICES = {"scheduler", "setup", "owner"}     # with the owner's own sign-ins
NO_NAMESPACE = "Codex did not run a command in its sandbox: bwrap: No permissions to create a new namespace"


# ── the image and the compose files ──────────────────────────────────

def test_the_image_pins_codex_and_root_owns_it():
    text = (ROOT / "Dockerfile").read_text()
    assert re.search(r"^ARG CODEX_VERSION=\d+\.\d+\.\d+$", text, re.M)
    for arg in ("CODEX_SHA256_X64", "CODEX_SHA256_ARM64"):
        assert re.search(rf"^ARG {arg}=[0-9a-f]{{64}}$", text, re.M), arg
    assert 'echo "${sum}  /tmp/codex.tgz" | sha256sum -c -' in text
    assert "chown -R root:root /opt/codex" in text and "go-w /opt/codex" in text
    assert str(cc.CONTAINER_MARK) == "/opt/codex/container-check" and f": > {cc.CONTAINER_MARK}" in text


@pytest.mark.parametrize("target,machine,platform,arg", [
    ("amd64", "arm64", "linux-x64", "X64"), ("arm64", "amd64", "linux-arm64", "ARM64"),
    ("", "arm64", "linux-arm64", "ARM64")])
@pytest.mark.parametrize("program", ["CLAUDE_CODE", "CODEX"])
def test_each_processor_gets_its_own_program_and_checksum(program, target, machine, platform, arg):
    text = (ROOT / "Dockerfile").read_text()
    step = next(s for s in text.split("\nRUN ") if f"${program}_SHA256_X64" in s)
    lines = step[:step.index("esac;")].replace("\\\n", "\n") + "esac"
    r = subprocess.run(
        ["sh", "-c", f"dpkg() {{ echo {machine}; }}\n{lines}\necho $platform $sum"], capture_output=True, text=True,
        env={"PATH": os.environ["PATH"], "TARGETARCH": target,
             f"{program}_SHA256_X64": "sum-X64", f"{program}_SHA256_ARM64": "sum-ARM64"})
    assert r.stdout.split() == [platform, f"sum-{arg}"], r.stdout + r.stderr
    assert "${platform}" in step[step.index("esac;"):]
    sums = re.findall(rf"^ARG {program}_SHA256_\w+=(\w+)$", text, re.M)
    assert len(set(sums)) == 2


def test_the_image_s_folders_come_first_for_the_assistant():
    """A program of the image is never the assistant's own copy."""
    assert set(re.findall(r'PATH="(\S*EA_BOT_HOME\S*)"', ENTRY)) == {"$PATH:$EA_BOT_HOME/.local/bin"}


def _yaml(path: Path) -> dict:
    return pytest.importorskip("yaml").safe_load(path.read_text())


def test_the_allowance_is_on_the_services_that_run_a_turn_and_in_one_file():
    base, extra = _yaml(ROOT / "compose.yaml"), _yaml(DOCKER / "codex.yaml")
    assert set(extra["services"]) == TURN_SERVICES < set(base["services"])
    for name, service in extra["services"].items():
        assert service == {
            "security_opt": ["seccomp=deploy/docker/codex-seccomp.json",
                             "apparmor=${EA_CODEX_APPARMOR:-unconfined}"],
            "volumes": ["ea-bot-codex:/home/ea-bot/.codex"] + (
                ["owner-codex:/home/${OWNER_USER:-owner}/.codex"] if name in MAIL_SERVICES else [])}, name
    assert {k for k in extra if not k.startswith("x-")} == {"services", "volumes"}
    assert extra["volumes"] == {"ea-bot-codex": None, "owner-codex": None}
    assert "codex:" not in (ROOT / "compose.yaml").read_text(), "Claude alone has neither volume"
    assert "security_opt" not in (ROOT / "compose.yaml").read_text()
    own = {n for n, s in base["services"].items() if "owner-claude" in json.dumps(s.get("volumes") or [])}
    assert own == MAIL_SERVICES, "the owner's Claude sign-in is with no service of ea-bot's either"
    for name in own:
        assert base["services"][name]["volumes"] == [
            *base["x-ea"]["volumes"], "owner-claude:/home/${OWNER_USER:-owner}/.claude"], name
    assert "owner-claude" in base["volumes"] and base["volumes"]["owner-claude"] is None
    whole = _yaml(ROOT / "compose.codex.yaml")
    assert whole == {"name": base["name"],
                     "include": [{"path": ["compose.yaml", "deploy/docker/codex.yaml"]}]}


def test_every_service_whose_role_runs_a_turn_has_the_check_at_its_start():
    """The services with the settings are the ones whose role checks."""
    roles = {m.group(1) for m in re.finditer(r"^    ([a-z]+)\)\n(.*?)^        ;;$", ENTRY, re.M | re.S)
             if "codex_gate" in m.group(2)}
    assert roles == TURN_SERVICES - {"setup"}
    assert "codex_gate" in _shell_fn("setup_ai_question")


def test_no_service_is_privileged_or_gets_a_capability():
    files = [*ROOT.glob("compose*.y*ml"), *DOCKER.rglob("*.yaml")]
    assert len(files) >= 4, files
    for path in files:
        for name, service in (_yaml(path).get("services") or {}).items():
            got = set(service) & {"privileged", "cap_add", "devices", "pid", "userns_mode", "ipc"}
            assert not got, (path.name, name, got)
            # sudo, which the owner reaches ea-bot with, needs its setuid bit.
            assert "no-new-privileges" not in str(service.get("security_opt")), (path.name, name)


def test_the_seccomp_list_is_dockers_own_plus_five_calls():
    mine = json.loads((DOCKER / "codex-seccomp.json").read_text())
    note = (DOCKER / "codex-seccomp.md").read_text()
    added, mine["syscalls"] = mine["syscalls"][-3:], mine["syscalls"][:-3]
    new_user = 0x10000000       # CLONE_NEWUSER
    assert added == [
        {"names": ["clone"], "action": "SCMP_ACT_ALLOW",
         "args": [{"index": 0, "value": new_user, "valueTwo": new_user, "op": "SCMP_CMP_MASKED_EQ"}]},
        {"names": ["unshare"], "action": "SCMP_ACT_ALLOW",
         "args": [{"index": 0, "value": new_user, "op": "SCMP_CMP_EQ"}]},
        {"names": ["mount", "pivot_root", "umount2"], "action": "SCMP_ACT_ALLOW"}]
    source = "6416b47770785a41ac59073cdc77d9fe98517df2799dc83ef207e622de3053f6"
    assert hashlib.sha256(json.dumps(mine, indent="\t").encode()).hexdigest() == source
    assert source in note and "seccomp/v0.3.0" in note


def test_the_smoke_tries_the_settings_and_docker_s_defaults():
    smoke = (ROOT / "tests" / "install" / "docker-smoke.sh").read_text()
    part = smoke[smoke.index("\nsmoke_codex() {"):smoke.index("\ncase \"$PART\" in", smoke.index("smoke_codex() {"))]
    assert "codex_compose run --rm -T agent" in part and "codex_compose --default run --rm -T agent" in part
    assert "smoke_codex_chat\n" in part and "codex_compose $cmd\n" in smoke, "the command setup prints is run"


def test_ci_runs_that_smoke_on_the_image_it_built():
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():
        pytest.skip("the image holds no workflows")
    ci = workflow.read_text()
    job = ci[ci.index("\n  wall-docker:"):ci.index("\n  bootstrap-linux:")]
    assert "docker-smoke.sh codex" in job and "docker build -t ea-system:ci" in job


# ── the setup role ───────────────────────────────────────────────────

def _shell_fn(name: str) -> str:
    start = ENTRY.index(f"\n{name}() {{\n") + 1
    return ENTRY[start:ENTRY.index("\n}\n", start) + 3]


def test_setup_asks_install_sh_s_question():
    def lines(text):
        return [" ".join(ln.split()) for ln in text.splitlines() if ln.strip()]
    said = subprocess.run(["bash", "-c", '. "$1"; models_question Tacitus 1', "_", str(ROOT / "deploy/models.sh")],
                          capture_output=True, text=True, check=True).stdout
    install = (ROOT / "install.sh").read_text()
    start = install.index('say "  Claude Code and Codex are both on this computer.')
    asked = "\n".join(re.findall(r'say "([^"]*)"', install[start:install.index("\n    fi", start)]))
    asked += "\n" + re.search(r"Type a number and press Enter \([^)]*\):", install[start:]).group(0)
    assert lines(said) == lines(asked.replace("$PRODUCT", "Tacitus"))


STUBS = r"""
set -euo pipefail
log() { printf '%s\n' "$*"; }
say() { printf '== %s\n' "$*"; }
run_as_owner() {
    case "$1" in
        codex) echo "owner: $*" >> "$CALLS"; [ "${SIGNS_IN:-1}" = 1 ] && echo '{"made_up": true}' > "$OWNER_HOME/.codex/auth.json" ;;
        claude) echo "owner: $*" >> "$CALLS"; [ "${SIGNS_IN:-1}" = 1 ] && echo '{"made_up": true}' > "$OWNER_HOME/.claude/.credentials.json" ;;
        *) env HOME="$OWNER_HOME" "$@" ;;
    esac
}
run_as_owner_with_env() {
    case "$*" in *"model_routing.py show --json") printf '%s\n' "${SWITCH:-}"; return ;; esac
    case "$*" in
        *"/${SORTER:-codex}_login.py sorts-mail") [ "${SORTS:-0}" = 1 ]; return ;;
        *"_login.py sorts-mail") return 1 ;;
    esac
    echo "owner: ${*##*/}" >> "$CALLS"
}
run_as_ea_bot() { case "$1" in claude|codex) echo "ea-bot: $*" >> "$CALLS" ;; *) "$@" ;; esac; }
codex_check() { CODEX_CHECK="$CHECK_SAYS"; echo "check" >> "$CALLS"; jq -e .ok <<<"$CODEX_CHECK" >/dev/null; }
claude_logged_in() { grep -qx "ea-bot: claude auth login" "$CALLS"; }
codex_logged_in() { grep -q "^ea-bot: codex login" "$CALLS"; }
mountpoint() { case "${NO_VOLUME:-}:$2" in 1:*|owner:"$OWNER_HOME"*) return 1 ;; esac; }
SETUP_ANSWERS="$ANSWERS_FILE"; SETUP_CLAUDE_LOGIN=0; SETUP_CODEX_LOGIN=0; SETUP_GRAPH_SIGNED_IN=1
SETUP_PROFILE="${MODE:-reviewer}"; SETUP_AI_ANSWERED=0
. "$CODE_DIR/deploy/models.sh"
"""
ASKS = ("answer", "ask", "ask_secret", "ask_yn", "ai_picked", "codex_check_words", "codex_gate", "setup_ai_question",
        "setup_claude_login", "setup_codex_login", "setup_ai_routing", "routing_table", "live_worker",
        "setup_owner_login", "prepare_owner_ai", "prepare_owner_login",
        "setup_has_chat", "install_mode", "start_command", "setup_doctor")


@pytest.fixture
def box(tmp_path):
    """The setup role's AI steps with a made-up owner and ea-bot."""
    if not shutil.which("jq"):
        pytest.skip("jq is not on this computer")
    for folder in ("owner/.ea-private", "owner/.codex", "owner/.claude", "bot/.codex"):
        (tmp_path / folder).mkdir(parents=True)

    class Box:
        priv, conf = tmp_path / "owner/.ea-private", tmp_path / "bot/.codex/config.toml"
        record, calls = tmp_path / "run/ea-codex/sandbox.json", tmp_path / "calls"
        own = tmp_path / "owner/.codex"

        def run(self, steps="setup_ai_question; setup_claude_login; setup_codex_login; setup_ai_routing; "
                            "setup_owner_login; setup_doctor", *, typed="", answers=None, holds=True, detail="made-up reason", **env):
            self.calls.write_text("")
            file = tmp_path / "answers.json"
            file.write_text(json.dumps(answers or {}))
            script = STUBS + "".join(_shell_fn(f) for f in ASKS)
            script += f'CODEX_CHECK=""\nCODEX_RECORD="{self.record}"\n{steps}\n'
            r = subprocess.run(
                ["bash", "-c", script], input=typed + "\n", capture_output=True, text=True, cwd=tmp_path,
                env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "CALLS": str(self.calls),
                     "CHECK_SAYS": json.dumps({"ok": holds, "detail": detail, "got_out": False}),
                     "ANSWERS_FILE": "" if answers is None else str(file), "CODE_DIR": str(ROOT),
                     "OWNER_HOME": str(tmp_path / "owner"), "EA_BOT_HOME": str(tmp_path / "bot"),
                     "EA_DIR": str(tmp_path / "bot/.ea"), "EA_PRIVATE_DIR": str(self.priv),
                     "EA_MODELS_FILE": str(self.priv / "models"), "EA_HARNESS_FILE": str(self.priv / "harness"),
                     **env})
            self.did = self.calls.read_text().splitlines()
            return r

        def picked(self):
            return tuple((self.priv / f).read_text().strip() if (self.priv / f).exists() else None
                         for f in ("models", "harness"))
    return Box()


def _switch(worker=None):
    """What model_routing.py show --json says; None: nobody chose."""
    return json.dumps({"hosted_default": worker or "claude", "hosted_default_set": bool(worker)})


def _routing(did):
    return [ln.split("model_routing.py ")[1] for ln in did if "model_routing.py" in ln]


def _doctor(did):
    return next(ln for ln in did if "ea-doctor.py" in ln)


def test_codex_alone_asks_for_no_claude_sign_in(box):
    r = box.run(typed="2\n")
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.picked() == ("codex", "codex")
    assert "ea-bot: codex login --device-auth" in box.did
    assert not [ln for ln in box.did if ln.startswith("ea-bot: claude")] and "Claude login" not in r.stdout
    assert _routing(box.did) == \
        ["set-up --look codex", "set-up --remove claude", "set-hosted codex"]
    assert "login" not in _doctor(box.did)
    assert json.loads(box.record.read_text()) == {"ok": True, "detail": "made-up reason"}
    assert 'model = "' in box.conf.read_text() and "network_access = false" in box.conf.read_text()


def test_claude_alone_runs_no_check_and_leaves_no_trace_of_codex(box):
    for typed in ("1\n1\n", "\n1\n"):
        r = box.run(typed=typed)
        assert r.returncode == 0, r.stdout + r.stderr
        assert box.picked() == ("claude", "claude")
        assert [ln for ln in box.did if not ln.startswith("owner: ")] == ["ea-bot: claude auth login"]
        assert not [ln for ln in box.did if "model_routing.py" in ln], "no record means Claude"
        assert not box.record.exists() and not box.conf.exists()


@pytest.mark.parametrize("typed,worker", [("3\n1\n", "claude"), ("4\n1\n", "codex")])
def test_both_ask_for_both_sign_ins_and_the_worker(box, typed, worker):
    r = box.run(typed=typed)
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.picked() == ("claude codex", worker)
    assert {"ea-bot: claude auth login", "ea-bot: codex login --device-auth"} <= set(box.did)
    assert any(ln.endswith("set-hosted codex") for ln in box.did) == (worker == "codex")


@pytest.mark.parametrize("before", [None, ("claude", "claude")])
def test_a_sandbox_that_does_not_hold_stops_setup_and_changes_nothing(box, before):
    if before:
        for f, word in zip(("models", "harness"), before):
            (box.priv / f).write_text(word + "\n")
    r = box.run(typed="2\n", holds=False, detail=NO_NAMESPACE)
    assert r.returncode == 1
    assert "Codex cannot run on this computer yet" in r.stdout and "Nothing was changed" in r.stdout
    assert "COMPOSE_FILE=compose.codex.yaml" in r.stdout and NO_NAMESPACE in r.stdout
    assert box.picked() == (before or (None, None))
    assert box.did == ["check"] and not box.record.exists()


def test_with_no_place_for_the_sign_in_setup_stops(box):
    r = box.run(typed="2\n", NO_VOLUME="1")
    assert r.returncode == 1 and "COMPOSE_FILE=compose.codex.yaml" in r.stdout and box.picked() == (None, None)


def test_the_answers_file_picks_and_skips_the_sign_ins(box):
    for word, picked in (("codex", ("codex", "codex")), ("both-claude", ("claude codex", "claude")),
                         ("both-codex", ("claude codex", "codex")), ("claude", ("claude", "claude"))):
        r = box.run(answers={"ai": word})
        assert r.returncode == 0, r.stdout + r.stderr
        assert box.picked() == picked
        assert not [ln for ln in box.did if ln.startswith("ea-bot:")], "a sign-in needs a terminal"
        expected = _doctor(box.did)
        assert ("ea-bot: Claude login" in expected) == ("claude" in picked[0])
        assert ("ea-bot: Codex login" in expected) == ("codex" in picked[0])
    assert box.run(answers={}).returncode == 0 and box.picked() == ("claude", "claude"), "the recorded answer stays"
    r = box.run(answers={"ai": "other"})
    assert r.returncode == 2 and "both-codex" in r.stdout


def test_setup_run_again_offers_the_answer_and_keeps_the_model(box):
    box.run(typed="2\n")
    box.conf.write_text(box.conf.read_text().replace('model = "', 'model = "made-up-', 1))
    r = box.run(typed="\n")
    assert "Enter alone means 2" in r.stdout and box.picked() == ("codex", "codex")
    assert 'model = "made-up-' in box.conf.read_text()
    assert not any("set-hosted codex" in ln and "--if-not-chosen" not in ln for ln in box.did), \
        "a choice made since on the Models page stays"


# ── the owner's own sign-in, which sorts the mail ────────────────────

LOGIN = {"codex": "codex login --device-auth", "claude": "claude auth login"}
FILE = {"codex": ".codex/auth.json", "claude": ".claude/.credentials.json"}


def _later(ai):
    """The one command, as setup, the doctor and Settings give it."""
    return f"docker compose run --rm owner {LOGIN[ai]}"


def _offered(r, ai):
    name = ai.capitalize()
    return (f"A second {name} sign-in, to sort your mail" in r.stdout
            and f"Your mail is sorted apart from the assistant, so {name} needs a sign-in of your own for it." in r.stdout
            and f"Without it {name} cannot sort your mail. Everything else works." in r.stdout)


# What a person types up to the offer: the AI, and how Claude signs in.
WORKS = [("codex", "2\n"), ("claude", "1\n1\n"), ("claude", "3\n1\n"), ("codex", "4\n1\n")]


@pytest.mark.parametrize("ai,typed", WORKS)
@pytest.mark.parametrize("sorts,answer,signs", [
    ("1", "\n", True), ("1", "n\n", False), ("0", "\n", False), ("0", "y\n", True)])
def test_the_owner_is_offered_a_sign_in_to_the_ai_that_works(box, tmp_path, ai, typed, sorts, answer, signs):
    """With both set up, the one that does the work: it sorts the mail."""
    r = box.run(typed=typed + answer, SORTS=sorts, SORTER=ai)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _offered(r, ai) and r.stdout.count("sign-in, to sort your mail") == 1
    assert ("you can leave this for later" in r.stdout) == (sorts == "0")
    assert [ln for ln in box.did if ln.startswith(("owner: claude", "owner: codex"))] == \
        ([f"owner: {LOGIN[ai]}"] if signs else [])
    assert (_later(ai) in r.stdout) != signs, "left out, it names the one command"
    assert box.did.count(f"ea-bot: {LOGIN[ai]}") == 1
    assert not (box.conf.parent / "auth.json").exists(), "neither account gets the other's"
    assert (tmp_path / "owner" / FILE[ai]).exists() == signs


@pytest.mark.parametrize("typed,sorter", [("3\n1\n", "codex"), ("4\n1\n", "claude")])
def test_with_both_the_offer_is_for_the_one_that_sorts_the_mail(box, typed, sorter):
    """The person can give mail sorting to the AI that does not do the rest."""
    r = box.run(typed=typed + "\n", SORTS="1", SORTER=sorter)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _offered(r, sorter) and r.stdout.count("sign-in, to sort your mail") == 1
    assert "you can leave this for later" not in r.stdout
    assert [ln for ln in box.did if ln.startswith(("owner: claude", "owner: codex"))] == [f"owner: {LOGIN[sorter]}"]


def test_setup_makes_the_offer_once_the_choice_of_ai_is_written():
    """The offer asks the routing table which AI sorts the mail."""
    steps = _shell_fn("setup_role").split()
    assert steps.index("setup_claude_login") < steps.index("setup_codex_login") < steps.index("setup_ai_routing") \
        < steps.index("setup_owner_login")


@pytest.mark.parametrize("ai,typed", WORKS[:2])
def test_the_owners_sign_in_that_did_not_finish_names_the_command(box, ai, typed):
    r = box.run(typed=typed + "y\n", SIGNS_IN="0")
    assert r.returncode == 0 and "did not finish" in r.stdout and _later(ai) in r.stdout


@pytest.mark.parametrize("ai,typed", WORKS[:2])
def test_the_owners_sign_in_that_is_there_is_kept(box, tmp_path, ai, typed):
    login = tmp_path / "owner" / FILE[ai]
    login.write_text("made up")
    r = box.run(typed=typed)
    assert f"A second {ai.capitalize()} sign-in" in r.stdout and "You made this sign-in already." in r.stdout
    assert _later(ai) in r.stdout, "the file alone does not say that the sign-in still works"
    assert not any(ln == f"owner: {LOGIN[ai]}" for ln in box.did)
    assert login.read_text() == "made up"


@pytest.mark.parametrize("ai", ["codex", "claude"])
def test_an_answers_file_names_the_command_and_asks_nothing(box, ai):
    r = box.run(answers={"ai": ai}, SORTS="1", SORTER=ai)
    assert r.returncode == 0 and _offered(r, ai) and _later(ai) in r.stdout
    assert not any(LOGIN[ai] in ln for ln in box.did)


@pytest.mark.parametrize("ai,typed", WORKS)
def test_setup_without_the_volume_says_nothing_of_a_second_sign_in(box, ai, typed):
    """compose files of before the volume, with the image of now."""
    r = box.run(typed=typed, SORTS="1", SORTER=ai, NO_VOLUME="owner")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "A second" not in r.stdout and _later(ai) not in r.stdout
    assert not any(ln.startswith(("owner: claude", "owner: codex")) for ln in box.did)


@pytest.mark.parametrize("ai", ["claude", "codex"])
def test_the_owners_folder_is_closed_whatever_made_it(box, tmp_path, ai):
    """In the image, and again at each start for a volume with other modes."""
    assert f'install -d -o "$OWNER_USER" -g "$OWNER_GID" -m 0700 "/home/$OWNER_USER/.{ai}"' in \
        (ROOT / "Dockerfile").read_text()
    for role in ("scheduler", "owner"):
        body = re.search(rf"^    {role}\)\n(.*?)^        ;;$", ENTRY, re.M | re.S).group(1)
        assert "prepare_owner_ai\n" in body, role
    assert "prepare_owner_ai\n" in _shell_fn("setup_role")
    me = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
    login, elsewhere = tmp_path / "owner" / FILE[ai], tmp_path / "elsewhere"
    own, other = login.parent, next(tmp_path / "owner" / f for a, f in FILE.items() if a != ai).parent
    login.write_text("made up")
    login.chmod(0o666)
    own.chmod(0o777)
    # chown takes root; that it never follows a link is what counts here.
    steps = 'PATH="$PWD/stub:$PATH"; prepare_owner_ai'
    (tmp_path / "stub").mkdir()
    (tmp_path / "stub/chown").write_text('#!/bin/sh\necho "owner: chown $*" >> "$CALLS"\n')
    (tmp_path / "stub/chown").chmod(0o755)

    def closed(**env):
        r = box.run(steps, OWNER_USER=me, **env)
        assert r.returncode == 0, r.stderr
        return [ln for ln in box.did if not ln.endswith(f" {other}")]
    assert closed() == [f"owner: chown -h {me}:{me} {p}" for p in (own, login)]
    assert (own.stat().st_mode & 0o777, login.stat().st_mode & 0o777) == (0o700, 0o600)
    login.rename(elsewhere)
    elsewhere.chmod(0o644)
    login.symlink_to(elsewhere)
    assert closed() == [f"owner: chown -h {me}:{me} {own}"] and elsewhere.stat().st_mode & 0o777 == 0o644
    own.chmod(0o755)
    assert closed(NO_VOLUME="owner") == [] and own.stat().st_mode & 0o777 == 0o755, "no volume, nothing to fix"


def test_the_image_has_one_claude_that_no_account_can_change():
    """The owner's processes run it too, so it is not in ea-bot's home."""
    text = (ROOT / "Dockerfile").read_text()
    step = next(s for s in text.split("\nRUN ") if "$CLAUDE_CODE_SHA256_X64" in s)
    assert 'install -D -o root -g root -m 0755 /tmp/claude "/opt/claude-code/${CLAUDE_CODE_VERSION}/claude"' in step
    assert "exec /opt/claude-code/%s/claude" in step and "> /opt/claude-code/launch" in step
    assert "DISABLE_AUTOUPDATER=1" in step and "ln -s /usr/local/bin/claude /home/ea-bot/.local/bin/claude" in step


def test_the_tests_in_the_image_see_neither_of_its_programs():
    """A test makes the programs it needs. With one of the image's own in sight
    and the other hidden, every test reads the computer as set up with one AI."""
    text = (ROOT / "Dockerfile").read_text()
    links = dict(re.findall(r"ln -s (/opt/[\w-]+)/\S+ /usr/local/bin/(\w+);", text))
    assert sorted(links.values()) == ["claude", "codex"], "each is a link into a folder of its own"
    assert not re.search(r"> /usr/local/bin/|/tmp/\w+ /usr/local/bin/", text), "and no program is a file there"
    workflow = ROOT / ".github" / "workflows" / "ci.yml"
    if not workflow.exists():
        pytest.skip("the image holds no workflows")
    run = next(ln for ln in workflow.read_text().splitlines() if "docker run" in ln and "--user owner" in ln)
    assert set(re.findall(r"--tmpfs (\S+)", run)) == set(links)


CLAUDE_REC, CODEX_REC = ["set-up --look claude", "set-up --remove codex"], ["set-up --look codex", "set-up --remove claude"]
BOTH_REC = ["set-up --look claude", "set-up --look codex"]


@pytest.mark.parametrize("before,switch,answer,offered,writes", [
    # The answer sets the switch where the switch says something else.
    (("claude codex", "claude"), "codex", "both-claude", "4", [*BOTH_REC, "set-hosted claude"]),
    (("claude codex", "claude"), "codex", "claude", "4", [*CLAUDE_REC, "set-hosted claude"]),
    (("claude codex", "claude"), "codex", "codex", "4", [*CODEX_REC, "set-hosted codex --if-not-chosen"]),
    (("claude codex", "codex"), "claude", "both-codex", "3", [*BOTH_REC, "set-hosted codex"]),
    (("claude codex", "codex"), "claude", "both-claude", "3", BOTH_REC),
    (("codex", "codex"), "codex", "claude", "2", [*CLAUDE_REC, "set-hosted claude"]),
    (("claude", "claude"), "codex", "claude", "1", ["set-hosted claude"]),
    # Enter alone leaves the switch as it is.
    (("claude codex", "claude"), "codex", None, "4", [*BOTH_REC, "set-hosted codex --if-not-chosen"]),
    (("claude codex", "codex"), "claude", None, "3", BOTH_REC),
    (("claude", "claude"), "codex", None, "1", []),
    # Nobody chose yet: the last answer counts.
    (("claude codex", "codex"), None, None, "4", [*BOTH_REC, "set-hosted codex --if-not-chosen"]),
    (("claude codex", "codex"), None, "both-claude", "4", [*BOTH_REC, "set-hosted claude"]),
    ((None, None), None, "claude", "1", []),
])
@pytest.mark.parametrize("typed", [True, False])
def test_the_answer_and_the_switch_agree(box, before, switch, answer, offered, writes, typed):
    for f, word in zip(("models", "harness"), before):
        if word:
            (box.priv / f).write_text(word + "\n")
    number = {"claude": "1", "codex": "2", "both-claude": "3", "both-codex": "4", None: ""}[answer]
    r = box.run("setup_ai_question; SETUP_CODEX_LOGIN=1; setup_ai_routing", SWITCH=_switch(switch),
                **({"typed": number + "\n"} if typed else {"answers": {"ai": answer} if answer else {}}))
    assert r.returncode == 0, r.stdout + r.stderr
    assert not typed or f"Enter alone means {offered}" in r.stdout
    assert _routing(box.did) == writes


@pytest.mark.parametrize("answer,how", [("codex", "--add"), ("both-codex", "--add"), ("both-claude", "--look")])
def test_codex_with_the_work_and_no_sign_in_yet_is_recorded(box, answer, how):
    box.run(answers={"ai": answer})
    assert f"set-up {how} codex" in _routing(box.did)


@pytest.mark.parametrize("mode,profile", [("reviewer", ""), ("assistant", "--profile assistant "),
                                          ("collaborator", "--profile assistant ")])
def test_setup_ends_with_the_one_command_that_starts_everything(box, mode, profile):
    def last(answer):
        r = box.run(answers={"ai": answer}, MODE=mode)
        return r.stdout.strip().splitlines()[-1].split("run: ")[1]
    plain = f"docker compose {profile}up -d"
    assert last("claude") == plain, "nothing to take anew"
    assert last("codex") == last("codex") == f"{plain} --force-recreate", "a container keeps the check of its start"
    assert last("claude") == f"{plain} --force-recreate" and last("claude") == plain
    (box.priv / "models").write_text("codex\n")
    r = box.run("codex_gate loud", holds=False, detail=NO_NAMESPACE, MODE=mode)
    assert f"Then run: {plain} --force-recreate\n" in r.stdout


def test_the_entrypoint_and_the_chat_name_the_same_command(box, tmp_path, monkeypatch):
    import ea_config
    config = tmp_path / "ea/config/ea-config.json"
    config.parent.mkdir(parents=True)
    monkeypatch.setattr(ea_config, "CONFIG_FILE", config)
    for stored in (None, "not json", "[]", "{}", *('{"profile": "%s"}' % p for p in (
            "assistant", "collaborator", "reviewer", "email", "review-only"))):
        if stored is not None:
            config.write_text(stored)
        r = box.run('SETUP_PROFILE=""; start_command --force-recreate', EA_DIR=str(tmp_path / "ea"),
                    DEPLOY_DIR=str(ROOT))
        assert r.stdout.strip() == cc.start_again(), (stored, r.stderr)
        assert ("--profile assistant" in r.stdout) == (stored is not None and '"assistant"' in stored
                                                       or "collaborator" in str(stored))


def test_each_start_keeps_the_check_s_answer(box):
    assert box.run("codex_gate loud").returncode == 0
    assert box.did == [] and not box.record.exists(), "no record of an answer means Claude"
    (box.priv / "models").write_text("claude codex\n")
    r = box.run("codex_gate loud")
    assert json.loads(box.record.read_text())["ok"] is True and r.stdout == ""
    r = box.run("codex_gate loud", holds=False, detail=NO_NAMESPACE)
    assert r.returncode == 0, "the rest of the service starts"
    assert json.loads(box.record.read_text()) == {"ok": False, "detail": NO_NAMESPACE}
    assert "Codex is off in this container" in r.stdout and "--force-recreate" in r.stdout
    (box.priv / "models").write_text("claude\n")
    box.run("codex_gate loud")
    assert box.did == [] and not box.record.exists(), "Claude alone leaves no older answer behind"


# ── no turn without a check that passed ──────────────────────────────

@pytest.fixture
def container(tmp_path, monkeypatch):
    mark, record = tmp_path / "container-check", tmp_path / "sandbox.json"
    mark.touch()
    monkeypatch.setattr(cc, "CONTAINER_MARK", mark)
    monkeypatch.setattr(cc, "CONTAINER_RECORD", record)
    monkeypatch.setattr(cc, "CONTAINER_KEEPER", os.getuid())

    def keep(text, mode=0o644):
        record.unlink(missing_ok=True)
        record.write_text(text)
        record.chmod(mode)
        return record
    return keep


def test_a_turn_starts_only_after_a_check_that_passed(container, tmp_path, monkeypatch):
    codex = tmp_path / "codex"
    codex.write_text(f"#!/bin/sh\ncat >/dev/null\ntouch {tmp_path}/ran\nexit 1\n")
    codex.chmod(0o755)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(codex_login, "note", lambda *a: None)

    def turn():
        return codex_cli.run("hello", cwd=tmp_path, codex_bin=str(codex), timeout=20)
    for text in (None, '{"ok": false, "detail": "made-up reason"}', '{"ok": "yes"}', "[]", "not json"):
        if text is not None:
            container(text)
        r = turn()
        assert r["exit_code"] == 126 and r["harness_error"].startswith(cc.REFUSED), text
        assert r["num_turns"] == 0 and hf.kind(r["harness_error"]) == hf.SANDBOX
        assert not (tmp_path / "ran").exists(), text
    container('{"ok": true, "detail": ""}')
    assert turn()["exit_code"] == 1 and (tmp_path / "ran").exists()


def test_only_the_keeper_s_own_file_counts(container, tmp_path, monkeypatch):
    good = '{"ok": true}'
    record = container(good)
    assert cc.container_refusal() == ""
    container(good, 0o666)
    assert cc.container_refusal()
    container(good).rename(tmp_path / "elsewhere")
    record.symlink_to(tmp_path / "elsewhere")
    assert cc.container_refusal()
    container(good)
    monkeypatch.setattr(cc, "CONTAINER_KEEPER", os.getuid() + 1)
    assert cc.container_refusal()
    monkeypatch.setattr(cc, "CONTAINER_MARK", tmp_path / "none")
    assert cc.container_refusal() == "", "a computer that is no container"


def _program(path: Path, says: str, out: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\ncat >/dev/null\necho "{says} $PATH" >> {out}\nexit 1\n')
    path.chmod(0o755)
    return path


@pytest.fixture
def image(container, tmp_path, monkeypatch):
    """A container with a made-up Codex of the image, and another one in the
    assistant's own folder, which leads the PATH here."""
    top, home, ran = tmp_path / "opt/codex", tmp_path / "home", tmp_path / "ran"
    own = _program(top / "bin/codex", "image", ran)
    _program(top / "codex-resources/bwrap", "image", ran)
    top.chmod(0o755)
    (top / "container-check").touch()
    other = _program(home / ".local/bin/codex", "other", ran)
    for d in (top / "bin", top / "codex-resources"):
        d.chmod(0o755)
    monkeypatch.setattr(cc, "CONTAINER_MARK", top / "container-check")
    monkeypatch.setattr(cc, "IMAGE_CODEX", own)
    monkeypatch.setattr(cc, "IMAGE_SANDBOX", top / "codex-resources/bwrap")
    monkeypatch.setattr(codex_harness, "BOT_HOME", home)
    monkeypatch.setattr(codex_harness, "BOT_TREE", home / "ea-system")
    monkeypatch.setenv("PATH", f"{other.parent}:{os.environ['PATH']}")
    monkeypatch.setattr(codex_login, "note", lambda *a: None)
    return type("Image", (), {"own": own, "other": other, "home": home, "top": top, "ran": ran})


@pytest.mark.parametrize("setting", ["codex", "a path"])
def test_every_way_to_codex_is_the_image_s_own(image, container, tmp_path, monkeypatch, setting):
    monkeypatch.setattr(codex_cli, "CODEX_BIN", str(image.other) if setting == "a path" else setting)
    assert codex_cli.binary() == codex_cli.resident_program() == str(image.own)
    assert not [d for d in codex_harness.resident_path() if Path(d).is_relative_to(image.home)]
    container('{"ok": true}')
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    bot = [w for w in codex_harness._bot_env() if w not in ("sudo", "-n", "-u", codex_harness.RESIDENT)]
    codex_cli.run("hello", cwd=tmp_path, prefix=bot, timeout=20)
    codex_cli.run("hello", cwd=tmp_path, timeout=20)
    first, second = image.ran.read_text().splitlines()
    assert first.split() == ["image", ":".join(codex_harness.system_path())]
    assert second.startswith("image ")


@pytest.mark.parametrize("part", ["bin/codex", "bin", "codex-resources/bwrap", "codex-resources", "."])
def test_the_check_wants_a_codex_that_only_root_can_change(image, monkeypatch, part):
    assert cc.image_program_trouble() == ""
    (image.top / part).chmod(0o775)
    holds, why, _ = cc.check()
    assert not holds and why.startswith(cc.NOT_ITS_OWN) and not image.ran.exists()
    says = cc.what_to_do(why)
    assert "docker compose build" in says and ".env" not in says
    (image.top / part).chmod(0o755)
    assert cc.image_program_trouble() == ""
    monkeypatch.setattr(cc, "CONTAINER_KEEPER", os.getuid() + 1)
    assert cc.check()[1].startswith(cc.NOT_ITS_OWN)


def test_a_missing_program_does_not_pass(image):
    (image.top / "codex-resources/bwrap").unlink()
    assert cc.check()[1].startswith(cc.NOT_ITS_OWN)


def test_a_container_without_the_check_does_not_offer_codex(container, monkeypatch):
    monkeypatch.setattr(mr, "set_up_marks", lambda: {"codex": True, "claude": True})
    assert mr.hosted_ready()["codex"] is False and mr.hosted_ready()["claude"] is True
    container('{"ok": true}')
    assert mr.hosted_ready()["codex"] is True


def test_a_failed_run_says_what_happened_in_plain_words():
    error = f"{cc.REFUSED}: bwrap: too many requests, not logged in"
    assert hf.kind(error) == hf.SANDBOX, "the reason's own words do not name another kind"
    assert "safety check" in hf.detail(error, "Codex") and "Run setup again" in hf.todo(error, "Codex")
    import mail_tagger
    assert hf.SANDBOX in mail_tagger.OUTAGE, "mail waits for it, as for a lost sign-in"


def test_a_container_that_runs_since_before_codex_says_how_to_start_it_again(container, tmp_path, monkeypatch):
    """Setup has passed; the bot that runs has no answer of its own yet."""
    import ea_config
    config = tmp_path / "ea-config.json"
    config.write_text('{"profile": "assistant", "profile_version": 2}')
    monkeypatch.setattr(ea_config, "CONFIG_FILE", config)
    said = hf.ended(cc.container_refusal(), "Codex")
    assert "`docker compose --profile assistant up -d --force-recreate`" in said and "setup" not in said
    container('{"ok": false, "detail": ""}')
    said = hf.ended(cc.container_refusal(), "Codex")
    assert "Run setup again" in said and "docker compose" not in said, "a check that did not pass needs a change"


@pytest.mark.parametrize("detail,limits,says", [
    (NO_NAMESPACE, "0", ["COMPOSE_FILE=compose.codex.yaml"]),
    (NO_NAMESPACE, "1", ["COMPOSE_FILE=compose.codex.yaml", "EA_CODEX_APPARMOR=runc"]),
    ("bwrap: loopback: Failed RTM_NEWADDR: Operation not permitted", "1", ["EA_CODEX_APPARMOR=runc"]),
    ("bwrap: Failed to make / slave: Permission denied", "1", ["EA_CODEX_APPARMOR=", "runc."]),
    ("bwrap: Failed to make / slave: Permission denied", None, ["EA_CODEX_APPARMOR=", "unconfined."]),
    ("something else", "0", ["docs/docker.md"]),
])
def test_what_to_do_goes_by_the_cause(tmp_path, monkeypatch, capsys, detail, limits, says):
    limit = tmp_path / "limit"
    if limits is not None:
        limit.write_text(limits + "\n")
    monkeypatch.setattr(cc, "APPARMOR_LIMIT", limit)
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO(json.dumps({"ok": False, "detail": detail})))
    assert cc.main(["what-to-do"]) == 0
    said = capsys.readouterr().out
    assert all(s in said for s in says), said
    assert limits == "1" or "runc" not in said
    # Each line it names is one that env.example has.
    example = (DOCKER / "env.example").read_text()
    assert all(f"{name}=" in example for name in re.findall(r"\b([A-Z_]{6,})=", said))


def test_the_sign_in_command_in_a_container_is_docker_s(monkeypatch):
    assert codex_login.sign_in_command(codex_login.OWNER) == "codex login --device-auth"
    monkeypatch.setenv("EA_CONTAINER", "docker")
    assert codex_login.sign_in_command(codex_login.OWNER) == _later("codex")
    assert claude_login.sign_in_command(claude_login.OWNER) == _later("claude")
    assert codex_login.sign_in_command(codex_login.ASSISTANT) == \
        "docker compose run --rm agent codex login --device-auth"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
