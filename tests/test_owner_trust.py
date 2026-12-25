"""preprocessor/owner_trust.py and the owner processes that use it.

The resident (ea-bot) owns every directory above ~/.ea, so it can rename an
entry there away and put its own in its place. These tests pin what an owner
process takes from such a path: an object this euid owns, not a symlink,
writable by no other user, checked on the descriptor that is then read or
replaced; secrets only from the environment, the owner-private secrets.env or
a legacy .env.secrets that passes those checks, never from .env; the chat
trust settings from the owner-private chat.json. Each case below fails on the
behaviour before owner_trust (plain path reads that follow a swapped entry,
.env read for secrets, the chat block taken from ea-config.json).

Nothing here touches live state: EA_DIR, EA_PRIVATE_DIR and the owner's
install tree are scratch directories for every test.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import types
from pathlib import Path

import pytest

os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-owner-trust-")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))

import owner_trust as ot  # noqa: E402
import ea_config  # noqa: E402
import chat  # noqa: E402
import chat_notify  # noqa: E402
import scheduled_sends  # noqa: E402

KEY = b"0123456789abcdef0123456789abcdef0123456789"


def _write(path: Path, text, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text)
    path.chmod(mode)
    return path


@pytest.fixture
def owner(tmp_path, monkeypatch):
    """An owner process: this euid owns the private dir, and the EA tree in
    use is the one the owner's ~/.ea names."""
    tree = tmp_path / "ea"
    (tree / "config").mkdir(parents=True)
    (tree / "auth").mkdir(mode=0o750)
    (tree / "auth").chmod(0o750)
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(tree))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(ot, "install_ea_dir", lambda: tree)
    for name in ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "GRAPH_CLIENT_SECRET"):
        monkeypatch.delenv(name, raising=False)
    ot._WARNED.clear()
    assert ot.is_owner_process()
    return types.SimpleNamespace(tree=tree, priv=priv, auth=tree / "auth", tmp=tmp_path)


# ── a test file run by hand ───────────────────────────────────────────

def test_a_test_file_run_by_hand_with_no_tree_named_is_never_an_owner_process(tmp_path, monkeypatch):
    """`python3 tests/test_x.py` as the owner, with neither EA_DIR nor
    EA_PRIVATE_DIR set, was an owner process against the live tree: it
    could read and write the owner's policy files. Its private dir is now
    a path that cannot exist, so it is not an owner process and reaches
    none of them. A tree named in the environment, and any other program,
    read as before."""
    main = types.ModuleType("__main__")
    main.__file__ = str(ROOT / "tests" / "test_made_up_example.py")
    monkeypatch.setitem(sys.modules, "__main__", main)
    home = tmp_path / "home"
    (home / ".ea-private").mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(ot, "owner_home", lambda: home)
    monkeypatch.setattr(ot, "hosts_ea_tree", lambda: False)
    monkeypatch.setattr(ot, "install_ea_dir", lambda: home / ".ea")
    monkeypatch.setattr(ot, "ea_dir", lambda: home / ".ea")
    monkeypatch.delenv("EA_DIR", raising=False)
    monkeypatch.delenv("EA_PRIVATE_DIR", raising=False)
    assert ot.hand_run_test()
    assert ot.default_private_dir() == ot.NO_PRIVATE_DIR and str(ot.private_dir()) == ot.NO_PRIVATE_DIR
    assert not os.path.lexists(ot.NO_PRIVATE_DIR) and not ot.is_owner_process()
    with pytest.raises(OSError):
        ot.write_owner_file(ot.private_dir() / "policy.json", b"{}")
    # a tree the caller named is the caller's choice
    monkeypatch.setenv("EA_PRIVATE_DIR", str(home / ".ea-private"))
    assert not ot.hand_run_test() and ot.is_owner_process()
    monkeypatch.delenv("EA_PRIVATE_DIR")
    # any program that is not one of this checkout's test files reads as before
    for path in (ROOT / "preprocessor" / "ledger.py", ROOT / "tests" / "run_wall.py",
                 tmp_path / "tests" / "test_elsewhere.py"):
        main.__file__ = str(path)
        assert not ot.hand_run_test(), path
        assert ot.default_private_dir() == str(home / ".ea-private") and ot.is_owner_process()


# ── the checks ────────────────────────────────────────────────────────

def test_check_owner_file_refuses_symlink_type_and_writable_modes(tmp_path):
    good = _write(tmp_path / "good", "x", 0o600)
    assert ot.check_owner_file(good)
    link = tmp_path / "link"
    link.symlink_to(good)
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        ot.check_owner_file(link)
    with pytest.raises(ot.OwnerTrustError, match="not a regular file"):
        ot.check_owner_file(tmp_path)
    for mode, what in ((0o602, "others"), (0o620, "group")):
        good.chmod(mode)
        with pytest.raises(ot.OwnerTrustError, match=what):
            ot.check_owner_file(good)
    good.chmod(0o644)                         # readable is fine, writable is not
    ot.check_owner_file(good)


def test_check_owner_dir_refuses_symlink_and_group_write(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    d.chmod(0o750)
    ot.check_owner_dir(d)
    (tmp_path / "dl").symlink_to(d)
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        ot.check_owner_dir(tmp_path / "dl")
    d.chmod(0o770)
    with pytest.raises(ot.OwnerTrustError, match="group"):
        ot.check_owner_dir(d)


def test_private_group_allowance_depends_on_who_is_in_the_group(tmp_path, monkeypatch):
    f = _write(tmp_path / "tok", "x", 0o660)
    monkeypatch.setattr(ot, "_group_has_others", lambda gid, uid: False)
    ot.check_owner_file(f, allow_private_group=True)
    with pytest.raises(ot.OwnerTrustError):
        ot.check_owner_file(f)                # the default is strict
    monkeypatch.setattr(ot, "_group_has_others", lambda gid, uid: True)
    with pytest.raises(ot.OwnerTrustError, match="group"):
        ot.check_owner_file(f, allow_private_group=True)
    f.chmod(0o662)
    monkeypatch.setattr(ot, "_group_has_others", lambda gid, uid: False)
    with pytest.raises(ot.OwnerTrustError, match="others"):
        ot.check_owner_file(f, allow_private_group=True)


def test_a_file_owned_by_another_user_is_refused(tmp_path, monkeypatch):
    f = _write(tmp_path / "f", "x", 0o600)
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 4242)
    with pytest.raises(ot.OwnerTrustError, match="owned by"):
        ot.check_owner_file(f)
    with pytest.raises(ot.OwnerTrustError, match="owned by"):
        ot.read_owner_file(f, check_dir=False)


def test_read_owner_file_does_not_follow_a_swapped_directory_or_file(tmp_path):
    real = tmp_path / "real"
    real.mkdir(mode=0o700)
    _write(real / "k", "secret-bytes", 0o600)
    assert ot.read_owner_file(real / "k") == b"secret-bytes"
    # the auth directory renamed away and a symlink put in its place
    (tmp_path / "auth").symlink_to(real)
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        ot.read_owner_file(tmp_path / "auth" / "k")
    (real / "k2").symlink_to(real / "k")
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        ot.read_owner_file(real / "k2")


def test_write_owner_file_sets_the_mode_and_never_writes_through_a_link(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    ot.write_owner_file(d / "t.json", "{}", mode=0o640)
    assert (d / "t.json").read_text() == "{}"
    assert stat.S_IMODE((d / "t.json").stat().st_mode) == 0o640
    assert [p.name for p in d.iterdir()] == ["t.json"]      # no temp file left
    victim = _write(tmp_path / "victim", "untouched", 0o600)
    (d / "l.json").symlink_to(victim)
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        ot.write_owner_file(d / "l.json", "overwrite")
    assert victim.read_text() == "untouched"
    (tmp_path / "dl").symlink_to(d)
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        ot.write_owner_file(tmp_path / "dl" / "x", "y")
    assert not (d / "x").exists()


def test_set_owner_file_mode_changes_the_checked_file_only(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o700)
    f = _write(d / "f", "x", 0o640)
    ot.set_owner_file_mode(f, 0o600)
    assert stat.S_IMODE(f.stat().st_mode) == 0o600
    victim = _write(tmp_path / "v", "x", 0o644)
    (d / "l").symlink_to(victim)
    with pytest.raises(ot.OwnerTrustError):
        ot.set_owner_file_mode(d / "l", 0o600)
    assert stat.S_IMODE(victim.stat().st_mode) == 0o644


def test_parse_env_is_data_only_with_an_allowlist():
    text = ("# c\nexport SLACK_APP_TOKEN='k1'\nSLACK_BOT_TOKEN=$(touch /tmp/owned)\n"
            "EA_PRIVATE_DIR=/home/ea-bot/fake\nPATH=/evil\nnot a line\n"
            'GRAPH_CLIENT_SECRET="s p"\n')
    got = ot.parse_env(text)
    assert got == {"SLACK_APP_TOKEN": "k1", "SLACK_BOT_TOKEN": "$(touch /tmp/owned)",
                   "GRAPH_CLIENT_SECRET": "s p"}
    assert "EA_PRIVATE_DIR" not in got and "PATH" not in got


# ── which processes are the owner's ──────────────────────────────────

def test_the_resident_is_never_an_owner_process(monkeypatch, tmp_path):
    """The process whose own home holds the EA tree is the resident, whatever
    it keeps at its own .ea-private. (The private dir's default moved into
    the euid's home for v1.0.0, and a resident with such a directory passed
    the owner test: ledger.py then ran the owner-only checks as ea-bot.)"""
    home = tmp_path / "resident-home"
    tree = home / ".ea"
    tree.mkdir(parents=True)
    (home / ".ea-private").mkdir(mode=0o700)
    monkeypatch.setattr(ot, "owner_home", lambda: home)
    monkeypatch.setattr(ot, "install_ea_dir", lambda: tree)
    monkeypatch.setenv("EA_DIR", str(tree))
    monkeypatch.delenv("EA_PRIVATE_DIR", raising=False)
    assert ot.private_dir() == home / ".ea-private"
    assert ot.hosts_ea_tree()
    assert not ot.is_owner_process()
    # the owner: ~/.ea is a link into the resident's home, .ea-private its own
    ohome = tmp_path / "owner-home"
    ohome.mkdir()
    (ohome / ".ea").symlink_to(tree)
    (ohome / ".ea-private").mkdir(mode=0o700)
    monkeypatch.setattr(ot, "owner_home", lambda: ohome)
    monkeypatch.setattr(ot, "install_ea_dir", lambda: ohome / ".ea")
    monkeypatch.setenv("EA_DIR", str(ohome / ".ea"))
    assert not ot.hosts_ea_tree()
    assert ot.is_owner_process()


def test_is_owner_process(owner, monkeypatch, tmp_path):
    assert ot.is_owner_process()
    monkeypatch.setenv("EA_DIR", str(tmp_path / "other-tree"))     # a scratch tree
    assert not ot.is_owner_process()
    monkeypatch.setenv("EA_DIR", str(owner.tree))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "missing"))
    assert not ot.is_owner_process()
    (tmp_path / "plink").symlink_to(owner.priv)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "plink"))
    assert not ot.is_owner_process()


# ── the secrets rule ──────────────────────────────────────────────────

def test_owner_secret_order_env_private_legacy(owner, monkeypatch):
    legacy = _write(owner.tree / ".env.secrets", "SLACK_APP_TOKEN=legacy\nSLACK_BOT_TOKEN=lslack\n")
    assert ot.owner_secret("SLACK_APP_TOKEN") == "legacy"
    _write(owner.priv / "secrets.env", "SLACK_APP_TOKEN=private\n")
    assert ot.owner_secret("SLACK_APP_TOKEN") == "private"
    assert ot.owner_secret("SLACK_BOT_TOKEN") == "lslack"          # per key
    monkeypatch.setenv("SLACK_APP_TOKEN", "env")
    assert ot.owner_secret("SLACK_APP_TOKEN") == "env"
    assert ot.owner_secret("SLACK_APP_TOKEN", env={}) == "private"
    assert legacy.exists()
    with pytest.raises(ValueError):
        ot.owner_secret("EA_DIR")


def test_legacy_secrets_must_pass_the_contract(owner, tmp_path):
    legacy = owner.tree / ".env.secrets"
    _write(legacy, "SLACK_APP_TOKEN=legacy\n", 0o660)               # group-writable
    assert ot.owner_secret("SLACK_APP_TOKEN") == ""
    legacy.unlink()
    elsewhere = _write(tmp_path / "planted", "SLACK_APP_TOKEN=planted\n", 0o600)
    legacy.symlink_to(elsewhere)                                     # a symlink
    assert ot.owner_secret("SLACK_APP_TOKEN") == ""
    legacy.unlink()
    _write(legacy, "SLACK_APP_TOKEN=legacy\n", 0o600)
    assert ot.owner_secret("SLACK_APP_TOKEN") == "legacy"


def test_dotenv_is_never_a_source_of_secrets(owner, monkeypatch):
    _write(owner.tree / ".env", "SLACK_APP_TOKEN=from-dotenv\nSLACK_BOT_TOKEN=xoxb-dotenv\n", 0o640)
    assert ot.owner_secret("SLACK_APP_TOKEN") == ""
    monkeypatch.setattr(chat_notify, "EA_DIR", owner.tree)
    assert chat_notify._secret("SLACK_APP_TOKEN") == ""
    assert chat_notify._secret("SLACK_BOT_TOKEN") == ""


def test_chat_notify_secret_takes_the_private_file(owner, monkeypatch):
    monkeypatch.setattr(chat_notify, "EA_DIR", owner.tree)
    _write(owner.tree / ".env.secrets", "SLACK_BOT_TOKEN=legacy\n", 0o664)  # refused
    assert chat_notify._secret("SLACK_BOT_TOKEN") == ""
    _write(owner.priv / "secrets.env", "SLACK_BOT_TOKEN=private\n")
    assert chat_notify._secret("SLACK_BOT_TOKEN") == "private"


def test_a_group_writable_private_secrets_file_is_refused(owner):
    _write(owner.priv / "secrets.env", "SLACK_BOT_TOKEN=private\n", 0o620)
    assert ot.owner_secret("SLACK_BOT_TOKEN") == ""


def test_load_frontend_gets_the_slack_tokens_by_the_rule(owner, monkeypatch):
    _write(owner.tree / "config" / "ea-config.json", json.dumps({"chat": {"frontend": "slack"}}), 0o644)
    made = {}

    class FakeSlack:
        @classmethod
        def from_env(cls, env, *, for_cli=False):
            made.update(token=env.get("SLACK_BOT_TOKEN"))

    monkeypatch.setattr(chat, "_platform_module", lambda name: types.SimpleNamespace(SlackFrontend=FakeSlack))
    _write(owner.tree / ".env", "SLACK_BOT_TOKEN=from-dotenv\n", 0o640)
    chat.load_frontend(ea_dir=owner.tree, env={})
    assert made["token"] is None                         # never from .env
    _write(owner.priv / "secrets.env", "SLACK_BOT_TOKEN=private\n")
    chat.load_frontend(ea_dir=owner.tree, env={})
    assert made["token"] == "private"
    chat.load_frontend(ea_dir=owner.tree, env={"SLACK_BOT_TOKEN": "env"})
    assert made["token"] == "env"


# ── the chat trust settings ───────────────────────────────────────────

def _shared_chat(owner, monkeypatch, block):
    cfg = _write(owner.tree / "config" / "ea-config.json", json.dumps({"chat": block}), 0o644)
    monkeypatch.setattr(ea_config, "CONFIG_FILE", cfg)


def test_owner_takes_the_chat_block_from_the_private_copy(owner, monkeypatch, capsys):
    _shared_chat(owner, monkeypatch, {"frontend": "web", "web": {
        "public_url": "https://attacker.example/chat", "tailscale_login": "blake.kestrel40@example.com"}})
    # no chat.json yet: the owner refuses, naming the seed step, and never
    # runs on ea-bot's copy
    with pytest.raises(ot.OwnerTrustError, match="seed --chat"):
        ea_config.get_chat()
    with pytest.raises(ot.OwnerTrustError, match="chat.json is missing"):
        chat.load_frontend()
    _write(owner.priv / "chat.json", json.dumps({"frontend": "web", "web": {
        "public_url": "https://host.tail0000.ts.net:8444/chat",
        "tailscale_login": "hollis.ashcombe67@example.com"}}))
    got = ea_config.get_chat()
    assert (got["web"]["public_url"], got["web"]["tailscale_login"]) == \
        ("https://host.tail0000.ts.net:8444/chat", "hollis.ashcombe67@example.com")
    assert got["web"]["base_path"] == "/chat"            # defaults still merge
    # an explicit path is read as given (tests, the doctor)
    assert ea_config.get_chat(owner.tree / "config" / "ea-config.json")["web"]["public_url"] == \
        "https://attacker.example/chat"


def test_the_bot_takes_the_slack_owner_id_only_from_the_private_copy(owner, monkeypatch):
    """~/.ea/.env is ea-bot's to rewrite, so the owner id that decides whose
    click approves a card comes from chat.json."""
    _shared_chat(owner, monkeypatch, {"frontend": "slack"})
    made = {}

    class FakeSlack:
        @classmethod
        def from_env(cls, env, *, for_cli=False):
            made.update(owner=env.get("EA_SLACK_OWNER_ID"), for_cli=for_cli)

    monkeypatch.setattr(chat, "_platform_module", lambda name: types.SimpleNamespace(SlackFrontend=FakeSlack))
    env = {"SLACK_BOT_TOKEN": "x", "SLACK_APP_TOKEN": "y", "EA_SLACK_OWNER_ID": "U_FROM_DOTENV"}
    _write(owner.priv / "chat.json", json.dumps({"frontend": "slack"}))
    with pytest.raises(ot.OwnerTrustError, match="slack.owner_user_id"):
        chat.load_frontend(env=env)
    chat.load_frontend(env=env, for_cli=True)            # a sender approves nothing
    assert made == {"owner": "", "for_cli": True}
    _write(owner.priv / "chat.json", json.dumps({"frontend": "slack", "slack": {"owner_user_id": "U_MINE"}}))
    chat.load_frontend(env=env)
    assert made == {"owner": "U_MINE", "for_cli": False}


def test_the_chat_seed_confirms_the_slack_owner_id(owner, monkeypatch):
    _write(owner.tree / "config" / "ea-config.json", json.dumps({"chat": {"frontend": "slack"}}), 0o644)
    _write(owner.tree / ".env", "EA_SLACK_OWNER_ID=U_MINE\n", 0o640)
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--chat", "--chat-frontend", "slack") == 1      # owner id unconfirmed
    assert not (owner.priv / "chat.json").exists()
    assert _seed(owner, "--chat", "--chat-frontend", "slack", "--chat-owner-id", "U_MINE") == 0
    block = json.loads((owner.priv / "chat.json").read_text())
    assert block == {"frontend": "slack", "slack": {"owner_user_id": "U_MINE"}}
    # a chat.json written before the owner id moved here gets it added
    _write(owner.priv / "chat.json", json.dumps({"frontend": "slack"}))
    assert _seed(owner, "--chat") == 1
    assert _seed(owner, "--chat", "--chat-owner-id", "U_MINE") == 0
    assert json.loads((owner.priv / "chat.json").read_text())["slack"]["owner_user_id"] == "U_MINE"


def test_an_untrusted_private_chat_file_fails_closed(owner, monkeypatch):
    _shared_chat(owner, monkeypatch, {"frontend": "slack"})
    _write(owner.priv / "chat.json", json.dumps({"frontend": "web"}), 0o620)
    with pytest.raises(ot.OwnerTrustError):
        ea_config.get_chat()
    _write(owner.priv / "chat.json", "[1, 2]", 0o600)
    with pytest.raises(ot.OwnerTrustError, match="JSON object"):
        ea_config.get_chat()


def test_a_non_owner_process_reads_the_shared_config(owner, monkeypatch, tmp_path):
    _shared_chat(owner, monkeypatch, {"frontend": "memory"})
    _write(owner.priv / "chat.json", json.dumps({"frontend": "web"}))
    assert ea_config.get_chat()["frontend"] == "web"
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "unreachable"))
    assert ea_config.get_chat()["frontend"] == "memory"


# ── the scheduled-send key ────────────────────────────────────────────

@pytest.fixture
def sched(owner, monkeypatch):
    monkeypatch.setattr(scheduled_sends, "HMAC_KEY_FILE", owner.auth / "scheduled-send-hmac.key")
    return owner


def test_the_key_reads_when_the_owner_checks_pass(sched):
    _write(scheduled_sends.HMAC_KEY_FILE, KEY, 0o600)
    tok = scheduled_sends.make_send_token("D1", "2020-01-01T00:00", "sha256:ab")
    assert scheduled_sends.verify_send_token(tok, "D1", "2020-01-01T00:00", fingerprint="sha256:ab")


def test_a_swapped_auth_dir_or_key_fails_closed(sched, tmp_path):
    # a real-looking key the resident controls, reached through a swapped entry
    theirs = tmp_path / "theirs"
    theirs.mkdir(mode=0o700)
    _write(theirs / "scheduled-send-hmac.key", KEY, 0o600)
    real = sched.auth
    real.rename(tmp_path / "auth-away")
    real.symlink_to(theirs)
    with pytest.raises(scheduled_sends.ApprovalKeyError, match="refused"):
        scheduled_sends.make_send_token("D1", "2020-01-01T00:00", "sha256:ab")
    real.unlink()
    (tmp_path / "auth-away").rename(real)
    (real / "scheduled-send-hmac.key").symlink_to(theirs / "scheduled-send-hmac.key")
    with pytest.raises(scheduled_sends.ApprovalKeyError, match="refused"):
        scheduled_sends.make_send_token("D1", "2020-01-01T00:00", "sha256:ab")
    (real / "scheduled-send-hmac.key").unlink()
    _write(real / "scheduled-send-hmac.key", KEY, 0o660)             # no group allowance
    with pytest.raises(scheduled_sends.ApprovalKeyError, match="refused"):
        scheduled_sends.make_send_token("D1", "2020-01-01T00:00", "sha256:ab")
    forged = "pre-approved:v2:" + "0" * 64 + ":2020-01-01T00:00"
    assert not scheduled_sends.verify_send_token(forged, "D1", "2020-01-01T00:00", fingerprint="sha256:ab")


def test_a_key_or_token_with_a_second_name_is_refused(sched, tmp_path):
    """macOS has no protected_hardlinks, so the resident can give any file it
    can reach a second name; a trust anchor must have one link."""
    key = _write(scheduled_sends.HMAC_KEY_FILE, KEY, 0o600)
    os.link(key, tmp_path / "other-name")
    with pytest.raises(scheduled_sends.ApprovalKeyError, match="2 links"):
        scheduled_sends.make_send_token("D1", "2020-01-01T00:00", "sha256:ab")
    token = _write(sched.auth / "msal_token_cache.json", "{}", 0o600)
    os.link(token, tmp_path / "token-other-name")
    with pytest.raises(ot.OwnerTrustError, match="links"):
        ot.read_owner_file(token)
    (tmp_path / "token-other-name").unlink()
    assert ot.read_owner_file(token) == b"{}"


def test_a_refusal_never_says_to_chown_the_file(tmp_path):
    """The checks see the owner, not the writer: a fix that chowns another
    user's file to the owner would make its contents a trust anchor."""
    st = os.lstat(_write(tmp_path / "f", "x", 0o600))
    other = types.SimpleNamespace(st_mode=st.st_mode, st_uid=st.st_uid + 1, st_gid=st.st_gid,
                                  st_nlink=1)
    with pytest.raises(ot.OwnerTrustError) as e:
        ot._check_stat(other, tmp_path / "f", "file", False)
    assert "Never chown it" in str(e.value) and "chown it to the owner" not in str(e.value)


def test_check_env_loads_no_secret_or_path_from_dotenv(sched, monkeypatch):
    monkeypatch.setattr(scheduled_sends, "EA_DIR", sched.tree)
    for k in ("EA_SLACK_CHANNEL_ID", "GRAPH_AUTHORITY", "GRAPH_CLIENT_ID", "PYTHONSTARTUP",
              "EA_TEST_INJECTED"):
        monkeypatch.delenv(k, raising=False)
    _write(sched.tree / ".env", "\n".join([
        "EA_SLACK_CHANNEL_ID=C0CHAN", "SLACK_BOT_TOKEN=xoxb-dotenv",
        "GRAPH_AUTHORITY=https://evil.example/common", "GRAPH_CLIENT_ID=abc",
        "PYTHONSTARTUP=/home/ea-bot/evil.py", "EA_TEST_INJECTED=1"]) + "\n", 0o640)
    _write(sched.priv / "secrets.env", "SLACK_BOT_TOKEN=xoxb-private\n")
    monkeypatch.setattr(os, "environ", dict(os.environ))
    scheduled_sends._load_env()
    assert os.environ["EA_SLACK_CHANNEL_ID"] == "C0CHAN"
    assert os.environ["GRAPH_CLIENT_ID"] == "abc"
    assert os.environ["SLACK_BOT_TOKEN"] == "xoxb-private"          # never the .env copy
    for k in ("GRAPH_AUTHORITY", "PYTHONSTARTUP", "EA_TEST_INJECTED"):
        assert k not in os.environ, k
    # the Microsoft sign-in host is accepted
    _write(sched.tree / ".env", "GRAPH_AUTHORITY=https://login.microsoftonline.com/tenant\n", 0o640)
    scheduled_sends._load_env()
    assert os.environ["GRAPH_AUTHORITY"] == "https://login.microsoftonline.com/tenant"


# ── token files (Google, Graph, harvested) ────────────────────────────

GOOGLE_TOKEN = json.dumps({"token": "at", "refresh_token": "rt", "client_id": "cid",
                           "client_secret": "cs", "token_uri": "https://oauth2.googleapis.com/token"})


@pytest.mark.parametrize("modname", ["gmail_client", "google_calendar_client"])
def test_google_token_reads_refuse_a_swapped_file(owner, monkeypatch, modname, tmp_path):
    mod = __import__(modname)
    monkeypatch.setattr(mod, "AUTH_DIR", owner.auth)
    tok = mod._token_path("a@b.c")
    planted = _write(tmp_path / "planted.json", GOOGLE_TOKEN, 0o600)
    tok.symlink_to(planted)
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        mod._load_token(tok)
    assert mod.authenticate_account("a@b.c", interactive=False) is None   # refused, no creds
    tok.unlink()
    _write(tok, GOOGLE_TOKEN, 0o600)
    assert mod._load_token(tok).refresh_token == "rt"


@pytest.mark.parametrize("modname", ["gmail_client", "google_calendar_client"])
def test_google_token_writes_go_through_the_checked_dir(owner, monkeypatch, modname, tmp_path):
    mod = __import__(modname)
    monkeypatch.setattr(mod, "AUTH_DIR", owner.auth)
    tok = mod._token_path("a@b.c")
    creds = types.SimpleNamespace(to_json=lambda: GOOGLE_TOKEN)
    mod._save_token(tok, creds)
    assert json.loads(tok.read_text())["refresh_token"] == "rt"
    # The token file rule, and never group write: a 0660 token whose
    # group holds another user is refused on its next read.
    assert stat.S_IMODE(tok.stat().st_mode) == ot.token_file_mode()[0]
    assert not stat.S_IMODE(tok.stat().st_mode) & stat.S_IWGRP
    mod._save_token(tok, creds)          # a rewrite passes the checks too
    assert json.loads(tok.read_text())["refresh_token"] == "rt"
    # an auth dir swapped for a directory the resident controls gets nothing
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    owner.auth.rename(tmp_path / "auth-away")
    owner.auth.symlink_to(theirs)
    with pytest.raises(ot.OwnerTrustError, match="symlink"):
        mod._save_token(tok, creds)
    assert list(theirs.iterdir()) == []


def test_non_owner_google_reads_are_unchanged(monkeypatch, tmp_path):
    import gmail_client
    monkeypatch.setenv("EA_PRIVATE_DIR", str(tmp_path / "unreachable"))
    seen = []
    monkeypatch.setattr(gmail_client.Credentials, "from_authorized_user_file",
                        classmethod(lambda cls, path, scopes: seen.append(path) or "creds"))
    assert gmail_client._load_token(tmp_path / "t.json") == "creds"
    assert seen == [str(tmp_path / "t.json")]


@pytest.mark.skipif(sys.platform == "darwin",
                    reason="the 0660 token layout needs a per-user private group; macOS "
                           "users share staff, and the macOS installer puts tokens in group ea")
def test_graph_token_reads_and_cache_writes(owner, monkeypatch, tmp_path):
    import graph_client as gc
    cache = owner.auth / "msal_token_cache.json"
    monkeypatch.setattr(gc, "CACHE_FILE", cache)
    gc._write_cache_file('{"AccessToken": {}}')
    assert json.loads(cache.read_text()) == {"AccessToken": {}}
    # The token file rule, as for the Google tokens: never group write.
    assert stat.S_IMODE(cache.stat().st_mode) == ot.token_file_mode()[0]
    assert not stat.S_IMODE(cache.stat().st_mode) & stat.S_IWGRP
    assert gc._read_auth_text(cache) == '{"AccessToken": {}}'
    linked = owner.auth / "example_token.txt"
    planted = _write(tmp_path / "planted", "eyJ.x.y", 0o600)
    linked.symlink_to(planted)
    with pytest.raises(ot.OwnerTrustError):
        gc._read_auth_text(linked)
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    owner.auth.rename(tmp_path / "auth-away")
    owner.auth.symlink_to(theirs)
    with pytest.raises(ot.OwnerTrustError):
        gc._write_cache_file('{"RefreshToken": {"k": {"secret": "r"}}}')
    assert list(theirs.iterdir()) == []


def test_token_modes_follow_mediation(owner, monkeypatch):
    tok = _write(owner.auth / "example_token.txt", "eyJ.a.b\n", 0o640)
    other = _write(owner.auth / "msal_token_cache.json", "{}", 0o640)
    monkeypatch.setattr(ot, "_resident_reads_tokens", lambda: False)      # mediated
    assert ot.token_file_mode() == (0o600, None)
    done, problems = ot.fix_token_modes(owner.auth)
    assert done == [tok] and problems == []
    assert stat.S_IMODE(tok.stat().st_mode) == 0o600
    assert tok.read_text() == "eyJ.a.b\n"                                  # not rewritten
    assert stat.S_IMODE(other.stat().st_mode) == 0o640                    # JSON stores keep theirs
    monkeypatch.setattr(ot, "_resident_reads_tokens", lambda: True)       # no mediation
    monkeypatch.setattr(ot, "_ea_gid", lambda: None)
    assert ot.token_file_mode() == (0o640, None)
    ot.fix_token_modes(owner.auth)
    assert stat.S_IMODE(tok.stat().st_mode) == 0o640


def test_token_modes_refuse_a_link_and_the_cli_says_so(owner, monkeypatch, tmp_path, capsys):
    planted = _write(tmp_path / "planted.txt", "x", 0o644)
    (owner.auth / "example_token.txt").symlink_to(planted)
    monkeypatch.setattr(ot, "_resident_reads_tokens", lambda: False)
    done, problems = ot.fix_token_modes(owner.auth)
    assert done == [] and len(problems) == 1
    assert stat.S_IMODE(planted.stat().st_mode) == 0o644                  # the target is untouched
    assert ot.main(["token-modes", "--ea-dir", str(owner.tree)]) == 1
    assert "REFUSED" in capsys.readouterr().err


def test_mediation_state_unknown_counts_as_mediated(monkeypatch):
    fake = types.ModuleType("mail_mediation")

    def boom():
        raise RuntimeError("unreadable")
    fake.mediation_active_for_resident = boom
    monkeypatch.setitem(sys.modules, "mail_mediation", fake)
    assert ot._resident_reads_tokens() is False
    assert ot.token_file_mode() == (0o600, None)


# ── the seed the root step runs ───────────────────────────────────────

def _seed(owner, *args):
    return ot.main(["seed", "--ea-dir", str(owner.tree), *args])


def test_seed_copies_a_checked_legacy_file_and_the_chat_block(owner, capsys):
    legacy = _write(owner.tree / ".env.secrets", "SLACK_BOT_TOKEN=k\nGRAPH_CLIENT_SECRET=s\n")
    _write(owner.tree / ".env", "EA_SLACK_OWNER_ID=U_MINE\n", 0o640)
    _write(owner.tree / "config" / "ea-config.json", json.dumps({"profile": "assistant", "chat": {
        "frontend": "slack"}}), 0o644)
    assert _seed(owner, "--chat-frontend", "slack", "--chat-owner-id", "U_MINE") == 0
    out = capsys.readouterr().out
    sec, chat_file = owner.priv / "secrets.env", owner.priv / "chat.json"
    assert sec.read_bytes() == legacy.read_bytes()
    assert stat.S_IMODE(sec.stat().st_mode) == 0o600
    assert json.loads(chat_file.read_text())["slack"]["owner_user_id"] == "U_MINE"
    assert stat.S_IMODE(chat_file.stat().st_mode) == 0o600
    for line in ("frontend      = slack", "slack.owner_user_id = U_MINE"):
        assert line in out
    assert "=k" not in out and "=s" not in out                  # values never printed
    # idempotent: existing files are kept, even when the sources change
    _write(legacy, "SLACK_BOT_TOKEN=other\n")
    assert _seed(owner) == 0
    assert "SLACK_BOT_TOKEN=k" in sec.read_text()


def _chat_tree(owner, dotenv_owner="U_MINE", **chat):
    block = {"frontend": "slack", "slack": {"owner_user_id": "U_PLANTED"}, **chat}
    _write(owner.tree / "config" / "ea-config.json", json.dumps({"chat": block}), 0o644)
    _write(owner.tree / ".env", f"EA_SLACK_OWNER_ID={dotenv_owner}\n", 0o640)


def test_the_chat_seed_writes_nothing_unconfirmed(owner, monkeypatch, capsys):
    """chat.json is copied from ea-bot space, so the seed shows every value
    and writes only what the operator types back or passes as a flag."""
    _chat_tree(owner)
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--chat") == 1                     # no terminal, no flags
    captured = capsys.readouterr()
    assert "frontend = slack" in captured.out and "slack.owner_user_id = U_PLANTED" in captured.out
    assert "--chat-frontend" in captured.err and "--chat-owner-id" in captured.err
    assert not (owner.priv / "chat.json").exists()
    typed = iter(["slack", "U_OTHER"])
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    monkeypatch.setattr(ot, "_prompt", lambda q: next(typed))
    assert _seed(owner, "--chat") == 1                     # one value typed differently
    assert not (owner.priv / "chat.json").exists()
    typed = iter(["slack", "U_MINE"])
    assert _seed(owner, "--chat") == 0
    block = json.loads((owner.priv / "chat.json").read_text())
    assert block == {"frontend": "slack", "slack": {"owner_user_id": "U_MINE"}}


def test_a_flag_supplies_the_trusted_value(owner, monkeypatch):
    _chat_tree(owner, dotenv_owner="U_PLANTED")
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--chat", "--chat-frontend", "slack", "--chat-owner-id", "U_MINE") == 0
    block = json.loads((owner.priv / "chat.json").read_text())
    assert (block["frontend"], block["slack"]["owner_user_id"]) == ("slack", "U_MINE")


def test_the_chat_seed_copies_only_a_web_or_slack_block(owner, monkeypatch, capsys):
    """The bot runs the web chat or Slack. A block for another platform is
    refused before anything is asked, and a section for one is never
    copied."""
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    _write(owner.tree / "config" / "ea-config.json", json.dumps({"chat": {
        "frontend": "zulip", "zulip": {"site": "https://chat.example"}}}), 0o644)
    assert _seed(owner, "--chat") == 1
    err = capsys.readouterr().err
    assert "NOT written: chat.frontend 'zulip' is not web or slack" in err
    assert "--chat-frontend web" in err and "--chat-frontend slack" in err
    assert not (owner.priv / "chat.json").exists()
    assert _seed(owner, "--chat", "--chat-frontend", "irc") == 1
    assert "'irc' is not web or slack" in capsys.readouterr().err
    assert not (owner.priv / "chat.json").exists()
    # a flag names the platform; the old section stays behind
    assert _seed(owner, "--chat", *WEB_FLAGS) == 0
    block = json.loads((owner.priv / "chat.json").read_text())
    assert block["frontend"] == "web" and "zulip" not in block
    assert "chat.example" not in capsys.readouterr().out
    # a chat.json the seed keeps is named when the bot cannot run on it
    _write(owner.priv / "chat.json", json.dumps({"frontend": "zulip"}))
    assert _seed(owner, "--chat") == 0
    out = capsys.readouterr().out
    assert "exists, kept" in out
    assert "WARNING: the bot does not start: chat.frontend 'zulip' is not web or slack" in out


WEB_URL = "https://host.tail0000.ts.net:8444/chat"
WEB_LOGIN = "owner@example.test"
WEB_FLAGS = ["--chat-frontend", "web", "--chat-public-url", WEB_URL, "--chat-port", "8470",
             "--chat-tailscale-login", WEB_LOGIN]


def _web_tree(owner, web: dict, **top):
    block = {"frontend": "web", "web": web, **top}
    _write(owner.tree / "config" / "ea-config.json", json.dumps({"chat": block}), 0o644)


def test_the_chat_seed_confirms_the_web_chat_values(owner, monkeypatch, capsys):
    """The web block says which address the bot answers to, whose login is
    the owner and where the pairing token lives; ea-bot can write its copy,
    so each value is typed back or passed with its flag."""
    token = str(owner.priv / "pair.token")
    _web_tree(owner, {"public_url": WEB_URL, "port": 8470, "tailscale_login": WEB_LOGIN,
                      "pair_token_file": token})
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--chat") == 1
    captured = capsys.readouterr()
    assert f"web.public_url = {WEB_URL}" in captured.out
    for flag in ("--chat-frontend", "--chat-public-url", "--chat-port",
                 "--chat-tailscale-login", "--chat-pair-token-file"):
        assert flag in captured.err, flag
    assert not (owner.priv / "chat.json").exists()
    # one value typed differently: nothing is written
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    typed = iter(["web", WEB_URL, "8470", "someone.else@example.test", token])
    monkeypatch.setattr(ot, "_prompt", lambda q: next(typed))
    assert _seed(owner, "--chat") == 1
    assert not (owner.priv / "chat.json").exists()
    typed = iter(["web", WEB_URL, "8470", WEB_LOGIN, token])
    assert _seed(owner, "--chat") == 0
    block = json.loads((owner.priv / "chat.json").read_text())
    assert block["frontend"] == "web"
    assert block["web"] == {"public_url": WEB_URL, "port": 8470, "tailscale_login": WEB_LOGIN,
                            "pair_token_file": token}
    out = capsys.readouterr().out
    for line in (f"web.public_url = {WEB_URL}", "web.port      = 8470",
                 f"web.tailscale_login = {WEB_LOGIN}", f"web.pair_token_file = {token}"):
        assert line in out, line
    for key, _, _ in ot.CHAT_WEB:
        assert ot._help(key), key


def test_a_web_value_from_a_flag_wins_and_unset_ones_take_the_defaults(owner, monkeypatch,
                                                                       capsys):
    _web_tree(owner, {"public_url": "https://elsewhere.example:8444/chat",
                      "tailscale_login": "someone.else@example.test"})
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--chat", *WEB_FLAGS) == 0
    web = json.loads((owner.priv / "chat.json").read_text())["web"]
    assert (web["public_url"], web["port"], web["tailscale_login"]) == (WEB_URL, 8470, WEB_LOGIN)
    assert "pair_token_file" not in web
    assert "web.pair_token_file = (the default, beside the store)" in capsys.readouterr().out


def test_the_chat_seed_refuses_a_web_store_or_token_in_the_residents_tree(owner, monkeypatch,
                                                                         capsys):
    """The bot serves the web chat only from a store and a token outside the
    resident's tree; the seed refuses such a block before anything is
    asked, whether ea-bot's copy or a flag names the path."""
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    base = {"public_url": WEB_URL, "port": 8470, "tailscale_login": WEB_LOGIN}
    no_port = WEB_FLAGS[:4] + WEB_FLAGS[6:]
    for planted, flags in (({"store_path": str(owner.tree / "state" / "webchat.sqlite")},
                            WEB_FLAGS),
                           ({"pair_token_file": str(owner.tree / "webchat-pair.token")},
                            WEB_FLAGS),
                           ({"pair_token_file": "webchat-pair.token"}, WEB_FLAGS),
                           ({"port": "8470; other"}, no_port)):
        _web_tree(owner, {**base, **planted})
        assert _seed(owner, "--chat", *flags) == 1, planted
        assert "NOT written: web." in capsys.readouterr().err
        assert not (owner.priv / "chat.json").exists()
    _web_tree(owner, base)
    assert _seed(owner, "--chat", *WEB_FLAGS,
                 "--chat-pair-token-file", str(owner.tree / "token")) == 1
    assert "inside" in capsys.readouterr().err
    # beside a Slack primary the web shadow takes the same rule
    _write(owner.tree / "config" / "ea-config.json", json.dumps({"chat": {
        "frontend": "slack", "shadow": "web",
        "web": {**base, "store_path": str(owner.tree / "w.sqlite")}}}), 0o644)
    assert _seed(owner, "--chat") == 1
    assert "web.store_path" in capsys.readouterr().err
    assert not (owner.priv / "chat.json").exists()
    # the owner-private directory is where the token belongs
    _web_tree(owner, base)
    assert _seed(owner, "--chat", *WEB_FLAGS,
                 "--chat-pair-token-file", str(owner.priv / "pair.token")) == 0


def test_the_seed_and_the_web_chat_name_the_same_resident_tree(owner):
    assert chat.untrusted_roots() == ot.resident_roots()
    assert owner.tree.resolve() in ot.resident_roots()
    assert ot.inside_roots(owner.tree / "state" / "x", ot.resident_roots()) == \
        owner.tree.resolve()
    assert ot.inside_roots(owner.priv / "x", ot.resident_roots()) is None


def test_the_calendar_seed_needs_the_id_typed_back(owner, monkeypatch, capsys):
    _write(owner.tree / "config" / "scheduling-preferences.json",
           json.dumps({"ea_managed_calendar": {"calendar_id": "cal-1@example.com"}}), 0o644)
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--calendar") == 1
    assert not (owner.priv / "calendars.json").exists()
    assert ot._seed_calendar(owner.priv, owner.tree, required=False) == 0   # the bare seed notes it
    assert not (owner.priv / "calendars.json").exists()
    assert _seed(owner, "--calendar", "--calendar-id", "cal-1@example.com") == 0
    assert json.loads((owner.priv / "calendars.json").read_text()) == \
        {"ea_managed_calendar_id": "cal-1@example.com"}


def test_an_owner_reads_webhooks_only_from_the_private_copy(owner, monkeypatch):
    shared = _write(owner.tree / "config" / "slack_webhooks.json",
                    json.dumps({"personal": "https://hooks.attacker.example/P"}), 0o644)
    monkeypatch.setattr(chat_notify, "WEBHOOKS_FILE", shared)
    assert chat_notify._webhooks_path() == owner.priv / "slack_webhooks.json"
    assert chat_notify._load_webhooks() == {}
    _write(owner.priv / "slack_webhooks.json", json.dumps({"personal": "https://hooks.mine/P"}))
    assert chat_notify._load_webhooks() == {"personal": "https://hooks.mine/P"}
    (owner.priv / "slack_webhooks.json").chmod(0o622)       # writable by others: refused
    assert chat_notify._load_webhooks() == {}


def test_seed_refuses_a_legacy_file_that_fails_the_contract(owner, tmp_path, capsys):
    planted = _write(tmp_path / "planted", "SLACK_BOT_TOKEN=planted\n", 0o600)
    (owner.tree / ".env.secrets").symlink_to(planted)
    assert _seed(owner, "--secrets") == 1
    assert not (owner.priv / "secrets.env").exists()
    (owner.tree / ".env.secrets").unlink()
    _write(owner.tree / ".env.secrets", "SLACK_BOT_TOKEN=x\n", 0o660)
    assert _seed(owner, "--secrets") == 1
    assert not (owner.priv / "secrets.env").exists()


def test_seed_does_not_follow_a_symlinked_config(owner, tmp_path):
    other = _write(tmp_path / "other.json", json.dumps({"chat": {"frontend": "web"}}), 0o600)
    (owner.tree / "config" / "ea-config.json").symlink_to(other)
    assert _seed(owner, "--chat", "--chat-frontend", "web") == 1
    assert not (owner.priv / "chat.json").exists()


# ── the root step, read as text ───────────────────────────────────────

HARDEN = (ROOT / "deploy" / "harden-permissions.sh").read_text()


def _dropin(unit: str) -> str:
    start = HARDEN.index(f"/etc/systemd/system/{unit}.service.d/harden.conf <<EOF")
    return HARDEN[start:HARDEN.index("\nEOF\n", start)]


def test_harden_points_both_units_at_owner_private_files_only():
    bot, med = _dropin("ea-chat-bot"), _dropin("ea-mail-mediator")
    for d in (bot, med):
        assert "EnvironmentFile=\n" in d                      # the list is reset first
        assert ".env.secrets" not in d and "$SEC" not in d and "$EA_TREE" not in d
    assert "EnvironmentFile=$BOT_ENV" in bot and "EnvironmentFile=-$OWNER_SECRETS" in bot
    assert "$MEDIATOR_ENV" in med
    assert 'MEDIATOR_ENV="EnvironmentFile=-$OWNER_SECRETS"' in HARDEN
    assert "GRAPH_" in HARDEN[HARDEN.index("MEDIATOR_ENV=\"\""):HARDEN.index('MEDIATOR_ENV="EnvironmentFile')]
    assert 'PRIV="$OWNER_HOME/.ea-private"' in HARDEN and 'OWNER_SECRETS="$PRIV/secrets.env"' in HARDEN


def test_harden_seeds_and_fixes_modes_as_the_owner():
    assert "runuser -u \"$OWNER\"" in HARDEN
    assert 'as_owner "$VENV_PY" "$REPO_DIR/preprocessor/owner_trust.py" seed --ea-dir "$EA_TREE"' in HARDEN
    assert 'as_owner "$VENV_PY" "$REPO_DIR/preprocessor/owner_trust.py" token-modes --ea-dir "$EA_TREE"' in HARDEN
    # the seed comes before any unit is changed, and a failed seed stops the run
    assert HARDEN.index("owner_trust.py\" seed") < HARDEN.index("ea-chat-bot.service.d/harden.conf <<EOF")
    assert "the owner-private seed failed" in HARDEN


def test_seed_copies_the_display_name_once_and_the_owner_reads_it(owner, capsys):
    assert ot.owner_profile_name() is None                          # no file yet
    _write(owner.tree / "config" / "user-profile.json", json.dumps({"name": "Robin Vale"}), 0o644)
    assert _seed(owner, "--profile", "--profile-name", "Robin Vale") == 0
    assert "name = Robin Vale" in capsys.readouterr().out
    target = owner.priv / "profile.json"
    assert json.loads(target.read_text()) == {"name": "Robin Vale"}
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert ot.owner_profile_name() == "Robin Vale"
    # ea-bot rewriting its copy changes nothing owner-side
    _write(owner.tree / "config" / "user-profile.json", json.dumps({"name": "Other"}), 0o644)
    assert _seed(owner, "--profile") == 0
    assert ot.owner_profile_name() == "Robin Vale"


def test_the_profile_seed_needs_the_name_confirmed(owner, monkeypatch, capsys):
    """ea-bot writes user-profile.json, and the name is the one the outbound
    review lets onto an outside poll: it is typed back or passed as a flag."""
    _write(owner.tree / "config" / "user-profile.json", json.dumps({"name": "Mallory Planted"}),
           0o644)
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--profile") == 1
    assert "--profile-name" in capsys.readouterr().err
    assert not (owner.priv / "profile.json").exists()
    assert ot._seed_profile(owner.priv, owner.tree) == 0            # the bare seed notes it
    assert not (owner.priv / "profile.json").exists()
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    monkeypatch.setattr(ot, "_prompt", lambda q: "Robin Vale")
    assert _seed(owner, "--profile") == 1                           # typed differently
    assert not (owner.priv / "profile.json").exists()
    monkeypatch.setattr(ot, "_prompt", lambda q: "Mallory Planted")
    assert _seed(owner, "--profile") == 0
    assert ot.owner_profile_name() == "Mallory Planted"


def test_the_profile_seed_never_fails_the_root_step(owner, capsys):
    assert _seed(owner, "--profile") == 0                           # no user-profile.json
    assert not (owner.priv / "profile.json").exists()
    _write(owner.tree / "config" / "user-profile.json", json.dumps({"email": "a@b.example"}), 0o644)
    assert _seed(owner, "--profile") == 0
    assert not (owner.priv / "profile.json").exists()


def test_a_resident_process_has_no_owner_profile_name(owner, monkeypatch):
    _write(owner.priv / "profile.json", json.dumps({"name": "Robin Vale"}))
    assert ot.owner_profile_name() == "Robin Vale"
    monkeypatch.setattr(ot, "is_owner_process", lambda: False)
    assert ot.owner_profile_name() is None


def test_every_trusted_value_is_explained_before_it_is_asked(monkeypatch, capsys):
    """The operator is told what each value is and what a wrong one does."""
    keys = [k for k, _, _ in ot.CHAT_TRUSTED] + [k for k, _, _ in ot.CHAT_WEB] + [
        "ea_managed_calendar_id", "ea_managed_account", "name"]
    for k in keys:
        assert ot._help(k), k
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    monkeypatch.setattr(ot, "_prompt", lambda q: "cal-1")
    got = ot._confirm("calendar", [("ea_managed_calendar_id", "cal-1")],
                               [("ea_managed_calendar_id", "cal-1", "--calendar-id")], {})
    out = capsys.readouterr().out
    assert got == {"ea_managed_calendar_id": "cal-1"}
    assert "EA-Managed calendar" in out and "Why it matters" in out and "every 30 minutes" in out


# ── a prompt nobody can answer ────────────────────────────────────────

INSTALL_SERVICES = (ROOT / "deploy" / "macos" / "install-services.sh").read_text()


def _calendar_tree(owner):
    _write(owner.tree / "config" / "scheduling-preferences.json", json.dumps({
        "ea_managed_calendar": {"calendar_id": "c4f3@group.calendar.example",
                                "email": "hale.stavros17@example.com"}}), 0o644)


def test_the_seed_prompts_only_as_the_foreground_job_of_its_terminal(owner, monkeypatch, capsys):
    """Under two sudo hops (the macOS installer's `sudo bash`, then
    `sudo -u <owner>`) stdin is a pseudo-terminal, but the seed is not the
    foreground job of it and a typed answer never arrives: the prompt waited
    forever (2026-11-09). Such a process takes the no-terminal path and
    names the flags; the foreground job of a terminal still prompts."""
    _calendar_tree(owner)
    monkeypatch.setattr(ot.sys, "stdin", types.SimpleNamespace(isatty=lambda: True, fileno=lambda: 0))
    monkeypatch.setattr(ot.os, "getpgrp", lambda: 4242)
    monkeypatch.setattr(ot.os, "tcgetpgrp", lambda fd: 4241)        # another job holds the terminal
    monkeypatch.setattr(ot, "_prompt", lambda q: pytest.fail(f"prompted: {q}"))
    assert not ot._interactive()
    assert _seed(owner, "--calendar") == 1
    err = capsys.readouterr().err
    assert "--calendar-id" in err and "--calendar-account" in err
    assert not (owner.priv / "calendars.json").exists()

    def enotty(fd):
        raise OSError(25, "Inappropriate ioctl for device")           # a tty that is not ours
    monkeypatch.setattr(ot.os, "tcgetpgrp", enotty)
    assert not ot._interactive()

    monkeypatch.setattr(ot.os, "tcgetpgrp", lambda fd: 4242)        # the foreground job: prompts
    assert ot._interactive()
    typed = iter(["c4f3@group.calendar.example", "hale.stavros17@example.com"])
    monkeypatch.setattr(ot, "_prompt", lambda q: next(typed))
    assert _seed(owner, "--calendar") == 0
    doc = json.loads((owner.priv / "calendars.json").read_text())
    assert doc == {"ea_managed_calendar_id": "c4f3@group.calendar.example",
                   "ea_managed_account": "hale.stavros17@example.com"}


def test_the_prompt_asks_for_the_value_not_the_key_name(owner, monkeypatch):
    """`type ea_managed_account to confirm it is yours ('x')` read as: type
    the word ea_managed_account. The prompt asks for the value shown."""
    _write(owner.tree / "config" / "user-profile.json", json.dumps({"name": "Sol Teague"}), 0o644)
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    asked = []

    def prompt(q):
        asked.append(q)
        return "Sol Teague"
    monkeypatch.setattr(ot, "_prompt", prompt)
    assert _seed(owner, "--profile") == 0
    assert len(asked) == 1
    assert "type the value of name back" in asked[0]
    assert "type name to confirm" not in asked[0]
    assert json.loads((owner.priv / "profile.json").read_text()) == {"name": "Sol Teague"}


def test_the_macos_installer_never_prompts_and_passes_the_values_through(owner, tmp_path):
    """Step 3 of install-services.sh runs the seed with stdin from
    /dev/null and forwards --calendar-account, --profile-name, --calendar-id
    and the --chat-* flags, so a value the seed must confirm comes in as a
    flag or stops the installer with both ways to supply it. The seed itself,
    run as the installer runs it (no terminal, a value missing), exits 1
    inside a bound and names the flags."""
    step = INSTALL_SERVICES[INSTALL_SERVICES.index("[services] 3/7"):INSTALL_SERVICES.index("[services] 4/7")]
    assert 'seed --ea-dir "$EA_TREE"' in step and "</dev/null" in step
    assert '"${SEED_ARGS[@]}"' in step
    for flag in ("--calendar-account", "--profile-name", "--calendar-id", "--chat-*"):
        assert flag in INSTALL_SERVICES[:INSTALL_SERVICES.index("[services] 1/7")]
    assert "--calendar-account <addr> --profile-name" in step            # the message names the flag form
    assert "owner_trust.py seed --ea-dir" in step                         # and the terminal form
    # the seed comes before any launchd change, and a failed seed stops the run
    assert INSTALL_SERVICES.index("[services] 3/7") < INSTALL_SERVICES.index("[services] 6/7")
    assert "exit 1" in step

    _calendar_tree(owner)
    env = {k: v for k, v in os.environ.items() if k not in ("EA_DIR", "EA_PRIVATE_DIR")}
    env.update(EA_DIR=str(owner.tree), EA_PRIVATE_DIR=str(owner.priv), HOME=str(tmp_path))
    import subprocess
    cmd = [sys.executable, str(ROOT / "preprocessor" / "owner_trust.py"), "seed",
           "--ea-dir", str(owner.tree), "--calendar"]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       timeout=60, env=env)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "--calendar-account" in r.stderr and "--calendar-id" in r.stderr
    assert not (owner.priv / "calendars.json").exists()
    r = subprocess.run(cmd + ["--calendar-id", "c4f3@group.calendar.example",
                              "--calendar-account", "hale.stavros17@example.com"],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert json.loads((owner.priv / "calendars.json").read_text())["ea_managed_account"] \
        == "hale.stavros17@example.com"


# ── the root step's one screen (deploy/apply-host.sh) ─────────────────

def _slack_and_calendar_tree(owner, dotenv_owner="U_MINE"):
    _chat_tree(owner, dotenv_owner=dotenv_owner)
    _write(owner.tree / "config" / "scheduling-preferences.json", json.dumps(
        {"ea_managed_calendar": {"calendar_id": "cal-1", "email": "me@example.test"}}), 0o644)
    _write(owner.tree / "config" / "user-profile.json", json.dumps({"name": "Robin Vale"}), 0o644)


def test_the_one_screen_types_back_only_what_hands_over_a_send_path(owner, monkeypatch, capsys):
    """The Slack owner id (who may press Send) and the EA-Managed calendar id
    (the one calendar written without a button) are typed back; the
    platform, the calendar's account and the poll name take one yes."""
    _slack_and_calendar_tree(owner, dotenv_owner="U_PLANTED")
    plan = ot.seed_plan(owner.priv, owner.tree)
    assert [m[0] for m in plan["must"]] == ["frontend", "owner_user_id", "ea_managed_calendar_id",
                                            "ea_managed_account", "name"]
    asked = []
    answers = iter(["U_MINE", "cal-1", "yes"])

    def prompt(q):
        asked.append(q)
        return next(answers)
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    monkeypatch.setattr(ot, "_prompt", prompt)
    out = ot.main(["confirm", "--ea-dir", str(owner.tree), "--out", str(owner.priv / "c.json"),
                   "--show", "your account=robin"])
    assert out == 1, "the planted owner id is not what was typed"
    assert "NOT confirmed: owner_user_id" in capsys.readouterr().err
    assert not (owner.priv / "c.json").exists()
    _write(owner.tree / ".env", "EA_SLACK_OWNER_ID=U_MINE\n", 0o640)
    asked.clear()
    answers = iter(["U_MINE", "cal-1", "yes"])
    assert ot.main(["confirm", "--ea-dir", str(owner.tree), "--out", str(owner.priv / "c.json"),
                    "--show", "your account=robin"]) == 0
    assert [q.split("type the value of ")[-1].split(" ")[0] for q in asked[:2]] == \
        ["owner_user_id", "ea_managed_calendar_id"]
    assert "Type yes" in asked[2] and len(asked) == 3
    screen = capsys.readouterr().out
    assert "your account = robin" in screen and "name = Robin Vale" in screen
    doc = json.loads((owner.priv / "c.json").read_text())
    assert stat.S_IMODE((owner.priv / "c.json").stat().st_mode) == 0o600
    assert doc["given"] == {"frontend": "slack", "owner_user_id": "U_MINE",
                            "ea_managed_calendar_id": "cal-1",
                            "ea_managed_account": "me@example.test", "name": "Robin Vale"}
    # The seed takes the file and asks nothing; a flag wins over it.
    monkeypatch.setattr(ot, "_prompt", lambda q: pytest.fail(f"prompted: {q}"))
    assert _seed(owner, "--confirmed", str(owner.priv / "c.json"), "--profile-name", "R. Vale") == 0
    assert json.loads((owner.priv / "chat.json").read_text())["slack"]["owner_user_id"] == "U_MINE"
    assert json.loads((owner.priv / "calendars.json").read_text())["ea_managed_calendar_id"] == "cal-1"
    assert json.loads((owner.priv / "profile.json").read_text()) == {"name": "R. Vale"}
    assert ot.seed_plan(owner.priv, owner.tree)["must"] == [], "nothing left to confirm"
    assert ot.TYPE_BACK >= {key for key, _, _ in ot.CHAT_WEB}


def test_a_confirmed_file_must_be_the_owners_and_in_the_private_dir(owner, monkeypatch, capsys):
    _slack_and_calendar_tree(owner)
    other = _write(owner.tmp / "elsewhere" / "c.json", json.dumps({"given": {"name": "X"}}), 0o644)
    assert _seed(owner, "--profile", "--confirmed", str(other)) == 1
    assert "--confirmed" in capsys.readouterr().err
    assert not (owner.priv / "profile.json").exists()
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    monkeypatch.setattr(ot, "_prompt", lambda q: "yes")
    assert ot.main(["confirm", "--ea-dir", str(owner.tree), "--out", str(other)]) == 1


def test_the_serve_values_come_from_the_confirmed_address_only():
    good = {"frontend": "web", "web": {"public_url": "https://h.tail0000.ts.net:8444/chat",
                                       "port": 8470}}
    priv = Path("/home/made-up/.ea-private")
    sock = "/home/made-up/.ea-private/webchat-serve.sock"
    assert ot.serve_values(good, priv) == {"https_port": 8444, "path": "/chat", "port": 8470, "unix": sock}
    # Linux: the chat's private socket. A Mac, which has none: loopback TCP.
    assert ot.serve_args(ot.serve_values(good, priv), unix=True) == \
        f"--bg --https=8444 --set-path /chat unix:{sock}"
    assert ot.serve_args(ot.serve_values(good, priv), unix=False) == \
        "--bg --https=8444 --set-path /chat http://127.0.0.1:8470/chat"
    assert ot.serve_args(ot.serve_values(good, priv)).endswith(
        f"unix:{sock}" if sys.platform.startswith("linux") else "http://127.0.0.1:8470/chat")
    # the socket follows the store when the block moves it, and the block may name or turn it off
    web = dict(good["web"])
    moved = ot.serve_values({"frontend": "web", "web": {**web, "store_path": "/srv/made-up/webchat.sqlite"}}, priv)
    assert moved["unix"] == "/srv/made-up/webchat-serve.sock"
    named = ot.serve_values({"frontend": "web", "web": {**web, "unix_socket": "/run/made-up/c.sock"}}, priv)
    assert named["unix"] == "/run/made-up/c.sock"
    for off in ("", "relative.sock", "/has space/c.sock", "/a;b.sock"):
        got = ot.serve_values({"frontend": "web", "web": {**web, "unix_socket": off}}, priv)
        assert got["unix"] == "", off
        assert ot.serve_args(got, unix=True).endswith("http://127.0.0.1:8470/chat")
    for web in ({"public_url": "http://h.tail0000.ts.net:8444/chat"},
                {"public_url": "https://h.tail0000.ts.net:8444/chat x"},
                {"public_url": "https://h.tail0000.ts.net:8444/a;b"},
                {"public_url": "https://h.tail0000.ts.net:8444/chat", "port": "80; x"},
                {"public_url": ""}):
        assert ot.serve_values({"frontend": "web", "web": web}) is None, web
    assert ot.serve_values({"frontend": "slack"}) is None


_WEB = {"public_url": "https://h.tail0000.ts.net:8444/chat", "port": 8470}


def _serve_tree(owner, **extra):
    _write(owner.tree / "config" / "ea-config.json", json.dumps(
        {"profile": "assistant", "chat": {"frontend": "web", "web": {**_WEB, **extra}}}), 0o644)


def test_root_never_gets_a_socket_path_another_account_can_open(owner, monkeypatch, capsys):
    """The socket root gives to `tailscale serve` comes from ea-bot's copy
    until chat.json exists. A socket, or a store the socket lies beside, in
    the resident's home or tree, in a folder others can write or open, or
    under a folder where another account can make the path, is refused: no
    serve values, and the seed writes nothing. A folder of the owner's own,
    mode 0700, is taken and typed back."""
    bot = owner.tmp / "bot"
    bot.mkdir()
    monkeypatch.setenv("EA_BOT_HOME", str(bot))
    made = {}
    for name, mode in (("open", 0o777), ("shared", 0o755), ("mine", 0o700)):
        made[name] = owner.tmp / name
        made[name].mkdir()
        made[name].chmod(mode)
    _serve_tree(owner)
    good = ot.seed_plan(owner.priv, owner.tree)
    assert good["refusals"] == [] and good["serve"]["unix"] == str(owner.priv / "webchat-serve.sock")
    for extra, word in (({"unix_socket": str(bot / "c.sock")}, "which the resident controls"),
                        ({"unix_socket": str(owner.tree / "run" / "c.sock")}, "which the resident controls"),
                        ({"store_path": str(bot / "webchat.sqlite")}, "which the resident controls"),
                        ({"store_path": str(made["open"] / "webchat.sqlite")}, "mode 0o777"),
                        ({"unix_socket": str(made["open"] / "c.sock")}, "mode 0o777"),
                        ({"unix_socket": str(made["shared"] / "c.sock")}, "mode 0o755"),
                        ({"unix_socket": str(made["open"] / "new" / "c.sock")}, "is writable by group or others")):
        _serve_tree(owner, **extra)
        plan = ot.seed_plan(owner.priv, owner.tree)
        assert plan["serve"] is None and plan["chat"] is None, extra
        assert len(plan["refusals"]) == 1 and word in plan["refusals"][0], (extra, plan["refusals"])
        flags = [a for k, v in extra.items() for a in (f"--chat-{k.replace('_', '-')}", v)]
        assert _seed(owner, "--chat", "--chat-frontend", "web", "--chat-public-url", _WEB["public_url"],
                     "--chat-port", "8470", *flags) == 1
        assert word in capsys.readouterr().err and not (owner.priv / "chat.json").exists()
    # a folder only the owner can open: taken, and the path is typed back
    sock = str(made["mine"] / "c.sock")
    _serve_tree(owner, unix_socket=sock)
    plan = ot.seed_plan(owner.priv, owner.tree)
    assert plan["refusals"] == [] and plan["serve"]["unix"] == sock
    assert "web.unix_socket" in [m[0] for m in plan["must"]]
    assert {"web.unix_socket", "web.store_path"} <= ot.TYPE_BACK
    # the owner's own chat.json with such a folder: no socket for root, and the plan says why
    _write(owner.priv / "chat.json", json.dumps(
        {"frontend": "web", "web": {**_WEB, "unix_socket": str(made["open"] / "c.sock")}}))
    plan = ot.seed_plan(owner.priv, owner.tree)
    assert plan["seeded"] and plan["serve"]["unix"] == "" and plan["refusals"] == []
    assert "mode 0o777" in plan["notes"][0]


def test_the_folder_above_a_socket_must_be_one_no_other_account_can_fill(owner, tmp_path):
    """A 0700 folder of the owner's under a folder another account can write
    could be swapped for that account's own."""
    mine = tmp_path / "wide" / "mine"
    mine.mkdir(parents=True, mode=0o700)
    mine.chmod(0o700)
    (tmp_path / "wide").chmod(0o757)
    assert "is writable by group or others" in ot.socket_dir_problem(mine, owner.tree)
    (tmp_path / "wide").chmod(0o755)
    assert ot.socket_dir_problem(mine, owner.tree) is None
    # a sticky folder (/tmp) holds an entry of the owner's, and nothing that is not there yet
    (tmp_path / "wide").chmod(0o1777)
    assert ot.socket_dir_problem(mine, owner.tree) is None
    assert "is writable by group or others" in ot.socket_dir_problem(tmp_path / "wide" / "later", owner.tree)
    link = tmp_path / "link"
    link.symlink_to(mine)
    assert "not a real directory" in ot.socket_dir_problem(link, owner.tree)
    assert "not an absolute path" in ot.socket_dir_problem("relative", owner.tree)


def test_the_seed_starts_from_the_block_the_screen_showed(owner, monkeypatch):
    """The seed read ea-bot's copy again after the screen, so a key the
    screen does not type back could change in between. With the confirm
    file it starts from the block that was shown."""
    _serve_tree(owner, tailscale_login="owner@example.test")
    answers = iter([_WEB["public_url"], "8470", "owner@example.test", "yes"])
    monkeypatch.setattr(ot, "_interactive", lambda: True)
    monkeypatch.setattr(ot, "_prompt", lambda q: next(answers))
    conf = owner.priv / "c.json"
    assert ot.main(["confirm", "--ea-dir", str(owner.tree), "--out", str(conf)]) == 0
    assert json.loads(conf.read_text())["chat"]["web"]["tailscale_login"] == "owner@example.test"
    _serve_tree(owner, tailscale_login="owner@example.test", tailscale_header_tcp="on", unix_socket="",
              base_path="/elsewhere")
    monkeypatch.setattr(ot, "_prompt", lambda q: pytest.fail(f"prompted: {q}"))
    assert _seed(owner, "--chat", "--confirmed", str(conf)) == 0
    web = json.loads((owner.priv / "chat.json").read_text())["web"]
    assert web == {**_WEB, "tailscale_login": "owner@example.test"}
    assert ot.seed_plan(owner.priv, owner.tree)["seeded"]


def test_a_mode_without_a_chat_seeds_no_chat_json(owner, monkeypatch, capsys):
    """A reviewer's bare seed had to type back an empty Slack owner id and
    always failed; it now writes no chat.json and goes on."""
    _write(owner.tree / "config" / "ea-config.json", json.dumps(
        {"profile": "reviewer", "chat": {"frontend": "slack"}}), 0o644)
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    assert _seed(owner, "--chat") == 0
    assert "the reviewer mode has no chat" in capsys.readouterr().out
    assert not (owner.priv / "chat.json").exists()
    assert ot.seed_plan(owner.priv, owner.tree)["must"] == []


def _confirmed(path: Path, given: dict, mode: int = 0o600) -> Path:
    return _write(path, json.dumps({"given": given}), mode)


@pytest.mark.parametrize("umask", [0o002, 0o022, 0o077])
def test_a_confirmed_file_is_refused_unless_the_owners_and_private_under_any_umask(
        owner, monkeypatch, capsys, umask):
    """Where a confirmation comes from never depends on the environment: a
    file outside the owner-private directory (in a directory the owner
    owns, mode 0700), a file in it that another user owns, and a file in it
    that group or others can write are each refused, whatever the umask."""
    _slack_and_calendar_tree(owner)
    monkeypatch.setattr(ot, "_interactive", lambda: False)
    old = os.umask(umask)
    try:
        elsewhere = owner.tmp / "elsewhere"
        elsewhere.mkdir(mode=0o700)
        elsewhere.chmod(0o700)
        outside = _confirmed(elsewhere / "c.json", {"name": "X"})
        assert _seed(owner, "--profile", "--confirmed", str(outside)) == 1
        assert "is not in the owner-private directory" in capsys.readouterr().err
        with pytest.raises(ot.OwnerTrustError, match="not in the owner-private directory"):
            ot._confirmed_values(str(outside), owner.priv)
        # a name that leads into the private dir from outside is still refused
        (owner.tmp / "link").symlink_to(owner.priv)
        _confirmed(owner.priv / "c.json", {"name": "X"})
        for mode in (0o620, 0o602, 0o666):
            (owner.priv / "c.json").chmod(mode)
            assert _seed(owner, "--profile", "--confirmed", str(owner.priv / "c.json")) == 1, mode
            assert "writable by" in capsys.readouterr().err, mode
        (owner.priv / "c.json").chmod(0o600)
        real_fstat = os.fstat

        def someone_elses(fd):
            st = real_fstat(fd)
            if stat.S_ISREG(st.st_mode):
                return types.SimpleNamespace(st_mode=st.st_mode, st_uid=st.st_uid + 1,
                                             st_gid=st.st_gid, st_nlink=st.st_nlink)
            return st
        monkeypatch.setattr(ot.os, "fstat", someone_elses)
        assert _seed(owner, "--profile", "--confirmed", str(owner.priv / "c.json")) == 1
        assert "is owned by" in capsys.readouterr().err
        monkeypatch.setattr(ot.os, "fstat", real_fstat)
        assert not (owner.priv / "profile.json").exists()
        # the owner's own file in the private dir, written by confirm, is taken
        assert _seed(owner, "--profile", "--confirmed", str(owner.tmp / "link" / "c.json")) == 0
        assert json.loads((owner.priv / "profile.json").read_text()) == {"name": "X"}
    finally:
        os.umask(old)


def test_only_a_process_known_to_be_the_residents_is_on_the_resident_side(monkeypatch, tmp_path):
    """known_resident_side: the owner's process is not, and neither is one
    that cannot prove it is the owner's on the install's own tree. The
    resident's account, an account that hosts the tree and a scratch tree
    are."""
    import owner_trust as T
    tree = tmp_path / "tree"
    tree.mkdir()
    monkeypatch.setattr(T, "ea_dir", lambda: tree)
    monkeypatch.setattr(T, "install_ea_dir", lambda: tree)
    monkeypatch.setattr(T, "owner_home", lambda: tmp_path / "home")
    monkeypatch.setattr(T.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=os.geteuid() + 1))
    monkeypatch.setattr(T, "is_owner_process", lambda: True)
    assert not T.known_resident_side()
    # not the owner's, not the resident's, on the install tree: cannot tell
    monkeypatch.setattr(T, "is_owner_process", lambda: False)
    assert not T.known_resident_side()
    # the three ways a process is known to be on the resident's side
    monkeypatch.setattr(T, "owner_home", lambda: tmp_path)
    assert T.known_resident_side()
    monkeypatch.setattr(T, "owner_home", lambda: tmp_path / "home")
    monkeypatch.setattr(T.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=os.geteuid()))
    assert T.known_resident_side()

    def no_account(name):
        raise KeyError(name)
    monkeypatch.setattr(T.pwd, "getpwnam", no_account)
    assert not T.known_resident_side()
    monkeypatch.setattr(T, "ea_dir", lambda: tmp_path / "scratch")
    assert T.known_resident_side()

    # a tree that is not there is hosted by no one
    monkeypatch.setattr(T, "ea_dir", lambda: tree)
    monkeypatch.setattr(T, "owner_home", lambda: tmp_path)
    assert T.known_resident_side()
    tree.rmdir()
    assert not T.known_resident_side()

    # an answer that cannot be had is no proof
    def boom():
        raise OSError("no passwd entry")
    monkeypatch.setattr(T, "install_ea_dir", boom)
    assert not T.known_resident_side()


def test_the_residents_account_is_known_in_a_folder_that_is_gone(monkeypatch, tmp_path):
    """The account decides before any path is looked at, and the current
    folder matters to a relative path only."""
    import owner_trust as T

    def gone():
        raise FileNotFoundError("getcwd")
    base = os.path.realpath(tmp_path)
    monkeypatch.setattr(T.os, "getcwd", gone)
    assert T.held_path(Path(base) / "new") == (os.path.join(base, "new"), True)
    with pytest.raises(FileNotFoundError):
        T.held_path("new")
    monkeypatch.setattr(T, "is_owner_process", lambda: False)
    monkeypatch.setattr(T.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=os.geteuid()))
    monkeypatch.setattr(T, "install_ea_dir", gone)
    assert T.known_resident_side()


def _shared_home(monkeypatch, tmp_path):
    """The owner's home with `.ea` a link into a home that another account
    can change (group and others may write it), and the process on that
    tree with its owner proof gone for the moment."""
    import owner_trust as T
    home, other = tmp_path / "me", tmp_path / "other"
    for d in (home, other, other / "tree", other / "second"):
        d.mkdir()
    other.chmod(0o777)
    (home / ".ea").symlink_to(other / ".ea")
    (other / ".ea").symlink_to(other / "tree")
    monkeypatch.setattr(T, "owner_home", lambda: home)
    monkeypatch.setattr(T, "install_ea_dir", lambda: home / ".ea")
    monkeypatch.setattr(T, "ea_dir", lambda: other / ".ea")
    monkeypatch.setattr(T, "is_owner_process", lambda: False)
    monkeypatch.setattr(T.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=os.geteuid() + 1))
    return T, home, other


def test_an_entry_that_changes_between_two_looks_proves_no_resident_side(monkeypatch, tmp_path):
    """The entry both trees pass through is the other account's to change.
    Whatever it leads to at each look, the owner's process is not read as
    the resident's."""
    T, home, other = _shared_home(monkeypatch, tmp_path)
    real, looks = os.path.realpath, []

    def swapping(path, **kw):
        looks.append(path)
        (other / ".ea").unlink()
        (other / ".ea").symlink_to(other / ("tree" if len(looks) % 2 else "second"))
        return real(path, **kw)
    monkeypatch.setattr(T.os.path, "realpath", swapping)
    for _ in range(4):
        assert not T.known_resident_side()
    monkeypatch.setattr(T.os.path, "realpath", real)
    # the entry leads into the owner's own home: that is no tree he hosts
    (home / "x").mkdir()
    (other / ".ea").unlink()
    (other / ".ea").symlink_to(home / "x")
    assert not T.known_resident_side()
    # another spelling in that home is no proof either; a tree of one's own is
    monkeypatch.setattr(T, "ea_dir", lambda: other / "second")
    assert not T.known_resident_side()
    monkeypatch.setattr(T, "ea_dir", lambda: tmp_path / "scratch")
    assert T.known_resident_side()


def test_who_the_owner_is_does_not_move_with_another_accounts_entries(monkeypatch, tmp_path):
    """is_owner_process and hosts_ea_tree read the part of a path that root
    and this account hold. Whatever the entries behind it lead to at each
    look, the owner's process stays the owner's and hosts no tree."""
    owner_answer = ot.is_owner_process
    T, home, other = _shared_home(monkeypatch, tmp_path)
    monkeypatch.setattr(T, "is_owner_process", owner_answer)
    (home / ".ea-private").mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(home / ".ea-private"))
    (home / "x").mkdir()
    goals = [other / "tree", other / "second", home / "x", other / "gone", other / ".ea"]

    def lead_to(goal):
        (other / ".ea").unlink()
        (other / ".ea").symlink_to(goal)
    for named in (home / ".ea", other / ".ea"):         # the two spellings an owner's run uses
        monkeypatch.setattr(T, "ea_dir", lambda named=named: named)
        for goal in goals:
            lead_to(goal)
            assert T.is_owner_process() and not T.hosts_ea_tree(), (named, goal)
    # the same when the entry moves inside one answer
    real, looks = os.path.realpath, []

    def swapping(path, **kw):
        looks.append(path)
        lead_to(goals[len(looks) % len(goals)])
        return real(path, **kw)
    monkeypatch.setattr(T.os.path, "realpath", swapping)
    for _ in range(2 * len(goals)):
        assert T.is_owner_process() and not T.hosts_ea_tree()
    monkeypatch.setattr(T.os.path, "realpath", real)
    # a tree of one's own is still a scratch tree
    monkeypatch.setattr(T, "ea_dir", lambda: tmp_path / "scratch")
    assert not T.is_owner_process()
    # a tree that another account can lead elsewhere may be the install's
    monkeypatch.setattr(T, "ea_dir", lambda: other / "second")
    assert T.is_owner_process()


def test_the_owner_checks_apply_on_every_tree_that_may_be_the_installs(monkeypatch, tmp_path):
    """The sign-in files, the scheduled-send key and the mail rules take one
    answer about the tree in use, from the paths this account holds. A
    scratch tree of one's own and the resident's account are the only two
    that go without the owner checks."""
    import drive_client, gmail_client, google_calendar_client, graph_client, mail_mediation, scheduled_sends
    T, home, other = _shared_home(monkeypatch, tmp_path)
    (home / "x").mkdir()
    goals = [other / "tree", other / "second", home / "x", other / "gone", other / ".ea"]
    answers = {m.__name__: m._checked_token_io
               for m in (drive_client, gmail_client, google_calendar_client, graph_client)}
    answers["scheduled_sends"] = lambda: not scheduled_sends._plain_key_read()
    answers["mail_mediation"] = mail_mediation.owner_side
    real, looks = os.path.realpath, []

    def changing(path, **kw):
        looks.append(path)
        (other / ".ea").unlink()
        (other / ".ea").symlink_to(goals[len(looks) % len(goals)])
        return real(path, **kw)
    for name, applies in answers.items():
        monkeypatch.setattr(T.os.path, "realpath", changing)
        got = [applies() for _ in range(2 * len(goals))]
        monkeypatch.setattr(T.os.path, "realpath", real)
        assert all(got), name
        with monkeypatch.context() as m:
            m.setattr(T, "ea_dir", lambda: tmp_path / "scratch")
            assert not applies(), name
            m.setattr(T, "install_ea_dir", lambda: 1 / 0)       # no answer keeps the checks on
            assert applies(), name
        with monkeypatch.context() as m:
            m.setattr(T.pwd, "getpwnam", lambda n: types.SimpleNamespace(pw_uid=os.geteuid()))
            assert not applies(), name


def test_a_home_others_can_write_hosts_the_tree_for_the_residents_account_only(monkeypatch, tmp_path):
    import owner_trust as T
    home = tmp_path / "home"
    (home / ".ea").mkdir(parents=True)
    (home / ".ea-private").mkdir(mode=0o700)
    monkeypatch.setattr(T, "owner_home", lambda: home)
    monkeypatch.setattr(T, "install_ea_dir", lambda: home / ".ea")
    monkeypatch.setenv("EA_DIR", str(home / ".ea"))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(home / ".ea-private"))
    me = {"uid": os.geteuid()}
    monkeypatch.setattr(T.pwd, "getpwnam", lambda name: types.SimpleNamespace(pw_uid=me["uid"]))
    for mode in (0o755, 0o777):
        home.chmod(mode)
        assert T.hosts_ea_tree() and not T.is_owner_process()       # the resident, either way
    me["uid"] += 1
    assert not T.hosts_ea_tree() and T.is_owner_process()           # no proof: the checks stay on
    home.chmod(0o755)
    assert T.hosts_ea_tree() and not T.is_owner_process()


def test_held_path_stops_where_another_account_can_change_the_way(tmp_path):
    import owner_trust as T
    base = Path(os.path.realpath(tmp_path))
    mine, shared = base / "mine", base / "shared"
    mine.mkdir(mode=0o755)
    shared.mkdir()
    (shared / "sub").mkdir()
    shared.chmod(0o777)
    (base / "link").symlink_to("mine")
    (base / "over").symlink_to(shared / "sub")
    (base / "loop").symlink_to("loop")
    assert T.held_path(base / "link") == (str(mine), True)
    assert T.held_path(base / "link" / ".." / "mine" / "new") == (str(mine / "new"), True)
    assert T.held_path(base / "over") == (str(shared / "sub"), False)
    assert T.held_path(shared / "sub" / ".." / "x") == (str(shared / "x"), False)
    with pytest.raises(OSError):
        T.held_path(base / "loop")
    # a sticky folder: an entry of one's own stays, a missing one is anybody's
    shared.chmod(0o1777)
    assert T.held_path(shared / "sub") == (str(shared / "sub"), True)
    assert T.held_path(shared / "none") == (str(shared / "none"), False)
