"""hosted_text: one tool-less hosted call on Claude or on Codex. The
routing table picks the model; a Codex call runs with every tool off,
read-only, as the resident (as the owner for the tagger); a Codex call
with no answer hands the call to Claude once. Each caller (the still-open
check, the reconcile, the backstop, the thread states, the tagger) goes
through it. Nothing here starts a model."""
import hashlib
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
import codex_cli  # noqa: E402
import hosted_text as ht  # noqa: E402


def _answer(text="[]", **over):
    return {"output": text, "tool_calls": [], "harness_error": "", "usage": {"input_tokens": 9}, **over}


def _off(cmd):
    return [cmd[i + 1] for i, a in enumerate(cmd) if a == "--disable"]


def test_the_build_turns_features_off_and_takes_a_named_binary():
    cmd = codex_cli.build(cwd="/w", disable=("shell_tool", "apps"), codex_bin="/opt/codex/bin/codex")
    assert cmd[0] == "/opt/codex/bin/codex" and cmd[-1] == "-"
    assert _off(cmd) == ["apps", "plugins", "hooks", "memories", "shell_tool"], "each once"
    assert _off(codex_cli.build(cwd="/w")) == ["apps", "plugins", "hooks", "memories"], "a run with tools"


def test_a_tool_less_command_has_no_shell_browser_computer_image_or_web_search():
    cmd = codex_cli.build(cwd="/w", disable=ht.CODEX_OFF)
    assert {"shell_tool", "unified_exec", "view_image", "browser_use", "browser_use_external", "in_app_browser",
            "computer_use", "image_generation", "apps", "plugins", "hooks", "memories"} == set(_off(cmd))
    assert 'web_search="disabled"' in cmd


def test_a_resident_call_runs_read_only_with_every_tool_off_in_its_own_folder():
    seen = {}

    def run(prompt, **kw):
        seen.update(kw, prompt=prompt)
        return _answer('[{"ref": "R1"}]')
    made = []
    r = ht.codex("judge these", runner=run, scratch_runner=made.append, timeout=90)
    assert r == {"text": '[{"ref": "R1"}]', "cost_usd": None, "rc": 0, "stderr": "",
                 "usage": {"input_tokens": 9}}
    assert seen["sandbox"] == "read-only" and seen["ephemeral"] is True and seen["timeout"] == 90
    assert seen["disable"] == ht.CODEX_OFF and "shell_tool" in ht.CODEX_OFF
    assert seen["cwd"] == ht.text_cwd() and str(seen["cwd"]).endswith(".ea/state/codex-text")
    assert seen["prefix"][:4] == ["sudo", "-n", "-u", ht._resident().RESIDENT]
    assert seen["prompt"].startswith(ht.CODEX_PREAMBLE) and seen["prompt"].endswith("judge these")
    assert "install" in made[0] and str(ht.text_cwd()) in made[0]


def test_a_tool_call_an_error_or_no_answer_is_no_answer():
    for res in (_answer(tool_calls=[{"tool": "Bash"}]), _answer("", harness_error="codex timed out"),
                _answer("")):
        r = ht.codex("p", runner=lambda prompt, **kw: res, scratch_runner=lambda c: None)
        assert r["rc"] == 1 and r["text"] == "" and r["stderr"], res


def test_the_owner_call_runs_as_the_owner_with_its_own_binary_and_no_prefix(monkeypatch):
    seen = {}
    monkeypatch.setattr(ht.sys, "platform", "linux")    # a Mac asks for the record of the check (below)
    monkeypatch.setattr(ht, "owner_binary", lambda: "/home/o/.nvm/versions/node/v24/bin/codex")
    r = ht.codex("mail text", as_owner=True, runner=lambda prompt, **kw: seen.update(kw) or _answer("{}"))
    assert r["rc"] == 0 and "prefix" not in seen and "last_message_dir" not in seen
    assert seen["codex_bin"].endswith("/bin/codex") and seen["disable"] == ht.CODEX_OFF
    assert seen["env"]["PATH"].startswith("/home/o/.nvm/versions/node/v24/bin")
    monkeypatch.setattr(ht, "owner_binary", lambda: "")
    assert ht.codex("p", as_owner=True, runner=lambda *a, **k: pytest.fail("ran"))["rc"] == 127


def _line(path) -> str:
    return f"{hashlib.sha256(Path(path).read_bytes()).hexdigest()}  {path}\n"


def test_on_a_mac_the_owner_call_starts_only_the_codex_that_passed_the_check(tmp_path, monkeypatch):
    private = tmp_path / "private"
    private.mkdir()
    monkeypatch.setenv("EA_BOT_HOME", str(tmp_path))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    own, native, other = tmp_path / "own" / "codex.js", tmp_path / "own" / "native", tmp_path / "other"
    own.parent.mkdir()
    for p in (own, native, other):
        p.write_text(f"{p.name}\n")
    link = tmp_path / "link"
    link.symlink_to(own)
    monkeypatch.setattr(ht, "owner_binary", lambda: str(link))
    ran = []

    def run(prompt, **kw):
        ran.append(kw["codex_bin"])
        return _answer("{}")

    def starts() -> bool:
        before = len(ran)
        r = ht.codex("mail text", as_owner=True, runner=run)
        if len(ran) == before:
            assert r["rc"] == 127 and r["text"] == "" and "no checked Codex" in r["stderr"]
        else:
            assert r["rc"] == 0
        return len(ran) > before
    monkeypatch.setattr(ht.sys, "platform", "darwin")
    copy = tmp_path / ".local" / "bin" / "codex"
    copy.parent.mkdir(parents=True)
    copy.touch()
    assert not starts(), "no record"
    record = private / ht.CODEX_CHECKED
    good = _line(own) + _line(native)
    for bad in ("", "\n", f"{own}\n", _line(own).replace(str(own), "codex.js"), _line(other),
                _line(native) + _line(own), good + "\n", _line(own) + f"{'0' * 64}  {native}\n"):
        record.write_text(bad)
        assert not starts(), bad
    # The command may be behind a link; npm's launcher has a second line.
    for same in (_line(own), good, _line(link)):
        record.write_text(same)
        assert starts(), same
    # An update at the same path, of either file, and a program that is gone.
    record.write_text(good)
    for changed in (own, native):
        was = changed.read_text()
        changed.write_text("another version\n")
        assert not starts(), changed.name
        changed.write_text(was)
        assert starts()
    native.unlink()
    assert not starts()
    record.write_text(_line(own))
    copy.unlink()
    assert not starts(), "the assistant has no Codex"
    record.unlink()
    monkeypatch.setattr(ht.sys, "platform", "linux")
    assert starts() and set(ran) == {str(link)}


def test_run_takes_the_table_s_model_and_hands_a_codex_miss_to_claude_once(monkeypatch):
    calls = []

    def claude(p, m, **kw):
        calls.append(("claude", m, kw))
        return {"text": "claude says", "cost_usd": 0.01, "rc": 0, "stderr": ""}
    monkeypatch.setattr(ht, "model_for", lambda task: "claude")
    r = ht.run("review", "p", "opus", claude=claude, codex_call=lambda *a, **k: pytest.fail("codex"))
    assert r["model_used"] == "claude" and r["fell_back"] == "" and calls == [("claude", "opus", {})]
    monkeypatch.setattr(ht, "model_for", lambda task: "codex")
    r = ht.run("review", "p", "opus", claude=claude,
               codex_call=lambda p, **kw: {"text": "codex says", "rc": 0, "stderr": "", "cost_usd": None})
    assert (r["text"], r["model_used"]) == ("codex says", "codex") and len(calls) == 1
    r = ht.run("thread_state", "p", "opus", timeout=30, claude=claude,
               codex_call=lambda p, **kw: {"text": "", "rc": 1, "stderr": "codex timed out"})
    assert (r["text"], r["model_used"], r["fell_back"]) == ("claude says", "claude", "codex timed out")
    assert calls[-1] == ("claude", "opus", {"timeout": 30})


def test_an_unread_table_runs_on_claude(monkeypatch):
    import model_routing

    def broken(task):
        raise OSError("no table")
    monkeypatch.setattr(model_routing, "hosted_model", broken)
    assert ht.model_for("review") == "claude"


# ── the callers ───────────────────────────────────────────────────────

def test_the_still_open_check_names_codex_and_keeps_kept_mail_out(monkeypatch):
    import open_claims_audit as oca
    import remote_briefing as rb
    import remote_llm
    off = dict(remote_llm._off())
    monkeypatch.setattr(ht, "model_for", lambda task: "codex")
    assert rb.audit_judge(off) == "codex"
    seen = {}
    rec = {"asked": 1, "parked": [], "prompt": "P", "claims": [{"id": "row-1", "description": "d"}]}
    monkeypatch.setattr(rb, "audit_judge", lambda: "codex")
    monkeypatch.setattr(oca, "prepare", lambda **kw: seen.update(kw) or rec)
    monkeypatch.setattr(oca, "apply", lambda audit, verdicts: {"closed": [], "unsure": []})
    out = rb.audit_post("morning-briefing", "post", {}, dry_run=False, judge=lambda p: '{"verdicts": []}',
                        chat=lambda *a, **k: pytest.fail("the remote model was asked"))
    assert out["judge"] == "codex" and seen["claude_safe"] is True

    def down(p):
        raise RuntimeError("codex rc=1")
    out = rb.audit_post("morning-briefing", "post", {}, dry_run=False, judge=down,
                        chat=lambda *a, **k: {"content": '{"verdicts": []}'})
    assert out["judge"] == "remote (Codex failed)"


def test_the_reconcile_and_the_backstop_ask_for_review(monkeypatch):
    import ledger_reconcile as lr
    import sched_agent as sa
    asked = []
    monkeypatch.setattr(ht, "run", lambda task, prompt, model, **kw: asked.append((task, model)) or
                        {"text": '{"verdict": "ok"}', "rc": 0, "cost_usd": None, "model_used": "codex"})
    assert lr._hosted_judge("p") == ('{"verdict": "ok"}', None)
    obj, meta = sa._hosted_json("p", {}, "sonnet")
    assert obj == {"verdict": "ok"} and meta["model_used"] == "codex"
    assert [t for t, _m in asked] == ["review", "review"]
    out = sa.backstop_review({"history": "", "task_block": "", "user_msg": "x"}, {"writes": [], "reply": ""}, [],
                             judge=lambda p, s, m: ({"verdict": "ok"}, {"model_used": "codex"}))
    assert out["model"] == "codex" and out["verdict"] == "ok"
    out = sa.backstop_review({"history": "", "task_block": "", "user_msg": "x"}, {"writes": [], "reply": ""}, [],
                             judge=lambda p, s, m: ({"verdict": "ok"}, {"model_used": "claude"}))
    assert out["model"] == sa.backstop_model()


def test_the_tagger_asks_codex_as_the_owner_and_falls_back_to_claude(monkeypatch):
    import mail_tagger as mt
    monkeypatch.setattr(mt, "_remote_mode", lambda: False)
    monkeypatch.setattr(ht, "model_for", lambda task: "codex" if task == "tagging" else "claude")
    seen = {}
    monkeypatch.setattr(ht, "codex", lambda prompt, **kw: seen.update(kw) or
                        {"text": '{"tags": {"0": ["FYI"]}}', "rc": 0, "stderr": "", "usage": {}})
    verdicts, usage = mt.ask_model("mail text")
    assert verdicts == {"0": ["FYI"]} and usage["model"] == "codex" and seen["as_owner"] is True
    monkeypatch.setattr(ht, "codex", lambda prompt, **kw: {"text": "", "rc": 1, "stderr": "codex timed out"})

    class R:
        returncode, stderr = 0, ""
        stdout = '{"result": "{\\"tags\\": {\\"1\\": [\\"Action\\"]}}", "total_cost_usd": 0.001}'
    ran = []
    monkeypatch.setattr(mt.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or R())
    verdicts, usage = mt.ask_model("mail text", "haiku")
    assert verdicts == {"1": ["Action"]} and usage["model"] == "haiku" and "-p" in ran[0]


def test_the_owners_codex_is_found_where_its_own_installer_links_it(tmp_path, monkeypatch):
    import codex_cli
    monkeypatch.setattr(codex_cli, "binary", lambda: "")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert ht.owner_binary() == ""
    direct = tmp_path / ".local" / "bin" / "codex"
    direct.parent.mkdir(parents=True)
    direct.touch(mode=0o755)
    assert ht.owner_binary() == str(direct)
    nvm = tmp_path / ".nvm" / "versions" / "node" / "v24" / "bin" / "codex"
    nvm.parent.mkdir(parents=True)
    nvm.touch(mode=0o755)
    monkeypatch.setattr(ht.sys, "platform", "darwin")
    assert ht.owner_binary() == str(direct)
    monkeypatch.setattr(ht.sys, "platform", "linux")
    assert ht.owner_binary() == str(nvm)
