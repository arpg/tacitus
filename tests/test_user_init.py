"""scripts/install/user_init.py --chat: the Slack path writes no ea-config.json, the web
path writes a chat block that ea_config.get_chat reads back, and no other platform is
offered."""
import builtins
import json
import os
import signal
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts" / "install"))
sys.path.insert(0, str(ROOT / "preprocessor"))

import ea_config  # noqa: E402
import setup_questions as Q  # noqa: E402
import user_init  # noqa: E402


@pytest.fixture(autouse=True)
def _no_pip(monkeypatch):
    """A Slack answer installs Slack's packages when they are missing
    (install_plan.ensure_slack); here pip is never run."""
    monkeypatch.setattr(user_init.install_plan, "pip_run", lambda cmd: 0)


@pytest.fixture(autouse=True)
def _mail_can_be_sorted(monkeypatch):
    """The mail sorting question is not asked on a Mac where Claude would
    sort (test_setup_mail_sorting.py has that case). Here it is asked on
    every computer."""
    monkeypatch.setattr(user_init, "mac_claude_sorts", lambda: False)


ANSWERS = {
    "Full name": "Test User",
    "Primary work email": "test@example.edu",
    "Graph auth method": "4",
    "Set up Google Calendar now": "n",
    "Run writing style analysis": "n",
}


def _run(monkeypatch, ea_dir, *extra):
    def fake_input(p=""):
        for key, val in ANSWERS.items():
            if key in p:
                return val
        return ""
    monkeypatch.setattr(builtins, "input", fake_input)
    monkeypatch.setattr(user_init, "detect_system_timezone",
                        lambda: "America/Denver")
    monkeypatch.setattr(sys, "argv",
                        ["scripts/install/user_init.py", "--ea-dir", str(ea_dir), *extra])
    user_init.main()


def test_a_slack_choice_is_written_over_the_templates_web_chat(monkeypatch, tmp_path):
    """The template's chat block names the web chat, so a Slack choice on a
    fresh tree writes Slack; a file with no chat block already means Slack
    and is left as it is."""
    _run(monkeypatch, tmp_path, "--chat", "slack")
    assert (tmp_path / "config" / "user-profile.json").exists()
    assert ea_config.get_chat(tmp_path / "config" / "ea-config.json")["frontend"] == "slack"
    template = json.loads((ROOT / "config" / "ea-config.json").read_text())
    assert template["chat"]["frontend"] == "web"
    other = tmp_path / "other"
    (other / "config").mkdir(parents=True)
    (other / "config" / "ea-config.json").write_text(json.dumps({"profile": "assistant"}))
    user_init.use_ea_dir(other)
    assert ea_config.get_chat(other / "config" / "ea-config.json")["frontend"] == "slack"
    assert user_init.frontend_now() == "slack" and user_init.chat_block("slack") is None
    (other / "config" / "ea-config.json").unlink()
    assert user_init.frontend_now() == "web", "no file yet: the template setup.sh would copy"
    assert user_init.chat_block("slack") == {"frontend": "slack"}
    lines = (ROOT / "docs" / "SETUP.md").read_text()
    assert "an absent `chat` block means Slack" in lines
    assert "The template's `chat` block names the web chat" in lines


def test_the_wizard_ends_with_the_setup_pages_list(monkeypatch, tmp_path, capsys):
    """The wizard's last step prints the steps the setup page ends with
    (owner_steps.page_steps) for the install's mode, platform, chat
    platform, Drive accounts and Outlook sign-in, as owner_steps renders
    them; none of the old hand-made list is left."""
    import owner_steps
    import setup_web
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "user-profile.json").write_text(json.dumps({
        "name": "Robin Vale", "email": "robin@quill.example",
        "drive_accounts": ["robin@quill.example"]}))
    (tmp_path / ".env").write_text("GRAPH_AUTH_METHOD=device_code\n"
                                   "GRAPH_CLIENT_ID=00000000-1111-2222-3333-444444444444\n")
    env = {"GRAPH_AUTH_METHOD": "device_code",
           "GRAPH_CLIENT_ID": "00000000-1111-2222-3333-444444444444"}
    monkeypatch.setenv("EA_HARNESS_FILE", str(tmp_path / "no-harness"))
    for mode, chat, wants, gone in (("assistant", "web", "drive-chat", "slack-app"),
                                    ("collaborator", "slack", "slack-app", "drive-terminal"),
                                    ("reviewer", "web", "drive-terminal", "drive-chat")):
        (cfg / "ea-config.json").write_text(json.dumps({"profile": mode, "profile_version": 2,
                                                        "chat": {"frontend": chat}}))
        _run(monkeypatch, tmp_path, "--phase", "summary")
        out = capsys.readouterr().out
        ctx = user_init.context()
        steps = owner_steps.page_steps(ctx, sys.platform, env)
        assert steps == setup_web.next_steps(ctx, env=env), "the page's own list"
        assert owner_steps.render_page(steps) in out, mode
        ids = [s["id"] for s in steps]
        assert wants in ids and gone not in ids, (mode, ids)
        assert f"./scripts/install/setup.sh --profile {mode}" in out
        assert "python3 preprocessor/drive_client.py setup --email robin@quill.example" in out
        for stale in ("7 AM", "every 15 min", "MCP connectors", "systemd service",
                      "--model sonnet", "Setup Complete"):
            assert stale not in out, (mode, stale)


WEB_HOST, WEB_LOGIN = "host.tail0000.ts.net", "owner@example.test"
WEB_URL = f"https://{WEB_HOST}:8444/chat"


def _web_of(tmp_path) -> dict:
    return ea_config.get_chat(tmp_path / "config" / "ea-config.json")


def test_the_web_chat_is_the_default_choice_and_writes_its_block(monkeypatch, tmp_path, capsys):
    """A fresh assistant run offers the web chat first: Enter takes it, and
    the chat block gets the web block's port and base path; the phases
    after it ask no Slack token."""
    _run(monkeypatch, tmp_path)
    data = json.loads((tmp_path / "config" / "ea-config.json").read_text())
    assert "quiet_hours" in data, "the template's keys come along"
    chat = _web_of(tmp_path)
    assert (chat["frontend"], chat["shadow"]) == ("web", "")
    assert (chat["web"]["port"], chat["web"]["base_path"]) == (8470, "/chat")
    assert chat["web"]["public_url"] == "" and chat["web"]["tailscale_login"] == ""
    out = capsys.readouterr().out
    assert "Phase 7b: Chat Platform" in out and "--- Web chat ---" in out
    # the line for this platform: the private socket on Linux, the loopback port on a Mac, with the reason
    assert user_init.WEB_SERVE_LINE in out and user_init.owner_steps.WEB_SERVE_WHY[user_init.owner_steps.platform_name(sys.platform)] in out
    assert "Slack Bot Token" not in out


def test_chat_web_flags_write_the_address_and_the_login(monkeypatch, tmp_path, capsys):
    _run(monkeypatch, tmp_path, "--chat", "web", "--web-host", WEB_HOST + ".",
         "--web-login", WEB_LOGIN)
    web = _web_of(tmp_path)["web"]
    assert (web["public_url"], web["tailscale_login"], web["port"], web["base_path"]) == \
        (WEB_URL, WEB_LOGIN, 8470, "/chat")
    assert "Slack Bot Token" not in capsys.readouterr().out
    for bad in (("--web-host", "https://host.example"), ("--web-login", "no-at-sign")):
        with pytest.raises(SystemExit):
            _run(monkeypatch, tmp_path / "bad", "--chat", "web", *bad)
    with pytest.raises(SystemExit):
        _run(monkeypatch, tmp_path / "bad", "--chat", "slack", "--web-host", WEB_HOST)
    assert not (tmp_path / "bad").exists()


def test_the_chat_phase_from_an_answers_file(monkeypatch, tmp_path, capsys):
    """/setup writes answers-chat.json and runs the chat phase: the web
    block is written into the chat block ea-config.json has, keeping its
    other keys, and the auth phase then asks no Slack token. Choosing
    Slack later sets the frontend and keeps the rest; no third platform
    is a choice."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "ea-config.json").write_text(json.dumps({"profile": "assistant", "quiet_hours": {},
                                                    "chat": {"frontend": "slack",
                                                             "kept": {"any": "key"}}}))
    answers = tmp_path / "answers-chat.json"
    answers.write_text(json.dumps({"chat-platform": "web", "web-chat-host": WEB_HOST,
                                   "web-chat-login": WEB_LOGIN}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "chat")
    data = json.loads((cfg / "ea-config.json").read_text())
    assert data["profile"] == "assistant" and "quiet_hours" in data
    assert data["chat"]["kept"] == {"any": "key"}
    assert data["chat"]["web"] == {"port": 8470, "base_path": "/chat", "public_url": WEB_URL,
                                   "tailscale_login": WEB_LOGIN}
    auth = tmp_path / "answers-auth.json"
    auth.write_text(json.dumps({"graph-auth-method": "skip", "google-calendar-now": False}))
    _run_answers(monkeypatch, tmp_path, auth, "--phase", "auth")
    assert "slack-bot-token" not in user_init.ANSWERS_USED
    assert "--- Web chat ---" in capsys.readouterr().out
    # the next run offers what is there
    ctx = user_init.context()
    assert (ctx["chat_choice"], ctx["web_host"], ctx["web_login"]) == ("web", WEB_HOST, WEB_LOGIN)
    answers.write_text(json.dumps({"chat-platform": "zulip"}))
    with pytest.raises(SystemExit, match="chat-platform"):
        _run_answers(monkeypatch, tmp_path, answers, "--phase", "chat")
    assert _web_of(tmp_path)["frontend"] == "web"
    answers.write_text(json.dumps({"chat-platform": "slack"}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "chat")
    chat = json.loads((cfg / "ea-config.json").read_text())["chat"]
    assert chat["frontend"] == "slack" and chat["web"]["public_url"] == WEB_URL
    # a reviewer install is asked nothing and writes nothing
    data = json.loads((cfg / "ea-config.json").read_text())
    (cfg / "ea-config.json").write_text(json.dumps({**data, "profile": "reviewer"}))
    before = (cfg / "ea-config.json").read_bytes()
    answers.write_text(json.dumps({"chat-platform": "slack"}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "chat")
    assert (cfg / "ea-config.json").read_bytes() == before


def test_a_bad_web_host_names_its_key(monkeypatch, tmp_path):
    answers = tmp_path / "answers-chat.json"
    answers.write_text(json.dumps({"chat-platform": "web", "web-chat-host": "host:8444"}))
    with pytest.raises(SystemExit, match="web-chat-host"):
        _run_answers(monkeypatch, tmp_path, answers, "--phase", "chat")


def test_a_slack_install_is_offered_slack_again(monkeypatch, tmp_path):
    """The template's chat block says Slack with no choice behind it; the
    Slack ids in ~/.ea/.env are the choice, and the default follows them."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "slack"}}))
    user_init.use_ea_dir(tmp_path)
    assert user_init.context()["chat_choice"] is None
    (tmp_path / ".env").write_text("EA_SLACK_CHANNEL_ID=C0EXAMPLE\n")
    assert user_init.context()["chat_choice"] == "slack"
    assert user_init.context("web")["chat_choice"] == "web"
    # a block that names a platform setup no longer offers is no choice
    (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "zulip"}}))
    assert user_init.context()["chat_choice"] is None


def test_the_state_phase_keeps_other_ea_config_keys(monkeypatch, tmp_path):
    """--chat web on a single phase (the container's state phase) writes
    the chat block and keeps every other key."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "ea-config.json").write_text(json.dumps({"profile": "reviewer"}))
    _run(monkeypatch, tmp_path, "--phase", "state", "--chat", "web")
    data = json.loads((cfg / "ea-config.json").read_text())
    assert data["profile"] == "reviewer"
    assert data["chat"]["frontend"] == "web"


def test_preferences_phase_records_each_answer_as_a_rule(monkeypatch, tmp_path, capsys):
    """`--phase preferences` asks the whole first-week bank; a non-empty
    answer becomes a rule in the scratch preferences store and an empty
    one leaves the question for later."""
    import onboarding
    import preferences as prefs
    bank = onboarding.load_bank()
    answers = {f"[{bank[0]['id']}]": "My chair and my students.",
               f"[{bank[2]['id']}]": "A deadline inside two days."}

    def fake_input(p=""):
        for key, val in answers.items():
            if key in p:
                return val
        return ""
    monkeypatch.setattr(builtins, "input", fake_input)
    # The stores are written through resident_io, which treats a tree
    # outside EA_DIR as the owner's and hands the write to the resident.
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv",
                        ["scripts/install/user_init.py", "--ea-dir", str(tmp_path), "--phase", "preferences"])
    user_init.main()

    store = prefs.load(tmp_path / "config" / "preferences.json")
    assert [r["id"] for r in store["rules"]] == [f"onboarding-{bank[0]['id']}",
                                                  f"onboarding-{bank[2]['id']}"]
    assert store["rules"][0]["quote"] == "My chair and my students."
    assert store["rules"][0]["source"] == "onboarding"
    st = onboarding.status(ea_dir=tmp_path)
    assert st["answered"] == [bank[0]["id"], bank[2]["id"]]
    # a question that waits on a local model is not asked without one
    assert len(st["remaining"]) == len([q for q in bank if not q.get("requires")]) - 2
    out = capsys.readouterr().out
    assert bank[1]["question"] in out and "Recorded 2 rule(s)" in out


def test_full_setup_offers_the_preferences_phase_and_skips_it_by_default(monkeypatch, tmp_path, capsys):
    _run(monkeypatch, tmp_path)
    out = capsys.readouterr().out
    assert "Later: python3 scripts/install/user_init.py --phase preferences" in out
    assert not (tmp_path / "state" / "onboarding.json").exists()
    assert not (tmp_path / "config" / "preferences.json").exists()


def test_only_web_and_slack_are_chat_flags(monkeypatch, tmp_path):
    """--chat takes web or slack; any other name stops before a file is
    written."""
    for argv in (("--chat", "zulip"), ("--chat", "web", "--zulip-site", "https://z.example")):
        with pytest.raises(SystemExit):
            _run(monkeypatch, tmp_path, *argv)
    assert not (tmp_path / "config").exists()


# ── --answers: every prompt from a file, never the terminal ──────────

ANSWERS_FILE = ROOT / "tests" / "install" / "answers-reviewer.json"


def _run_answers(monkeypatch, ea_dir, answers_file=ANSWERS_FILE, *extra):
    def no_input(p=""):
        raise AssertionError(f"input() was called with --answers: {p!r}")
    monkeypatch.setattr(builtins, "input", no_input)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(ea_dir / "private"))
    monkeypatch.setattr(sys, "argv", ["scripts/install/user_init.py", "--ea-dir", str(ea_dir),
                                      "--answers", str(answers_file), *extra])
    user_init.main()


def test_answers_file_drives_the_whole_wizard_without_input(monkeypatch, tmp_path, capsys):
    _run_answers(monkeypatch, tmp_path)
    cfg = tmp_path / "config"
    profile = json.loads((cfg / "user-profile.json").read_text())
    assert profile["name"] == "Pat Example" and profile["email"] == "pat.example@example.edu"
    inst = profile["institution"]
    assert inst["domains"] == ["example.edu"] and inst["safety_rail_domain"] == "example.edu"
    assert inst["related_domains"] == ["med.example.edu"]
    assert inst["video"] == {"platform": "Zoom", "link": "https://example.zoom.us/my/pat.example"}
    assert profile["zoom_link"] == inst["video"]["link"]
    assert profile["drive_accounts"] == ["pat.example@example.edu"]
    assert inst["letterhead"]["template_dir"] == "~/.ea/templates/letterhead"
    sched = json.loads((cfg / "scheduling-preferences.json").read_text())
    assert sched["timezone"] == "America/Chicago", "the answer wins over the detected zone"
    assert sched["slot_selection"]["preferred_duration_minutes"] == 30
    assert sched["calendars"]["google_primary"]["email"] == "pat.example.cal@gmail.com"
    assert sched["response_style"]["student"] == "Warm, brief."
    assert json.loads((cfg / "autonomy-tiers.json").read_text())["task_tiers"]["draft_email_response"]["tier"] == "ask-first"
    assert json.loads((cfg / "group-senders.json").read_text()) == {}
    assert json.loads((cfg / "deadline-senders.json").read_text()) == {"nsf.gov": "grants"}
    assert json.loads((cfg / "preprocessor-config.json").read_text())["stale_thread_days"] == 3
    env = dict(line.split("=", 1) for line in (tmp_path / ".env").read_text().splitlines())
    assert env == {"GRAPH_AUTH_METHOD": "device_code",
                   "GRAPH_CLIENT_ID": "00000000-1111-2222-3333-444444444444"}
    assert "dean@example.edu" in (cfg / "vip_senders.txt").read_text()
    assert not (cfg / "reimbursement-config.json").exists()
    push = tmp_path / "private" / "push.json"
    assert json.loads(push.read_text()) == {"ntfy_url": "https://ntfy.sh",
                                            "topic": "ea-install-smoke-7f3a9c2e5b1d4860",
                                            "include_text": False}
    assert push.stat().st_mode & 0o777 == 0o600
    assert (tmp_path / "private").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "state" / "obligations-ledger.json").exists()
    # every key in the file was asked for
    keys = {k for k in json.loads(ANSWERS_FILE.read_text()) if not k.startswith("_")}
    assert keys <= user_init.ANSWERS_USED, keys - user_init.ANSWERS_USED
    assert "answers never asked for" not in capsys.readouterr().out


def test_answers_with_phase_runs_that_phase_only(monkeypatch, tmp_path):
    _run_answers(monkeypatch, tmp_path, ANSWERS_FILE, "--phase", "identity")
    # the profile, and the pack the work-kind answer (or its default) picks
    assert sorted(p.name for p in (tmp_path / "config").iterdir()) == ["pack-choice.json",
                                                                       "user-profile.json"]
    assert not (tmp_path / "private").exists()
    _run_answers(monkeypatch, tmp_path, ANSWERS_FILE, "--phase", "push")
    assert (tmp_path / "private" / "push.json").exists()
    # a second identity run keeps the file's other keys and the block
    (tmp_path / "config" / "user-profile.json").write_text(json.dumps(
        {"name": "Old", "email": "old@example.edu", "gmail_accounts": ["x@gmail.com"]}))
    _run_answers(monkeypatch, tmp_path, ANSWERS_FILE, "--phase", "identity")
    profile = json.loads((tmp_path / "config" / "user-profile.json").read_text())
    assert profile["name"] == "Pat Example" and profile["gmail_accounts"] == ["x@gmail.com"]


def test_answers_absent_keys_take_defaults_and_a_missing_required_one_stops(monkeypatch, tmp_path):
    small = tmp_path / "small.json"
    small.write_text(json.dumps({"full-name": "A B", "work-email": "ab@dept.example.org"}))
    _run_answers(monkeypatch, tmp_path, small, "--phase", "identity")
    profile = json.loads((tmp_path / "config" / "user-profile.json").read_text())
    assert profile["slack_channel_name"] == "ea-assistant"
    assert profile["institution"]["domains"] == ["dept.example.org"]
    assert profile["institution"]["safety_rail_domain"] == "dept.example.org"
    assert profile["institution"]["video"]["platform"] == "Zoom"
    # a fresh directory: no existing profile to supply the name as a default
    fresh = tmp_path / "fresh"
    small.write_text(json.dumps({"work-email": "ab@dept.example.org"}))
    with pytest.raises(SystemExit, match="full-name"):
        _run_answers(monkeypatch, fresh, small, "--phase", "identity")
    assert not (fresh / "config" / "user-profile.json").exists()
    small.write_text("[1, 2]")
    with pytest.raises(SystemExit):
        _run_answers(monkeypatch, fresh, small, "--phase", "identity")


def test_tone_out_writes_the_baseline_to_the_file_not_the_config_dir(monkeypatch, tmp_path):
    """The container's owner holds the mail token but not ea-bot's config:
    --out hands the baseline to a file ea-bot then writes."""
    import types
    monkeypatch.setattr(user_init, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(user_init, "prompt_yn", lambda *a, **k: True)
    monkeypatch.setattr(user_init, "analyze_writing_style_deep",
                        lambda sent: {"default_greeting": "Hi {name},", "sample_size": len(sent)})
    monkeypatch.setitem(sys.modules, "graph_client",
                        types.SimpleNamespace(get_sent=lambda days_back: [{}, {}]))
    out = tmp_path / "baseline.json"
    user_init.phase_tone(out)
    assert json.loads(out.read_text())["sample_size"] == 2
    assert (out.stat().st_mode & 0o777) == 0o600
    assert not (tmp_path / "config").exists(), "--out writes nothing to the config dir"
    user_init.phase_tone()
    assert (tmp_path / "config" / "writing-style-baseline.json").exists()


def test_out_goes_only_with_the_tone_phase(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["scripts/install/user_init.py", "--ea-dir", str(tmp_path),
                                      "--phase", "vip", "--out", str(tmp_path / "x.json")])
    with pytest.raises(SystemExit):
        user_init.main()


def test_scripted_prompts_accept_json_shapes(monkeypatch):
    monkeypatch.setattr(builtins, "input", lambda p="": pytest.fail("input() called"))
    monkeypatch.setattr(user_init, "ANSWERS", {
        "yes-text": "Yes", "no-text": "n", "yes-bool": True, "empty": "",
        "list": ["a@x.org", " b@x.org ", ""], "csv": "c@x.org, d@x.org", "number": 45,
        "time": "08:30", "bad-time": "soon",
    })
    monkeypatch.setattr(user_init, "ANSWERS_USED", set())
    yn = user_init.prompt_yn
    assert yn("Q", default=False, key="yes-text") is True
    assert yn("Q", default=True, key="no-text") is False
    assert yn("Q", default=False, key="yes-bool") is True
    assert yn("Q", default=True, key="empty") is True, "an empty answer is Enter"
    assert yn("Q", default=False, key="absent") is False
    assert user_init.prompt_list("Q", key="list") == ["a@x.org", "b@x.org"]
    assert user_init.prompt_list("Q", key="csv") == ["c@x.org", "d@x.org"]
    assert user_init.prompt_list("Q", key="absent") == []
    assert user_init.prompt("Q", "30", key="number") == "45"
    assert user_init.prompt("Q", "30", key="empty") == "30"
    assert user_init.prompt("Q", key="absent") == ""
    assert user_init.prompt_time("Q", "09:00", key="time") == "08:30"
    with pytest.raises(SystemExit, match="bad-time"):
        user_init.prompt_time("Q", "09:00", key="bad-time")
    assert user_init.answer_key("Tenant ID (blank = multi-tenant 'common')") == "tenant-id-blank-multi-tenant-common"
    assert {"yes-text", "absent", "bad-time"} <= user_init.ANSWERS_USED


def test_auth_secrets_go_to_the_owner_private_file(monkeypatch, tmp_path):
    """The client secret and the chat tokens land in ~/.ea-private/secrets.env
    (0600 in a 0700 directory), never in ~/.ea, which is ea-bot space."""
    answers = tmp_path / "answers-auth.json"
    answers.write_text(json.dumps({
        "graph-auth-method": "confidential", "graph-client-id": "cid",
        "graph-tenant-id": "tid", "graph-client-secret": "s3cret",
        "graph-sign-in-now": False, "google-calendar-now": False,
        "slack-bot-token": "bot-token-fake", "slack-app-token": "app-token-fake",
        "slack-channel-id": "C1", "slack-owner-id": "U1"}))
    ea = tmp_path / "ea"
    _run_answers(monkeypatch, ea, answers, "--phase", "auth")
    secrets = ea / "private" / "secrets.env"
    text = secrets.read_text()
    assert "GRAPH_CLIENT_SECRET=s3cret" in text and "SLACK_BOT_TOKEN=bot-token-fake" in text
    assert secrets.stat().st_mode & 0o777 == 0o600
    assert (ea / "private").stat().st_mode & 0o777 == 0o700
    env = (ea / ".env").read_text()
    assert "GRAPH_CLIENT_ID=cid" in env and "EA_SLACK_OWNER_ID=U1" in env
    assert "s3cret" not in env and "token-fake" not in env
    assert not (ea / ".env.secrets").exists()


def test_no_terminal_and_no_answers_stops_with_the_way_out(monkeypatch, tmp_path):
    def eof(p=""):
        raise EOFError
    monkeypatch.setattr(builtins, "input", eof)
    monkeypatch.setattr(sys, "argv", ["scripts/install/user_init.py", "--ea-dir", str(tmp_path),
                                      "--phase", "identity"])
    with pytest.raises(SystemExit) as e:
        user_init.main()
    assert "--answers FILE" in str(e.value)


def test_template_placeholders_are_never_offered_as_defaults(monkeypatch, tmp_path):
    """scripts/install/setup.sh copies the templates before the identity phase runs (on the
    host and in the container), so the template's placeholders are in the
    file; the prompts offer none of them, and the template keys the phase
    does not ask about survive."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    for name in ("user-profile.json", "scheduling-preferences.json"):
        (cfg / name).write_text((ROOT / "config" / name).read_text())
    shown = []

    def fake_input(p=""):
        shown.append(p)
        return {"Full name": "Pat Example", "Primary work email": "pat@uni.example"}.get(
            p.split(" [")[0].rstrip(": "), "")
    monkeypatch.setattr(builtins, "input", fake_input)
    monkeypatch.setattr(sys, "argv", ["scripts/install/user_init.py", "--ea-dir", str(tmp_path), "--phase", "identity"])
    user_init.main()
    text = "\n".join(shown)
    for placeholder in ("Your Name", "you@example.edu", "DARPA", "Example University",
                        "ai-assistant-yourname"):
        assert placeholder not in text, placeholder
    saved = json.loads((cfg / "user-profile.json").read_text())
    assert saved["name"] == "Pat Example" and saved["institution"]["domains"] == ["uni.example"]
    assert "gmail_accounts_note" in saved and "family_note" in saved
    sched = json.loads((cfg / "scheduling-preferences.json").read_text())
    monkeypatch.setattr(sys, "argv", ["scripts/install/user_init.py", "--ea-dir", str(tmp_path), "--phase", "scheduling"])
    monkeypatch.setattr(user_init, "detect_system_timezone", lambda: "America/Denver")
    user_init.main()
    after = json.loads((cfg / "scheduling-preferences.json").read_text())
    assert "ea_managed_calendar" in sched and after["ea_managed_calendar"] == sched["ea_managed_calendar"]


def test_the_profile_phase_records_the_profile_and_the_notice_once(monkeypatch, tmp_path, capsys):
    """`--phase profile` asks what /setup and the setup page ask first, and
    records both the way setup.sh --acknowledged does, starting from the
    template when ea-config.json does not exist yet."""
    answers = tmp_path / "answers-profile.json"
    answers.write_text(json.dumps({"profile": "assistant", "acknowledged": True}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "profile")
    cfg = json.loads((tmp_path / "config" / "ea-config.json").read_text())
    assert cfg["profile"] == "assistant" and cfg["acknowledged"]["responsibility"]
    assert cfg["profile_version"] == 2, "a mode name carries its marker"
    assert "quiet_hours" in cfg, "the template's keys come along"
    assert "Tacitus is not an ordinary program." in capsys.readouterr().out
    assert {"drafting", "reports"}.isdisjoint(user_init.ANSWERS_USED), "asked of a reviewer only"
    # accepted once: a second run neither asks again nor moves the date
    cfg["acknowledged"]["responsibility"] = "2026-01-02"
    (tmp_path / "config" / "ea-config.json").write_text(json.dumps(cfg))
    answers.write_text(json.dumps({"profile": "reviewer"}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "profile")
    cfg = json.loads((tmp_path / "config" / "ea-config.json").read_text())
    assert cfg["profile"] == "reviewer" and cfg["acknowledged"]["responsibility"] == "2026-01-02"
    assert cfg.get("drafting") is not False and cfg["reports"] == {"schedule": "weekdays"}
    # a no stops the install
    fresh = tmp_path / "fresh"
    answers.write_text(json.dumps({"profile": "reviewer", "acknowledged": False}))
    with pytest.raises(SystemExit, match="accept the notice"):
        _run_answers(monkeypatch, fresh, answers, "--phase", "profile")
    assert not (fresh / "config" / "ea-config.json").exists()


def test_a_reviewer_without_drafts_records_the_switch_and_the_schedule(monkeypatch, tmp_path):
    """The reviewer's two questions: drafts off writes "drafting": false
    (the launchers then deny every drafting verb) and the report schedule
    goes in reports.schedule; the next run offers both back, and drafts on
    again clears the switch."""
    answers = tmp_path / "answers-profile.json"
    answers.write_text(json.dumps({"profile": "reviewer", "acknowledged": True,
                                   "drafting": False, "reports": "none"}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "profile")
    path = tmp_path / "config" / "ea-config.json"
    cfg = json.loads(path.read_text())
    assert (cfg["profile"], cfg["profile_version"]) == ("reviewer", 2)
    assert cfg["drafting"] is False and cfg["reports"] == {"schedule": "none"}
    assert ea_config.profile_features(config_path=path)["drafting"] is False
    assert ea_config.get_report_schedule(path) == "none"
    ctx = user_init.context()
    assert (ctx["recorded_drafting"], ctx["recorded_reports"]) == (False, "none")
    answers.write_text(json.dumps({"profile": "reviewer", "drafting": True, "reports": "daily"}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "profile")
    cfg = json.loads(path.read_text())
    assert cfg["drafting"] is True and cfg["reports"] == {"schedule": "daily"}


def test_an_old_profile_name_in_an_answers_file_is_mapped(monkeypatch, tmp_path, capsys):
    """An answers file written for the old names still runs: the drafting-off
    name becomes a reviewer with drafting off, and an install that stores an
    old name reads as its mode."""
    answers = tmp_path / "answers-profile.json"
    answers.write_text(json.dumps({"profile": "review-only", "acknowledged": True}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "profile")
    cfg = json.loads((tmp_path / "config" / "ea-config.json").read_text())
    assert cfg["profile"] == "reviewer" and cfg["drafting"] is False
    assert "is an old name" in capsys.readouterr().out
    (tmp_path / "config" / "ea-config.json").write_text(json.dumps({"profile": "assistant"}))
    ctx = user_init.context()
    assert ctx["profile"] == "collaborator", "the old assistant had project rooms"


def test_the_chat_platform_defaults_to_the_chat_block(monkeypatch, tmp_path, capsys):
    """With a web chat block in ea-config.json and no --chat, the auth
    phase asks no Slack token."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "ea-config.json").write_text(json.dumps({"profile": "assistant",
                                                    "chat": {"frontend": "web"}}))
    answers = tmp_path / "answers-auth.json"
    answers.write_text(json.dumps({"graph-auth-method": "skip", "google-calendar-now": False}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "auth")
    assert "slack-bot-token" not in user_init.ANSWERS_USED
    assert "--- Web chat ---" in capsys.readouterr().out


def test_a_bad_scripted_answer_names_its_key(monkeypatch, tmp_path):
    answers = tmp_path / "answers.json"
    for phase, bad in (("identity", {"full-name": "A B", "work-email": "not-an-address"}),
                       ("scheduling", {"default-duration-minutes": "half an hour"}),
                       ("autonomy", {"conservative-defaults": False,
                                     "tier-create-calendar-hold": "sometimes"})):
        answers.write_text(json.dumps(bad))
        key = [k for k in bad if k not in ("full-name", "conservative-defaults")][0]
        with pytest.raises(SystemExit, match=key):
            _run_answers(monkeypatch, tmp_path / phase, answers, "--phase", phase)


def test_the_terminal_google_sign_in_calls_the_client_setup(tmp_path, monkeypatch, capsys):
    """google_sign_in calls the function the client module has; a name
    that does not exist there made every terminal sign-in print "auth
    failed" and move on."""
    import sys as _sys, types as _types
    import importlib
    ui = importlib.import_module("user_init") if "user_init" in _sys.modules else None
    if ui is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("user_init", str(ROOT / "scripts" / "install" / "user_init.py"))
        ui = importlib.util.module_from_spec(spec); spec.loader.exec_module(ui)
    monkeypatch.setattr(ui, "AUTH_DIR", tmp_path)
    (tmp_path / "google_client_secret.json").write_text("{}")
    calls = []
    fake = _types.ModuleType("google_calendar_client"); fake.setup_all_accounts = lambda: calls.append("setup")
    monkeypatch.setitem(_sys.modules, "google_calendar_client", fake)
    ui.google_sign_in()
    out = capsys.readouterr().out
    assert calls == ["setup"] and "successful" in out and "failed" not in out


def test_a_gmail_answer_writes_both_copies_and_no_graph_settings(monkeypatch, tmp_path, capsys):
    """A person with no Microsoft account: mail from Gmail, the calendar
    from the same Google account, no one's free/busy read, in ea-config.json
    and in the owner's accounts.json; no Graph settings and no Graph
    question."""
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"mail-source": "gmail",
                                   "gmail-account": "Rook.Talbot@Example.com"}))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "scheduling-preferences.json").write_text(json.dumps({"calendars": {}}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "auth")
    cfg = json.loads((tmp_path / "config" / "ea-config.json").read_text())
    want = {"mail": {"backend": "gmail", "account": "rook.talbot@example.com"},
            "calendar": {"backend": "google", "account": "rook.talbot@example.com"}}
    # The label answer (a new install with its own Google client, so it is
    # asked; yes by default) is the resident copy's alone.
    assert {k: cfg[k] for k in ("mail", "calendar")} == {
        **want, "mail": {**want["mail"], "labels": True}}
    assert cfg["availability"]["provider"] == "none"
    owner = tmp_path / "private" / "accounts.json"
    assert json.loads(owner.read_text()) == want
    assert owner.stat().st_mode & 0o777 == 0o600
    sched = json.loads((tmp_path / "config" / "scheduling-preferences.json").read_text())
    assert sched["calendars"]["gmail"] == {"type": "google_calendar_mcp",
                                           "email": "rook.talbot@example.com",
                                           "blocks_availability": True}
    env = tmp_path / ".env"
    assert not env.exists() or "GRAPH_" not in env.read_text()
    out = capsys.readouterr().out
    assert "gmail_client.py --setup --email rook.talbot@example.com --labels" in out
    # A second run offers the recorded choice as the default.
    user_init.use_ea_dir(tmp_path)
    ctx = user_init.context()
    assert ctx["recorded_mail_source"] == "gmail"
    assert ctx["recorded_gmail_account"] == "rook.talbot@example.com"
    import setup_questions as Q
    values, errors = Q.resolve("auth", {}, ctx, front="terminal")
    assert not errors and values["mail-source"] == "gmail"
    assert "graph-auth-method" not in values and "graph-client-id" not in values


def _gmail_profile_install(monkeypatch, tmp_path, work, gmail, listed=None):
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "scheduling-preferences.json").write_text(json.dumps({"calendars": {}}))
    prof = {"name": "Pat Example", "email": work}
    if listed is not None:
        prof["gmail_accounts"] = listed
    (cfg / "user-profile.json").write_text(json.dumps(prof))
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"mail-source": "gmail", "gmail-account": gmail}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "auth")
    return json.loads((cfg / "user-profile.json").read_text())


def test_a_gmail_account_other_than_the_work_email_is_an_owner_address(monkeypatch, tmp_path):
    import institution
    prof = _gmail_profile_install(monkeypatch, tmp_path, "pat@example.edu", "pat.example@gmail.com")
    assert prof["gmail_accounts"] == ["pat.example@gmail.com"]
    assert institution.owner_addresses(prof) == {"pat@example.edu", "pat.example@gmail.com"}


def test_the_gmail_account_joins_a_list_after_the_first_and_never_twice(monkeypatch, tmp_path):
    prof = _gmail_profile_install(monkeypatch, tmp_path, "pat@example.edu", "Pat.Example@Gmail.com",
                                  listed=["first@example.com"])
    assert prof["gmail_accounts"] == ["first@example.com", "pat.example@gmail.com"]


def test_a_listed_gmail_account_is_not_added_again(monkeypatch, tmp_path):
    prof = _gmail_profile_install(monkeypatch, tmp_path, "pat@example.edu", "pat.example@gmail.com",
                                  listed=["PAT.example@gmail.com"])
    assert prof["gmail_accounts"] == ["PAT.example@gmail.com"]


def test_an_account_added_after_the_root_step_is_written_as_the_resident(monkeypatch, tmp_path):
    """After the root step the EA tree is the resident's, so the auth phase
    of a mailbox connected then writes ~/.ea/.env and the config files
    through resident_io, at the modes they have; before it, and on a tree
    that is not the install's, it writes them itself."""
    import owner_trust
    import resident_io
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    tree = tmp_path / ".ea"
    cfg = tree / "config"
    cfg.mkdir(parents=True)
    monkeypatch.setattr(user_init, "record_identity", lambda *a, **k: True)
    for name in ("EA_DIR", "CONFIG_DIR", "STATE_DIR", "AUTH_DIR"):
        monkeypatch.setattr(user_init, name, getattr(user_init, name))
    user_init.use_ea_dir(tree)
    (cfg / "ea-config.json").write_text("{}")
    (cfg / "ea-config.json").chmod(0o644)
    (cfg / "user-profile.json").write_text("{}")
    (cfg / "user-profile.json").chmod(0o640)
    (tree / ".env").write_text("KEPT=1\n")
    (tree / ".env").chmod(0o640)
    asked = {}

    def replace_text(path, text, mode):
        asked[Path(path).name] = mode
        Path(path).write_text(text)
        return True

    monkeypatch.setattr(resident_io, "replace_text", replace_text)
    values = {"accounts": ["outlook:you@example.edu", "gmail:you@example.com"], "mail-source": "gmail",
              "gmail-account": "you@example.com", "graph-auth-method": "device_code",
              "graph-client-id": "made-up-id", "graph-tenant-id": ""}
    ctx = {"profile": "reviewer"}
    monkeypatch.setattr(owner_trust, "install_ea_dir", lambda: tree)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    user_init.write_auth(dict(values), ctx)
    assert asked == {}, "before the root step"
    monkeypatch.setattr(resident_io, "_availability", lambda: False)   # no sudo in a test
    monkeypatch.setattr(resident_io, "_owner_check", lambda: True)
    monkeypatch.setattr(owner_trust, "install_ea_dir", lambda: tmp_path / "other")
    user_init.write_auth(dict(values), ctx)
    assert asked == {}, "another tree"
    monkeypatch.setattr(owner_trust, "install_ea_dir", lambda: tree)
    (tree / ".env").chmod(0o640)
    (cfg / "user-profile.json").write_text("{}")
    user_init.write_auth(dict(values), ctx)
    assert asked[".env"] == 0o640 and asked["ea-config.json"] == 0o644
    assert asked["user-profile.json"] == 0o640
    env = (tree / ".env").read_text()
    assert "KEPT=1" in env and "GRAPH_CLIENT_ID=made-up-id" in env
    (cfg / "vip_senders.txt").write_text("a@example.org\n")
    user_init.write_vip({"vip-addresses": ["b@example.org"]})
    assert "vip_senders.txt" in asked and user_init.read_vips() == ["a@example.org", "b@example.org"]
    monkeypatch.setattr(resident_io, "replace_text", lambda *a, **k: False)
    with pytest.raises(SystemExit, match="was not written"):
        user_init.save_config("ea-config.json", {})


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
@pytest.mark.parametrize("closed", ["tree", "files"])
def test_settings_this_login_cannot_read_are_never_written_over(monkeypatch, tmp_path, closed):
    """A login made before the root step cannot read the settings, while the
    write as the resident would go through. Each writer stops, says to log
    in again and asks for no write; a file that is not there is still made."""
    import owner_trust
    import resident_io
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    home = tmp_path / "assistant"
    tree = home / ".ea"
    cfg = tree / "config"
    cfg.mkdir(parents=True)
    for name in ("EA_DIR", "CONFIG_DIR", "STATE_DIR", "AUTH_DIR"):
        monkeypatch.setattr(user_init, name, getattr(user_init, name))
    user_init.use_ea_dir(tree)
    kept = {cfg / "ea-config.json": '{"profile": "assistant"}',
            cfg / "scheduling-preferences.json": '{"ea_managed_calendar": {"calendar_id": "made-up"}}',
            cfg / "user-profile.json": '{"name": "Test User"}',
            cfg / "vip_senders.txt": "a@example.org\n", tree / ".env": "KEPT=1\n"}
    for path, text in kept.items():
        path.write_text(text)
    asked = []
    monkeypatch.setattr(resident_io, "replace_text",
                        lambda path, text, mode: asked.append(Path(path).name) or True)
    monkeypatch.setattr(owner_trust, "install_ea_dir", lambda: tree)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: True)
    monkeypatch.setattr(resident_io, "_availability", lambda: False)   # no sudo in a test
    shut = [home] if closed == "tree" else list(kept)
    for path in shut:
        path.chmod(0)
    try:
        for write in (lambda: user_init.load_existing("scheduling-preferences.json"),
                      lambda: user_init.save_config("scheduling-preferences.json", {}),
                      lambda: user_init.merge_env_file(tree / ".env", {"NEW": "1"}),
                      lambda: user_init.write_vip({"vip-addresses": ["b@example.org"]}),
                      lambda: user_init.write_chat_config({"frontend": "web"}),
                      lambda: user_init.add_gmail_account_to_profile("you@example.com"),
                      lambda: user_init.untouched("style")):
            with pytest.raises(SystemExit, match="log in again"):
                write()
        if closed == "tree":
            monkeypatch.setattr(sys, "argv", ["user_init.py", "--ea-dir", str(tree), "--phase", "auth"])
            with pytest.raises(SystemExit, match="log in again"):
                user_init.main()
    finally:
        for path in shut:
            path.chmod(0o700)
    assert asked == [] and {p: p.read_text() for p in kept} == kept
    user_init.save_config("group-senders.json", {})
    assert asked == ["group-senders.json"]


READERS = {
    "group-senders.json": lambda: user_init.load_existing("group-senders.json"),
    "ea-config.json": lambda: user_init.close_damaged("ea-config.json"),
    "user-profile.json": lambda: user_init.save_config("user-profile.json", {}),
    "vip_senders.txt": lambda: user_init.write_vip({"vip-addresses": ["b@example.org"]}),
    ".env": lambda: user_init.merge_env_file(user_init.EA_DIR / ".env", {"NEW": "1"}),
    "autonomy-tiers.json": lambda: user_init.archive_default(),
}


@pytest.mark.parametrize("name", READERS)
def test_after_the_root_step_settings_are_read_as_the_resident(monkeypatch, tmp_path, name):
    """What a phase puts back into the resident's tree is what the resident
    can read: each read goes through resident_io, and one it refuses stops
    the phase with nothing written. On a tree of this account's own the
    phases read the file themselves."""
    import owner_trust
    import resident_io
    cfg = _tree(monkeypatch, tmp_path)
    path = cfg.parent / name if name == ".env" else cfg / name
    text = "A=1\n" if name in (".env", "vip_senders.txt") else '{"a": 1}'
    path.write_text(text)
    asked, wrote, real = [], [], resident_io.read_bytes
    monkeypatch.setattr(resident_io, "read_bytes", lambda p: asked.append(Path(p).name) or real(p))
    monkeypatch.setattr(resident_io, "replace_text", lambda p, *a, **k: wrote.append(Path(p).name) or True)
    monkeypatch.setattr(resident_io, "replace_bytes", lambda p, *a, **k: wrote.append(Path(p).name) or True)
    monkeypatch.setattr(resident_io, "_availability", lambda: False)   # no sudo in a test
    monkeypatch.setattr(owner_trust, "install_ea_dir", lambda: cfg.parent)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)
    READERS[name]()
    assert asked == wrote == []
    path.write_text(text)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: True)
    READERS[name]()
    assert set(asked) == {name} and set(wrote) <= {name}
    wrote.clear()
    elsewhere = tmp_path / "elsewhere"
    path.rename(elsewhere)
    path.symlink_to(elsewhere)
    for data in (text, "{damaged"):
        elsewhere.write_text(data)
        with pytest.raises(SystemExit, match="left it as it is") as stop:
            READERS[name]()
        assert str(path) in str(stop.value) and wrote == [] and path.is_symlink()


@pytest.fixture
def no_wait():
    """A read that waits fails its test after 20 seconds."""
    def late(*_):
        raise RuntimeError("the read waits")

    held = signal.signal(signal.SIGALRM, late)
    signal.alarm(20)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, held)


@pytest.mark.parametrize("name", READERS)
def test_a_setting_that_is_no_plain_file_stops_the_phase(monkeypatch, tmp_path, no_wait, name):
    """The open does not wait: a phase stops at once and names the file."""
    cfg = _tree(monkeypatch, tmp_path)
    path = cfg.parent / name if name == ".env" else cfg / name
    os.mkfifo(path)
    with pytest.raises(SystemExit, match="is not a plain file.*left it as it is") as stop:
        READERS[name]()
    assert str(path) in str(stop.value) and path.is_fifo()


@pytest.mark.parametrize("read", [lambda: user_init.merge_env_file(user_init.EA_DIR / ".env", {"NEW": "1"}),
                                  lambda: user_init.recorded_graph_method(), lambda: user_init.read_vips()])
def test_a_text_file_that_is_not_utf8_stops_the_phase(monkeypatch, tmp_path, read):
    cfg = _tree(monkeypatch, tmp_path)
    for path in (cfg.parent / ".env", cfg / "vip_senders.txt"):
        path.write_bytes(b"A=caf\xe9\n")
    with pytest.raises(SystemExit, match=r"not UTF-8 text \(byte 6\).*Correct that character"):
        read()
    assert (cfg.parent / ".env").read_bytes() == b"A=caf\xe9\n"


# ── a damaged settings file ──────────────────────────────────────────

def _tree(monkeypatch, tmp_path) -> Path:
    """An EA directory the writers point at; its config directory."""
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "private"))
    for name in ("EA_DIR", "CONFIG_DIR", "STATE_DIR", "AUTH_DIR"):
        monkeypatch.setattr(user_init, name, getattr(user_init, name))
    cfg = tmp_path / ".ea" / "config"
    cfg.mkdir(parents=True)
    user_init.use_ea_dir(cfg.parent)
    return cfg


def _kept(cfg: Path, name: str) -> list[Path]:
    return sorted(cfg.glob(f"{name}.damaged-*"))


@pytest.mark.parametrize("held", [b'{"ea_managed_calendar": {"calendar_id": "made-up"}, "timezone": "UTC"',
                                  b'{"timezone": "caf\xe9"}', b'["a list"]', b"[" * 200000])
def test_a_damaged_file_is_kept_beside_the_new_one(monkeypatch, tmp_path, capsys, held):
    """A phase that saves a settings file it cannot parse leaves the old
    text on disk, at no wider a mode, and says so once."""
    cfg = tmp_path / "config"
    cfg.mkdir()
    sched = cfg / "scheduling-preferences.json"
    sched.write_bytes(held)
    sched.chmod(0o664)
    _run_answers(monkeypatch, tmp_path, ANSWERS_FILE, "--phase", "style")
    assert json.loads(sched.read_text())["response_style"]["default"]
    [kept] = _kept(cfg, sched.name)
    assert kept.read_bytes() == held and kept.stat().st_mode & 0o777 & ~0o640 == 0
    said = [ln for ln in capsys.readouterr().out.splitlines() if "was damaged" in ln]
    assert len(said) == 1 and str(kept) in said[0]
    _run_answers(monkeypatch, tmp_path, ANSWERS_FILE, "--phase", "style")
    assert _kept(cfg, sched.name) == [kept], "a sound file is not copied"


def test_a_kept_file_never_replaces_an_older_one(monkeypatch, tmp_path):
    cfg = _tree(monkeypatch, tmp_path)

    class Still(user_init.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2030, 1, 2, tzinfo=tz)

    monkeypatch.setattr(user_init, "datetime", Still)
    path = cfg / "group-senders.json"
    for text in ("{first", "{second", "{third"):
        path.write_text(text)
        path.chmod(0o600)
        user_init.save_config(path.name, {})
    kept = _kept(cfg, path.name)
    assert sorted(p.read_text() for p in kept) == ["{first", "{second", "{third"]
    assert {p.stat().st_mode & 0o777 for p in kept} == {0o600}


def test_a_damaged_file_that_cannot_be_copied_is_not_replaced(monkeypatch, tmp_path):
    cfg = _tree(monkeypatch, tmp_path)
    path = cfg / "group-senders.json"
    path.write_text("{damaged")

    real = os.open

    def full(p, flags, *a, **k):
        if flags & os.O_CREAT:
            raise OSError(28, "No space left on device")
        return real(p, flags, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(user_init.os, "open", full)
        with pytest.raises(SystemExit, match="was not replaced"):
            user_init.save_config(path.name, {})
    assert path.read_text() == "{damaged"


def test_after_the_root_step_a_damaged_file_is_copied_as_the_resident(monkeypatch, tmp_path):
    """The bytes are read and the copy is written through resident_io, so
    nothing the resident cannot read reaches its tree; when either fails
    the damaged file stays."""
    import owner_trust
    import resident_io
    cfg = _tree(monkeypatch, tmp_path)
    monkeypatch.setattr(owner_trust, "install_ea_dir", lambda: cfg.parent)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: True)
    path = cfg / "scheduling-preferences.json"
    path.write_text("{damaged")
    path.chmod(0o660)
    wrote = {}
    readable = {"yes": True}

    def replace(target, data, mode):
        wrote[Path(target)] = (data, mode)
        return True

    monkeypatch.setattr(resident_io, "read_bytes",
                        lambda p: Path(p).read_bytes() if readable["yes"] else None)
    monkeypatch.setattr(resident_io, "list_dir", lambda p: [("f", n) for n in os.listdir(p)])
    monkeypatch.setattr(resident_io, "replace_bytes", replace)
    monkeypatch.setattr(resident_io, "replace_text", replace)
    user_init.save_config(path.name, {"timezone": "UTC"})
    first, second = wrote
    assert first.name.startswith(f"{path.name}.damaged-") and wrote[first] == (b"{damaged", 0o640)
    assert second == path
    assert os.listdir(cfg) == [path.name], "this process itself writes nothing there"
    wrote.clear()
    readable["yes"] = False
    with pytest.raises(SystemExit, match="left it as it is"):
        user_init.save_config(path.name, {})
    readable["yes"] = True
    monkeypatch.setattr(resident_io, "replace_bytes", lambda *a, **k: False)
    with pytest.raises(SystemExit, match="was not replaced"):
        user_init.save_config(path.name, {})
    assert wrote == {}


def test_a_new_file_for_a_damaged_ea_config_keeps_every_switch_closed(monkeypatch, tmp_path, capsys):
    """What a damaged ea-config.json said about the pause and the switches
    is not known, so the new one has each of them closed; only an answer
    given in this run opens one."""
    cfg = _tree(monkeypatch, tmp_path)
    path = cfg / "ea-config.json"
    path.write_text('{"ea_enabled": false, "drafting": false')
    user_init.write_chat_config({"frontend": "web"})
    now = json.loads(path.read_text())
    assert now["chat"] == {"frontend": "web"}
    assert ea_config.switch_values(now) == dict.fromkeys(ea_config.switch_values({}), False)
    assert ea_config.is_ea_enabled(path) is False
    said = capsys.readouterr().out
    assert "policy_switches.py resume" in said
    # The mode is the narrowest one, not the default of a file with none.
    assert ea_config.resolve_profile(now)[0] == "reviewer" and "The mode in it is reviewer" in said
    # The reviewer's draft question: its default is off, and a yes turns drafts on.
    path.write_text("{damaged")
    assert user_init.context(load=False)["recorded_drafting"] is False
    for answer, on in ((False, False), (True, True)):
        path.write_text("{damaged")
        user_init.write_profile({"profile": "reviewer", "drafting": answer}, {})
        now = json.loads(path.read_text())
        assert now["drafting"] is on and now["ea_enabled"] is False


def test_a_damaged_tiers_file_never_turns_archive_as_completion_on(monkeypatch, tmp_path):
    cfg = _tree(monkeypatch, tmp_path)
    path = cfg / "autonomy-tiers.json"
    path.write_text('{"inbox_as_completion": {"enabled": false}')
    ctx = user_init.context()
    assert not user_init.untouched("autonomy")
    user_init.apply_phase("autonomy", {"conservative-defaults": True, "auto-promote-threshold": 5}, ctx)
    assert json.loads(path.read_text())["inbox_as_completion"]["enabled"] is False
    assert len(_kept(cfg, path.name)) == 1


@pytest.mark.parametrize("held", ['{"inbox_as_completion": {"enabled": false}',
                                  '{"inbox_as_completion": {"enabled": false}}'])
@pytest.mark.parametrize("load", [True, False])
def test_archive_as_completion_stays_off_when_the_inbox_phase_has_no_answer(monkeypatch, tmp_path, held, load):
    cfg = _tree(monkeypatch, tmp_path)
    path = cfg / "autonomy-tiers.json"
    path.write_text(held)
    ctx = user_init.context(load=load)
    inbox, _errors = Q.resolve("inbox", {}, ctx, "web")
    assert inbox["archive-as-completion"] is False
    result = user_init.apply_phase("inbox", inbox, ctx)
    user_init.apply_phase("autonomy", Q.resolve("autonomy", {}, ctx, "web")[0], ctx, result)
    assert json.loads(path.read_text())["inbox_as_completion"]["enabled"] is False


def test_archive_as_completion_follows_the_owners_tiers(monkeypatch, tmp_path):
    """The owner's process reads its own tiers, not the copy the assistant's
    account can write."""
    import autonomy_tiers
    cfg = _tree(monkeypatch, tmp_path)
    store = tmp_path / "private" / "autonomy-tiers.json"
    store.parent.mkdir(mode=0o700)
    monkeypatch.setattr(autonomy_tiers, "_owner", lambda: True)
    monkeypatch.setattr(autonomy_tiers, "store_path", lambda: store)
    assert user_init.archive_default() is True
    (cfg / store.name).write_text('{"inbox_as_completion": {"enabled": true}}')
    for mine in ('{"inbox_as_completion": {"enabled": false}}', "{damaged"):
        store.write_text(mine)
        assert user_init.archive_default() is False


def test_damaged_tiers_are_kept_in_both_copies(monkeypatch, tmp_path):
    """As the owner the tiers have two copies, and each damaged one is kept
    in its own directory."""
    import autonomy_tiers
    cfg = _tree(monkeypatch, tmp_path)
    store = tmp_path / "private" / "autonomy-tiers.json"
    store.parent.mkdir(mode=0o700)
    monkeypatch.setattr(autonomy_tiers, "_owner", lambda: True)
    monkeypatch.setattr(autonomy_tiers, "store_path", lambda: store)
    monkeypatch.setattr(autonomy_tiers, "TIERS_FILE", cfg / store.name)
    monkeypatch.setattr(autonomy_tiers, "save", lambda data: [p.write_text(json.dumps(data))
                                                              for p in (store, cfg / store.name)])
    store.write_text("{mine")
    store.chmod(0o600)
    (cfg / store.name).write_text("{copy")
    user_init._save_autonomy({"task_tiers": {}})
    [mine], [copied] = _kept(store.parent, store.name), _kept(cfg, store.name)
    assert mine.read_text() == "{mine" and mine.stat().st_mode & 0o777 == 0o600
    assert copied.read_text() == "{copy"


GIVEN = {"send_scheduling_availability": "do-and-tell",
         "_promoted": {"send_scheduling_availability": {"on": "2020-01-02", "quote": "just send it", "source": "chat"}}}


def _owner_tiers_at(monkeypatch, tmp_path, cfg) -> Path:
    """The tiers module as the owner's process has it; the owner's store."""
    import autonomy_tiers
    store = tmp_path / "private" / "autonomy-tiers.json"
    store.parent.mkdir(mode=0o700)
    monkeypatch.setattr(autonomy_tiers, "_owner", lambda: True)
    monkeypatch.setattr(autonomy_tiers, "TIERS_FILE", cfg / store.name)
    return store


@pytest.mark.parametrize("conservative", [True, False])
def test_the_autonomy_phase_keeps_what_it_does_not_ask_about(monkeypatch, tmp_path, capsys, conservative):
    path = tmp_path / "config" / "autonomy-tiers.json"
    path.parent.mkdir()
    template = user_init.template_values(path.name)
    [example] = [k for k in template["per_contact_overrides"] if not k.startswith("_")]
    held = json.loads(json.dumps(template))
    held["per_contact_overrides"]["pat@example.org"] = GIVEN
    held["mine"] = {"kept": True}
    held["escalation_rules"]["never_autonomous"] = ["Made-up rule"]
    held["task_tiers"]["draft_email_response"].update(tier="do-and-tell", promoted={"quote": "just draft"})
    held["task_tiers"]["fill_scheduling_poll"]["tier"] = "do-and-tell"
    path.write_text(json.dumps(held))
    answers = tmp_path / "answers.json"
    answers.write_text(json.dumps({"conservative-defaults": conservative, "auto-promote-threshold": 7}))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "autonomy")
    now = json.loads(path.read_text())
    assert now["per_contact_overrides"]["pat@example.org"] == GIVEN
    assert example not in now["per_contact_overrides"], "the template's example is nobody's permission"
    assert now["mine"] == {"kept": True}
    assert now["escalation_rules"] == {"never_autonomous": ["Made-up rule"],
                                       "promote_after_n_successes": {
                                           **template["escalation_rules"]["promote_after_n_successes"],
                                           "threshold": 7}}
    tasks = now["task_tiers"]
    assert tasks["draft_email_response"]["tier"] == "ask-first" and "promoted" not in tasks["draft_email_response"]
    assert tasks["send_scheduling_availability"]["promotable_per_contact"] is True
    assert tasks["send_email"]["tier"] == "button-required"
    # Ask first for every task covers the ones the phase has no question for.
    poll = tasks.get("fill_scheduling_poll", {}).get("tier")
    assert poll == (None if conservative else "do-and-tell")
    assert "The settings for 1 contact stay as they are" in capsys.readouterr().out
    path.write_text(json.dumps(template))
    _run_answers(monkeypatch, tmp_path, answers, "--phase", "autonomy")
    assert "The settings for" not in capsys.readouterr().out


def test_as_the_owner_the_kept_permissions_come_from_the_owners_tiers(monkeypatch, tmp_path, capsys):
    """The copy in config is the assistant's to write, so an entry only it
    has is no permission, also when the owner's own file is damaged."""
    cfg = _tree(monkeypatch, tmp_path)
    store = _owner_tiers_at(monkeypatch, tmp_path, cfg)
    copy = cfg / store.name
    answers = {"conservative-defaults": True, "auto-promote-threshold": 5}
    for mine, kept in ((json.dumps({"per_contact_overrides": {"pat@example.org": GIVEN}}), ["pat@example.org"]),
                       ("{damaged", [])):
        store.write_text(mine)
        store.chmod(0o600)
        copy.write_text(json.dumps({"per_contact_overrides": {"other@example.org": GIVEN},
                                    "task_tiers": {"draft_email_response": {"tier": "fire-and-forget"}}}))
        user_init.apply_phase("autonomy", answers, user_init.context())
        for path in (store, copy):
            now = json.loads(path.read_text())
            assert [k for k in now["per_contact_overrides"] if k != "_doc"] == kept, path
            assert now["task_tiers"]["draft_email_response"]["tier"] == "ask-first"
        assert ("The settings for" in capsys.readouterr().out) is bool(kept)
    # A file of the owner's that another account could have changed is not written over.
    store.write_text(json.dumps({"per_contact_overrides": {"pat@example.org": GIVEN}}))
    store.chmod(0o666)
    with pytest.raises(SystemExit, match=store.name):
        user_init.apply_phase("autonomy", answers, user_init.context())
    assert "pat@example.org" in store.read_text()


def test_as_the_owner_tiers_that_could_not_be_read_are_not_written_over(monkeypatch, tmp_path):
    """Before the owner has tiers of their own, the first read takes the
    copy over. A copy that is sound and could not be taken over stops the
    phase; an empty one is a damaged one."""
    cfg = _tree(monkeypatch, tmp_path)
    store = _owner_tiers_at(monkeypatch, tmp_path, cfg)
    import autonomy_tiers
    copy, answers = cfg / store.name, {"conservative-defaults": True, "auto-promote-threshold": 5}
    held = json.dumps({"per_contact_overrides": {"pat@example.org": GIVEN}})
    copy.write_text(held)
    with monkeypatch.context() as m:
        m.setattr(autonomy_tiers._resident_io, "read_text", lambda path: None)
        with pytest.raises(SystemExit, match="were not changed"):
            user_init.apply_phase("autonomy", answers, user_init.context())
    assert copy.read_text() == held and not store.exists()
    copy.write_text("")
    user_init.apply_phase("autonomy", answers, user_init.context())
    assert list(json.loads(store.read_text())["per_contact_overrides"]) == ["_doc"]


def _per_task(tier: str) -> dict:
    return {"conservative-defaults": False, "auto-promote-threshold": 5,
            **{"tier-" + task.replace("_", "-"): tier or default for task, _d, default in user_init.Q.TASK_TYPES}}


def test_archiving_set_to_ask_first_leaves_no_wider_archive_row(monkeypatch, tmp_path):
    """The template calls the task archive_email, the question
    archive_organize_inbox: one answer covers both."""
    path = _tree(monkeypatch, tmp_path) / "autonomy-tiers.json"
    for answers in (_per_task("ask-first"), {"conservative-defaults": True, "auto-promote-threshold": 5}):
        path.write_text(json.dumps(user_init.template_values(path.name)))
        user_init.write_autonomy(answers, {}, True)
        rows = json.loads(path.read_text())["task_tiers"]
        assert {k: v["tier"] for k, v in rows.items() if k.startswith("archive")} == {
            "archive_organize_inbox": "ask-first"}


def test_a_note_about_the_old_tier_goes_when_the_tier_changes(monkeypatch, tmp_path):
    path = _tree(monkeypatch, tmp_path) / "autonomy-tiers.json"
    asked = {task for task, _d, _t in user_init.Q.TASK_TYPES}

    def rows_after(answers):
        user_init.write_autonomy(answers, {}, True)
        return {k: v for k, v in json.loads(path.read_text())["task_tiers"].items() if k in asked}

    cautious = rows_after({"conservative-defaults": True, "auto-promote-threshold": 5})
    now = rows_after(_per_task(""))
    changed = {k for k in asked if now[k]["tier"] != cautious[k]["tier"]}
    assert "create_calendar_hold" in changed and changed != asked
    assert {k for k, v in now.items() if "note" not in v} == changed
    assert now["send_scheduling_availability"]["promotable_per_contact"] is True
    path.write_text(json.dumps(user_init.template_values(path.name)))
    assert "note" not in rows_after(_per_task("ask-first"))["post_slack_summary"]


def test_no_cautious_note_says_to_ask_first():
    """A promotion in chat changes the tier and keeps the note, so a note
    that says to ask first would stand against the new tier."""
    import autonomy_tiers
    tiers = json.loads(json.dumps(user_init.CONSERVATIVE_TIERS))
    asking = {task for task, row in tiers.items()
              if any(words in row["note"].lower() for words in ("ask first", "ask-first", "after asking"))}
    assert asking == set()
    task = "upload_letter_of_recommendation"
    autonomy_tiers.promote_in({"task_tiers": tiers}, task=task, tier="do-and-tell",
                              quote="for letter uploads, just do them")
    assert (tiers[task]["tier"], tiers[task]["note"]) == ("do-and-tell", "Upload an approved letter through a tool.")


@pytest.mark.parametrize("task", ["draft_email_response", "prep_reimbursement_email"])
def test_a_drafting_note_stays_true_after_a_promotion(task):
    """The note says what the task is and that only the person's press of
    Send sends the email. The asking is the tier's alone, in the table
    setup writes and in the template."""
    import autonomy_tiers
    for rows, who in ((user_init.CONSERVATIVE_TIERS, "you press"),
                      (user_init.template_values("autonomy-tiers.json")["task_tiers"], "the owner presses")):
        tiers = json.loads(json.dumps(rows))
        autonomy_tiers.promote_in({"task_tiers": tiers}, task=task, tier="do-and-tell", quote="just draft them")
        assert tiers[task]["tier"] == "do-and-tell"
        note = tiers[task]["note"]
        assert note.endswith(f" It goes out only when {who} Send.")
        assert not [w for w in ("ask", "approv", "wait", "show", "slack") if w in note.lower()]


def test_the_first_owner_run_names_the_contacts_it_takes_over(monkeypatch, tmp_path, capsys):
    cfg = _tree(monkeypatch, tmp_path)
    store = _owner_tiers_at(monkeypatch, tmp_path, cfg)
    (cfg / store.name).write_text(json.dumps({"per_contact_overrides": {"pat@example.org": GIVEN, "a\nb": GIVEN}}))
    answers = {"conservative-defaults": True, "auto-promote-threshold": 5}
    user_init.apply_phase("autonomy", answers, user_init.context())
    out = capsys.readouterr().out
    assert f"The settings for 2 contacts come from {cfg / store.name}. " in out
    assert "Check that they are yours: 'pat@example.org', 'a\\nb'\n" in out
    user_init.apply_phase("autonomy", answers, user_init.context())
    assert "The settings for 2 contacts stay as they are." in capsys.readouterr().out


@pytest.mark.parametrize("held", ["{damaged", '["a list"]', '{"per_contact_overrides": [1], "task_tiers": "x", '
                                  '"escalation_rules": null, "inbox_as_completion": 3}'])
def test_tiers_with_nothing_to_keep_start_as_a_first_run_has_them(monkeypatch, tmp_path, capsys, held):
    cfg = _tree(monkeypatch, tmp_path)
    path = cfg / "autonomy-tiers.json"
    answers = {"conservative-defaults": True, "auto-promote-threshold": 5}
    fresh = user_init.write_autonomy(answers, {}, True)
    path.write_text(held)
    user_init.write_autonomy(answers, {}, True)
    assert json.loads(path.read_text()) == fresh
    assert "The settings for" not in capsys.readouterr().out
