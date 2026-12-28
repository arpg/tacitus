"""scripts/install/owner_steps.py, the one list of install steps.

The setup page, install.sh's summary, docs/INSTALL.md "Your steps" and
the /setup skill all read it. These tests hold each of them to it: the
page's list is the source's, the INSTALL.md section names the same steps
with the same titles and commands in the same order, and the skill prints
the list instead of restating it.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
INSTALL_DIR = REPO / "scripts" / "install"
sys.path.insert(0, str(INSTALL_DIR))
import owner_steps as O  # noqa: E402
import setup_web  # noqa: E402
import user_init  # noqa: E402

GUIDE = (REPO / "docs" / "INSTALL.md").read_text()
SKILL = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()
WORDS = {"three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
         "eleven": 11, "twelve": 12, "thirteen": 13}
OPTIONS = [dict(chat_platform=c, google=g, codex=x, drive=d, mail=m)
           for c in ("web", "slack") for g in (True, False) for x in (False, True)
           for d in (False, True) for m in ("outlook", "gmail")]


@pytest.fixture(autouse=True)
def _no_recorded_harness(tmp_path, monkeypatch):
    """No pick recorded by install.sh, whatever this host's home holds."""
    monkeypatch.setenv("EA_HARNESS_FILE", str(tmp_path / "no-harness"))
    monkeypatch.setenv("EA_MODELS_FILE", str(tmp_path / "models"))


def _norm(text: str) -> str:
    return " ".join(text.split())


def test_it_runs_on_the_standard_library_alone():
    """install.sh runs it before the Python packages are installed."""
    for cmd in (["summary"], ["list", "--mode", "reviewer", "--platform", "macos"],
                ["list", "--json", "--codex", "--drive", "--chat", "slack"]):
        r = subprocess.run([sys.executable, "-I", "-S", str(INSTALL_DIR / "owner_steps.py"), *cmd],
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip()


def test_every_step_is_complete():
    ids = [s["id"] for s in O.STEPS]
    assert len(ids) == len(set(ids))
    for s in O.STEPS:
        assert s["title"] and s["why"].strip(), s["id"]
        assert chr(0x2014) not in repr(s), s["id"]
        if s["owner"]:
            assert s["where"], s["id"]
        assert set(s["when"]) <= {"platform", "chat", "chat_platform", "google", "codex",
                                  "drive", "drafting", "mail", "outlook"}, s["id"]
    for mode in O.MODES:
        for plat in O.PLATFORMS:
            for kw in OPTIONS:
                for s in O.select(mode, plat, **kw):
                    assert all(isinstance(s[f], bool) for f in O.FLAGS)
                    for cmd in s["commands"] + s["check"]:
                        assert "{" not in cmd and "}" not in cmd, cmd
                        for path in re.findall(r"(?:\./|/home/ea-bot/ea-system/|"
                                               r"/Users/ea-bot/ea-system/|/opt/ea-system/)?"
                                               r"((?:scripts|preprocessor|deploy)/[\w./-]+\.(?:py|sh))",
                                               cmd):
                            assert (REPO / path).is_file(), (cmd, path)


def test_counts_per_mode_and_platform():
    """The counts docs/INSTALL.md states, and the ones it implies."""
    def n(mode, plat, **kw):
        return len(O.owner_steps(mode, plat, **kw))
    assert n("assistant", "linux") == n("collaborator", "linux") == 7
    assert n("reviewer", "linux", google=False) == 3
    assert n("assistant", "macos") == n("collaborator", "macos") == 7, "one root step on macOS too"
    assert n("reviewer", "macos") == n("reviewer", "linux") == 6
    assert n("assistant", "linux", codex=True) == 9 == n("assistant", "macos", codex=True)
    assert n("assistant", "linux", drive=True) == 8 == n("reviewer", "linux", drive=True) + 1
    assert n("assistant", "linux", chat_platform="slack") == 7
    every = O.counts(O.owner_steps("assistant", "linux"))
    assert every == {"total": 7, "password": 1, "browser": 5, "device": 1, "it_wait": 1}
    assert O.counts(O.owner_steps("assistant", "macos")) == every
    for mode in O.MODES:
        for plat in O.PLATFORMS:
            steps = O.owner_steps(mode, plat)
            assert [s["id"] for s in steps if s["password"]] == ["root"], (mode, plat)


def test_a_gmail_install_drops_the_outlook_sign_in_and_its_it_wait():
    """A person with no Microsoft account: no Outlook sign-in and no IT
    group to wait for; one Google sign-in for Gmail and the same account's
    calendar, after the Google app."""
    for plat, outlook_total in (("linux", 7), ("macos", 7)):
        outlook = O.owner_steps("assistant", plat)
        gmail = O.owner_steps("assistant", plat, mail="gmail", gmail="rook.talbot@example.com")
        ids = [s["id"] for s in gmail]
        assert len(outlook) == outlook_total and len(gmail) == outlook_total - 1
        assert "outlook" not in ids and "google-signin" not in ids
        assert ids.index("google-app") < ids.index("gmail-signin")
        step = gmail[ids.index("gmail-signin")]
        assert step["commands"] == [
            "python3 preprocessor/gmail_client.py --setup --email rook.talbot@example.com",
            "python3 preprocessor/google_calendar_client.py --setup"]
        c = O.counts(gmail)
        assert c["it_wait"] == 0 and c["browser"] == O.counts(outlook)["browser"] - 1
    assert O.counts(O.owner_steps("assistant", "linux", mail="gmail")) == {
        "total": 6, "password": 1, "browser": 4, "device": 1, "it_wait": 0}
    # Without Google an Outlook install has no Google steps; a Gmail install
    # keeps them, since its mail is Google.
    assert "google-app" in [s["id"] for s in O.owner_steps("reviewer", "linux", google=False,
                                                            mail="gmail")]
    r = subprocess.run([sys.executable, "-I", "-S", str(INSTALL_DIR / "owner_steps.py"), "list",
                        "--mail", "gmail", "--json"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and '"gmail-signin"' in r.stdout


def test_the_setup_page_lists_the_gmail_steps_for_a_gmail_choice():
    ctx = {"profile": "assistant", "chat": "web", "recorded_mail_source": "gmail",
           "recorded_gmail_account": "rook.talbot@example.com"}
    ids = [s["id"] for s in setup_web.next_steps(ctx, "linux", {})]
    assert "gmail-signin" in ids and "outlook" not in ids


def test_the_setup_page_reads_its_list_from_the_source():
    """next_steps is the source's page list; each owner step on the page has
    the title and commands the source gives it, in the source's order."""
    for profile in O.MODES:
        for chat in ("web", "slack"):
            for plat, sysplat in (("linux", "linux"), ("macos", "darwin")):
                ctx = {"profile": profile, "chat": chat}
                env = {"GRAPH_AUTH_METHOD": "confidential"}
                page = setup_web.next_steps(ctx, sysplat, env)
                assert page == O.page_steps(ctx, sysplat, env, repo=setup_web.REPO)
                mine = [s for s in O.owner_steps(profile, plat, chat_platform=chat) if s["page"]]
                shown = [s for s in page if s["owner"]]
                assert [(s["title"], s["commands"] + s["check"]) for s in mine] == \
                    [(s["title"], s["commands"]) for s in shown], (profile, chat, plat)
                for s in page:
                    assert s["why"] and isinstance(s["commands"], list)


def test_the_page_hands_over_one_root_step():
    """On Linux and macOS the page lists the one root step where it listed
    the service account, the login, the serve line, the hardening (the
    services on macOS), mail mediation, the cron lines and the remaining
    root steps; the Codex sign-in, which needs ea-bot, comes after it on
    Linux."""
    for profile in O.MODES:
        for sysplat in ("linux", "darwin"):
            ids = [s["id"] for s in setup_web.next_steps({"profile": profile, "chat": "web"}, sysplat)]
            for gone in ("service-account", "bot-login", "overlay", "web-serve", "harden", "cron",
                         "mediation", "apply-host", "connectors"):
                assert gone not in ids, (profile, sysplat, gone)
            assert ids.index("style") < ids.index("root") < ids.index("checklist")
            root = next(s for s in setup_web.next_steps({"profile": profile}, sysplat)
                        if s["id"] == "root")
            assert root["commands"] == ["sudo bash deploy/apply-host.sh"] and root["password"]
        codex = [s["id"] for s in setup_web.next_steps({"profile": profile, "harness": "codex"},
                                                       "linux")]
        assert codex.index("root") < codex.index("codex") < codex.index("checklist")
        slack = [s["id"] for s in O.owner_steps(profile, "linux", chat_platform="slack")]
        assert profile == "reviewer" or slack.index("slack-app") < slack.index("root")


def test_the_serve_line_has_one_source():
    assert user_init.WEB_SERVE_LINE == O.WEB_SERVE_LINE == O.web_serve_line(sys.platform)
    assert O.WEB_SERVE_LINE.startswith("sudo tailscale serve --bg --https=8444")
    # Linux: the chat's private socket. A Mac has none: its loopback port. Each says why.
    assert O.web_serve_line("linux") == ("sudo tailscale serve --bg --https=8444 --set-path /chat "
                                         "unix:$HOME/.ea-private/webchat-serve.sock")
    for mac in ("darwin", "macos"):
        assert O.web_serve_line(mac) == ("sudo tailscale serve --bg --https=8444 --set-path /chat "
                                         "http://127.0.0.1:8470/chat")
    assert "private socket" in O.WEB_SERVE_WHY["linux"] and "Mac" in O.WEB_SERVE_WHY["macos"]
    # the docs print the same Linux line
    doc = (Path(O.__file__).resolve().parents[2] / "docs" / "security-owner-steps.md").read_text()
    assert O.web_serve_line("linux") in doc


def test_the_gate_step_says_how_to_go_back_to_the_earlier_gate():
    """The update removes the old tree before it checks the new gate, so
    the step names the commit to keep and the way back to it."""
    doc = (REPO / "docs" / "security-owner-steps.md").read_text()
    step = _norm(doc[doc.index("## 4. The Graph gate"):].split("\n## ")[0])
    assert "`cat /opt/ea-gate/COMMIT`" in step
    assert "git -C <your git checkout> worktree add <dir> <commit> sudo bash <dir>/deploy/enable-graph-gate.sh --update --from-checkout" in step
    assert "Never check out an older commit in the tree that deploys" in step
    script = (REPO / "deploy" / "enable-graph-gate.sh").read_text()
    assert '"$new/COMMIT"' in script and 'git -C "$GATE_REPO" archive "$GATE_REF"' in script


def test_the_docs_run_the_gate_script_from_opt_only_where_it_works_there():
    """/opt/ea-system holds no git data, and the script's preflight takes the
    code from the updater's history or refuses such a tree. So the docs give
    a command from there only for an action that has no preflight, and for
    the update beside the form from the git checkout."""
    script = (REPO / "deploy" / "enable-graph-gate.sh").read_text()
    bodies = dict(re.findall(r"^(\w+)\(\)\{\n(.*?)^\}", script, re.M | re.S))
    needs_git = {n for n, body in bodies.items() if re.search(r"\bpreflight\b", body)}
    assert "update" in needs_git and "gate_source\n" in bodies["preflight"]
    actions = {flag: call for flag, call in re.findall(r"^    (--[\w-]+)\) +(?:AUDIT_AFTER=1; )?(\w+)", script, re.M)}
    assert actions["--update"] == "update"
    seen = 0
    for page in (REPO / "docs").rglob("*.md"):
        for flag in re.findall(r"/opt/ea-system/deploy/enable-graph-gate\.sh\s*(--[\w-]+)?", page.read_text()):
            seen += 1
            assert flag in actions, (page.name, flag)
            both = page.name == "security-owner-steps.md" and flag == "--update"
            assert both or actions[flag] not in needs_git, (page.name, flag)
    assert seen
    doc = (REPO / "docs" / "security-owner-steps.md").read_text()
    update = "sudo bash <your git checkout>/deploy/enable-graph-gate.sh --update"
    row = next(ln for ln in doc.splitlines() if ln.startswith("| [4. "))
    step = doc[doc.index("## 4. The Graph gate"):].split("\n## ")[0]
    for command in (update, update.replace("<your git checkout>", "/opt/ea-system")):
        assert command in row and command in step.split("```")[1]


def test_the_summary_counts_the_steps_after_the_installer():
    for mode in O.MODES:
        for plat in O.PLATFORMS:
            steps = [s for s in O.owner_steps(mode, plat) if s["id"] != "installer"]
            text = _norm(O.summary(mode, plat))
            assert text.startswith("Yours to do ")
            assert f"{len(steps)} more steps need you" in text
            password = sum(s["password"] for s in steps)
            assert f"{password} {'asks' if password == 1 else 'ask'} for your password" in text
            assert f"For {mode} mode on" in text and "default" not in text
            assert f"do not add up to {len(steps)}" in text
    assert "(the default; setup asks first)" in _norm(O.summary(None, "linux"))
    for line in O.summary(None, "linux").splitlines():
        assert len(line) <= 72


# -- docs/INSTALL.md "Your steps" -------------------------------------------

def _section(start: str, end: str) -> str:
    return GUIDE[GUIDE.index(start):GUIDE.index(end)]


def _items(section: str) -> list[tuple[str, str]]:
    """(title, the item's text) of each numbered step."""
    found = re.findall(r"^\d+\. \*\*(.+?)\*\*(.*?)(?=^\d+\. \*\*|^\S|\Z)", section, re.M | re.S)
    return [(title.rstrip("."), _norm(body)) for title, body in found]


def _numbers(text: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", text)]


def test_install_md_lists_the_source_steps_in_order():
    steps = O.owner_steps("assistant", "linux")
    section = _section("### Your steps", "### Use Tacitus on your other devices")
    items = _items(section)
    assert [t for t, _ in items] == [s["title"] for s in steps]
    for (title, body), s in zip(items, steps):
        for cmd in s["commands"]:
            assert cmd in body, (title, cmd)
    assert "scripts/install/owner_steps.py" in section


def test_install_md_counts_and_numbers_match_the_source():
    assistant = O.owner_steps("assistant", "linux")
    ids = [s["id"] for s in assistant]
    head = GUIDE[:GUIDE.index("## 1. Before you start")]
    m = re.search(r"needs (\w+) steps from you", head)
    assert m and WORDS[m.group(1)] == len(assistant)
    m = re.search(r"A `reviewer` install without Google needs (\w+)\.", _norm(head))
    assert m and WORDS[m.group(1)] == len(O.owner_steps("reviewer", "linux", google=False))
    second = _norm(_section("### Keep a second terminal open", "### What setup asks"))
    m = re.search(r"\(steps ([\d, and]+) below\)", second)
    assert m and _numbers(m.group(1)) == [i for i, s in enumerate(assistant, 1)
                                          if s["where"] == O.SECOND]
    tail = _norm(_section("The count leaves out the IT request", "### Use Tacitus on your other devices"))
    m = re.search(r"A `reviewer` install skips steps? ([\d, and]+); without Google it also skips "
                  r"steps? ([\d, and]+)\.", tail)
    assert m, tail
    reviewer = [s["id"] for s in O.owner_steps("reviewer", "linux")]
    bare = [s["id"] for s in O.owner_steps("reviewer", "linux", google=False)]
    assert _numbers(m.group(1)) == [i for i, x in enumerate(ids, 1) if x not in reviewer]
    assert sorted(_numbers(m.group(1)) + _numbers(m.group(2))) == \
        [i for i, x in enumerate(ids, 1) if x not in bare]
    assert f"same {[k for k, v in WORDS.items() if v == len(assistant)][0]} steps" in tail
    assert len(O.owner_steps("collaborator", "linux")) == len(assistant)
    codex = next(s for s in O.owner_steps("assistant", "linux", codex=True) if s["id"] == "codex")
    assert codex["commands"][0] in tail
    drive = [s for s in O.owner_steps("reviewer", "linux", drive=True) if s["id"] == "drive-terminal"]
    assert drive[0]["commands"][0] in tail and "connect Google Drive <account>" in tail
    slack = [s["id"] for s in O.owner_steps("assistant", "linux", chat_platform="slack")]
    assert "slack-app" in slack and "phone" not in slack
    assert slack.index("slack-app") == slack.index("root") - 1
    assert f"the Slack app (SETUP.md \"Slack\") comes before step {ids.index('root') + 1}" in tail
    assert f"there is no step {ids.index('phone') + 1}" in tail


def test_the_codex_step_is_the_same_on_a_mac():
    for plat in ("linux", "macos"):
        ids = [s["id"] for s in O.owner_steps("assistant", plat, codex=True)]
        assert ids.index("codex") > ids.index("root"), "the account it signs in is the root step's"
        assert "codex" not in [s["id"] for s in O.owner_steps("assistant", plat)]
    step = {p: next(s for s in O.owner_steps("assistant", p, codex=True) if s["id"] == "codex")
            for p in ("linux", "macos")}
    assert step["linux"] == step["macos"]


def test_install_md_says_macos_has_the_same_steps():
    """On macOS the one root step takes the macOS order: the paragraph says
    so, names each script it runs there, and the count is the source's."""
    linux = O.owner_steps("assistant", "linux")
    mac = O.owner_steps("assistant", "macos")
    assert [s["id"] for s in mac] == [s["id"] for s in linux]
    i = [s["id"] for s in linux].index("root") + 1
    tail = _norm(_section("Each part of step", "### Use Tacitus on your other devices"))
    assert f"On macOS step {i} is the same command" in tail
    for script in ("deploy/apply-host-macos.sh", "scripts/install/setup-ea-user-macos.sh",
                   "deploy/macos/install-services.sh", "deploy/enable-mail-mediation.sh"):
        assert f"`{script}`" in tail, script
        assert (REPO / script).is_file(), script
    words = [k for k, v in WORDS.items() if v == len(mac)][0]
    assert f"{words} steps for `assistant`, as on Linux" in tail


# -- the /setup skill -------------------------------------------------------

def test_the_skill_prints_the_list_and_hands_over_the_one_root_step():
    assert "python3 scripts/install/owner_steps.py list" in _norm(SKILL)
    assert "never restate it" in _norm(SKILL)
    assert "two on Linux, three on macOS" not in SKILL, "the count lives in the source"
    sec8 = SKILL[SKILL.index("## 8. Acceptance"):SKILL.index("## 9. First week")]
    apply = sec8.index("`sudo bash deploy/apply-host.sh`")
    assert apply < sec8.index("python3 scripts/ea-doctor.py --profile <name>")
    para = sec8[sec8.rfind("\n\n", 0, apply):apply]
    assert "second" in para and "on Linux and on macOS" in _norm(para)
    assert "boundary-audit.py --dry-run" in _norm(sec8) and "one screen" in _norm(sec8)
    mac = _norm(sec8[sec8.index("On macOS the same command"):])
    assert mac.index("install-services.sh") < mac.index("enable-mail-mediation.sh") \
        < mac.index("the cron lines")
    assert "deploy/apply-host-macos.sh" in mac
    root = next(s for s in O.STEPS if s["id"] == "root")
    assert root["commands"][0] in SKILL


@pytest.mark.parametrize("mode", O.MODES)
def test_list_prints_where_and_what_each_step_needs(mode):
    r = subprocess.run([sys.executable, str(INSTALL_DIR / "owner_steps.py"), "list", "--mode", mode,
                        "--platform", "linux"], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    steps = O.owner_steps(mode, "linux")
    assert r.stdout.startswith(f"Your steps in {mode} mode on Linux: {len(steps)},")
    for i, s in enumerate(steps, 1):
        assert f"{i:2d}. {s['title']}" in r.stdout
        for cmd in s["commands"]:
            assert f"Type:  {cmd}" in r.stdout
    assert "Needs: your password" in r.stdout and "Where: the second terminal" in r.stdout


def test_the_steps_name_the_assistant_from_the_brand(tmp_path, monkeypatch):
    """The lines a person reads take the assistant's name from the brand;
    identifiers (ea-bot, ~/.ea, EA-Managed) stay."""
    import json
    sys.path.insert(0, str(REPO / "preprocessor"))
    import brand
    named = tmp_path / "brand.json"
    named.write_text(json.dumps({"product": "Lab Desk", "assistant": "Robin"}))
    monkeypatch.setenv("EA_BRAND_FILE", str(named))
    brand.reset()
    try:
        steps = {s["id"]: s for s in O.select("assistant", "linux", drive=True)}
        assert steps["outlook"]["why"].startswith("Robin reads your mail")
        assert steps["packages"]["why"].startswith("Robin's scripts")
        assert "Robin's own account" in steps["root"]["why"]
        for s in steps.values():
            for text in (s["title"], s["why"], s["text"]):
                assert "the EA " not in text and "The EA " not in text, (s["id"], text)
                assert "{assistant}" not in text, s["id"]
        assert "EA-Managed" in steps["ea-managed"]["title"]
    finally:
        brand.reset()


def _step_text(steps, id_):
    return next(s for s in steps if s["id"] == id_)["text"]


def test_a_chat_install_signs_in_to_google_calendar_and_gmail_from_the_chat():
    chat = O.owner_steps("assistant", "linux", mail="gmail", gmail="rook.talbot@example.com")
    text = _step_text(chat, "gmail-signin")
    assert "connect Gmail rook.talbot@example.com" in text
    assert "connect Google Calendar rook.talbot@example.com" in text
    assert "label changes" in text and "--labels" in text
    outlook = O.owner_steps("assistant", "linux", accounts=["rook.talbot@example.com"])
    assert "connect Google Calendar rook.talbot@example.com" in _step_text(outlook, "google-signin")
    # The terminal commands stay as the way without the chat.
    step = next(s for s in chat if s["id"] == "gmail-signin")
    assert step["commands"][0].startswith("python3 preprocessor/gmail_client.py --setup --email ")


def test_an_install_without_a_chat_keeps_the_terminal_sign_ins():
    for mail, id_ in (("gmail", "gmail-signin"), ("outlook", "google-signin")):
        text = _step_text(O.owner_steps("reviewer", "linux", mail=mail), id_)
        assert "connect " not in text and "chat" not in text


# -- Claude, Codex or both ---------------------------------------------------

def _words(step):
    return " ".join((step["title"], step["why"], step["text"], *step["commands"], *step["check"]))


@pytest.mark.parametrize("plat", O.PLATFORMS)
@pytest.mark.parametrize("mode", O.MODES)
def test_codex_alone_has_no_step_that_asks_for_claude(mode, plat):
    for kw in OPTIONS:
        steps = O.owner_steps(mode, plat, models=("codex",), **{**kw, "codex": False})
        ids = [s["id"] for s in steps]
        assert ids.index("codex-own") < ids.index("root") < ids.index("codex")
        for s in steps:
            assert "claude" not in _words(s).lower().replace("claude or codex", ""), s["id"]
            assert "Claude" not in s["where"], s["id"]
    root = steps[ids.index("root")]
    assert not root["browser"] and root["password"]
    # Said before the first sign-in: there are two, and why.
    first = steps[ids.index("codex-own")]
    assert "You sign in to Codex twice" in first["why"] and first["commands"] == ["codex login"]
    # A computer without a screen has its own command, on the page and in the list.
    assert "type codex login --device-auth instead" in first["text"]
    assert "Type:  codex login --device-auth  (in its place" in O.render_list(steps, mode, plat)
    # A mode without a chat is promised none.
    second = steps[ids.index("codex")]
    assert ("in the chat" in _words(second)) == (mode != "reviewer")


def test_each_of_the_three_cases_has_its_own_steps():
    ids = {m: [s["id"] for s in O.owner_steps("assistant", "linux", models=m)]
           for m in (("claude",), ("codex",), ("claude", "codex"))}
    assert ids[("claude",)] == [s["id"] for s in O.owner_steps("assistant", "linux")]
    assert ids[("codex",)] == ids[("claude", "codex")]
    assert set(ids[("codex",)]) - set(ids[("claude",)]) == {"codex-own", "codex"}
    both = {s["id"]: s for s in O.owner_steps("assistant", "linux", models=("claude", "codex"))}
    assert "Claude login" in _words(both["root"]) and both["root"]["browser"]
    # A pick with no recorded models (an install.sh from before the question).
    assert O.models_for("codex") == ("claude", "codex") and O.models_for("claude") == ("claude",)
    assert O.models_for("codex", ("codex",)) == ("codex",)


def test_the_recorded_models_drive_the_page_and_the_printed_list(tmp_path):
    rec = O.models_file()
    ctx = {"profile": "assistant", "chat": "web"}
    page = [s["id"] for s in O.page_steps(ctx, "linux")]
    assert "codex-alone" not in page and "codex-own" not in page and O.recorded_models() == ()
    rec.write_text("codex\n")
    page = O.page_steps(ctx, "linux")
    assert page[0]["id"] == "codex-alone" and not page[0]["owner"]
    # One item to a line, on the page and in the terminal.
    assert page[0]["items"] == list(O.CODEX_ALONE)
    said = O.render_page(page)
    assert said.count("\n    - ") == len(O.CODEX_ALONE)
    assert "reviewer mode has no chat, so there you cannot ask it anything" in _norm(said)
    assert "bash scripts/install/ea-bot-token.sh" in page[0]["text"]
    r = subprocess.run([sys.executable, str(INSTALL_DIR / "owner_steps.py"), "list"],
                       capture_output=True, text=True, timeout=60)
    assert "Sign in to Codex in your own account" in r.stdout and "Claude login" not in r.stdout
    rec.write_text("claude codex\n")
    assert O.recorded_models() == ("claude", "codex")
    page = [s["id"] for s in O.page_steps(ctx, "linux")]
    assert "codex-alone" not in page and "codex-own" in page
    for word in ("gpt", "", "codex claude", "claude gpt"):
        rec.write_text(word)
        assert O.recorded_models() == (), word
    # install.sh passes the record's own form, a person types "both".
    for form in ("both", "claude codex"):
        r = subprocess.run([sys.executable, str(INSTALL_DIR / "owner_steps.py"), "summary",
                            "--models", form], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and "10 more steps" not in r.stdout, r.stderr
        assert "8 more steps need you" in r.stdout
