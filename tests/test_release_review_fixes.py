#!/usr/bin/env python3
"""The plugin trust and bot fixes from the release review.

A locked plugin is read only through the owner's lock, whatever its live
manifest says; the install policy comes only from the owner-private file;
an adopted agent-zone plugin needs explicit consent; a tool grant has one
shape; the context grants are part of the accepted manifest; a card token
lives owner-private on a mediated install and a resident executor's check
goes through the mediator; the dash rewrite leaves code spans alone; a
plugin card is claimed once; the session registry writes under a lock.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import types
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO))
# A sandboxed EA_DIR makes this process a resident one for resident_io, so
# its writes act directly on the test's temp paths.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-review-fixes-")

import plugin_cards as C  # noqa: E402
import plugin_install as I  # noqa: E402
import plugin_manifest as PM  # noqa: E402
import plugin_registry as R  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _v2(name: str, **extra) -> dict:
    m = {"manifest_version": 2, "name": name, "zone": "agent",
         "capabilities": {"chat": {"skill": "skill.md", "keywords": ["go"]},
                          "schedules": [{"label": "daily", "cron": "0 1 * * *"}]}}
    m.update(extra)
    return m


def _lock_with(name: str, manifest: dict, enabled: bool = True) -> dict:
    norm, errors = PM.normalize(manifest, name)
    assert not errors, errors
    summary = PM.capability_summary(norm)
    digest = PM.capability_digest(summary)
    return {"lock_version": 1, "plugins": {name: {
        "name": name, "zone": "agent", "enabled": enabled, "manifest": norm,
        "capability_digest": digest, "accepted": {"digest": digest, "how": "accepted"},
        "files": {}}}}


# ── a locked directory is never a v1 plugin ───────────────────────────

def test_a_v1_rewrite_of_a_locked_plugin_is_ignored(tmp_path, monkeypatch):
    pdir = tmp_path / "plugins"
    d = pdir / "locked-one"
    d.mkdir(parents=True)
    (d / "skill.md").write_text("skill")
    # The resident downgrades the manifest to v1 with a chat trigger.
    (d / "plugin.json").write_text(json.dumps(
        {"name": "locked-one", "enabled": True, "slack": {"skill": "skill.md", "keywords": ["x"]}}))
    lock = _lock_with("locked-one", _v2("locked-one"), enabled=False)
    monkeypatch.setattr(R, "managed_plugins", lambda lock=None, **k: [])
    R._CACHE["sig"] = None
    found = R.discover_interactive_plugins(pdir, lock=lock)
    assert [p.name for p in found] == []
    assert R.plugin_tool_grants(pdir, lock=lock) == []
    # With no lock at all the same directory is an ordinary v1 plugin.
    R._CACHE["sig"] = None
    assert [p.name for p in R.discover_interactive_plugins(pdir)] == ["locked-one"]


def test_schedule_config_follows_the_lock_for_a_locked_name(monkeypatch):
    lock = _lock_with("locked-one", _v2("locked-one"), enabled=False)
    live_v1 = {"name": "locked-one", "enabled": True, "schedule": "0 1 * * *"}
    monkeypatch.setattr(R, "get_plugin", lambda name, lock=None, **k: None)
    assert R.schedule_config(live_v1, (), name="locked-one", lock=lock)["enabled"] is False
    # a v1 plugin the lock does not hold: the owner never adopted it
    assert R.schedule_config({"name": "free-one", "enabled": True}, (), name="free-one",
                             lock=lock)["enabled"] is False


def test_locked_names_lists_every_entry_enabled_or_not():
    lock = _lock_with("a", _v2("a"), enabled=False)
    assert R.locked_names(lock) == {"a"}
    assert R.locked_names({"plugins": {}}) == set()
    assert R.locked_names({"junk": 1}) == set()


# ── the install policy has one source ─────────────────────────────────

def test_policy_never_falls_back_to_the_residents_config(tmp_path, monkeypatch):
    cfg = tmp_path / "config"
    cfg.mkdir()
    (cfg / "ea-config.json").write_text(json.dumps({"plugins": {"trusted_sources": ["*"]}}))
    monkeypatch.setattr(R, "EA_DIR", tmp_path)
    monkeypatch.setattr(R, "_is_owner", lambda: False)
    assert R.install_policy() == {"trusted_sources": [], "blocked_sources": []}
    monkeypatch.setattr(R, "_is_owner", lambda: True)
    monkeypatch.setattr(R._owner_trust, "private_dir", lambda: tmp_path / "nowhere")
    assert R.install_policy() == {"trusted_sources": [], "blocked_sources": []}


# ── adopt needs consent for the agent zone ────────────────────────────

def test_adopting_an_agent_zone_plugin_needs_explicit_consent(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    agent = tmp_path / "plugins"
    d = agent / "mine"
    d.mkdir(parents=True)
    (d / "skill.md").write_text("skill")
    (d / "plugin.json").write_text(json.dumps(_v2("mine")))
    out = []
    ctx = I.Context(private=private, agent_dir=agent, ea_dir=tmp_path / "ea", out=out.append)
    policy = {"trusted_sources": ["*"], "blocked_sources": []}
    with pytest.raises(I.PluginError) as e:
        I.adopt(ctx, "mine", zone="agent", accept=False, policy=policy)
    assert e.value.code == I.EXIT_CONSENT
    entry = I.adopt(ctx, "mine", zone="agent", accept=True, policy=policy)
    assert entry["accepted"]["how"] in ("accepted", "trusted-source")
    assert ctx.read_lock()["plugins"]["mine"]["enabled"] is True


# ── one shape of tool grant ───────────────────────────────────────────

@pytest.mark.parametrize("grant", [
    "Bash(python3 {plugin_dir}/../../bin/x *)", "Bash(*)", "Bash(bash {plugin_dir}/x.sh)",
    "Read({plugin_dir}/*)", "Bash(python3 {plugin_dir}/x.py; rm -rf /)",
])
def test_a_tool_grant_outside_the_one_shape_is_an_error(grant):
    _norm, errors = PM.normalize(_v2("p", capabilities={
        "chat": {"skill": "skill.md", "keywords": ["go"]}, "tools": [grant]}), "p")
    assert any("capabilities.tools" in e for e in errors), errors


def test_the_usual_grant_passes():
    _norm, errors = PM.normalize(_v2("p", capabilities={
        "chat": {"skill": "skill.md", "keywords": ["go"]},
        "tools": ["Bash(python3 {plugin_dir}/*.py *)", "Bash(python3 {plugin_dir}/collect.py)"]}), "p")
    assert errors == []


# ── context grants ride in the accepted manifest ──────────────────────

def test_context_grants_are_normalised_and_summarised_only_when_present():
    plain, errors = PM.normalize(_v2("p"), "p")
    assert errors == [] and plain["context"] == {}
    assert "context" not in PM.capability_summary(plain)
    withctx, errors = PM.normalize(_v2("p", context={
        "ledger_read": "own", "ledger_write": False, "graph_actions": ["search-mail", "get-message"],
        "fetch_url": True, "google_calendar": False}), "p")
    assert errors == []
    assert withctx["context"] == {"ledger_read": "own", "fetch_url": True,
                                  "graph_actions": ["get-message", "search-mail"]}
    summary = PM.capability_summary(withctx)
    assert summary["context"] == withctx["context"]
    assert PM.capability_digest(summary) != PM.capability_digest(PM.capability_summary(plain))
    assert any("search-mail" in line for line in PM.describe(summary))
    _n, errors = PM.normalize(_v2("p", context={"ledger_read": "all", "graph_actions": ["X Y"]}), "p")
    assert len(errors) == 2


# ── card tokens ───────────────────────────────────────────────────────

def test_the_token_file_is_owner_private_on_a_mediated_install(tmp_path, monkeypatch):
    monkeypatch.setattr(C._owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(C._owner_trust, "private_dir", lambda: tmp_path / "private")
    monkeypatch.setattr(C, "mediated_install", lambda: True)
    assert C.token_path() == tmp_path / "private" / C.TOKEN_FILE
    monkeypatch.setattr(C, "mediated_install", lambda: False)
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    assert C.token_path() == tmp_path / "ea" / "state" / C.TOKEN_FILE
    # An explicit directory wins either way.
    assert C.token_path(tmp_path / "x") == tmp_path / "x" / "state" / C.TOKEN_FILE


def test_a_resident_executor_asks_the_mediator(monkeypatch):
    seen = {}

    class _P:
        returncode = 0
        stdout = '{"ok": true}\n'

    def run(argv, **kw):
        seen["argv"] = argv
        return _P()

    monkeypatch.setattr(C, "_is_resident", lambda: True)
    monkeypatch.setattr(C, "mediated_install", lambda: True)
    monkeypatch.setattr(C.subprocess, "run", run)
    assert C.consume_token("tok", "p", "c", {"x": 1}) is True
    argv = seen["argv"]
    assert argv[1].endswith("plugin_cards.py") and argv[2] == C.CONSUME_VERB
    assert argv[argv.index("--action") + 1] == C.action_of("p", "c", {"x": 1})
    assert argv[argv.index("--token") + 1] == "tok"
    _P.returncode, _P.stdout = 1, '{"ok": false}\n'
    assert C.consume_token("tok", "p", "c", {"x": 1}) is False


def test_the_cli_takes_a_token_once_as_the_owner(tmp_path, monkeypatch, capsys):
    path = tmp_path / "state" / C.TOKEN_FILE
    raw = C.mint_token("p", "c", {"x": 1}, path=path)
    monkeypatch.setattr(C, "token_path", lambda ea_dir=None: path)

    class _MM:
        @staticmethod
        def forward_or_none(tool, argv):
            return None

        @staticmethod
        def check_child_parse(parser, args):
            return None

    monkeypatch.setitem(sys.modules, "mail_mediation", _MM)
    action = C.action_of("p", "c", {"x": 1})
    assert C.main([C.CONSUME_VERB, "--action", action, "--token", raw]) == 0
    assert C.main([C.CONSUME_VERB, "--action", action, "--token", raw]) == 1
    assert C.main([C.CONSUME_VERB, "--action", "card:bad", "--token", raw]) == 2
    out = capsys.readouterr().out.strip().splitlines()
    assert json.loads(out[0]) == {"ok": True} and json.loads(out[1]) == {"ok": False}


def test_the_mediator_lists_the_verb():
    import mail_mediation as M
    import mail_mediator as MM
    assert M.SAFE["plugin_cards"] == {"consume-token"}
    assert MM.TOOLS["plugin_cards"].name == "plugin_cards.py"
    assert M.is_safe("plugin_cards", "consume-token")
    assert not M.is_safe("plugin_cards", "mint-token")


# ── the bot ───────────────────────────────────────────────────────────

def test_the_bot_mints_without_naming_a_store_and_claims_each_card_once():
    i = BOT_SRC.index("def _run_plugin_card(")
    body = BOT_SRC[i:BOT_SRC.index("\n\n\n", i)]
    assert "_pcards.mint_token(lp.name, spec[\"id\"], item)" in body
    assert "TOKEN_FILE" not in body
    for handler in ("def handle_approve_plugin_card(", "def handle_cancel_plugin_card("):
        j = BOT_SRC.index(handler)
        hb = BOT_SRC[j:BOT_SRC.index("\n\n\n", j)]
        assert "_reject_if_stale_confirmation(ev" in hb
        assert "if not _claim_plugin_card(ev):" in hb


def test_a_plugin_card_claim_is_one_shot():
    start = BOT_SRC.index("_PLUGIN_CARD_CLAIMS: set")
    end = BOT_SRC.index("@app.action(\"plugin_card_approve\")", start)

    class _Log:
        def info(self, *a, **k):
            pass

    ns = {"threading": threading, "log": _Log()}
    exec(compile(BOT_SRC[start:end], "ea-chat-bot.py[claims]", "exec"), ns)

    class _Card:
        channel, id = "C1", "m1"

    class _Ev:
        card = _Card()

    assert ns["_claim_plugin_card"](_Ev()) is True
    assert ns["_claim_plugin_card"](_Ev()) is False


def test_the_dash_rewrite_leaves_code_spans_alone():
    ns = {"re": re, "html": __import__("html")}
    import ast
    tree = ast.parse(BOT_SRC)
    picked = []
    for node in tree.body:
        names = set()
        if isinstance(node, ast.FunctionDef):
            names = {node.name}
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    names.add(t.id)
                elif isinstance(t, ast.Tuple):
                    names |= {e.id for e in t.elts if isinstance(e, ast.Name)}
        if any(("dash" in n.lower() or "mask" in n.lower() or n.isupper()
                or n.startswith("_TIME")) for n in names):
            picked.append(node)
    for _ in range(3):
        for node in picked:
            try:
                exec(compile(ast.Module([node], []), "x", "exec"), ns)
            except Exception:
                pass
    f = ns["_replace_dashes"]
    for text in ("Run <code>git log --oneline</code> now",
                 "Use `--flag` here", "<pre>a -- b</pre>",
                 "```\nmake --jobs 4\n```"):
        assert f(text) == text, text
    assert f("See `--flag` -- then stop") == "See `--flag`, then stop"


def test_the_rotation_holds_the_old_session_lock_and_journals():
    body = bot_source.block("def _maybe_rotate_room_session(", "# ---- Verify before you assert")
    assert "old_lock.acquire(blocking=False)" in body
    assert "old_lock.release()" in body
    assert "_journal_room_rotation(room, old, new, size)" in body
    assert "project_store.py" in body
    i = BOT_SRC.index("with _room_rotate_lock(channel):\n        if not sched_lane and not session_key:")
    j = BOT_SRC.index("got_session_lock = session_lock.acquire(blocking=False)", i)
    assert j - i < 900


def test_the_reply_check_second_pass_carries_the_code_evidence():
    import reply_check_pass
    code = {"results": [{"kind": "ledger", "claim": "X is submitted", "ref": "x-1",
                         "outcome": "contradicted", "why": "status open"},
                        {"kind": "mail", "claim": "They replied", "ref": "c",
                         "outcome": "held", "why": ""}]}
    text = reply_check_pass.prompt({"ledger": ["X is submitted"], "mail": ["They replied"],
                                    "negative": []}, code, script_dir="/t")
    assert "X is submitted: ledger read of x-1 found status open" in text
    assert "They replied" in text and "found" not in text.split("They replied")[-1][:40]


# ── the session registry writes under a lock ──────────────────────────

def test_registry_writers_do_not_lose_each_others_rows(tmp_path, monkeypatch):
    import session_registry as ss
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    monkeypatch.setattr(ss, "REGISTRY", tmp_path / "state" / "slack-sessions.json")
    threads = [f"t-{i}" for i in range(40)]
    workers = [threading.Thread(target=ss.lookup, args=(t,)) for t in threads]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    reg = json.loads(ss.REGISTRY.read_text())
    assert set(reg) == set(threads)
    assert len({r["session_id"] for r in reg.values()}) == 40
    sid = reg["t-0"]["session_id"]
    ss.remember("t-0", title="first")
    ss.mark_used("t-1")
    assert ss.describe("t-0")["meta"]["title"] == "first"
    assert ss.lookup("t-0")[0] == sid
    assert "_atomic" not in [n for n in dir(ss) if n == "_atomic"]


def test_a_registry_the_resident_cannot_read_is_never_written(tmp_path, monkeypatch):
    import session_registry as ss
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    state = tmp_path / "state"
    state.mkdir()
    victim = tmp_path / "victim.json"
    victim.write_text(json.dumps({"t-x": {"session_id": "0" * 8 + "-0000-0000-0000-" + "0" * 12}}))
    os.symlink(victim, state / "slack-sessions.json")
    monkeypatch.setattr(ss, "REGISTRY", state / "slack-sessions.json")
    sid, resumable, meta = ss.lookup("t-x")
    assert not resumable and meta == {}
    assert json.loads(victim.read_text())["t-x"]["session_id"].startswith("00000000")
    assert ss.set_title("t-x", "nope") is False



class _NoTerminal:
    def isatty(self):
        return False


class _NoAccounts:
    def get_accounts(self):
        return []


def test_the_graph_sign_in_command_runs_with_no_terminal(monkeypatch):
    """A `!` command in Claude Code has no terminal. The library refuses an
    interactive sign-in there (a headless subprocess would hang on it), but
    graph_client.py's own command line is a sign-in the user asked for, and
    its flows read nothing from the keyboard."""
    msal = pytest.importorskip("msal")  # noqa: F841
    import graph_client as gc
    monkeypatch.setattr(gc.sys, "stdin", _NoTerminal())
    monkeypatch.setattr(gc, "_app", _NoAccounts())
    monkeypatch.setattr(gc, "_source_token", lambda: None)
    monkeypatch.setattr(gc, "_use_confidential", lambda: False)
    monkeypatch.setattr(gc, "_interactive_seed", lambda *a, **k: "signed-in")
    monkeypatch.setattr(gc, "_published_seed", lambda *a, **k: "signed-in")
    monkeypatch.setattr(gc, "_SIGN_IN_REQUESTED", False)
    with pytest.raises(gc.SignInNeeded, match="No Outlook sign-in yet"):
        gc.authenticate()
    monkeypatch.setattr(gc, "_SIGN_IN_REQUESTED", True)
    assert gc.authenticate() == "signed-in"
    src = (REPO / "preprocessor" / "graph_client.py").read_text()
    main = src[src.index('if __name__ == "__main__":'):]
    assert main.index("_SIGN_IN_REQUESTED = True") < main.index("token = authenticate()")


def test_the_bot_names_a_missing_chat_setting():
    src = bot_source.text()
    assert "try:\n    FRONTEND = _chat.load_frontend()\nexcept KeyError as _missing:\n    sys.exit(" in src
    assert "the chat setting {_missing.args[0]} is not set" in src


def test_harden_counts_a_unit_up_only_when_its_process_stays():
    """Type=simple reads active the moment a crashing bot restarts; the
    check holds the same MainPID for 15s before it reports the unit up."""
    harden = (REPO / "deploy" / "harden-permissions.sh").read_text()
    loop = harden[harden.index("for svc in $UNITS; do"):]
    assert 'pid="$(systemctl show -p MainPID --value "$svc"' in loop
    assert 'state="restarting"' in loop and 'journalctl -u "$svc" -n 6' in loop
    assert 'UNITS="${UNITS:+$UNITS }ea-mail-mediator"' in harden
    assert "BOT_RETIRE=1" in harden and "the bot is not hardened yet" in harden



def _bot_function(name: str, ns: dict):
    """One function of ea-chat-bot.py, run in ns (its decorator left out)."""
    import ast
    src = bot_source.text()
    for node in ast.parse(src).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            exec(compile(ast.get_source_segment(src, node), "ea-chat-bot.py", "exec"), ns)
            return ns[name]
    raise AssertionError(f"no function {name}")


class _NoModalFrontend:
    def __init__(self, refuse=()):
        self.posts, self.refuse = [], set(refuse)

    def supports(self, what):
        return False

    def post(self, channel, text, *, thread_ts=None, unfurl=True):
        if channel in self.refuse:
            raise RuntimeError(f"no thread {thread_ts} in {channel}")
        self.posts.append((channel, thread_ts, text))
        return types.SimpleNamespace(id=f"m{len(self.posts)}")

    def permalink(self, channel, msg_id):
        return f"https://chat.example/{channel}/{msg_id}"


def _edit_tap(fe, value, subject="Lab visit"):
    """An Edit tap on a Send card at the top of the owner's DM: the card
    is the first message of a thread of its own (w200 opens t200)."""
    ns = {"FRONTEND": fe, "_verify_button_user": lambda ev: True, "CHANNEL_ID": "main",
          "_delivery_channel": lambda key: {"t100": "main", "t300": "dm"}.get(key, "main"),
          "_card_value": lambda ev: value,
          "_fetch_draft_body": lambda did, *acct: {"subject": subject, "body": "x"} if subject
          else {"error": "offline"},
          "_draft_account": lambda v: ("outlook", ""), "_one_list": lambda: False,
          "_cards_in_thread": lambda: False,
          "log": types.SimpleNamespace(debug=lambda *a, **k: None, warning=lambda *a, **k: None)}
    handle = _bot_function("handle_edit_draft", ns)
    card = types.SimpleNamespace(thread_key="t200", channel="dm", id="w200")
    handle(types.SimpleNamespace(card=card))


def test_an_edit_tap_asks_in_the_conversation_that_made_the_draft():
    """With no modal, the question goes to the conversation the card's
    value names, never the card's own thread, and a line under the card
    links to the question there."""
    fe = _NoModalFrontend()
    _edit_tap(fe, {"draft_id": "d1", "thread_ts": "t100", "ea_channel": "main"})
    (ch1, key1, ask), (ch2, key2, pointer) = fe.posts
    assert (ch1, key1) == ("main", "t100")
    assert "What should I change in the draft to *Lab visit*?" in ask and "new Send" in ask
    assert (ch2, key2) == ("dm", "w200")
    assert "https://chat.example/main/m1" in pointer and "in the conversation" in pointer
    # a conversation in the DM, as the Replies thread is, is still not the card
    fe = _NoModalFrontend()
    _edit_tap(fe, {"draft_id": "d1", "thread_ts": "t300", "ea_channel": "dm"})
    assert [p[:2] for p in fe.posts] == [("dm", "t300"), ("dm", "w200")]
    assert "https://chat.example/dm/m1" in fe.posts[1][2]


def test_a_draft_from_no_conversation_is_asked_about_under_its_card():
    fe = _NoModalFrontend()
    _edit_tap(fe, {"draft_id": "d1"}, subject="")
    assert len(fe.posts) == 1 and "What should I change in the draft?" in fe.posts[0][2]
    assert fe.posts[0][:2] == ("dm", "w200"), "asked under the card"
    # a conversation that is gone refuses the question: it goes under the card
    fe = _NoModalFrontend(refuse={"main"})
    _edit_tap(fe, {"draft_id": "d1", "thread_ts": "t100"})
    assert len(fe.posts) == 1 and fe.posts[0][:2] == ("dm", "w200")
    assert "*Lab visit*" in fe.posts[0][2]


class _TapsOnlyFrontend(_NoModalFrontend):
    """The web chat: its DM (Action requests) takes button presses only."""
    dm_takes_text = False

    def is_dm(self, channel):
        return channel == "dm"


def test_where_the_dm_takes_taps_only_the_question_opens_a_conversation_in_the_ea_channel():
    """On the web chat nobody types in Action requests: a draft from no
    conversation, or from one in the DM (the Replies thread), is asked about
    in a new conversation in the EA channel, and the card points there. A
    draft from a conversation in a talk place is asked about there."""
    for value in ({"draft_id": "d1"}, {"draft_id": "d1", "thread_ts": "t300", "ea_channel": "dm"}):
        fe = _TapsOnlyFrontend()
        _edit_tap(fe, value)
        (ch1, key1, ask), (ch2, key2, pointer) = fe.posts
        assert (ch1, key1) == ("main", None), value  # a new conversation
        assert "What should I change in the draft to *Lab visit*?" in ask
        assert (ch2, key2) == ("dm", "w200") and "https://chat.example/main/m1" in pointer
    fe = _TapsOnlyFrontend()
    _edit_tap(fe, {"draft_id": "d1", "thread_ts": "t100", "ea_channel": "main"})
    assert [p[:2] for p in fe.posts] == [("main", "t100"), ("dm", "w200")]


class _ModalFrontend:
    def __init__(self):
        self.posts, self.modals = [], []

    def supports(self, what):
        return True

    def post(self, channel, text, *, thread_ts=None, unfurl=True):
        self.posts.append((channel, thread_ts, text))

    def open_modal(self, trigger, view):
        self.modals.append((trigger, view))


def _account_fn():
    from preprocessor import draft_events
    ns = {"_GMAIL_ACCOUNT": "me@example.test", "_load_draft_confirms": dict,
          "_draft_events": types.SimpleNamespace(read_since=lambda n: [], system_of=draft_events.system_of)}
    exec(bot_source.defs("_draft_home", "_reply_draft_account"), ns)
    return _bot_function("_draft_account", ns)


def test_edit_opens_a_gmail_draft_too():
    """A Gmail draft's Edit reads it from its own account and opens the box,
    as an Outlook draft's does."""
    fe, reads = _ModalFrontend(), []
    ns = {"FRONTEND": fe, "_verify_button_user": lambda ev: True, "json": __import__("json"),
          "_card_value": lambda ev: {"draft_id": "g1", "email_system": "gmail",
                                     "gmail_email": "other@example.test"},
          "_fetch_draft_body": lambda did, system, acct: reads.append((did, system, acct))
          or {"to": "pat@example.test", "subject": "Hi", "body": "Hello"},
          "_draft_account": _account_fn(),
          "log": types.SimpleNamespace(warning=lambda *a, **k: None)}
    handle = _bot_function("handle_edit_draft", ns)
    handle(types.SimpleNamespace(card=types.SimpleNamespace(channel="dm", id="w1"),
                                 trigger_id="web:t"))
    assert reads == [("g1", "gmail", "other@example.test")]
    assert not fe.posts, fe.posts
    (trigger, view), = fe.modals
    assert trigger == "web:t" and view["blocks"][1]["element"]["initial_value"] == "Hello"


def test_the_card_value_names_the_drafts_account():
    acct = _account_fn()
    assert acct({"draft_id": "d"}) == ("outlook", "")
    assert acct({"email_system": "gmail"}) == ("gmail", "me@example.test")
    assert acct({"email_system": "gmail", "gmail_email": "b@example.test"}) == ("gmail", "b@example.test")


# The clock the Send card tests read: a card posted at NOW is inside its
# click window, one posted 49 hours before is past it.
NOW = 1_800_000_000.0
_CLOCK = types.SimpleNamespace(time=lambda: NOW)


def _state_fn(registry: dict):
    """The bot's _draft_confirmation_state over `registry`, on the pinned clock."""
    return _bot_function("_draft_confirmation_state", {
        "_load_draft_confirms": lambda: registry, "time": _CLOCK, "MAX_CONFIRM_AGE_HOURS": 48})


def _bot_constant(name: str):
    """A literal module constant of ea-chat-bot.py."""
    import ast
    for node in ast.parse(bot_source.text()).body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"no constant {name}")


def test_a_gmail_edit_saves_through_mail_actions(tmp_path, monkeypatch):
    import subprocess
    runs, built = [], []

    def run(cmd, **kw):
        runs.append(cmd)
        return types.SimpleNamespace(stdout='{"draft_id": "g1"}', returncode=0, stderr="")
    monkeypatch.setattr(subprocess, "run", run)
    registry = {"g1": {"status": "live", "channel": "dm", "message_ts": "1.1", "posted_at": NOW}}
    ns = {"FRONTEND": types.SimpleNamespace(post=lambda **k: None, update_card=lambda *a: None),
          "CHANNEL_ID": "main", "_private_tmp": lambda: tmp_path, "_HELPER_PY": "python3",
          "SCRIPT_DIR": REPO, "Path": __import__("pathlib").Path, "os": __import__("os"),
          "json": __import__("json"), "_draft_account": _account_fn(),
          "_build_send_confirmation": lambda *a: built.append(a) or (None, "x"),
          "_load_draft_confirms": lambda: registry, "_draft_confirmation_state": _state_fn(registry),
          "log": types.SimpleNamespace(info=lambda *a: None, error=lambda *a: None)}
    _bot_function("_apply_draft_edit", ns)({"draft_id": "g1", "email_system": "gmail",
                                            "thread_ts": "t1"}, "New text")
    (cmd,), = [runs]
    assert cmd[1].endswith("mail_actions.py") and cmd[2:9] == [
        "update-draft", "--provider", "gmail", "--account", "me@example.test", "--draft-id", "g1"]
    assert built == [("main", "t1", "g1", "gmail", "me@example.test")]


def _edit(tmp_path, monkeypatch, registry: dict):
    """Save an edit opened on card 1.1 of draft d1 with `registry` as the
    Send card registry: (cards redrawn, cards posted, cards retired, notes)."""
    import subprocess
    out = {"updated": [], "posted": [], "retired": [], "notes": [], "built": [], "marks": []}
    monkeypatch.setattr(subprocess, "run",
                        lambda cmd, **kw: types.SimpleNamespace(stdout="{}", returncode=0, stderr=""))
    ns = {"FRONTEND": types.SimpleNamespace(post=lambda **k: out["notes"].append(k.get("text")),
                                            update_card=lambda ref, card: out["updated"].append(ref)),
          "CHANNEL_ID": "main", "_private_tmp": lambda: tmp_path, "_HELPER_PY": "python3",
          "SCRIPT_DIR": REPO, "Path": __import__("pathlib").Path, "os": __import__("os"),
          "json": __import__("json"), "_draft_account": _account_fn(),
          "_build_send_confirmation": lambda *a: out["built"].append(a[:2])
          or (types.SimpleNamespace(content_fingerprint="f"), None),
          "_load_draft_confirms": lambda: registry, "_draft_confirmation_state": _state_fn(registry),
          "_card_ref": lambda ch, ts: (ch, ts), "_card_summary": lambda c: {},
          "_set_draft_fingerprint": lambda *a, **k: out["marks"].append(k),
          "_post_send_confirmation": lambda *a, **k: (out["posted"].append(a[2]), out["marks"].append(k))
          and ("dm", "3.3"),
          "_replace_buttons_with_status": lambda ch, ts, text: out["retired"].append((ch, ts, text)),
          "_replaced_card_line": lambda head, where: f"{head} new card at {where[1]}",
          "log": types.SimpleNamespace(info=lambda *a: None, error=lambda *a: None,
                                       warning=lambda *a: None)}
    _bot_function("_apply_draft_edit", ns)({"draft_id": "d1", "dm_channel": "dm",
                                            "message_ts": "1.1", "thread_ts": "t1"}, "New")
    return out


def test_an_edit_window_redraws_the_drafts_live_card_not_the_one_it_was_opened_from(tmp_path, monkeypatch):
    # The window was opened on the first card; a chat revision then retired
    # it and posted a second. Saving must not bring the first back live and
    # leave the second with the old text.
    out = _edit(tmp_path, monkeypatch,
                {"d1": {"status": "live", "channel": "dm", "message_ts": "2.2", "posted_at": NOW - 3600,
                        "ea_channel": "room", "thread_ts": "t2"}})
    assert out["updated"] == [("dm", "2.2")] and out["posted"] == [] and out["retired"] == []
    # Its buttons keep answering to the conversation of the live card.
    assert out["built"] == [("room", "t2")]
    assert out["notes"] == [":pencil2: Draft revised in chat; the Send block shows the new text."]
    # His text is not the assistant's: the send record keeps the drafted body.
    assert out["marks"] == [{"edited_in_card": True}]


def test_an_edit_with_no_live_card_posts_a_new_one(tmp_path, monkeypatch):
    out = _edit(tmp_path, monkeypatch,
                {"d1": {"status": "retired", "channel": "dm", "message_ts": "1.1", "posted_at": NOW}})
    assert out["updated"] == [] and out["posted"] == ["d1"] and out["retired"] == []
    assert out["marks"][0]["edited_in_card"] is True


def test_an_edit_on_a_card_past_its_window_posts_a_new_card_and_points_the_old_one_at_it(
        tmp_path, monkeypatch):
    # Its buttons refuse the click, so the new text goes on a card that can
    # still be sent, and the old card stops offering buttons.
    out = _edit(tmp_path, monkeypatch, {"d1": {"status": "live", "channel": "dm", "message_ts": "2.2",
                                               "posted_at": NOW - 49 * 3600}})
    assert out["updated"] == [] and out["posted"] == ["d1"]
    assert out["retired"] == [("dm", "2.2", ":pencil2: Revised. new card at 3.3")]


def test_an_edit_gives_no_card_to_a_finished_draft_or_one_being_sent(tmp_path, monkeypatch):
    for status, said in (("consumed", "marked sent"), ("sending", "had already started")):
        out = _edit(tmp_path, monkeypatch, {"d1": {"status": status, "channel": "dm",
                                                   "message_ts": "2.2", "posted_at": NOW}})
        assert out["updated"] == [] and out["posted"] == [] and out["retired"] == [], status
        assert len(out["notes"]) == 1 and said in out["notes"][0], status


def test_a_draft_counts_as_unsent_only_when_a_read_says_so():
    for read, want in (({"is_draft": True}, True), ({"is_draft": None}, True),
                       ({"is_draft": False}, False), ({"error": "gone"}, False)):
        ns = {"_fetch_draft_body": lambda *a, **k: read}
        assert _bot_function("_draft_still_unsent", ns)("d1") is want, read
    assert _bot_function("_draft_still_unsent", {"_fetch_draft_body": None})("") is False


def test_the_owners_mail_in_a_thread_counts_from_a_minute_before_the_card():
    from datetime import datetime, timezone
    msgs = [{"from": {"address": "pat@example.test"}, "sent": "2027-01-15T08:10:00Z"},
            {"from": {"address": "me@example.test"}, "sent": "2027-01-15T08:10:00Z", "is_draft": True},
            {"from": {"address": "me@example.test"}, "sent": "2027-01-15T07:58:00Z"},
            {"from": {"address": "Me@Example.test"}, "sent": "2027-01-15T08:05:00Z"}]
    ns = {"_graph_json": lambda *a: {"messages": msgs}, "_USER_EMAIL": "me@example.test",
          "datetime": datetime, "timezone": timezone, "SENT_TEXT_CHARS": 50000}
    for helper in ("_utc_text", "_owner_sent_message"):
        _bot_function(helper, ns)
    found = _bot_function("_owner_sent_in_thread", ns)
    card_at = datetime(2027, 1, 15, 8, 0, tzinfo=timezone.utc).timestamp()
    assert found("c1", card_at) == "2027-01-15T08:05:00Z"
    assert found("c1", card_at + 3600) == ""
    assert found("", card_at) == ""


def _sent_myself(monkeypatch, *, unsent: bool, owner_sent: str = "", system: str = "outlook",
                 posted_at: float = NOW):
    """Press Done: I sent it on card 1.1 of draft d1: what it posted, marked,
    closed, wrote on the card and ran."""
    import subprocess
    out = {"posted": [], "marked": [], "closed": [], "status": [], "ran": [], "asked": []}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: out["ran"].append(cmd)
                        or types.SimpleNamespace(stdout="{}", returncode=0, stderr=""))
    ev = types.SimpleNamespace(card=types.SimpleNamespace(channel="dm", id="1.1"))
    ns = {"_verify_button_user": lambda ev: True, "_wait_for_delete": lambda *a: False,
          "_card_value": lambda ev: {"thread_ts": "t1", "draft_id": "d1", "conversation_id": "c1",
                                     "ea_channel": "main", "email_system": system},
          "_draft_account": _account_fn(), "_draft_still_unsent": lambda *a: unsent,
          "_load_draft_confirms": lambda: {"d1": {"status": "live", "posted_at": posted_at}},
          "_owner_sent_in_thread": lambda conv, since: out["asked"].append((conv, since)) or owner_sent,
          "SENT_MYSELF_STILL_A_DRAFT": _bot_constant("SENT_MYSELF_STILL_A_DRAFT"),
          "FRONTEND": types.SimpleNamespace(post=lambda **k: out["posted"].append(k)),
          "_mark_draft_confirmation": lambda *a, sent=False, sent_at="": out["marked"].append((*a, sent, sent_at)),
          "_close_ledger_for_draft": lambda *a, **k: out["closed"].append((a, k)),
          "_replace_buttons_with_status": lambda ch, ts, text: out["status"].append(text),
          "_with_closed": lambda text, closed: text,
          "_file_admissions_after_send": lambda conv: None,
          "_hold_offered_times": lambda conv, **k: out.setdefault("held", []).append(conv),
          "_offer_invite": lambda *a, **k: None,
          "SCRIPT_DIR": REPO, "json": json,
          "log": types.SimpleNamespace(info=lambda *a: None, warning=lambda *a: None)}
    _bot_function("handle_sent_myself", ns)(ev)
    return out


def test_done_i_sent_it_closes_nothing_while_the_draft_is_unsent(monkeypatch):
    out = _sent_myself(monkeypatch, unsent=True)
    assert out["marked"] == [] and out["closed"] == [] and out["status"] == [] and out["ran"] == []
    # The line goes under the card the owner pressed, which keeps its buttons.
    (post,), = [out["posted"]]
    assert (post["channel"], post["thread_ts"]) == ("dm", "1.1")
    assert post["text"] == _bot_constant("SENT_MYSELF_STILL_A_DRAFT")[1]
    assert "Nothing was closed" in post["text"] and "ledger" not in post["text"].lower()
    assert out["asked"] == [("c1", NOW)]


def test_done_i_sent_it_closes_when_the_owners_own_reply_went_out_in_the_thread(monkeypatch):
    # He answered from Outlook, not with this draft: his word stands, with
    # his send's time as the evidence clock and the signal of his press.
    out = _sent_myself(monkeypatch, unsent=True, owner_sent="2027-01-15T08:05:00Z")
    assert out["posted"] == [] and out["marked"] == [("d1", "consumed", True, "2027-01-15T08:05:00Z")]
    ((args, kw),) = out["closed"]
    assert args == ("main", "t1", "c1", "d1")
    assert kw["how"] == "sent_myself" and kw["sent_at"] == "2027-01-15T08:05:00Z"
    assert out["status"] == [":incoming_envelope: Done. You sent it yourself. "
                             "This draft is still in your Drafts."]
    assert any("archive-conversation" in cmd for cmd in out["ran"])


def test_done_i_sent_it_takes_the_owners_word_when_the_draft_is_gone(monkeypatch):
    out = _sent_myself(monkeypatch, unsent=False)
    assert out["posted"] == [] and out["asked"] == [] and out["marked"] == [("d1", "consumed", True, "")]
    ((_args, kw),) = out["closed"]
    assert kw["how"] == "sent_myself" and kw["sent_at"] == ""
    assert out["status"] == [":incoming_envelope: Done. You sent it yourself."]
    assert any("archive-conversation" in cmd for cmd in out["ran"])


def test_done_i_sent_it_on_an_unsent_gmail_draft_reads_no_outlook_thread(monkeypatch):
    out = _sent_myself(monkeypatch, unsent=True, system="gmail")
    assert out["asked"] == [] and out["closed"] == []
    assert out["posted"][0]["text"] == _bot_constant("SENT_MYSELF_STILL_A_DRAFT")[0]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
