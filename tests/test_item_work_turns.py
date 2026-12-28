"""item_work's tool-using turns: the capture, the spool and its drain, the
two harness adapters (Claude Code's stream-json, Codex's --json), the cap
on long tool results, the prompt and steering stored once by hash, the
scrubber and the withheld secrets-file reads, the untrusted reads (the
resident's session file, the spool), a restart between a turn and its
recording, the switch, the local and hosted marks, a failing recorder,
and the hooks in the bot's runner, the cron pipe and the Codex turn.
Every transcript here is made up; nothing reaches a model, the network or
the real store."""
import gzip
import io
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import item_work as iw  # noqa: E402
import owner_trust  # noqa: E402

ZONE = ZoneInfo("America/Denver")
T0 = datetime(2026, 3, 10, 16, 0, tzinfo=timezone.utc)
ENDED = T0.timestamp()
SID = "0a1b2c3d-1111-4222-8333-444455556666"
# Made-up secrets; none may reach the store.
FAKE_SECRET = "zq-made-up-client-secret-7781"
FAKE_BEARER = "eyJmYWtlIjoidG9rZW4ifQ.fake.signature-value-123"
FAKE_CONFIRM = "cf-7788-made-up-confirm"


class Clock:
    """The store's clock: each capture takes the next millisecond, so the
    spools drain in the order they were made."""

    def __init__(self):
        self.at = T0

    def __call__(self):
        from datetime import timedelta
        self.at = self.at + timedelta(milliseconds=1)
        return self.at


@pytest.fixture
def store(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    (tmp_path / "ea").mkdir()
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setenv("EA_DIR", str(tmp_path / "ea"))
    monkeypatch.delenv(iw.PURPOSE_ENV, raising=False)
    monkeypatch.delenv("EA_RUN_ID", raising=False)
    monkeypatch.setattr(iw, "_now", Clock())
    monkeypatch.setattr(iw, "_zone", lambda: ZONE)
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(iw, "enabled", lambda: True)
    monkeypatch.setattr(iw, "_ENV_SECRETS", None)
    monkeypatch.setitem(iw._TURN_Q, "queue", None)
    monkeypatch.setitem(iw._TURN_Q, "thread", None)
    for k in iw.COUNTS:
        iw.COUNTS[k] = 0
    return priv / iw.DIRNAME


def _ev(**kw):
    return json.dumps(kw)


def claude_turn(*, tag="1", result_text='{"status": "ok", "draft_id": "DRAFT-1234567890"}', extra=()):
    """One made-up Claude Code stream: init, a thinking block and a draft
    call, its result, a subagent's call, the answer, the result line."""
    return [
        _ev(type="system", subtype="init", session_id=SID, model="claude-test", claude_code_version="9.9.9",
            tools=["Bash", "Read", "Agent"], cwd="/home/resident/ea-system", uuid=f"init-{tag}"),
        _ev(type="assistant", uuid=f"a1-{tag}", timestamp="2026-03-10T16:00:01Z", parent_tool_use_id=None,
            message={"id": f"m1-{tag}", "model": "claude-test", "usage": {"input_tokens": 5},
                     "content": [{"type": "thinking", "thinking": "Find the thread first.", "signature": "U0lH" * 40},
                                 {"type": "tool_use", "id": f"t1-{tag}", "name": "Bash", "input": {
                                     "command": "python3 /home/resident/ea-system/preprocessor/mail_actions.py "
                                                "create-reply --provider outlook --message-id msg-1 "
                                                "--conversation-id CONV-A1 --body-file /tmp/b.txt --ledger-id row-7"}}]}),
        _ev(type="user", uuid=f"u1-{tag}", timestamp="2026-03-10T16:00:02Z", parent_tool_use_id=None,
            message={"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t1-{tag}",
                                                  "content": result_text}]},
            tool_use_result={"stdout": result_text, "interrupted": False}),
        _ev(type="assistant", uuid=f"a2-{tag}", parent_tool_use_id=f"t9-{tag}",
            message={"content": [{"type": "tool_use", "id": f"t2-{tag}", "name": "Write",
                                  "input": {"file_path": "/home/resident/.ea/state/pending-event.json",
                                            "content": '{"subject": "Review"}'}}]}),
        _ev(type="user", uuid=f"u2-{tag}", parent_tool_use_id=f"t9-{tag}",
            message={"content": [{"type": "tool_result", "tool_use_id": f"t2-{tag}", "content": "written"}]}),
        *extra,
        _ev(type="rate_limit_event", rate_limit_info={"status": "allowed"}),
        _ev(type="assistant", uuid=f"a3-{tag}", message={"content": [{"type": "text", "text": "Draft created."}]}),
        _ev(type="result", subtype="success", result="Draft created.", is_error=False, num_turns=3,
            duration_ms=4200, duration_api_ms=3900, total_cost_usd=0.042, session_id=SID, uuid=f"r-{tag}",
            usage={"input_tokens": 120, "output_tokens": 40, "cache_read_input_tokens": 900,
                   "cache_creation_input_tokens": 30}),
    ]


def capture(lines, prompt="Hello there.", **meta):
    c = iw.Capture("claude-stream-json", prompt=prompt,
                   meta={"lane": "chat", "model": "opus", "session_id": SID, "persisted": True,
                         "started": ENDED - 5, "ended": ENDED, **meta})
    for line in lines:
        c.add(line)
    return c


def recs(base, kind="turn"):
    if not base.exists():
        return []
    return [dict(r, _month=m) for m, _o, r in iw.records(base) if r.get("kind") == kind]


def all_stored_text(base) -> str:
    """Every byte in the store as text: records, and every blob unzipped."""
    out = []
    for p in sorted(base.rglob("*")):
        if not p.is_file():
            continue
        raw = p.read_bytes()
        if p.parent.name == "blobs":
            raw = gzip.decompress(raw)
        out.append(raw.decode("utf-8", "replace"))
    return "\n".join(out)


def drain(**kw):
    kw.setdefault("reader", lambda p: None)
    return iw.drain_turns(**kw)


# ── capture, spool, drain ────────────────────────────────────────────

def test_a_claude_turn_is_spooled_then_recorded_with_its_transcript_and_what_it_did(store):
    sid = iw.turn_capture(capture(claude_turn()), harness="claude-code")
    spools = list((store / iw.PENDING).glob("*.spool"))
    assert sid and [p.name for p in spools] == [f"{sid}.spool"]
    assert oct(spools[0].stat().st_mode & 0o777) == "0o600"
    assert drain() == {"recorded": 1, "skipped": 0, "failed": 0, "deleted": 0, "left": 0, "busy": False}
    assert not list((store / iw.PENDING).glob("*.spool"))
    (r,) = recs(store)
    assert r["id"] == sid and r["harness"] == "claude-code" and r["format"] == "claude-stream-json"
    assert r["harness_version"] == "9.9.9" and r["model"] == "opus" and r["model_reported"] == "claude-test"
    assert r["where"] == "hosted" and r["export"] == "as-sent" and r["purpose"] == "work"
    assert r["session"] == {"id": SID, "resumed": False, "persisted": True, "place": 0}
    assert r["tokens"] == {"in": 120, "out": 40, "cache_read": 900, "cache_write": 30}
    assert r["cost_usd"] == 0.042 and r["num_turns"] == 3 and r["latency_ms"] == 5000
    assert r["effects"]["drafts"] == [{"script": "mail_actions", "verb": "create-reply", "ok": True,
                                       "id": "DRAFT-1234567890"}]
    assert r["effects"]["cards"] == ["pending-event.json"]
    assert r["items"] == [{"key": "conv:CONV-A1", "rows": ["row-7"], "conv": "CONV-A1", "via": "tool"}]
    parts = iw.turn_parts(r, store)
    assert parts["prompt"] == "Hello there."
    tr = parts["transcript"]
    assert [e["type"] for e in tr] == ["system", "assistant", "user", "assistant", "user", "assistant", "result"]
    thinking = tr[1]["content"][0]
    assert thinking["thinking"] == "Find the thread first." and "signature" not in thinking
    assert tr[3]["parent"] == "t9-1"                       # the subagent's call keeps its parent
    assert tr[2]["content"][0]["content"] == '{"status": "ok", "draft_id": "DRAFT-1234567890"}'
    assert parts["steering"]["harness"][0]["tools"] == ["Bash", "Read", "Agent"]


def test_each_run_is_its_own_turn_and_the_session_counts_its_place(store):
    for tag in ("1", "2"):
        iw.turn_capture(capture(claude_turn(tag=tag), resumed=tag == "2"), harness="claude-code")
    drain()
    first, second = recs(store)
    assert first["session"]["place"] == 0 and second["session"]["place"] == 1
    assert second["session"]["resumed"] is True
    t1 = iw.turn_parts(first, store)["transcript"]
    t2 = iw.turn_parts(second, store)["transcript"]
    assert {e.get("uuid") for e in t1 if e.get("uuid")}.isdisjoint({e.get("uuid") for e in t2 if e.get("uuid")})


def test_a_codex_turn_keeps_its_commands_outputs_and_answer(store):
    lines = [
        _ev(type="thread.started", thread_id="thread-x1"),
        _ev(type="turn.started"),
        _ev(type="item.started", item={"id": "i1", "type": "command_execution", "command": "ls"}),
        _ev(type="item.completed", item={"id": "i0", "type": "reasoning", "text": "Look at the ledger."}),
        _ev(type="item.completed", item={
            "id": "i1", "type": "command_execution", "exit_code": 0, "status": "completed",
            "command": "python3 /srv/ea/preprocessor/ledger.py update --id row-3 --last-action done",
            "aggregated_output": '{"ok": true}'}),
        _ev(type="item.completed", item={"id": "i2", "type": "file_change", "status": "completed",
                                         "changes": [{"path": "/srv/ea/state/pending-schedule-send.json",
                                                      "kind": "add"}]}),
        _ev(type="item.completed", item={"id": "i3", "type": "agent_message", "text": "Updated the row."}),
        _ev(type="turn.completed", usage={"input_tokens": 300, "cached_input_tokens": 100, "output_tokens": 20}),
    ]
    c = iw.Capture.of_text("codex-json", "\n".join(lines) + "\nnot json\n", prompt="Do it.",
                           meta={"lane": "chat:main", "started": ENDED - 2, "ended": ENDED})
    iw.turn_capture(c, harness="codex")
    drain()
    (r,) = recs(store)
    assert r["harness"] == "codex" and r["session"]["id"] == "thread-x1" and r["where"] == "hosted"
    assert r["tokens"]["in"] == 300 and r["tokens"]["cache_read"] == 100 and r["tokens"]["out"] == 20
    assert r["counts"]["bad_lines"] == 1
    assert r["effects"]["ledger"] == [{"verb": "update", "ok": True}]
    assert r["effects"]["cards"] == ["pending-schedule-send.json"]
    assert "row:row-3" in {d["key"] for d in r["items"]}
    tr = iw.turn_parts(r, store)["transcript"]
    cmd = next(e["item"] for e in tr if e.get("type") == "item" and e["item"]["type"] == "command_execution")
    assert cmd["aggregated_output"] == '{"ok": true}'
    assert any(e.get("item", {}).get("text") == "Updated the row." for e in tr)


# ── size caps ────────────────────────────────────────────────────────

def test_a_long_tool_result_is_its_own_blob_capped_with_its_true_size_and_hash(store):
    big = ("line of a long mail body\n" * 20000)            # about 500 KB
    iw.turn_capture(capture(claude_turn(result_text=big)), harness="claude-code")
    drain()
    (r,) = recs(store)
    raw = json.loads(gzip.decompress((store / r["_month"] / "blobs" / r["output"]).read_bytes()))
    ref = raw[2]["content"][0]["content"]
    whole = big.encode()
    assert ref["bytes"] == len(whole) and ref["kept"] == iw.BLOB_CAP
    import hashlib
    assert ref["sha256"] == hashlib.sha256(whole).hexdigest()
    head = iw.blob(r["_month"], ref["blob"], store)
    assert head == big[:iw.BLOB_CAP] and r["counts"]["cut"] == 1
    assert r["counts"]["bytes_cut"] == len(whole) - iw.BLOB_CAP
    # The harness's own copy of the result keeps its size, not its text.
    assert raw[2]["result_facts"]["stdout"] == f"<{len(big)} chars>"


def test_a_run_past_the_stream_cap_keeps_its_result_line_and_counts_the_rest():
    c = iw.Capture("claude-stream-json", cap=200)
    for i in range(10):
        c.add(_ev(type="assistant", message={"content": [{"type": "text", "text": "x" * 40}]}))
    c.add(_ev(type="result", result="done"))
    assert c.dropped > 0 and json.loads(c.lines[-1])["type"] == "result"


# ── stored once by hash ──────────────────────────────────────────────

GUIDE = "\n\n".join(f"Guide paragraph {i}: " + ("the rule says this and that. " * 30) for i in range(40))


def test_the_prompts_repeated_blocks_and_the_steering_are_stored_once(store, tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "CLAUDE.md").write_text("# Operating file\n\n" + "Rule. " * 800)
    for i, ask in enumerate(("First, draft the reply.", "Second, check the calendar.")):
        iw.turn_capture(capture(claude_turn(tag=str(i)), prompt=GUIDE + "\n\nUSER: " + ask, tree_run=True),
                        harness="claude-code")
    drain(tree=tree)
    a, b = recs(store)
    assert iw.turn_parts(a, store)["prompt"].endswith("First, draft the reply.")
    assert iw.turn_parts(b, store)["prompt"].endswith("Second, check the calendar.")
    assert {s["name"] for s in a["steering"]} == {"harness", "operating file"}
    assert [s["sha"] for s in a["steering"]] == [s["sha"] for s in b["steering"]]
    rope_a = iw.blob(a["_month"], a["input"], store)
    rope_b = iw.blob(b["_month"], b["input"], store)
    shared = {p["h"] for p in rope_a if "h" in p} & {p["h"] for p in rope_b if "h" in p}
    assert shared and sum(p.get("n", 0) for p in rope_a if p.get("h") in shared) > len(GUIDE) // 2
    # The second turn added only its own parts: its transcript, its rope,
    # its result, never a second copy of the guide or the operating file.
    new = set(b["blobs"]) - set(a["blobs"])
    assert not new & shared and not new & {s["sha"] for s in a["steering"]}


def test_prompt_chunks_give_back_the_text_and_cut_a_block_the_same_way_anywhere():
    text = "Intro line.\n\n" + GUIDE + "\n\n\nTail."
    chunks = iw.prompt_chunks(text)
    assert "".join(chunks) == text and len(chunks) > 2
    moved = "A different opening that is longer.\n\n" + GUIDE + "\n\n\nTail."
    assert set(chunks[1:]) <= set(iw.prompt_chunks(moved)) | {chunks[-1]}


# ── the scrubber and secrets files ───────────────────────────────────

def test_secrets_in_tool_arguments_results_and_secrets_files_never_reach_the_store(store, monkeypatch):
    monkeypatch.setenv("GRAPH_CLIENT_SECRET", FAKE_SECRET)
    monkeypatch.setattr(iw, "_ENV_SECRETS", None)
    extra = [
        _ev(type="assistant", uuid="s1", message={"content": [
            {"type": "tool_use", "id": "s1", "name": "Bash",
             "input": {"command": f"python3 /x/preprocessor/mail_actions.py send-draft --draft-id d1 "
                                  f"--confirm-token {FAKE_CONFIRM}"}},
            {"type": "tool_use", "id": "s2", "name": "Read", "input": {"file_path": "/home/resident/.ea/.env.secrets"}},
            {"type": "tool_use", "id": "s3", "name": "Bash", "input": {"command": "cat ~/.ea/auth/msal_token_cache.json"}},
            {"type": "tool_use", "id": "s4", "name": "Bash", "input": {"command": "env | sort"}},
            {"type": "tool_use", "id": "s5", "name": "Bash", "input": {"command": "curl -s https://api.example.org/x"}}]}),
        _ev(type="user", uuid="s1r", message={"content": [
            {"type": "tool_result", "tool_use_id": "s1", "content": f"refused for token={FAKE_CONFIRM}"},
            {"type": "tool_result", "tool_use_id": "s2", "content": "GRAPH_CLIENT_SECRET=plainvalue-in-a-file-99"},
            {"type": "tool_result", "tool_use_id": "s3", "content": '{"refresh_token": "rt-plain-in-cache-55"}'},
            {"type": "tool_result", "tool_use_id": "s4", "content": "SOME_VAR=visible-only-in-env-dump-77"},
            {"type": "tool_result", "tool_use_id": "s5",
             "content": f"Authorization: Bearer {FAKE_BEARER}\nset-cookie: sid=cookie-value-42\n"
                        f"https://login.example.org/cb?code=signin-code-31&state=x\n{FAKE_SECRET}"}]}),
        _ev(type="assistant", uuid="s2a", message={"content": [
            {"type": "tool_use", "id": "s6", "name": "Bash", "input": {"command": "echo hi",
                                                                      "actions": [{"value": "card-payload-13"}]}}]}),
    ]
    prompt = f"The user pasted Authorization: Bearer {FAKE_BEARER} by mistake."
    iw.turn_capture(capture(claude_turn(extra=extra), prompt=prompt), harness="claude-code")
    drain()
    stored = all_stored_text(store)
    for secret in (FAKE_SECRET, FAKE_BEARER, FAKE_CONFIRM, "plainvalue-in-a-file-99", "rt-plain-in-cache-55",
                   "visible-only-in-env-dump-77", "cookie-value-42", "signin-code-31"):
        assert secret not in stored, secret
    (r,) = recs(store)
    assert r["counts"]["withheld"] == 3
    tr = iw.turn_parts(r, store)["transcript"]
    results = {b["tool_use_id"]: b["content"] for e in tr if e.get("type") == "user"
               for b in e["content"] if b.get("type") == "tool_result"}
    assert results["s2"] == results["s3"] == results["s4"] == iw.WITHHELD
    assert "refused for token=" in results["s1"]           # the call stays, its secret goes


@pytest.mark.parametrize("call, secret", [
    ({"tool": "Read", "input": {"file_path": "/home/x/.ea-private/secrets.env"}}, True),
    ({"tool": "Bash", "input": {"command": "cat /home/x/.ea/.env"}}, True),
    ({"tool": "Bash", "input": {"command": "head -3 ~/.ssh/id_ed25519"}}, True),
    ({"tool": "Bash", "input": {"command": "cat /proc/self/environ"}}, True),
    ({"tool": "Bash", "input": {"command": "printenv"}}, True),
    ({"tool": "Read", "input": {"file_path": "/x/.ea/state/plugin-card-tokens.json"}}, True),
    ({"tool": "Read", "input": {"file_path": "/x/tool-gateway.token"}}, True),
    ({"tool": "Bash", "input": {"command": "python3 /x/preprocessor/ledger.py list --status open"}}, False),
    ({"tool": "Read", "input": {"file_path": "/x/.ea/config/user-profile.json"}}, False),
    ({"tool": "Bash", "input": {"command": "grep -n token_budget notes.md"}}, False),
])
def test_a_call_that_reads_a_secrets_file_or_the_environment_is_known(call, secret):
    assert iw.reads_secrets(call) is secret


# ── the resident's session file: read without trusting it ────────────

def session_lines(*turns):
    """A made-up session file: earlier history, then each turn's prompt,
    request shapes, attachments and messages by the stream's uuids."""
    out = [{"type": "user", "uuid": "old-u", "message": {"content": "an earlier ask"}},
           {"type": "api-request-shape", "shapeHash": "S-old", "shape": {"system": "OLD SYSTEM", "tools": ["Old"]}},
           {"type": "attachment", "uuid": "old-att", "attachment": {"type": "memory", "content": "old memory"}}]
    for tag in turns:
        out += [{"type": "user", "uuid": f"p-{tag}", "message": {"content": f"prompt {tag}"}},
                {"type": "attachment", "uuid": f"att-{tag}", "attachment": {"type": "memory", "content": f"memory {tag}"}},
                {"type": "api-request-shape", "shapeHash": f"S-{tag}",
                 "shape": {"system": f"SYSTEM PROMPT {tag}", "tools": [{"name": "Bash", "tag": tag}]}},
                {"type": "api-request", "shapeHash": f"S-{tag}"},
                {"type": "assistant", "uuid": f"a1-{tag}", "message": {"content": [{"type": "text", "text": "x"}]}},
                {"type": "user", "uuid": f"u1-{tag}", "message": {"content": [{"type": "tool_result", "content": "r"}]}},
                {"type": "assistant", "uuid": f"a3-{tag}", "message": {"content": [{"type": "text", "text": "y"}]}}]
    return "".join(json.dumps(d) + "\n" for d in out).encode()


def test_the_session_file_gives_this_turns_system_prompt_tools_and_attachments_only():
    data = session_lines("1", "2")
    found, note = iw.session_steering(Path("/s.jsonl"), ["a1-2", "u1-2", "a3-2"], reader=lambda p: data)
    assert note == "read"
    assert found == [("system", "SYSTEM PROMPT 2"), ("tools", [{"name": "Bash", "tag": "2"}]),
                     ("attachment", {"type": "memory", "content": "memory 2"})]


def test_the_session_steering_is_stored_by_hash_and_read_with_the_residents_access(store, tmp_path):
    home = tmp_path / "home"
    path = iw.session_file_path(SID, "/home/resident/ea-system", str(home))
    path.parent.mkdir(parents=True)
    path.write_bytes(session_lines("1"))
    import resident_io
    iw.turn_capture(capture(claude_turn(tag="1")), harness="claude-code")
    iw.drain_turns(reader=resident_io.read_bytes, home=str(home))
    (r,) = recs(store)
    names = [s["name"] for s in r["steering"]]
    assert names == ["harness", "system", "tools", "attachment"] and r["steering_note"] == "read"
    assert iw.turn_parts(r, store)["steering"]["system"] == ["SYSTEM PROMPT 1"]


def test_a_symlink_at_the_session_file_is_not_followed(store, tmp_path):
    home = tmp_path / "home"
    path = iw.session_file_path(SID, "/home/resident/ea-system", str(home))
    path.parent.mkdir(parents=True)
    owner_only = tmp_path / "owner-only.txt"
    owner_only.write_text(json.dumps({"type": "attachment", "uuid": "a1-1", "attachment": "OWNER SECRET"}) + "\n")
    path.symlink_to(owner_only)
    import resident_io
    iw.turn_capture(capture(claude_turn(tag="1")), harness="claude-code")
    assert iw.drain_turns(reader=resident_io.read_bytes, home=str(home))["recorded"] == 1
    (r,) = recs(store)
    assert r["steering_note"] == "unread" and "OWNER SECRET" not in all_stored_text(store)


def test_an_oversize_session_file_is_not_used(store, monkeypatch):
    monkeypatch.setattr(iw, "SESSION_CAP", 1000)
    found, note = iw.session_steering(Path("/s.jsonl"), ["a1-1"], reader=lambda p: session_lines("1") + b" " * 2000)
    assert found == [] and note.startswith("over 1000 bytes")


def test_a_session_file_that_changes_while_read_gives_only_whole_lines_or_nothing():
    data = session_lines("1")
    torn = data + b'{"type": "attachment", "uuid": "late", "attachment": "half writ'
    found, note = iw.session_steering(Path("/s.jsonl"), ["a1-1", "a3-1"], reader=lambda p: torn)
    assert note == "read" and all(v != "half writ" for _n, v in found)
    replaced = session_lines("9")                             # another file under the same name
    found, note = iw.session_steering(Path("/s.jsonl"), ["a1-1", "a3-1"], reader=lambda p: replaced)
    assert found == [] and note == "the turn is not in the session file"


def test_a_session_file_path_comes_only_from_a_uuid_and_a_folder_name():
    assert iw.session_file_path("../../etc/passwd", "/x") is None
    p = iw.session_file_path(SID, "/home/resident/../ea-system", "/home/resident")
    assert p.parent.name == "-home-resident----ea-system" and p.parent.parent.name == "projects"


# ── the spool: read back without trusting it ─────────────────────────

def test_a_spool_that_is_a_link_too_big_or_changing_is_refused(store, tmp_path, monkeypatch):
    sid = iw.turn_capture(capture(claude_turn()), harness="claude-code")
    path = store / iw.PENDING / f"{sid}.spool"
    assert iw.read_spool(path)["id"] == sid
    link = store / iw.PENDING / "1a2b3c4d5e-0011aabb.spool"
    link.symlink_to(path)
    with pytest.raises(owner_trust.OwnerTrustError):
        iw.read_spool(link)
    link.unlink()
    monkeypatch.setattr(iw, "SPOOL_CAP", 100)
    with pytest.raises(ValueError, match="over 100"):
        iw.read_spool(path)
    monkeypatch.setattr(iw, "SPOOL_CAP", 48 * 1024 * 1024)
    real = owner_trust.read_owner_file

    def growing(p, **kw):
        data = real(p, **kw)
        with open(p, "ab") as f:
            f.write(b'{"type": "assistant"}\n')
        return data
    monkeypatch.setattr(owner_trust, "read_owner_file", growing)
    with pytest.raises(ValueError, match="changed while it was read"):
        iw.read_spool(path)


def test_an_unreadable_spool_is_deleted_and_noted_never_recorded(store):
    pdir = iw._subdir(iw.root(), iw.PENDING)
    bad = pdir / "1a2b3c4d5e-0011aabb.spool"
    bad.write_bytes(b'{"fmt": "something else"}\n')
    bad.chmod(0o600)
    out = drain()
    assert out["failed"] == 1 and out["deleted"] == 1 and not bad.exists() and recs(store) == []
    assert "turn_spool_read" in (store / iw.FAILURES).read_text()


# ── a restart between the turn and its recording ─────────────────────

def test_a_turn_spooled_before_a_restart_is_recorded_after_it_and_only_once(store, monkeypatch):
    sid = iw.turn_capture(capture(claude_turn()), harness="claude-code")
    # The process ends here: nothing in memory survives.
    monkeypatch.setitem(iw._TURN_Q, "queue", None)
    monkeypatch.setitem(iw._TURN_Q, "thread", None)
    iw.reset_switch()
    monkeypatch.setattr(iw, "enabled", lambda: True)
    assert drain()["recorded"] == 1 and [r["id"] for r in recs(store)] == [sid]
    assert drain()["recorded"] == 0 and len(recs(store)) == 1


def test_a_drain_that_stopped_between_the_write_and_the_delete_writes_nothing_twice(store):
    sid = iw.turn_capture(capture(claude_turn()), harness="claude-code")
    path = store / iw.PENDING / f"{sid}.spool"
    iw.record_turn(iw.read_spool(path), reader=lambda p: None)      # written, spool still there
    out = drain()
    assert out == {"recorded": 0, "skipped": 1, "failed": 0, "deleted": 0, "left": 0, "busy": False}
    assert len(recs(store)) == 1 and not path.exists()


def test_the_bots_recorder_thread_spools_and_records_off_the_callers_thread(store, monkeypatch):
    monkeypatch.setattr(iw, "DRAIN_EVERY_S", 0.05)
    real = iw.drain_turns
    monkeypatch.setattr(iw, "drain_turns", lambda **kw: real(reader=lambda p: None, **kw))
    assert iw.start_turn_worker()
    try:
        t0 = time.monotonic()
        sid = iw.turn_capture(capture(claude_turn()), harness="claude-code")
        assert time.monotonic() - t0 < 0.5 and sid
        for _ in range(100):
            if recs(store):
                break
            time.sleep(0.05)
        assert [r["id"] for r in recs(store)] == [sid]
    finally:
        iw.stop_turn_worker()  # a thread left running drains under the next test


def test_a_stopped_recorder_thread_drains_nothing_more(store, monkeypatch):
    monkeypatch.setattr(iw, "DRAIN_EVERY_S", 0.02)
    seen = []
    monkeypatch.setattr(iw, "drain_turns", lambda **kw: seen.append(1) or {})
    assert iw.start_turn_worker()
    thread = iw._TURN_Q["thread"]
    iw.stop_turn_worker()
    assert not thread.is_alive() and iw._TURN_Q == {"queue": None, "thread": None}
    n = len(seen)
    time.sleep(0.15)
    assert len(seen) == n
    assert iw.start_turn_worker()  # it starts again after a stop
    iw.stop_turn_worker()


def test_a_failing_record_is_tried_again_then_deleted(store, monkeypatch):
    sid = iw.turn_capture(capture(claude_turn()), harness="claude-code")
    monkeypatch.setattr(iw, "record_turn", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    for n in range(1, iw.SPOOL_TRIES):
        drain()
        assert (store / iw.PENDING / f"{sid}.{n}.spool").exists()
    out = drain()
    assert out["deleted"] == 1 and not list((store / iw.PENDING).glob("*.spool"))


# ── the switch, the owner, the marks ─────────────────────────────────

def test_with_the_switch_off_a_turn_writes_nothing(tmp_path, monkeypatch):
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(iw, "_owner", lambda: True)
    monkeypatch.setattr(iw, "enabled", lambda: False)
    assert iw.turn_capture(capture(claude_turn()), harness="claude-code") == ""
    assert not (priv / iw.DIRNAME).exists()


def test_with_the_switch_off_a_drain_records_nothing_and_clears_old_spools(store, monkeypatch):
    fresh = iw.turn_capture(capture(claude_turn(tag="1")), harness="claude-code")
    old = iw.turn_capture(capture(claude_turn(tag="2")), harness="claude-code")
    old_path = store / iw.PENDING / f"{old}.spool"
    t = time.time() - iw.SPOOL_STALE_S - 60
    os.utime(old_path, (t, t))
    monkeypatch.setattr(iw, "enabled", lambda: False)
    out = drain()
    assert out["recorded"] == 0 and out["deleted"] == 1 and out["left"] == 1
    assert (store / iw.PENDING / f"{fresh}.spool").exists() and not old_path.exists()


def test_a_resident_process_cannot_record_or_drain_or_read(tmp_path, monkeypatch):
    import remote_llm
    priv = tmp_path / "private"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    owner_trust.write_owner_file(priv / remote_llm.CONFIG_FILE,
                                 json.dumps({"endpoint": "https://llm.example.edu/v1", "model": "m",
                                             "work_record": "on"}).encode(), mode=0o600)
    monkeypatch.setattr(iw, "_owner", lambda: False)
    monkeypatch.setattr(remote_llm, "_owner", lambda: False)
    iw.reset_switch()
    try:
        assert not iw.enabled()
        assert iw.turn_capture(capture(claude_turn()), harness="claude-code") == ""
        with pytest.raises(owner_trust.OwnerTrustError):
            iw.drain_turns()
        assert iw.main(["drain-turns"]) == 2
        assert not (priv / iw.DIRNAME).exists()
    finally:
        iw.reset_switch()


def test_a_turn_on_the_on_prem_model_is_marked_local_and_a_hosted_one_as_sent(store):
    iw.turn_capture(capture(claude_turn(tag="1"), **iw.claude_meta(
        ["-p", "--model", "qwen+slim", "--bare", "--session-id", SID],
        {"ANTHROPIC_BASE_URL": "http://127.0.0.1:3070", "ANTHROPIC_AUTH_TOKEN": "gw-made-up-token-8"})),
        harness="claude-code")
    iw.turn_capture(capture(claude_turn(tag="2")), harness="claude-code")
    drain()
    local, hosted = recs(store)
    assert local["where"] == "local" and local["export"] == "local" and local["via_gateway"] is True
    assert local["model"] == "qwen+slim"
    assert hosted["where"] == "hosted" and hosted["export"] == "as-sent" and hosted["via_gateway"] is False
    assert "gw-made-up-token-8" not in all_stored_text(store)


def test_the_command_line_names_model_effort_and_session_never_the_environment():
    m = iw.claude_meta(["-p", "--model", "opus", "--effort", "high", "--resume", SID,
                        "--no-session-persistence"], {"SECRET_THING": "v"})
    assert m == {"model": "opus", "effort": "high", "session_id": SID, "resumed": True, "persisted": False,
                 "bare": False, "gateway": False}


def test_a_frame_names_the_task_items_and_purpose_of_the_turn_inside_it(store, monkeypatch):
    monkeypatch.setenv(iw.PURPOSE_ENV, "evaluation")
    with iw.about(task="reply_draft", items=[iw.item(rows=["row-42"], conv="CONV-42", keep="summary")]):
        iw.turn_capture(capture(claude_turn()), harness="claude-code")
    monkeypatch.delenv(iw.PURPOSE_ENV)
    drain()                                                   # the drainer's environment does not decide
    (r,) = recs(store)
    assert r["task"] == "reply_draft" and r["purpose"] == "evaluation"
    assert r["items"][0] == {"key": "conv:CONV-42", "rows": ["row-42"], "conv": "CONV-42", "keep": "summary"}


# ── a failing recorder never reaches the turn ────────────────────────

def test_a_failing_store_never_reaches_the_caller(store, monkeypatch):
    monkeypatch.setattr(iw, "root", lambda: (_ for _ in ()).throw(OSError("disk full")))
    assert iw.turn_capture(capture(claude_turn()), harness="claude-code") == ""
    assert iw.turn_capture(None, harness="claude-code") == ""
    assert iw.COUNTS["failed"] >= 1


import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()
FAKE = textwrap.dedent("""
    import json, sys
    sys.stdin.read()
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "s", "uuid": "i"}))
    print(json.dumps({"type": "assistant", "uuid": "a", "message": {"content": [{"type": "text", "text": "hi"}]}}))
    print(json.dumps({"type": "result", "subtype": "success", "num_turns": 1, "result": "the reply"}))
""")


def _runner_ns(tmp_path):
    """The bot's runner compiled from its source, as tests/test_claude_runner.py does."""
    import logging
    from dataclasses import dataclass, field
    sys.path.insert(0, str(ROOT))
    from preprocessor import turn_watch
    fake = tmp_path / "fake_claude.py"
    fake.write_text(FAKE)

    class _Journal:
        @staticmethod
        def gmail_ids_in(text):
            return []
    ns = {"json": json, "os": os, "subprocess": subprocess, "threading": threading, "time": time,
          "dataclass": dataclass, "field": field, "log": logging.getLogger("test-turns"),
          "EA_BOT_SCRIPT_DIR": tmp_path, "_draft_events": _Journal, "_turn_watch": turn_watch,
          "STALL_SECONDS": 600, "_is_gmail_draft_tool": lambda *a: False,
          "_LOGIN_LOST_MARKERS": ("Not logged in",), "_login_lost_message": lambda: "login lost",
          "_claude_login": SimpleNamespace(note_run=lambda result, lost="": None),
          "_renew_dispatch": lambda run_id: None,
          "_note_rate_limits": lambda event, label: None,
          "_sudo_claude_cmd": lambda args, run_id="", extra_env=None: [sys.executable, str(fake), *args]}

    src = bot_source.block
    code = src("@dataclass\nclass ClaudeResult", "\n\n\n_GMAIL_DRAFT_TOOLS") + "\n\n" + \
        src("def _run_claude_streaming(", "\n# ----")
    exec(compile(code, "ea-chat-bot.py[runner]", "exec"), ns)
    return ns


def test_the_bots_runner_hands_its_stream_over_and_a_failing_recorder_leaves_the_reply_whole(
        store, tmp_path, monkeypatch):
    from preprocessor import item_work as piw
    assert piw is iw
    ns = _runner_ns(tmp_path)
    args = ["-p", "the prompt", "--model", "opus", "--session-id", SID, "--output-format", "json"]
    cr = ns["_run_claude_streaming"](args, timeout=30, label="mono", record={"lane": "chat", "room": "dm"})
    assert cr.output == "the reply" and cr.returncode == 0
    (spool,) = [iw.read_spool(p) for p in (store / iw.PENDING).glob("*.spool")]
    assert spool["prompt"] == "the prompt" and spool["meta"]["room"] == "dm" and spool["meta"]["model"] == "opus"
    assert spool["meta"]["session_id"] == SID and spool["meta"]["tree_run"] is True
    assert [json.loads(x)["type"] for x in spool["lines"]] == ["system", "assistant", "result"]
    # The usage refresh is no turn.
    ns["_run_claude_streaming"](["-p", "ok", "--model", "haiku"], timeout=30, label="usage")
    assert len(list((store / iw.PENDING).glob("*.spool"))) == 1
    monkeypatch.setattr(iw, "turn_capture", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("recorder down")))
    monkeypatch.setattr(iw.Capture, "add", lambda self, line: (_ for _ in ()).throw(RuntimeError("no room")))
    cr = ns["_run_claude_streaming"](args, timeout=30, label="mono")
    assert cr.output == "the reply" and cr.returncode == 0


def test_every_chat_run_of_a_turn_carries_what_the_dispatcher_knows():
    body = bot_source.turn()
    assert 'turn_record = {"lane": "chat", "room": _turn_lane(channel, user_id), "side": bool(session_key),' in body
    assert 'run_kw = {"extra_env": arm_env, "record": turn_record,' in body
    assert 'run_kw = {"extra_env": None, "result_chars": 300, "record": turn_record}' in body
    assert body.count("record=turn_record)") == 1
    assert '_work_about("reply_draft", row=row, parts=parts)' in BOT_SRC and '_work_about("home_note",' in BOT_SRC
    assert "_item_work.start_turn_worker()" in BOT_SRC


# ── the cron pipe and the Codex turn ─────────────────────────────────

def test_the_cron_pipe_passes_the_answer_through_and_spools_the_turn_with_its_prompt(store, tmp_path, monkeypatch):
    import log_claude_cost as lcc
    monkeypatch.setattr(lcc, "LOG_PATH", tmp_path / "cost.log")
    monkeypatch.setattr(lcc, "LOG_DIR", tmp_path)
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("Write the morning briefing.")
    prompt_file.chmod(0o600)
    monkeypatch.setattr(sys, "argv", ["log_claude_cost.py", "--agent", "morning-briefing", "--model", "opus",
                                      "--prompt-file", str(prompt_file)])
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n".join(claude_turn()) + "\n"))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    assert lcc.main() == 0
    assert out.getvalue() == "Draft created.\n"
    drain()
    (r,) = recs(store)
    assert r["lane"] == "cron:morning-briefing" and r["task"] == "lane" and r["model"] == "opus"
    assert iw.turn_parts(r, store)["prompt"] == "Write the morning briefing."


def test_a_codex_turn_is_handed_over_by_the_turn_runner(store):
    import codex_turn
    stream = "\n".join([_ev(type="thread.started", thread_id="th-9"),
                        _ev(type="item.completed", item={"id": "i", "type": "agent_message", "text": "ok"}),
                        _ev(type="turn.completed", usage={"input_tokens": 1, "output_tokens": 1})])
    codex_turn._work_record({"stream": stream, "exit_code": 0, "harness_error": ""}, "the sent prompt",
                            started=ENDED - 1, run_id="run-1", live=False, lane="dm", model="")
    drain()
    (r,) = recs(store)
    assert r["harness"] == "codex" and r["purpose"] == "evaluation" and r["lane"] == "chat:dm"
    assert iw.turn_parts(r, store)["prompt"] == "the sent prompt"


def test_codex_hands_its_event_stream_back():
    import codex_cli
    src = (ROOT / "preprocessor" / "codex_cli.py").read_text()
    assert '"stream": r.stdout or ""' in src
    assert "stream" in codex_cli.run.__doc__


# ── forget takes a turn's parts with it ──────────────────────────────

def test_forget_removes_a_turns_record_and_parts_and_keeps_what_another_turn_shares(store):
    iw.turn_capture(capture(claude_turn(tag="1", result_text="A" * 9000)), harness="claude-code")
    other = [line.replace("CONV-A1", "CONV-B2").replace("row-7", "row-8") for line in claude_turn(tag="2")]
    iw.turn_capture(capture(other), harness="claude-code")
    drain()
    gone, kept = recs(store)
    assert gone["items"][0]["key"] == "conv:CONV-A1"
    out = iw.forget("conv:CONV-A1", yes=True)
    assert out["records_removed"] == 1
    (left,) = recs(store)
    assert left["id"] == kept["id"]
    on_disk = {p.name for p in store.rglob("blobs/*")}
    assert set(kept["blobs"]) <= on_disk
    assert not (set(gone["blobs"]) - set(kept["blobs"])) & on_disk
    assert iw.turn_parts(left, store)["transcript"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
