"""The size of a chat turn's prompt by part (preprocessor/prompt_size.py).

The bot names the parts each lane's prompt carries (the operating file,
the overlay, each guide, each skill, the user's rules, the indexes, the
thread so far, the briefing extract, the tools text) and measures the
prompt it sends; whatever no part claims is the wrapper. These tests run
the bot's own prompt templates, taken from ea-chat-bot.py, on made-up
parts: the sizes sum to the assembled prompt's size, every part is found,
and no content reaches the prompt without a name.
"""
from __future__ import annotations

import ast
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

# Sandbox before import: dispatch_log fixes DB_PATH from EA_DIR at import.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-prompt-size-")

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import dispatch_log as dl  # noqa: E402
import prompt_size as ps  # noqa: E402

import bot_source  # noqa: E402  (the bot's source, its parts included)
BOT_SRC = bot_source.text()


def _nb(s: str) -> int:
    return len(s.encode("utf-8"))


# ── measure ────────────────────────────────────────────────────────────

def test_parts_and_wrapper_sum_to_the_prompt():
    prompt = "HEAD\n\nalpha text\n\nmiddle\n\nbéta text\n\nTAIL"
    rec = ps.measure(prompt, [("a", "alpha text"), ("b", "béta text")], lane="main", fresh=True)
    assert rec["parts"]["a"] == _nb("alpha text") and rec["parts"]["b"] == _nb("béta text")
    assert sum(rec["parts"].values()) == rec["total"] == rec["prompt"] == _nb(prompt)
    assert rec["parts"]["wrapper"] == _nb(prompt) - _nb("alpha text") - _nb("béta text")
    assert rec["unplaced"] == [] and rec["loaded"] == [] and rec["lane"] == "main" and rec["fresh"] is True


def test_a_part_is_found_with_its_whitespace_trimmed_and_a_missing_one_is_named():
    prompt = "x\nguide body\ny"
    rec = ps.measure(prompt, [("guide:g.md", "\n  guide body \n"), ("skill:s", "not in it"), ("empty", "  ")])
    assert rec["parts"]["guide:g.md"] == _nb("guide body")
    assert rec["unplaced"] == ["skill:s"] and "empty" not in rec["parts"]
    assert sum(rec["parts"].values()) == _nb(prompt)


def test_the_same_text_twice_is_claimed_once_each_and_a_repeated_name_adds():
    prompt = "msg | history: msg | msg"
    rec = ps.measure(prompt, [("history", "history: msg"), ("message", "msg"), ("message", "msg")])
    assert rec["parts"]["history"] == _nb("history: msg")
    assert rec["parts"]["message"] == 2 * _nb("msg")
    assert rec["unplaced"] == []
    rec = ps.measure("one msg", [("message", "msg"), ("again", "msg")])
    assert rec["unplaced"] == ["again"]


def test_loaded_files_add_to_the_total_beside_the_prompt(tmp_path):
    (tmp_path / "CLAUDE.md").write_text("core " * 100)
    (tmp_path / "CLAUDE.local.md").write_text("overlay")
    loaded = ps.loaded_sizes(["CLAUDE.md", "CLAUDE.local.md", "missing.md"], tmp_path)
    assert loaded == {"operating_file": 500, "install_overlay": 7}
    rec = ps.measure("the prompt", [], loaded=loaded)
    assert rec["prompt"] == 10 and rec["total"] == 517
    assert rec["loaded"] == ["install_overlay", "operating_file"]
    assert sum(rec["parts"].values()) == rec["total"]
    assert sum(v for k, v in rec["parts"].items() if k not in rec["loaded"]) == rec["prompt"]


def test_the_record_holds_names_and_sizes_only():
    rec = ps.measure("SECRET-ish words here", [("message", "SECRET-ish words")])
    assert "SECRET" not in json.dumps(rec)


def test_report_gives_median_p90_and_the_heaviest_parts():
    recs = [ps.measure("w" * n, [], loaded={"operating_file": 1000}, lane="main", fresh=True)
            for n in (100, 200, 300, 400, 500, 600, 700, 800, 900, 1000)]
    recs.append(ps.measure("x" * 50, [], lane="main", fresh=False))
    recs.append(ps.measure("y" * 70, [], lane="scheduling", fresh=True, harness="codex"))
    rows = {r["group"]: r for r in ps.report(recs)}
    main = rows["main/fresh"]
    assert main["turns"] == 10 and main["median"] == 1500 and main["p90"] == 1900
    assert [p["part"] for p in main["top"]] == ["operating_file", "wrapper"]
    assert main["top"][0]["median"] == 1000 and main["top"][0]["turns"] == 10
    assert rows["main/resumed"]["median"] == 50
    assert rows["scheduling/fresh (codex)"]["turns"] == 1
    text = ps.format_report(ps.report(recs), 7)
    assert "main/fresh: 10 turns, median 1500, p90 1900" in text
    assert ps.format_report([], 3) == "No turn in the last 3 days has a prompt size record."


def test_summary_line():
    rec = ps.measure("abc def", [("message", "def"), ("gone", "zzz")], lane="reply", fresh=True)
    line = ps.summary(rec)
    assert line.startswith("reply/fresh 7 bytes (prompt 7): ") and "message 3" in line
    assert line.endswith("not found in the prompt: gone")


# ── the dispatch log keeps the record ──────────────────────────────────

def test_the_dispatch_log_stores_and_reads_the_record():
    rec = ps.measure("p" * 40, [("message", "p" * 10)], lane="main", fresh=True)
    dl.log_claude("hello", "claude_single", [], [], [], prompt_size=rec)
    dl.log_claude("no record", "claude_single", [], [], [])
    got = dl.prompt_records(days=1)
    assert got == [rec]
    conn = sqlite3.connect(str(dl.DB_PATH))
    row = conn.execute("SELECT lane, prompt_bytes FROM dispatch_log WHERE prompt_parts IS NOT NULL").fetchone()
    conn.close()
    assert row == ("main", 40)


def test_an_old_database_gets_the_new_columns(tmp_path, monkeypatch):
    old = tmp_path / "state" / "dispatch-log.db"
    old.parent.mkdir()
    conn = sqlite3.connect(str(old))
    conn.execute("CREATE TABLE dispatch_log (id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT NOT NULL, "
                 "message_hash TEXT, message_preview TEXT, path TEXT NOT NULL, handler_name TEXT, "
                 "entities_extracted TEXT, ledger_match_id TEXT, ledger_match_score REAL, "
                 "ledger_runner_up_score REAL, briefing_ids_injected TEXT, tool_calls TEXT, "
                 "tool_call_count INTEGER, redundant_searches INTEGER DEFAULT 0, "
                 "used_preloaded_ids INTEGER DEFAULT 0, duration_ms INTEGER, cost_usd REAL, "
                 "num_turns INTEGER, produced_draft INTEGER DEFAULT 0, produced_event INTEGER DEFAULT 0, "
                 "produced_ledger_op INTEGER DEFAULT 0, user_correction INTEGER DEFAULT 0, category TEXT)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(dl, "DB_PATH", old)
    dl.log_claude("hi", "claude_single", [], [], [], prompt_size=ps.measure("abc", [], lane="reply"))
    conn = sqlite3.connect(str(old))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(dispatch_log)")}
    conn.close()
    assert {"lane", "prompt_bytes", "prompt_parts"} <= cols
    assert dl.prompt_records(days=1)[0]["lane"] == "reply"


# ── the bot's own templates ────────────────────────────────────────────

# Names in the bot's templates whose text is the wrapper's own.
WRAPPER_NAMES = {"_PS", "EA_DIR", "EA_BOT_SCRIPT_DIR", "thread_ts", "EA_CHANNEL_LABEL", "stopped_block"}


class _Strings(dict):
    def __missing__(self, key):
        return f"(front-end text {key})"


def _handler() -> ast.FunctionDef:
    """The turn's prompt phase (_turn_prompt), where the templates are."""
    tree = ast.parse(BOT_SRC)
    return next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_turn_prompt")


def _blocks(node):
    for field in ("body", "orelse", "finalbody", "handlers"):
        stmts = getattr(node, field, None)
        if isinstance(stmts, list) and stmts and isinstance(stmts[0], ast.AST):
            yield stmts
            for st in stmts:
                yield from _blocks(st)


def _assigns_to(st, name: str) -> bool:
    return isinstance(st, ast.Assign) and any(isinstance(t, ast.Name) and t.id == name for t in st.targets)


BUILDERS = ("scheduling_prompt", "reply_prompt", "main_prompt", "continuation_prompt")


def _builders() -> list:
    """The four template builders (turn_prompt.py), in their order there."""
    tree = ast.parse(BOT_SRC)
    found = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in BUILDERS}
    assert sorted(found) == sorted(BUILDERS), sorted(found)
    return [found[n] for n in BUILDERS]


def _template_pairs():
    """Each `prompt = f"..."` in a builder with the `size_parts = [...]`
    that follows it in the same block."""
    pairs = []
    for stmts in (b for builder in _builders() for b in _blocks(builder)):
        for i, st in enumerate(stmts):
            if _assigns_to(st, "prompt") and isinstance(st.value, ast.JoinedStr):
                parts = next((s for s in stmts[i + 1:] if _assigns_to(s, "size_parts")), None)
                assert parts is not None, f"the template at line {st.lineno} names no size_parts"
                pairs.append((st, parts))
    return pairs


def _namespace(template: ast.JoinedStr) -> dict:
    """Made-up values: a marker for each content name the template reads,
    and the composite blocks built from named markers as the bot builds
    them."""
    ns = {"_PS": _Strings(), "EA_DIR": "/srv/ea", "EA_BOT_SCRIPT_DIR": "/srv/ea-system",
          "thread_ts": "1700000000.000100", "EA_CHANNEL_LABEL": "#ea", "stopped_block": "",
          # a constant of the bot's own words: wrapper text, not a content part
          "OWNER_TEXT_RULE": "Name a draft by its recipient and subject."}
    for node in ast.walk(template):
        if isinstance(node, ast.Name) and node.id not in ns:
            ns[node.id] = f"«{node.id}»"
    ns["user_msg"] = "«user_msg»"
    ns["md_named"] = [("operating_file", "«core»"), ("install_overlay", "«overlay»"), ("guide:x.md", "«guide»")]
    ns["instructions"] = ("=== OPERATING INSTRUCTIONS ===\n«core»\n\n«overlay»\n\n"
                          "<!-- topic guide: docs/ea/x.md -->\n«guide»\n=== END OPERATING INSTRUCTIONS ===")
    ns["sched_named"] = [("skill:scheduling-rules.md", "«rules»"), ("scheduling_preferences", "«prefs»")]
    ns["scheduling_context"] = "SCHEDULING RULES (authoritative source):\n«rules»\n\nScheduling preferences (JSON):\n«prefs»"
    ns["skill_named"] = [("skill:reply", "«skill»"), ("user_rules", "«skill rules»")]
    ns["skill_instructions"] = "Follow these skill instructions:\n\n«skill»\n\n---\n\n«skill rules»\n"
    ns["continuation_skills"] = f"\nSkill instructions relevant to this message:\n{ns['skill_instructions']}\n"
    ns["task_named"] = [("thread_history", "«history»"), ("message", "«user_msg»")]
    ns["task_block"] = ("--- THREAD HISTORY ---\n«history»\n--- END THREAD HISTORY ---\n\n"
                        "The user's latest message (act on THIS):\n> «user_msg»\n")
    return ns


def test_every_lane_template_names_its_parts():
    pairs = _template_pairs()
    # scheduling, slim reply, main, and the resumed continuation
    assert len(pairs) == 4, [p[0].lineno for p in pairs]
    for tmpl, parts_st in pairs:
        ns = _namespace(tmpl.value)
        prompt = eval(compile(ast.Expression(tmpl.value), "bot-template", "eval"), ns)
        parts = eval(compile(ast.Expression(parts_st.value), "bot-size-parts", "eval"), ns)
        rec = ps.measure(prompt, parts)
        where = f"template at turn_prompt.py:{tmpl.lineno}"
        assert rec["unplaced"] == [], (where, rec["unplaced"])
        # The sizes sum to the assembled prompt's size.
        assert sum(rec["parts"].values()) == rec["prompt"] == _nb(prompt), where
        # The wrapper is exactly what is left with every part taken out,
        # and no content is left in it: each value the template reads is a
        # named part or wrapper text.
        rest = prompt
        for _name, text in parts:
            rest = rest.replace(text.strip(), "", 1)
        assert rec["parts"]["wrapper"] == _nb(rest), where
        assert "«" not in rest, (where, [w for w in rest.split() if "«" in w])


def test_every_block_appended_to_the_prompt_is_named():
    """`prompt = prompt + ... + X` for content X is followed by
    size_parts.append((name, X)); the notes the bot writes itself stay
    wrapper."""
    # (the staging token is the turn state's: st.stage_tok)
    notes = {"prompt", "STAGE_TOKEN_NOTE", "ROOM_ROTATION_NOTE", "SIDE_HISTORY_NOTE", "stopped_note", "st"}
    checked = 0
    for stmts in _blocks(_handler()):
        for i, st in enumerate(stmts):
            if not (_assigns_to(st, "prompt") and isinstance(st.value, ast.BinOp)):
                continue
            content = {n.id for n in ast.walk(st.value) if isinstance(n, ast.Name)} - notes
            if not content:
                continue
            nxt = stmts[i + 1] if i + 1 < len(stmts) else None
            src = ast.unparse(nxt) if nxt is not None else ""
            assert src.startswith("size_parts.append(") and all(c in src for c in content), (st.lineno, src)
            checked += 1
    assert checked >= 6


def test_the_record_rides_on_the_dispatch_row_and_the_work_record():
    body = bot_source.turn()
    assert '"thread": thread_ts, "prompt_size": prompt_rec}' in body
    assert "prompt_size=(dict(prompt_rec, harness=_routing.harness_of(tier_name) or \"local\")" in body
    # measured after the last change to the prompt it sends, and again when
    # a failed resume falls back to the fresh prompt
    assert body.index("prompt_rec = _prompt_size_record(prompt, size_parts,") > body.index("if resuming:\n")
    assert "prompt_rec = _prompt_size_record(prompt, fresh_parts, kind=fresh_kind, fresh=True," in body
