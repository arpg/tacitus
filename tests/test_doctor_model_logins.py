"""The doctor asks for a sign-in for each hosted model that is set up here,
and for no other: Claude alone, Codex alone and both. Every answer of the
two accounts is a fake; no model, no sudo and no network."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
import claude_cli  # noqa: E402
import codex_harness  # noqa: E402,F401 -- before a test says the platform is another one
import codex_login as cl  # noqa: E402
import model_routing  # noqa: E402

HOME = Path("/home/ea-bot")


@pytest.fixture
def look(monkeypatch, tmp_path):
    """look(up, ...) -> {row name: row} of check_model_logins. `claude` is
    ea-bot's Claude login; `codex` is {account: state}; `sorts` is whether
    the owner's own Codex sorts the mail; `owner_claude` is the owner's
    own Claude login, and `lost` the models that only a sign-out took out."""
    spec = importlib.util.spec_from_file_location("ea_doctor_for_logins", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    monkeypatch.setattr(sys, "platform", "linux")

    def run(up, *, claude=True, codex=None, sorts=False, starts=True, owner_has=True, probe=None, versions=None,
            owner_claude=True, lost=()):
        states = {cl.ASSISTANT: cl.SIGNED_IN, cl.OWNER: cl.SIGNED_IN, **(codex or {})}

        def as_bot(*cmd):
            out = '{"loggedIn": %s}' % ("true" if claude else "false") if "auth" in cmd else "no\n"
            return subprocess.CompletedProcess(cmd, 0, out, "")
        monkeypatch.setattr(doctor, "_as_ea_bot", as_bot)
        monkeypatch.setattr(model_routing, "watched", lambda home=None: [*up, *lost])
        monkeypatch.setattr(model_routing, "set_up_marks", lambda: {"claude": "claude" in up, "codex": "codex" in up})
        monkeypatch.setattr(claude_cli, "owner_signed_in", lambda: owner_claude)
        monkeypatch.setattr(cl, "program_version", lambda account: (
            (versions or {}).get(account, "codex-cli 1.2.3") if starts else ""))
        monkeypatch.setattr(cl, "state", lambda account: states[account])
        monkeypatch.setattr(cl, "owner_used", lambda: sorts)
        real = cl.command
        monkeypatch.setattr(cl, "command", lambda account: (
            (["/opt/made-up/codex"] if owner_has else [], None) if account == cl.OWNER else real(account)))
        doctor.RESULTS.clear()
        if probe is None:
            doctor.check_model_logins(HOME, tmp_path)
        else:
            asked = []

            def answer(cmd, **kw):
                asked.append(cmd)
                out, rc = probe["owner" if "--as-owner" in cmd else "assistant"]
                return subprocess.CompletedProcess(cmd, rc, out, "")
            monkeypatch.setattr(doctor.subprocess, "run", answer)
            monkeypatch.delenv("EA_CODEX_CLI", raising=False)
            doctor.check_codex_probe()
            run.asked = asked
        return {r["name"]: r for r in doctor.RESULTS}
    yield run


def _bad(rows):
    return {n: r["status"] for n, r in rows.items() if r["status"] != "PASS"}


def test_codex_alone_asks_nothing_about_claude(look):
    rows = look(["codex"], claude=False)
    assert not _bad(rows) and set(rows) == {"ea-bot: Codex program", "ea-bot: Codex login"}


def test_claude_alone_asks_nothing_about_codex(look):
    rows = look(["claude"], codex={cl.ASSISTANT: cl.SIGNED_OUT, cl.OWNER: cl.SIGNED_OUT}, sorts=True)
    assert not _bad(rows) and set(rows) == {"ea-bot: .local/bin/claude", "ea-bot: Claude login"}


def test_with_both_each_is_asked_and_only_the_lost_one_fails(look):
    assert not _bad(look(["claude", "codex"]))
    for up, lost in ((["claude", "codex"], []), (["claude"], ["codex"])):
        rows = look(up, codex={cl.ASSISTANT: cl.SIGNED_OUT}, lost=lost)
        assert _bad(rows) == {"ea-bot: Codex login": "FAIL"}
        fix = rows["ea-bot: Codex login"]["fix"]
        assert "login --device-auth" in fix and "set-up --remove codex" in fix, "the way for a person with Claude only"
    rows = look(["claude", "codex"], claude=False)
    assert _bad(rows) == {"ea-bot: Claude login": "FAIL"}
    assert "set-up --remove claude" in rows["ea-bot: Claude login"]["fix"], "the way for a person with Codex only"


def test_the_fix_does_not_offer_to_drop_the_only_model(look):
    assert "--remove" not in look(["claude"], claude=False)["ea-bot: Claude login"]["fix"]


@pytest.mark.parametrize("state", [cl.SIGNED_OUT, cl.REFUSED])
def test_a_lost_codex_login_names_the_account_and_the_command(look, state):
    row = look(["codex"], codex={cl.ASSISTANT: state})["ea-bot: Codex login"]
    assert row["status"] == "FAIL" and "ea-bot's Codex is signed out" in row["detail"]
    assert row["fix"].startswith("cd / && sudo -u ea-bot ") and row["fix"].endswith("login --device-auth")


def test_the_owners_own_login_counts_only_where_it_sorts_the_mail(look):
    lost = {cl.OWNER: cl.SIGNED_OUT}
    assert "your Codex login" not in look(["codex"], codex=lost)
    row = look(["codex"], codex=lost, sorts=True)["your Codex login"]
    assert row["status"] == "FAIL" and row["fix"] == "codex login --device-auth"
    assert "no mail is sorted" in row["detail"]
    row = look(["claude", "codex"], codex=lost, sorts=True)["your Codex login"]
    assert row["status"] == "WARN" and "Claude sorts your mail" in row["detail"]
    row = look(["claude", "codex"], codex=lost, sorts=True, owner_claude=False)["your Codex login"]
    assert row["status"] == "FAIL" and "no mail is sorted" in row["detail"], "your own Claude is signed out too"
    assert "Claude" not in " ".join(map(str, look(["codex"], codex=lost, sorts=True).values()))


@pytest.mark.parametrize("picked", ["codex", "claude codex", None])
def test_the_docker_install_says_what_the_missing_second_sign_in_costs(look, monkeypatch, tmp_path, picked):
    """The person may leave it out, so it is never a FAIL; the row names the
    one command that setup names."""
    command = "docker compose run --rm owner codex login --device-auth"
    monkeypatch.setenv("EA_CONTAINER", "docker")
    monkeypatch.setenv("EA_MODELS_FILE", str(tmp_path / "models"))
    if picked:
        (tmp_path / "models").write_text(picked + "\n")
    monkeypatch.setattr(cl, "owner_left_out", lambda: True)
    monkeypatch.setattr(cl, "sorts_mail", lambda: True)
    rows = look(["codex"], codex={cl.OWNER: cl.SIGNED_OUT})
    assert "your Codex login" not in rows
    row = rows["codex: sorting mail"]
    assert row["status"] == "WARN" and "no mail is sorted" in row["detail"] and row["fix"] == command
    assert "codex: sorting mail" not in look(["claude", "codex"]), "Claude sorts it"
    monkeypatch.setattr(cl, "sorts_mail", lambda: False)    # mail sorting is off
    row = look(["codex"]).get("codex: sorting mail")
    assert row["status"] == "INFO" and "cannot sort your mail" in row["detail"] and command in row["detail"]
    assert "codex: sorting mail" not in look(["claude", "codex"]), "Claude does the work"
    monkeypatch.setattr(model_routing, "hosted_default", lambda routing=None: "codex")
    assert "codex: sorting mail" in look(["claude", "codex"]), "setup offers it here too"
    monkeypatch.setattr(cl, "owner_left_out", lambda: False)
    assert "codex: sorting mail" not in look(["codex"])


@pytest.mark.parametrize("on", [True, False])
def test_the_docker_install_says_the_same_of_claude(look, monkeypatch, tmp_path, on):
    import claude_login
    import codex_confined
    command = "docker compose run --rm owner claude auth login"
    monkeypatch.setenv("EA_CONTAINER", "docker")
    monkeypatch.setattr(claude_login, "sorts_mail", lambda: on)
    monkeypatch.setattr(claude_login, "owner_left_out", lambda: True)
    monkeypatch.setattr(codex_confined, "in_image", lambda: False)
    assert "claude: sorting mail" not in look(["claude"]), "a computer that is no container"
    monkeypatch.setattr(codex_confined, "in_image", lambda: True)
    row = look(["claude"])["claude: sorting mail"]
    if on:
        assert row["status"] == "WARN" and "no mail is sorted" in row["detail"] and row["fix"] == command
    else:
        assert row["status"] == "INFO" and "cannot sort your mail" in row["detail"] and command in row["detail"]
    assert "claude: sorting mail" in look(["claude", "codex"]), "Claude does the work"
    monkeypatch.setattr(model_routing, "hosted_default", lambda routing=None: "codex")
    assert ("claude: sorting mail" in look(["claude", "codex"])) == on, "Codex does the work"
    assert "claude: sorting mail" not in look(["codex"])


@pytest.mark.parametrize("signed_in,status", [(True, "PASS"), (False, "FAIL"), (None, "WARN")])
def test_the_docker_install_checks_the_claude_that_sorts_the_mail(look, monkeypatch, signed_in, status):
    import claude_login
    import codex_confined
    monkeypatch.setenv("EA_CONTAINER", "docker")
    monkeypatch.setattr(codex_confined, "in_image", lambda: True)
    monkeypatch.setattr(claude_login, "owner_left_out", lambda: False)
    monkeypatch.setattr(claude_login, "state", lambda account: (signed_in, None))
    monkeypatch.setattr(claude_login, "owner_used", lambda: False)
    assert "your Claude login" not in look(["claude"])
    monkeypatch.setattr(claude_login, "owner_used", lambda: True)
    row = look(["claude"])["your Claude login"]
    assert row["status"] == status
    if signed_in:
        monkeypatch.setattr(claude_login, "owner_refused", lambda: True)
        row = look(["claude"])["your Claude login"]
        assert row["status"] == "WARN" and "refused" in row["detail"]
    assert "docker compose run --rm owner claude auth login" in row["fix"]


def test_a_codex_that_is_not_kept_current_gets_the_one_command(look, monkeypatch):
    import update_status
    said = {"mode": "layout", "channel": "stable"}
    monkeypatch.setattr(update_status, "load_status", lambda private: said)
    assert not _bad(look(["codex"]))
    said["codex"] = {"version": "1.2.3", "why": "Codex 1.3.0 was not put in: made up"}
    row = look(["codex"])["ea-bot: Codex program"]
    assert row["status"] == "WARN" and "made up" in row["detail"] and row["fix"].endswith("deploy/enable-codex.sh")
    del said["codex"]
    newer = {cl.ASSISTANT: "codex-cli 1.2.3", cl.OWNER: "codex-cli 1.10.0"}
    assert not _bad(look(["codex"], versions=newer)), "the next update run brings it"
    for off in ({"channel": "off"}, {"mode": "checkout"}):
        monkeypatch.setattr(update_status, "load_status", lambda private: {**said, **off})
        row = look(["codex"], versions=newer)["ea-bot: Codex program"]
        assert row["status"] == "WARN" and "1.10.0" in row["detail"] and row["fix"].endswith("deploy/enable-codex.sh")
        assert not _bad(look(["codex"]))


def test_a_codex_that_does_not_start_or_is_not_there_is_named(look):
    row = look(["codex"], starts=False)["ea-bot: Codex program"]
    assert row["status"] == "FAIL" and "deploy/enable-codex.sh" in row["fix"]
    row = look(["codex"], codex={cl.OWNER: cl.UNKNOWN}, sorts=True, owner_has=False)["your Codex login"]
    assert row["status"] == "FAIL" and "install Codex" in row["fix"]


def test_no_answer_is_no_failure(look):
    assert _bad(look(["codex"], codex={cl.ASSISTANT: cl.UNKNOWN})) == {"ea-bot: Codex login": "WARN"}


@pytest.mark.parametrize("picked, claude, codex", [
    (None, True, True), ("claude codex", True, True), ("made up", True, True),
    ("claude", True, False), ("codex", False, True)])
def test_no_model_at_all_is_one_failure_that_says_how_to_add_one(look, monkeypatch, tmp_path, picked, claude, codex):
    """One command for each model; only the one the person picked in setup."""
    answer = tmp_path / "models"
    monkeypatch.setenv("EA_MODELS_FILE", str(answer))
    if picked:
        answer.write_text(picked + "\n")
    rows = look([])
    assert len(rows) == 1 and _bad(rows) == {"ea-bot: a model to answer with": "FAIL"}
    fix = next(iter(rows.values()))["fix"]
    assert ("Claude" in fix, "Codex" in fix) == (claude, codex)
    assert (f"bash {ROOT}/scripts/install/ea-bot-token.sh" in fix) is claude
    assert (f"bash {ROOT}/deploy/enable-codex.sh" in fix) is codex


def test_a_computer_that_shows_no_model_counts_as_none(monkeypatch):
    """With no record and no program found, model_routing.set_up names every
    model, since it knows nothing; the doctor does not ask for each login."""
    spec = importlib.util.spec_from_file_location("ea_doctor_for_none", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    monkeypatch.setattr(model_routing, "set_up_marks", lambda: {})
    found = dict.fromkeys(model_routing.REGISTRY, (False, True))
    monkeypatch.setattr(model_routing, "_program_and_login", lambda home: found)
    assert doctor._models_watched() == []
    found["codex"] = (True, True)
    assert doctor._models_watched() == ["codex"]
    found["codex"] = (True, False)
    monkeypatch.setattr(model_routing, "_own_copy", lambda home, model: True)
    assert doctor._models_watched() == ["codex"], "signed out, and its login row says so"

    def unread():
        raise model_routing.SetUpUnread("made up")
    monkeypatch.setattr(model_routing, "set_up_marks", unread)
    assert doctor._models_watched() is None


def test_the_probe_proves_each_account_that_has_work(look):
    good = ("OK", 0)
    rows = look(["codex"], sorts=True, probe={"assistant": good, "owner": good})
    assert not _bad(rows) and set(rows) == {"codex probe", "codex probe (your own account)"}
    assert look.asked[0][:4] == ["sudo", "-n", "-u", "ea-bot"], "the assistant's account, not the owner's"
    assert set(look(["codex"], probe={"assistant": good, "owner": good})) == {"codex probe"}


def test_a_probe_says_which_account_is_signed_out(look):
    lost, good = ("401 Unauthorized: not logged in", 1), ("OK", 0)
    rows = look(["codex"], sorts=True, probe={"assistant": lost, "owner": good})
    assert _bad(rows) == {"codex probe": "FAIL"} and "sudo -u ea-bot" in rows["codex probe"]["fix"]
    rows = look(["codex"], sorts=True, probe={"assistant": good, "owner": lost})
    assert _bad(rows) == {"codex probe (your own account)": "FAIL"}
    assert rows["codex probe (your own account)"]["fix"] == "codex login --device-auth"


def test_a_limit_met_by_the_probe_is_no_failure_and_no_sign_out(look):
    row = look(["codex"], probe={"assistant": ("You've hit your usage limit", 1)})["codex probe"]
    assert row["status"] == "WARN" and "login" not in row["fix"]


def test_the_probe_has_nothing_to_prove_without_codex(look):
    row = look(["claude"], probe={})["codex probe"]
    assert row["status"] == "WARN" and "not set up" in row["detail"] and look.asked == []
