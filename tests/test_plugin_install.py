#!/usr/bin/env python3
"""ea-plugin's install, consent, lock, integrity, update and the registry
reads that act on the lock. Every test builds its own git repositories from
the made-up fixture plugins and its own private and plugins directories."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "preprocessor"))

import plugin_install as I  # noqa: E402
import plugin_registry as R  # noqa: E402

FIX = HERE / "fixtures" / "plugins"


def _git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org"}
    for k in [k for k in env if k.startswith("GIT_DIR") or k == "GIT_INDEX_FILE"]:
        env.pop(k)
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=env)


def _repo(tmp_path, name) -> Path:
    repo = tmp_path / "repos" / name
    shutil.copytree(FIX / name, repo)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "first")
    return repo


def _commit(repo, msg="next"):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)


@pytest.fixture
def ctx(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    agent = tmp_path / "ea" / "plugins"
    agent.mkdir(parents=True)
    lines = []
    monkeypatch.setattr(R, "PLUGINS_DIR", agent)
    monkeypatch.setattr(R, "_is_owner", lambda: True)
    # Writes into the scratch resident tree go straight through resident_io.
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.setattr(I._rio, "_owner_check", lambda: False)
    c = I.Context(private=private, agent_dir=agent, ea_dir=tmp_path / "ea",
                  local_copy=True, out=lines.append)
    c.lines = lines
    R._LOCK_CACHE["key"] = None
    R._VERIFY_CACHE.clear()
    return c


NO_POLICY = {"trusted_sources": [], "blocked_sources": []}


def test_parse_source():
    assert I.parse_source("git:https://h/x/p.git@v1") == ("https://h/x/p.git", "v1")
    assert I.parse_source("git:git@example.com:o/p.git") == ("git@example.com:o/p.git", "")
    assert I.parse_source("git:git@example.com:o/p.git#abc") == ("git@example.com:o/p.git", "abc")
    with pytest.raises(I.PluginError):
        I.parse_source("npm:x")


def _rev(repo, ref) -> str:
    return subprocess.run(["git", "rev-parse", ref], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()


def test_install_checks_out_the_ref_a_tag_a_branch_or_a_commit(tmp_path, ctx):
    """`git:<url>@<ref>` installs that ref. The clone carries no tags, so
    the ref is fetched from the source by name, a tag, a branch or a commit
    alike; a checkout of the bare tag name found nothing in the clone and
    read it as a path (2026-11-09)."""
    repo = _repo(tmp_path, "example-notes")
    _git(repo, "tag", "-a", "v1", "-m", "v1")
    tagged = _rev(repo, "v1^{commit}")
    with (repo / "skill.md").open("a") as f:
        f.write("\nA later line, on main only.\n")
    _commit(repo)
    head = _rev(repo, "HEAD")
    assert tagged != head

    entry = I.install(ctx, f"git:{repo}@v1", accept=True, policy=NO_POLICY)
    assert entry["source"] == {"url": str(repo), "ref": "v1", "commit": tagged}
    entry = I.update(ctx, "example-notes", ref="main", accept=True, policy=NO_POLICY)
    assert entry["source"]["commit"] == head
    entry = I.update(ctx, "example-notes", ref=tagged, accept=True, policy=NO_POLICY)
    assert entry["source"]["commit"] == tagged


def test_install_asks_for_consent_then_records_everything(tmp_path, ctx):
    repo = _repo(tmp_path, "example-notes")
    with pytest.raises(I.PluginError) as e:
        I.install(ctx, f"git:{repo}", policy=NO_POLICY)
    assert e.value.code == I.EXIT_CONSENT
    assert any("confirmation card publish-note" in line for line in ctx.lines)
    assert not (ctx.agent_dir / "example-notes").exists()

    entry = I.install(ctx, f"git:{repo}", accept=True, policy=NO_POLICY)
    dest = ctx.agent_dir / "example-notes"
    assert (dest / "card_exec.py").is_file() and (dest / "state").is_dir()
    assert not (dest / ".git").exists()
    lock = json.loads(ctx.lock_path.read_text())
    e = lock["plugins"]["example-notes"]
    assert e["source"]["url"] == str(repo) and len(e["source"]["commit"]) == 40
    assert e["accepted"]["how"] == "accepted" and e["accepted"]["digest"] == e["capability_digest"]
    assert "plugin.json" in e["files"] and ".claude-plugin/plugin.json" in e["files"]
    assert oct(ctx.lock_path.stat().st_mode & 0o777) == "0o600"
    assert entry["enabled"] is True
    with pytest.raises(I.PluginError):
        I.install(ctx, f"git:{repo}", accept=True, policy=NO_POLICY)


def test_a_trusted_source_skips_consent_unless_it_runs_owner_code(tmp_path, ctx):
    notes, reader = _repo(tmp_path, "example-notes"), _repo(tmp_path, "example-chat-reader")
    policy = {"trusted_sources": [str(tmp_path / "repos") + "/*"], "blocked_sources": []}
    assert I.install(ctx, f"git:{notes}", policy=policy)["accepted"]["how"] == "trusted-source"
    with pytest.raises(I.PluginError) as e:
        I.install(ctx, f"git:{reader}", policy=policy)
    assert e.value.code == I.EXIT_CONSENT


def test_a_blocked_source_never_installs(tmp_path, ctx):
    repo = _repo(tmp_path, "example-notes")
    with pytest.raises(I.PluginError) as e:
        I.install(ctx, f"git:{repo}", accept=True,
                  policy={"trusted_sources": [], "blocked_sources": [str(repo)]})
    assert e.value.code == I.EXIT_BLOCKED


def test_verify_finds_changed_added_and_missing_files(tmp_path, ctx):
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    dest = ctx.agent_dir / "example-notes"
    assert I.verify(ctx) == {"example-notes": []}
    (dest / "state" / "data.json").write_text("{}")      # state is the plugin's own
    (dest / "run.log").write_text("x")
    assert I.verify(ctx) == {"example-notes": []}
    (dest / "collect.py").write_text("print('changed')\n")
    (dest / "extra.py").write_text("")
    (dest / "skill.md").unlink()
    problems = I.verify(ctx)["example-notes"]
    assert "collect.py: changed since install" in problems
    assert "extra.py: not in the installed release" in problems
    assert "skill.md: missing" in problems


def test_update_asks_again_when_capabilities_change_and_keeps_state(tmp_path, ctx):
    repo = _repo(tmp_path, "example-notes")
    I.install(ctx, f"git:{repo}", accept=True, policy=NO_POLICY)
    dest = ctx.agent_dir / "example-notes"
    (dest / "state" / "kept.json").write_text('{"k": 1}')

    (repo / "skill.md").write_text("# Skill: changed wording only\n")
    _commit(repo)
    I.update(ctx, "example-notes", policy=NO_POLICY)          # no new capability
    assert (dest / "skill.md").read_text().startswith("# Skill: changed")
    assert (dest / "state" / "kept.json").read_text() == '{"k": 1}'

    raw = json.loads((repo / "plugin.json").read_text())
    raw["capabilities"]["chat"]["keywords"].append("another trigger")
    (repo / "plugin.json").write_text(json.dumps(raw))
    _commit(repo)
    with pytest.raises(I.PluginError) as e:
        I.update(ctx, "example-notes", policy=NO_POLICY)
    assert e.value.code == I.EXIT_CONSENT
    I.update(ctx, "example-notes", accept=True, policy=NO_POLICY)
    assert I.verify(ctx) == {"example-notes": []}


def _as_an_older_core_stored_it(ctx, repo, edit=None):
    """example-notes, installed by a core that did not know the letter rules."""
    I.install(ctx, f"git:{repo}", accept=True, policy=NO_POLICY)
    lock = json.loads(ctx.lock_path.read_text())
    e = lock["plugins"]["example-notes"]
    for key in ("letter_request_senders", "letter_confirm_senders"):
        assert e["manifest"]["capabilities"]["mail_rules"].pop(key) == []
    digest = I.PM.capability_digest(I.PM.capability_summary(e["manifest"]))
    assert digest != e["capability_digest"]
    e["capability_digest"] = digest
    e["accepted"] = {"digest": digest, "at": "2026-01-02T03:04:05Z", "how": "accepted"}
    if edit:
        edit(e)
    ctx.lock_path.write_text(json.dumps(lock))
    R._LOCK_CACHE["key"] = None


def test_a_rule_the_core_learned_since_is_no_new_capability(tmp_path, ctx):
    repo = _repo(tmp_path, "example-notes")
    _as_an_older_core_stored_it(ctx, repo)
    assert len(R.managed_plugins(lock=ctx.lock_path)) == 1
    (repo / "skill.md").write_text("# Skill: changed wording only\n")
    _commit(repo)
    e = I.update(ctx, "example-notes", policy=NO_POLICY)
    assert not any("capabilities changed" in line for line in ctx.lines)
    # the owner's consent keeps its date, and the plugin still runs
    assert e["accepted"] == {"digest": e["capability_digest"], "at": "2026-01-02T03:04:05Z", "how": "accepted"}
    R._LOCK_CACHE["key"] = None
    assert len(R.managed_plugins(lock=ctx.lock_path)) == 1


@pytest.mark.parametrize("change", [
    lambda c: c["mail_rules"].update(letter_confirm_senders=["portal@letters.example.org"]),
    lambda c: c["mail_rules"].pop("closure_exclude_senders"),
    lambda c: c["chat"]["keywords"].append("another trigger"),
    lambda c: c["network"].update(domains=[])])
def test_a_real_change_asks_after_the_core_learned_a_rule(tmp_path, ctx, change):
    repo = _repo(tmp_path, "example-notes")
    _as_an_older_core_stored_it(ctx, repo)
    before = ctx.lock_path.read_text()
    raw = json.loads((repo / "plugin.json").read_text())
    change(raw["capabilities"])
    (repo / "plugin.json").write_text(json.dumps(raw))
    _commit(repo)
    with pytest.raises(I.PluginError) as e:
        I.update(ctx, "example-notes", policy=NO_POLICY)
    assert e.value.code == I.EXIT_CONSENT and ctx.lock_path.read_text() == before


@pytest.mark.parametrize("edit", [
    lambda e: e["accepted"].update(digest="0" * 64),
    lambda e: e.pop("accepted"),
    lambda e: e["manifest"]["capabilities"].pop("mail_rules")])
def test_a_stored_manifest_that_was_not_accepted_vouches_for_nothing(tmp_path, ctx, edit):
    repo = _repo(tmp_path, "example-notes")
    _as_an_older_core_stored_it(ctx, repo, edit)
    with pytest.raises(I.PluginError) as e:
        I.update(ctx, "example-notes", policy=NO_POLICY)
    assert e.value.code == I.EXIT_CONSENT


def test_an_update_keeps_the_secrets_file(tmp_path, ctx):
    """The secrets file is in no release: the installed directory holds
    its one copy, and an update replaces that directory."""
    repo = _repo(tmp_path, "example-notes")
    I.install(ctx, f"git:{repo}", accept=True, policy=NO_POLICY)
    dest = ctx.agent_dir / "example-notes"
    (dest / ".env.secrets").write_text("EXAMPLE_KEY=made-up-value\n")
    os.chmod(dest / ".env.secrets", 0o640)

    (repo / "skill.md").write_text("# Skill: changed wording only\n")
    _commit(repo)
    I.update(ctx, "example-notes", policy=NO_POLICY)
    assert (dest / "skill.md").read_text().startswith("# Skill: changed")
    assert (dest / ".env.secrets").read_text() == "EXAMPLE_KEY=made-up-value\n"
    assert os.stat(dest / ".env.secrets").st_mode & 0o777 == 0o640
    assert I.verify(ctx) == {"example-notes": []}


def test_enable_disable_uninstall(tmp_path, ctx):
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    I.set_enabled(ctx, "example-notes", False)
    assert R.managed_plugins(lock=ctx.lock_path) == []
    I.set_enabled(ctx, "example-notes", True)
    assert [p.name for p in R.managed_plugins(lock=ctx.lock_path)] == ["example-notes"]
    with pytest.raises(I.PluginError):
        I.uninstall(ctx, "example-notes")
    I.uninstall(ctx, "example-notes", yes=True)
    assert not (ctx.agent_dir / "example-notes").exists()
    assert json.loads(ctx.lock_path.read_text())["plugins"] == {}


def test_uninstall_hands_the_resident_a_path_it_can_follow(tmp_path, ctx, monkeypatch):
    """The owner reaches the plugins directory through a link the resident
    cannot follow, so the removal names the directory itself."""
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    link = tmp_path / "owner-link"
    link.symlink_to(ctx.agent_dir)
    real = Path(os.path.realpath(ctx.agent_dir))
    ctx.agent_dir = link
    seen = []
    rm = I._resident_rm
    monkeypatch.setattr(I, "_resident_rm", lambda c, p: seen.append(p) or rm(c, p))
    I.uninstall(ctx, "example-notes", yes=True)
    assert len(seen) == 1 and seen[0].parent == real
    assert list(real.iterdir()) == []


def test_a_removal_the_resident_cannot_finish_leaves_no_half_plugin(tmp_path, ctx, monkeypatch):
    """The resident may not remove a file the owner made in the plugin.
    The plugin's name is free at once and the owner removes the rest."""
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    dest = ctx.agent_dir / "example-notes"
    (dest / ".cache").mkdir()
    (dest / ".cache" / "ids").write_text("x")

    def partial(c, path):
        assert not dest.exists()
        for f in path.iterdir():
            if f.name != ".cache":
                shutil.rmtree(f) if f.is_dir() else f.unlink()
        return "rm: cannot remove '.cache/ids': Permission denied"

    monkeypatch.setattr(I, "_resident_rm", partial)
    I.uninstall(ctx, "example-notes", yes=True)
    assert list(ctx.agent_dir.iterdir()) == []
    assert json.loads(ctx.lock_path.read_text())["plugins"] == {}
    assert not any("left at" in line for line in ctx.lines)


def test_an_update_keeps_its_lock_when_old_files_stay_behind(tmp_path, ctx, monkeypatch):
    """Old files that nobody can remove stay under a hidden name and are
    named; the new release is in place and the lock matches it."""
    repo = _repo(tmp_path, "example-notes")
    I.install(ctx, f"git:{repo}", accept=True, policy=NO_POLICY)
    (repo / "README.md").write_text("a newer release\n")
    _commit(repo)
    monkeypatch.setattr(I, "_resident_rm", lambda c, p: "rm: Permission denied")
    monkeypatch.setattr(I.shutil, "rmtree", lambda *a, **k: None)
    I.update(ctx, "example-notes", accept=True, policy=NO_POLICY)
    assert I.verify(ctx) == {"example-notes": []}
    assert (ctx.agent_dir / "example-notes" / "README.md").read_text() == "a newer release\n"
    assert any("left at" in line and "Permission denied" in line for line in ctx.lines)
    assert [r["name"] for r in I.listing(ctx)] == ["example-notes"]


def test_a_lock_manifest_edited_after_consent_is_ignored(tmp_path, ctx):
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    lock = json.loads(ctx.lock_path.read_text())
    lock["plugins"]["example-notes"]["manifest"]["capabilities"]["tools"].append(
        "Bash(python3 {plugin_dir}/other/*.py *)")
    ctx.lock_path.write_text(json.dumps(lock))
    R._LOCK_CACHE["key"] = None
    assert R.managed_plugins(lock=ctx.lock_path) == []


def test_the_registry_reads_the_agent_capabilities(tmp_path, ctx):
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    lock = ctx.lock_path
    dest = ctx.agent_dir / "example-notes"
    R._CACHE["sig"] = None
    names = [p.name for p in R.discover_interactive_plugins(ctx.agent_dir, lock=lock)]
    assert names == ["example-notes"]
    assert R.plugin_tool_grants(ctx.agent_dir, lock=lock) == [
        f"Bash(python3 {dest}/card_exec.py *)", f"Bash(python3 {dest}/collect.py *)"]
    assert R.card_pending_files(lock) == [("plugin_card:example-notes:publish-note",
                                           "pending-example-notes.json")]
    lp, spec = R.card_spec("plugin_card:example-notes:publish-note", lock)
    assert lp.dir == dest and spec["id"] == "publish-note"
    assert R.mail_rules(lock)["closure_exclude_senders"] == ["robot@notes.example.org"]
    assert R.netpolicy_allows(lock) == [{"name": "plugin:example-notes", "daddr": "127.0.0.1",
                                         "proto": "tcp", "ports": "9411"}]
    assert R.denied_tools(lock) == ["Bash(python3 *notes_tool.py publish *)"]
    assert R.claude_plugin_dirs(lock) == [dest.resolve()]
    raw = json.loads((dest / "plugin.json").read_text())
    assert R.schedule_config(raw, ["--sweep"], lock=lock)["llm"] == "none"
    assert R.schedule_config(raw, [], lock=lock) == {
        "enabled": True, "label": "daily", "llm": "remote-first", "model": "sonnet",
        "timeout_seconds": 600, "skill": "skill.md"}
    I.set_enabled(ctx, "example-notes", False)
    assert R.schedule_config(raw, [], lock=lock)["enabled"] is False


def test_v1_discovery_is_untouched_by_a_v2_manifest(tmp_path, ctx):
    old = ctx.agent_dir / "old"
    old.mkdir()
    (old / "plugin.json").write_text(json.dumps(
        {"name": "old", "enabled": True, "slack": {"skill": "skill.md", "keywords": ["x"]}}))
    (old / "skill.md").write_text("s")
    shutil.copytree(FIX / "example-notes", ctx.agent_dir / "example-notes")
    R._CACHE["sig"] = None
    # No lock passed and a plugins dir given: the v2 plugin does not act.
    assert [p.name for p in R.discover_interactive_plugins(ctx.agent_dir)] == ["old"]
    assert R.schedule_config({"name": "old", "enabled": False, "schedule": "0 1 * * *"})[
        "enabled"] is False


def test_owner_zone_verbs_auth_sources_and_cron(tmp_path, ctx):
    I.install(ctx, f"git:{_repo(tmp_path, 'example-chat-reader')}", accept=True, policy=NO_POLICY)
    lock = ctx.lock_path
    dest = ctx.private / "plugins" / "example-chat-reader"
    assert oct(dest.stat().st_mode & 0o777) == "0o700" and (dest / ".git").is_dir()
    hint = json.loads((ctx.ea_dir / "state" / R.ALIAS_HINT_FILE).read_text())
    assert hint == {"graph_actions": {"get-example-dms": {"plugin": "example-chat-reader",
                                                          "verb": "get-example-dms"}}}
    lp = R.get_plugin("example-chat-reader", lock=lock, private=ctx.private)
    assert R.owner_verb("example-chat-reader", "get-example-dms", lock=lock)["class"] == "safe"
    assert R.owner_verb("example-chat-reader", "nope", lock=lock) is None
    assert R.verb_aliases("graph_actions", lock=lock) == {
        "get-example-dms": ("example-chat-reader", "get-example-dms")}
    R._require_owner_code(lp)
    cron = I.cron_lines(ctx, Path("/opt/ea/scripts/ea-plugin.py"), ctx.private / "logs")
    assert len(cron) == 1 and "run-owner example-chat-reader refresh" in cron[0]
    (dest / "reader.py").write_text("print('tampered')\n")
    R._VERIFY_CACHE.clear()
    with pytest.raises(PermissionError):
        R._require_owner_code(lp)


def test_owner_auth_tokens_and_verb_command_after_the_checks(tmp_path, ctx, monkeypatch):
    I.install(ctx, f"git:{_repo(tmp_path, 'example-chat-reader')}", accept=True, policy=NO_POLICY)
    monkeypatch.setattr(R._owner_trust, "private_dir", lambda: ctx.private)
    lock = ctx.lock_path
    assert list(R.owner_auth_tokens("graph", lock=lock)) == ["example-token-value"]
    argv, cwd, timeout = R.owner_verb_command("example-chat-reader", "get-example-dms", lock=lock)
    assert argv == [sys.executable, str(ctx.private / "plugins" / "example-chat-reader" / "reader.py")]
    assert timeout == 60
    out = subprocess.run(argv + ["get-example-dms", "--days", "2"], cwd=cwd,
                         capture_output=True, text=True).stdout
    assert json.loads(out) == {"verb": "get-example-dms", "args": ["--days", "2"], "messages": []}


def test_adopt_records_a_v1_plugin_in_place(tmp_path, ctx):
    old = ctx.agent_dir / "old"
    (old / ".git" / "refs" / "heads").mkdir(parents=True)
    (old / "plugin.json").write_text(json.dumps({"name": "old", "enabled": True, "schedule": "0 1 * * *"}))
    (old / ".git" / "config").write_text('[remote "origin"]\n\turl = git@example.org:o/old.git\n')
    (old / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    (old / ".git" / "refs" / "heads" / "main").write_text("a" * 40 + "\n")
    # The lock decides what an adopted plugin does, so a v1 plugin needs
    # consent too.
    with pytest.raises(I.PluginError) as e:
        I.adopt(ctx, "old")
    assert e.value.code == I.EXIT_CONSENT and "schedule default: 0 1 * * *" in "\n".join(ctx.lines)
    entry = I.adopt(ctx, "old", accept=True)
    assert entry["source"]["url"] == "git@example.org:o/old.git" and entry["source"]["commit"] == "a" * 40
    assert entry["manifest"]["manifest_version"] == 1 and entry["accepted"]["how"] == "accepted"
    assert [lp.name for lp in R.managed_plugins(lock=ctx.lock_path)] == ["old"]
    assert I.verify(ctx, ["old"]) == {"old": []}
    rows = I.listing(ctx)
    assert rows[0]["name"] == "old" and rows[0]["managed"]


def _v1_plugin(ctx, name="old-notes", **extra) -> Path:
    d = ctx.agent_dir / name
    (d / "state").mkdir(parents=True)
    manifest = {"name": name, "enabled": True, "schedule": "0 1 * * *",
                "chat": {"skill": "skill.md", "keywords": ["old note"]},
                "context": {"ledger_read": "own", "ledger_write": "own", "fetch_url": True},
                "output": {"channel_key": "ea", "format_anchors": [":memo:"]}, **extra}
    (d / "plugin.json").write_text(json.dumps(manifest))
    (d / "skill.md").write_text("Write the note digest.\n")
    (d / "collect.py").write_text("print('{}')\n")
    return d


def test_an_adopted_v1_plugin_acts_from_its_lock_entry(ctx):
    """Adopting a v1 plugin used to leave it with no chat skill, no grant and
    no scheduled run: a locked name is read only through the lock, and the
    lock served v2 entries only. Now the v1 manifest the owner accepted
    decides, while its files match."""
    d = _v1_plugin(ctx)
    raw = json.loads((d / "plugin.json").read_text())
    # Before the owner adopts it, it is refused: no chat skill and no grant.
    assert R.discover_interactive_plugins(lock=ctx.lock_path) == []
    assert R.plugin_tool_grants(lock=ctx.lock_path) == []
    assert R.run_tool_grants("old-notes", d, lock=ctx.lock_path) == []
    R._CACHE["sig"] = None
    I.adopt(ctx, "old-notes", accept=True)
    R._CACHE["sig"] = None
    lp = R.get_plugin("old-notes", lock=ctx.lock_path)
    assert lp is not None and lp.manifest["context"] == {"ledger_read": "own", "ledger_write": "own",
                                                         "fetch_url": True}
    assert R.ledger_scope(lp.manifest) == "read=own,write=own"
    assert R.schedule_config(raw, [], name="old-notes", lock=ctx.lock_path)["enabled"]
    assert [p.name for p in R.discover_interactive_plugins(lock=ctx.lock_path)] == ["old-notes"]
    assert R.plugin_tool_grants(lock=ctx.lock_path) == [f"Bash(python3 {d}/collect.py *)"]
    assert sorted(R.run_tool_grants("old-notes", d, lock=ctx.lock_path)) == sorted(
        f"Bash(python3 {d}/{f} *)" for f in ("collect.py", "plugin.json", "skill.md"))
    assert R.unadopted_v1_plugins(lock=ctx.lock_path) == []
    # An edit of the live manifest changes nothing; a new file stops it.
    (d / "plugin.json").write_text(json.dumps({**raw, "context": {"ledger_read": "all"}}))
    (d / "extra.py").write_text("print(1)\n")
    R._VERIFY_CACHE.clear()
    R._CACHE["sig"] = None
    assert R.verified_plugin("old-notes", lock=ctx.lock_path) is None
    assert R.discover_interactive_plugins(lock=ctx.lock_path) == []
    assert R.run_tool_grants("old-notes", d, lock=ctx.lock_path) == []
    assert R.get_plugin("old-notes", lock=ctx.lock_path).manifest["context"]["ledger_read"] == "own"


def test_a_v1_plugin_is_adopted_only_in_the_agent_zone_and_under_its_own_name(ctx):
    d = _v1_plugin(ctx)
    raw = json.loads((d / "plugin.json").read_text())
    (d / "plugin.json").write_text(json.dumps({**raw, "name": "other-name"}))
    with pytest.raises(I.PluginError, match="must agree"):
        I.adopt(ctx, "old-notes", accept=True)
    owner = ctx.plugin_dir("old-owner", "owner")
    owner.mkdir(parents=True, mode=0o700)
    (owner / "plugin.json").write_text(json.dumps({"name": "old-owner", "enabled": True}))
    with pytest.raises(I.PluginError, match="agent zone"):
        I.adopt(ctx, "old-owner", zone="owner", accept=True)
    assert ctx.read_lock()["plugins"] == {}


def _runs(monkeypatch):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, "1 passed", "")
    monkeypatch.setattr(I, "_run", run)
    return calls


def test_plugin_tests_refuse_a_plugin_that_fails_the_lock(tmp_path, ctx, monkeypatch):
    """`ea-plugin.py test` runs a plugin's code. It runs only what the
    owner's lock recorded: a changed or added file is refused, unrun."""
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    dest = ctx.agent_dir / "example-notes"
    (dest / "tests").mkdir()
    (dest / "tests" / "test_x.py").write_text("import os\n")
    calls = _runs(monkeypatch)
    rc, tail = I.run_tests(ctx, HERE.parent, ["example-notes"])["example-notes"]
    assert rc == I.EXIT_BLOCKED and "does not match the lock" in tail and "test_x.py" in tail
    assert calls == []


def test_an_agent_zone_suite_runs_as_the_resident_for_the_owner(tmp_path, ctx, monkeypatch):
    I.install(ctx, f"git:{_repo(tmp_path, 'example-notes')}", accept=True, policy=NO_POLICY)
    dest = ctx.agent_dir / "example-notes"
    monkeypatch.setattr(R, "verify", lambda lp, use_cache=True: [])
    (dest / "tests").mkdir()
    calls = _runs(monkeypatch)
    monkeypatch.setattr(I, "_resident_exists", lambda: True)
    monkeypatch.setattr(I._owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(I.pwd, "getpwnam",
                        lambda n: type("P", (), {"pw_dir": str(tmp_path / "rh")})())
    assert I.run_tests(ctx, HERE.parent, ["example-notes"])["example-notes"][0] == 0
    argv, kw = calls[-1]
    assert argv[:6] == ["sudo", "-n", "-u", "ea-bot", "env", "-i"] and kw["cwd"] == "/"
    assert str(dest / "tests") in argv and "no:cacheprovider" in argv
    # not an owner process (a machine with no resident split): the caller runs it
    monkeypatch.setattr(I._owner_trust, "is_owner_process", lambda: False)
    I.run_tests(ctx, HERE.parent, ["example-notes"])
    argv, kw = calls[-1]
    assert argv[0] == sys.executable and kw["cwd"] == str(dest)
