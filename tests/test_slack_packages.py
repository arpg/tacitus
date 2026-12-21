"""Slack's two packages go only to an install whose chat runs on Slack.

requirements.txt holds no Slack package; requirements-slack.txt holds
both. scripts/install/install_plan.py decides which files an install
gets (install.sh and setup.sh take them from it, and their own tests in
tests/test_install_sh.py and tests/test_setup_crontab.py run the scripts),
setup's chat question installs the Slack file when Slack is the answer,
the doctor names a missing Slack package, and a process whose chat runs
on Slack without the packages gets one plain line, never an ImportError.
A web chat process imports no Slack package at all.
"""
from __future__ import annotations

import ast
import importlib.util
import json
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "scripts" / "install"))

import chat as chat_pkg  # noqa: E402
import install_plan  # noqa: E402
import user_init  # noqa: E402
from chat import ChatError  # noqa: E402
from chat import slack_frontend as sf  # noqa: E402

SLACK = ("slack_bolt", "slack_sdk")


def _names(path: Path) -> set[str]:
    return {n.lower().replace("_", "-") for n in install_plan.package_names(path)}


def test_the_base_list_holds_no_slack_package_and_the_slack_list_holds_both():
    assert not {n for n in _names(ROOT / "requirements.txt") if n.startswith("slack")}
    assert _names(ROOT / "requirements-slack.txt") == {"slack-bolt", "slack-sdk"}


def _private(tmp_path: Path, chat_json: dict | None = None, mode: int = 0o600) -> Path:
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700, exist_ok=True)
    if chat_json is not None:
        (priv / "chat.json").write_text(json.dumps(chat_json))
        (priv / "chat.json").chmod(mode)
    return priv


def _files(tmp_path, config, chat_json=None, profile=None, mode=0o600) -> list[str]:
    text = None if config is None else json.dumps(config)
    return [p.name for p in install_plan.requirement_files(_private(tmp_path, chat_json, mode),
                                                           text, profile)]


BASE = ["requirements.txt"]
WITH_SLACK = ["requirements.txt", "requirements-slack.txt"]


@pytest.mark.parametrize("config, chat_json, profile, want", [
    # a new install: no ea-config.json yet, so the template's web chat
    (None, None, None, BASE),
    # the owner's install: the web chat, alone or with a mode recorded
    ({"profile": "collaborator", "profile_version": 2, "chat": {"frontend": "web"}}, None, None, BASE),
    ({"chat": {"frontend": "slack"}}, None, None, WITH_SLACK),
    # an older Slack install whose file has no chat block: Slack, the code's default
    ({"profile": "assistant", "profile_version": 2}, None, None, WITH_SLACK),
    # the reviewer runs no chat, whatever its block says
    ({"chat": {"frontend": "slack"}}, None, "reviewer", BASE),
    ({"profile": "reviewer", "profile_version": 2, "chat": {"frontend": "slack"}}, None, None, BASE),
    # the owner's chat.json decides once the seed step wrote it
    ({"chat": {"frontend": "web"}}, {"frontend": "slack"}, None, WITH_SLACK),
    ({"chat": {"frontend": "slack"}}, {"frontend": "web"}, None, BASE),
    ({"chat": {"frontend": "slack"}}, {"frontend": "slack", "shadow": "web"}, "collaborator",
     WITH_SLACK),
])
def test_the_files_follow_the_mode_and_the_chat_platform(tmp_path, config, chat_json, profile, want):
    assert _files(tmp_path, config, chat_json, profile) == want


def test_a_chat_file_someone_else_can_write_is_not_the_owners(tmp_path):
    """A chat.json group or others can write is not read: the resident's
    config decides, as for the bot's backup line."""
    assert _files(tmp_path, {"chat": {"frontend": "web"}}, {"frontend": "slack"}, mode=0o666) == BASE


def _stub_pip(monkeypatch, missing_before: list[str], ok: bool = True) -> list[list[str]]:
    """install_plan's pip, recorded and never run; the packages
    `missing_before` are missing until a successful run."""
    calls: list[list[str]] = []
    state = {"missing": list(missing_before)}

    def run(cmd):
        calls.append(cmd)
        if ok:
            state["missing"] = []
        return 0 if ok else 1
    monkeypatch.setattr(install_plan, "pip_run", run)
    monkeypatch.setattr(install_plan, "missing", lambda files: list(state["missing"]))
    return calls


def test_ensure_installs_the_slack_file_only_when_a_package_is_missing(monkeypatch):
    calls = _stub_pip(monkeypatch, [])
    assert install_plan.ensure_slack(out=lambda _l: None) is True
    assert calls == [], "present: no pip"
    calls = _stub_pip(monkeypatch, ["slack-bolt"])
    said: list[str] = []
    assert install_plan.ensure_slack(out=said.append) is True
    assert len(calls) == 1
    cmd = calls[0]
    assert cmd[:4] == [sys.executable, "-m", "pip", "install"]
    assert cmd[-2:] == ["-r", str(ROOT / "requirements-slack.txt")]
    assert "uninstall" not in cmd
    assert any("slack-bolt" in line for line in said)


def test_a_failed_install_prints_the_command_and_the_doctor_row(monkeypatch):
    _stub_pip(monkeypatch, ["slack-sdk"], ok=False)
    said: list[str] = []
    assert install_plan.ensure_slack(out=said.append) is False
    text = "\n".join(said)
    assert "requirements-slack.txt" in text and "-m pip install" in text
    assert "slack: packages" in text


def test_the_chat_question_installs_slacks_packages_on_a_slack_answer(monkeypatch):
    """Setup's chat phase (the terminal, an answers file) installs the
    Slack file on Slack, so the bot the root step starts can import it;
    the web chat installs nothing."""
    ensured: list[int] = []
    monkeypatch.setattr(user_init.install_plan, "ensure_slack", lambda: ensured.append(1) or True)
    monkeypatch.setattr(user_init, "print_intro", lambda *a: None)
    monkeypatch.setattr(user_init, "write_chat", lambda values, ctx=None: None)
    for platform, want in (("web", 0), ("slack", 1)):
        ensured.clear()
        monkeypatch.setattr(user_init, "ask_phase", lambda pid, ctx, p=platform: {"chat-platform": p})
        ctx: dict = {}
        user_init.phase_chat(ctx)
        assert len(ensured) == want and ctx["chat"] == platform, platform


@pytest.fixture
def no_slack(monkeypatch):
    """This process as an install without Slack's packages: importing one
    fails as it would there."""
    for name in ("slack_bolt", "slack_bolt.adapter", "slack_bolt.adapter.socket_mode",
                 "slack_sdk", "slack_sdk.errors"):
        monkeypatch.setitem(sys.modules, name, None)


SLACK_ENV = {"SLACK_BOT_TOKEN": "xoxb-made-up", "SLACK_APP_TOKEN": "xapp-made-up",
             "EA_SLACK_CHANNEL_NAME": "ea", "EA_SLACK_CHANNEL_ID": "C0"}


def _ea_dir(tmp_path: Path, block: dict) -> Path:
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True, exist_ok=True)
    (ea / "config" / "ea-config.json").write_text(json.dumps({"chat": block}))
    return ea


def test_a_slack_chat_without_the_packages_fails_with_one_plain_line(tmp_path, no_slack):
    """The bot and every command-line sender build the front end through
    load_frontend: with Slack's packages missing they get a ChatError of one
    line that names the missing module and the command, not an ImportError."""
    with pytest.raises(sf.SlackNotInstalled) as raw:
        sf.SlackFrontend("xoxb-made-up", channel_name="ea", channel_id="C0")
    assert raw.value.module == "slack_bolt" and isinstance(raw.value, ChatError)
    ea = _ea_dir(tmp_path, {"frontend": "slack"})
    for for_cli in (False, True):
        with pytest.raises(ChatError) as err:
            chat_pkg.load_frontend(ea_dir=ea, env=SLACK_ENV, for_cli=for_cli)
        line = str(err.value)
        assert "\n" not in line and not isinstance(err.value, ImportError)
        assert err.value.__cause__ is None and err.value.__suppress_context__
        assert ("slack_bolt" if not for_cli else "slack_sdk") in line
        assert f"-m pip install -r {ROOT / 'requirements-slack.txt'}" in line
    with pytest.raises(sf.SlackNotInstalled):
        fe = sf.SlackFrontend.__new__(sf.SlackFrontend)
        fe.bolt, fe._app_token = object(), "xapp-made-up"
        fe.run_forever()


def test_the_chat_reader_skips_a_slack_chat_without_the_packages_in_one_line(
        tmp_path, no_slack, monkeypatch, capsys):
    """The briefing's chat reader, the one sender the briefing runs on any
    install, says so on one line and goes on."""
    import chat_read
    ea = _ea_dir(tmp_path, {"frontend": "slack"})
    pkg = types.SimpleNamespace(load_frontend=lambda for_cli=True: chat_pkg.load_frontend(
        ea_dir=ea, env=SLACK_ENV, for_cli=for_cli))
    monkeypatch.setattr(chat_read, "_chat_pkg", lambda: pkg)
    assert chat_read._frontend() is None
    err = capsys.readouterr().err
    assert "frontend unavailable (the chat runs on Slack" in err and "Traceback" not in err


def test_a_web_chat_process_imports_no_slack_package(tmp_path):
    """In an interpreter of its own where importing Slack's packages fails
    (an install without them), the chat package, the Slack module itself
    (the bot imports it for the Slack card helpers) and a web chat front end
    load, and no Slack package is imported."""
    ea = _ea_dir(tmp_path, {"frontend": "web", "web": {"port": 0}})
    probe = f"""
import sys
class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {SLACK!r}:
            raise ModuleNotFoundError("No module named " + repr(name), name=name)
        return None
sys.meta_path.insert(0, Block())
sys.path.insert(0, {str(ROOT / "preprocessor")!r})
import chat
from chat import slack_frontend
fe = chat.load_frontend(ea_dir={str(ea)!r}, env={{}})
print(type(fe).__name__, sorted(m for m in sys.modules if m.split(".")[0] in {SLACK!r}))
"""
    r = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                       timeout=120, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.strip() == "WebFrontend []", r.stdout


def test_no_module_imports_a_slack_package_by_name():
    """Only the Slack front end reaches Slack's packages, at call time
    through _slack_module: no import statement anywhere in the code names
    one, so no start-up path loads them."""
    hits = []
    import repo_files
    for path in repo_files.product_python(ROOT):
        rel = path.relative_to(ROOT)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            if any(n.split(".")[0] in SLACK for n in names):
                hits.append(f"{rel}:{node.lineno}")
    assert hits == [], hits


def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_slack_packages",
                                                  ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_doctor_names_a_missing_slack_package_with_its_command(monkeypatch):
    doctor = _doctor()
    for gone, status in ((["slack-bolt"], "FAIL"), ([], "PASS")):
        doctor.RESULTS.clear()
        monkeypatch.setattr(install_plan, "missing", lambda files, g=gone: list(g))
        doctor.check_slack_packages()
        [row] = [r for r in doctor.RESULTS if r["name"] == "slack: packages"]
        assert row["status"] == status, row
        if gone:
            assert "slack-bolt" in row["detail"]
            assert f"-m pip install -r {ROOT / 'requirements-slack.txt'}" in row["fix"]


def test_an_update_runs_pip_only_on_the_release_s_pinned_list():
    """An update never removes a package and never runs setup.sh's pip
    line: the deploy hooks run no pip, so the Slack packages an install
    has stay, and the run of setup.sh an upgrade asks for (docs/INSTALL.md,
    Upgrade; the root step's cron step) is what adds them
    (tests/test_setup_crontab.py). The signed-release updater's one pip is
    scripts/pinned_packages.py's, on the release's signed pinned list into
    that release's own folder (tests/test_update_packages.py). A release
    whose lists name a package that list does not cover is held, with the
    one command to run (install_plan.install_words), which the updater
    only names (tests/test_update.py)."""
    for path in sorted((ROOT / ".githooks").glob("*")):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\bpip3?\b(?!e)", text.replace("PIPE", "")), path
    text = (ROOT / "scripts" / "update.py").read_text(encoding="utf-8")
    assert not re.search(r"\b(?:pip_run|pip_command|ensure|ensure_slack)\(", text)
    assert "ip.install_words(specs)" in text and "shlex.join(" in text
    assert not re.search(r"""["']-m["'],\s*["']pip["']""", text), "update.py starts no pip of its own"
    pinned = (ROOT / "scripts" / "pinned_packages.py").read_text(encoding="utf-8")
    assert len(re.findall(r"""["']-m["'],\s*["']pip["']""", pinned)) == 2, \
        "one download and one install, each with --no-deps"
    assert "uninstall" not in pinned


def test_the_bot_start_up_prints_the_one_line_when_the_front_end_cannot_be_built(capsys):
    """ea-chat-bot.py's try around load_frontend turns a ChatError into one
    `ea-chat-bot: <line>` exit, with no traceback."""
    from pathlib import Path
    from preprocessor import chat as _chat, owner_trust as _owner_trust
    src = (Path(__file__).resolve().parent.parent / "ea-chat-bot.py").read_text(encoding="utf-8")
    start = src.index("try:\n    FRONTEND = _chat.load_frontend()")
    block = src[start:src.index("# Posted cards", start)]

    def refuse():
        raise _chat.ChatError("the chat runs on Slack, and Slack's Python packages are not installed")

    ns = {"_chat": types.SimpleNamespace(ChatError=_chat.ChatError, load_frontend=refuse),
          "_owner_trust": _owner_trust, "sys": sys}
    with pytest.raises(SystemExit) as stopped:
        exec(block, ns)
    assert str(stopped.value) == ("ea-chat-bot: the chat runs on Slack, and Slack's Python packages "
                                  "are not installed")
    assert "Traceback" not in capsys.readouterr().err
