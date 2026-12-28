"""The Models page's one pick and the install's one model question.

model_routing.simple_view gives the web chat's Models page one choice,
which hosted model does the work (the switch), with a line when custom
settings are on and a line when only one hosted model is set up
(hosted_ready). A pick saves the switch alone, so a task on the owner's
own model or set apart stays where it is. The /setup skill asks Claude
or Codex only when Codex is on the machine, and keeps the owner's own
model to an advanced section it skips unless the user asks; the setup
page and the terminal questions ask nothing about models. Nothing here
reaches the network or the real private directory.
"""
import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(REPO / "scripts" / "install"))
import ea_config  # noqa: E402
import model_routing as mr  # noqa: E402
import owner_trust  # noqa: E402
import remote_llm as rl  # noqa: E402
from plain_words import JARGON  # noqa: E402

ALL_SET_UP = {"claude": True, "codex": True, "antigravity": True}
PLAIN_TIERS = ea_config.tiers_from_block({})
SKILL = (REPO / ".claude" / "skills" / "setup" / "SKILL.md").read_text()


def remote(**over) -> dict:
    """A remote config with a made-up endpoint, every switch off and an
    empty keep list, unless `over` says."""
    cfg = rl._off()
    cfg.update(endpoint="https://llm.example.test/v1", model="local-27b",
               keep_from_frontier={"domains": [], "addresses": [], "admissions": False})
    cfg.update(over)
    return cfg


@pytest.fixture(autouse=True)
def floor(monkeypatch):
    """The chat floor as the template sets it, read from no file."""
    monkeypatch.setattr(ea_config, "local_chat_ready", lambda *a, **k: False)


@pytest.fixture
def owner(tmp_path, monkeypatch):
    """An owner process with a scratch private dir and EA tree, and a local
    model whose key is there and whose breaker is shut."""
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(ea_config, "CONFIG_FILE", ea / "config" / "ea-config.json")
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(rl, "api_key", lambda: "k")
    return priv


def view(routing: dict, cfg: dict | None = None, tiers: dict | None = None, ready: dict = ALL_SET_UP) -> dict:
    return mr.payload(cfg=cfg if cfg is not None else rl._off(), routing=routing,
                      tiers=tiers or PLAIN_TIERS, ready=ready)["simple"]


# ── the simple view ───────────────────────────────────────────────────

def test_a_plain_install_gets_one_pick_and_no_custom_line():
    """The template offers the three hosted providers in one picker."""
    plain = ea_config.DEFAULTS["routing"]
    s = view(plain)
    assert s == {"model": "claude", "choices": [{"model": "claude", "name": "Claude", "ready": True},
                                                {"model": "codex", "name": "Codex", "ready": True},
                                                {"model": "antigravity", "name": "Antigravity", "ready": True}],
                 "line": "", "custom": False, "custom_line": ""}
    assert view({**plain, "hosted_default": "codex"})["model"] == "codex"
    assert not view({**plain, "hosted_default": "codex"})["custom"]
    # the All Claude and All Codex presets are plain too: every task follows the one pick
    for name in ("claude", "codex"):
        p = mr.BUILTIN_PRESETS[name]
        s = view({"tasks": p["tasks"], "hosted_default": p["hosted_default"]})
        assert (s["model"], s["custom"]) == (name, False)


def test_custom_settings_are_named_in_one_line(owner):
    """A task on the owner's own model now, a task set apart, and (with no
    switch set) a task the tiers block puts on the other model each make
    the view custom, and the one line names which."""
    tail = " A pick here changes only the tasks that follow it."
    own = view(ea_config.DEFAULTS["routing"], cfg=remote(mail="enforce"))
    assert own["custom"] and own["custom_line"] == ("Custom settings are on. Some tasks run on your own model."
                                                    + tail)
    # an install shaped like a privacy setup: every task on auto, the local switches on, Codex picked
    shaped = {"tasks": {**ea_config.DEFAULTS["routing"]["tasks"]}, "hosted_default": "codex"}
    on = remote(mail="enforce", drafting="remote", digests="remote", briefings="remote", audits="remote")
    assert view(shaped, cfg=on)["custom_line"].startswith("Custom settings are on. Some tasks run on your own model.")
    apart = view({"tasks": {}, "hosted_default": "codex", "hosted": {"review": "claude"}})
    assert apart["custom_line"] == "Custom settings are on. Some tasks have their own pick." + tail
    # an override on the switch's own model still stays when the switch moves
    assert view({"tasks": {}, "hosted_default": "codex", "hosted": {"review": "codex"}})["custom"]
    lanes = ea_config.tiers_from_block({"lanes": {"main": "codex"}})
    split = view({"tasks": {}}, tiers=lanes)
    assert split["model"] == "claude"
    assert split["custom_line"] == "Custom settings are on. Some tasks run on Codex." + tail
    # once the switch is set it outranks that lane default, and nothing is custom
    assert not view({"tasks": {}, "hosted_default": "claude"}, tiers=lanes)["custom"]
    every = view({"tasks": {}, "hosted": {"review": "claude"}}, cfg=remote(mail="enforce"), tiers=lanes)
    assert every["custom_line"] == ("Custom settings are on. Some tasks run on your own model, have their own "
                                    "pick or run on Codex." + tail)
    for s in (own, apart, split, every):
        assert not JARGON.search(s["custom_line"]) and chr(0x2014) not in s["custom_line"]


def test_with_one_model_set_up_the_view_names_it():
    """Exactly one hosted model set up: a line names it in place of the
    choice, and says so when the switch names the one that is not."""
    plain = ea_config.DEFAULTS["routing"]
    only = {"claude": True, "codex": False, "antigravity": False}
    s = view(plain, ready=only)
    assert s["line"] == "Claude does the work. Codex and Antigravity are not set up on this computer."
    assert [c["ready"] for c in s["choices"]] == [True, False, False]
    s = view({**plain, "hosted_default": "codex"}, ready=only)
    assert s["line"] == "Codex is picked, but it is not set up on this computer. Claude does the work until it is."
    only_codex = {**only, "claude": False, "codex": True}
    s = view({**plain, "hosted_default": "codex"}, ready=only_codex)
    assert s["line"] == "Codex does the work. Claude and Antigravity are not set up on this computer."
    assert view(plain)["line"] == "" and view(plain, ready=dict.fromkeys(ALL_SET_UP, False))["line"] == ""
    for r in (only, only_codex):
        for line in (view(plain, ready=r)["line"], view({**plain, "hosted_default": "codex"}, ready=r)["line"]):
            assert not JARGON.search(line) and chr(0x2014) not in line


def test_hosted_ready_reads_the_resident_home(tmp_path, monkeypatch):
    """A model is set up when its program is on the resident's PATH and,
    for Codex, its login file is in the resident's home. A folder the owner
    cannot open counts as set up; with no resident every model does."""
    monkeypatch.setattr(mr, "RESIDENT_PATH", (".local/bin",))
    home = tmp_path / "resident"
    (home / ".local" / "bin").mkdir(parents=True)
    assert mr.hosted_ready(home) == {"claude": False, "codex": False, "antigravity": False}
    (home / ".local" / "bin" / "claude").write_text("#!/bin/sh\n")
    assert mr.hosted_ready(home) == {"claude": True, "codex": False, "antigravity": False}
    (home / ".local" / "bin" / "codex").write_text("#!/bin/sh\n")
    assert mr.hosted_ready(home) == {"claude": True, "codex": False, "antigravity": False}
    (home / ".codex").mkdir()
    (home / ".codex" / "auth.json").write_text("{}")
    assert mr.hosted_ready(home) == {**ALL_SET_UP, "antigravity": False}
    (home / ".local" / "bin" / "agy").write_text("#!/bin/sh\n")
    # Antigravity also needs a network probe that passed (sandbox_proof.py)
    import sandbox_proof
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    assert mr.hosted_ready(home) == {**ALL_SET_UP, "antigravity": False}
    assert sandbox_proof.write(False, "a command in the agy sandbox reached the internet (TCP)")
    assert mr.hosted_ready(home) == {**ALL_SET_UP, "antigravity": False}
    assert sandbox_proof.write(True, "the agy sandbox has no network")
    assert mr.hosted_ready(home) == ALL_SET_UP
    monkeypatch.setenv("EA_BOT_HOME", str(home))
    assert mr._resident_home() == home and mr.hosted_ready() == ALL_SET_UP
    monkeypatch.setattr(mr, "_there", lambda p: None)                  # the owner may not look
    (home / ".codex" / "auth.json").unlink()
    assert mr.hosted_ready(home) == ALL_SET_UP
    monkeypatch.setattr(mr, "_resident_home", lambda: None)
    assert mr.hosted_ready() == ALL_SET_UP


def test_on_a_mac_only_the_residents_own_codex_counts_as_set_up(tmp_path, monkeypatch):
    home, shared = tmp_path / "resident", tmp_path / "shared"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "auth.json").write_text("{}")
    shared.mkdir()
    (shared / "codex").write_text("#!/bin/sh\n")
    monkeypatch.setattr(mr, "RESIDENT_PATH", (".local/bin", str(shared)))
    monkeypatch.setattr(mr.sys, "platform", "linux")
    assert mr.hosted_ready(home)["codex"] is True
    monkeypatch.setattr(mr.sys, "platform", "darwin")
    assert mr.hosted_ready(home)["codex"] is False


def test_the_page_data_carries_the_simple_view():
    data = mr.payload(cfg=rl._off(), routing=ea_config.DEFAULTS["routing"], tiers=PLAIN_TIERS, ready=ALL_SET_UP)
    assert data["simple"]["model"] == data["hosted_default"] == "claude"
    assert set(data) >= {"simple", "rows", "presets", "local", "hosted_default"}


# ── a pick saves the switch alone ─────────────────────────────────────

def test_a_pick_saves_the_switch_alone_and_keeps_every_custom_setting(owner):
    """The pick at the top posts {"hosted_default": m}: routing.json gets
    the new switch, and every task value (the owner's own model on mail
    and drafting) and every override stay as they were. The change log
    names the switch alone."""
    priv = owner
    mr.save({"mail": "local", "drafting": "local", "chat": "auto"}, hosted={"review": "claude"},
            hosted_default="codex", cfg=remote())
    before = json.loads((priv / owner_trust.ROUTING_FILE).read_text())
    page = mr.WebSettings()
    out = page.save({"hosted_default": "claude"})
    after = json.loads((priv / owner_trust.ROUTING_FILE).read_text())
    assert after["hosted_default"] == "claude"
    assert after["tasks"] == before["tasks"] and after["tasks"]["mail"] == "local"
    assert after["hosted"] == before["hosted"] == {"review": "claude"}
    log = [json.loads(ln) for ln in (priv / rl.STORE_DIRNAME / mr.CHANGES).read_text().splitlines()]
    assert log[-1]["changed"] == {"hosted_default": ["codex", "claude"]} and log[-1]["via"] == "web"
    assert out["saved"] and out["simple"]["model"] == "claude" and out["simple"]["custom"]
    page.save({"hosted_default": "codex"})
    again = json.loads((priv / owner_trust.ROUTING_FILE).read_text())
    assert again["tasks"] == before["tasks"] and again["hosted"] == before["hosted"]
    with pytest.raises(mr.RoutingRefused, match="The hosted model is Claude or Codex."):
        page.save({"hosted_default": "your own model"})


# ── the install's model question ──────────────────────────────────────

def _section(title: str) -> str:
    """The skill's section under `title`, as written."""
    start = SKILL.index(f"\n## {title}")
    return SKILL[start:SKILL.index("\n## ", start + 1)]


def test_setup_asks_claude_or_codex_only_when_install_sh_did_not():
    """Section 5b reads what install.sh recorded and asks nothing then. With
    no record it offers exactly Claude and Codex, only when `codex` is on
    the PATH, asks nothing else about models, and records the answer."""
    s = _section("5b. Claude or Codex")
    offered = re.findall(r"^- `([A-Z][a-z]+)`: (.+)$", s, re.M)
    assert [name for name, _ in offered] == ["Claude", "Codex"]
    recorded = dict(re.findall(r"^- `?([a-zN][a-z ]+)`?: (.+)$", s, re.M))
    assert list(recorded) == ["claude", "codex", "claude codex", "Nothing"]
    assert all(line.startswith("ask nothing.") for name, line in recorded.items() if name != "Nothing")
    words = " ".join(s.split())
    assert "command -v codex" in words and "ask nothing and say that Claude does the work" in words
    assert "Ask nothing else about models" in words and "bash deploy/models.sh add codex" in words
    assert "signs in to it twice" in words and "Say so before the first" in words
    assert "deploy/enable-codex.sh" in words and "codex login --device-auth" in words
    # No model is set up before the root step, so the routing table refuses a
    # pick here. The answer goes in both records, which a second run reads.
    assert "set-hosted" not in words and "for Claude write `claude` to the `models` file" in words
    for _name, line in offered:
        assert not JARGON.search(line) and len(line.split()) <= 25 and chr(0x2014) not in line
    assert SKILL.index("## 5. Service account") < SKILL.index("## 5b. Claude or Codex") < SKILL.index("## 6. Chat")
    # a second run skips the question once it is answered or moot
    done = next(p for p in _section("0. Resume").split("\n- ") if "section 5b is done" in p)
    assert "`~/.local/share/ea-system/models` has a word in it" in done and "command -v codex" in done
    # The mode section says what the reviewer mode lacks with Codex alone.
    assert "they cannot ask it anything there" in " ".join(_section("1. Mode").split())
    assert (REPO / "deploy" / "enable-codex.sh").is_file() and (REPO / "deploy" / "models.sh").is_file()


def test_setup_skips_the_owners_own_model_unless_asked():
    """The own model is an advanced section the skill skips: it is never
    offered, and no other section asks about it."""
    s = _section("7b. Advanced: a model of their own (skipped by default)")
    words = " ".join(s.split())
    assert "Skip this section: do not offer it" in words
    assert "only when the user brings it up themselves" in words
    rest = SKILL.replace(s, "")
    for ask in ("do they run their own model", "OpenAI-compatible endpoint, that should",
                "remote_llm.py init"):
        assert ask not in rest, ask


def test_the_setup_page_and_the_terminal_ask_no_model_question():
    """The questions the setup page and the terminal ask (setup_questions)
    name no model: the one model question is the skill's, after the
    service account. The mail sorting question names the plan it uses and
    asks no choice."""
    import setup_questions as Q
    words = re.compile(r"\b(codex|claude or codex|own model|local model|remote model|llm|endpoint|hosted)\b", re.I)
    for q in Q._all_questions():
        text = " ".join(str(q.get(k) or "") for k in ("key", "label", "help", "why"))
        if q["key"] == "mail-sorting":
            text = text.replace("It uses your Claude or Codex plan, or your own model if you have one.", "")
        assert not words.search(text), q.get("key")


def test_the_reference_docs_name_the_choice_and_keep_the_own_model_advanced():
    setup = (REPO / "docs" / "SETUP.md").read_text()
    assert "\n## Claude or Codex\n" in setup and "\n## Advanced: your own model\n" in setup
    adv = setup[setup.index("\n## Advanced: your own model\n"):]
    assert adv.index("### Remote writer") < adv.index("\n## ", 1)
    assert "Setup skips this section unless you ask for it" in adv
    install = (REPO / "docs" / "INSTALL.md").read_text()
    assert "| A model you host | advanced, optional |" in install
    assert "Setup does not ask again which AI you use" in install and "./install.sh --models codex" in install
