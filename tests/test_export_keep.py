"""The export of a chat thread follows the keep levels like every other
read: a hosted model and the resident's folder get kept mail at its level,
the owner's own workspace, the local model and the plain record have it
whole. Made-up people and domains only; nothing reaches the network or the
real private dir."""
import base64
import json
import logging
import subprocess
import types

import pytest

import file_check_mail
from test_keep_levels import (  # noqa: F401  (env is the fixture)
    APPLICANT, APPLY_BODY, COLLEAGUE, NOW, _extract, _iso, _msg, _rules, _write_cfg, env)

import bot_source
import context_export as cx
import mail_privacy as mp
import privacy_rules as pr

bot_source.bind_private_state()
from preprocessor.chatbot import context_export as ce  # noqa: E402

SECRET = "SECRET-LINE"
OPEN = "AAMk" + "openopenopenopenopen01"
KEPT = "AAMk" + "keptkeptkeptkeptkept02"
SAME = "AAMk" + "samesamesamesamesame03"
LISTED = "someone@army.mil"


def _full(mid, conv, body, kind="text", **kw):
    return {**_msg(mid, conv, **kw), "body": {"contentType": kind, "content": body}, "hasAttachments": True}


def _open_mail():
    return _full(OPEN, "c-open", "ORDINARY-LINE: the room is booked.", frm=COLLEAGUE, subject="Room")


def _kept_mail(**kw):
    return _full(KEPT, "c-kept", f"{SECRET} is in here.", **{"frm": LISTED, "subject": "SECRET-SUBJECT", **kw})


class Export:
    """go() runs one export of a thread that names every message of `mail`.
    `local` is what the local model writes ('' for none), `hosted` which
    hosted model answers: "codex", "claude" or None. Kept after a run:
    `whole` (the local model's prompt), `prompt` (Codex's), `shared` (the
    resident's folder, {name: text}), `text` (the uploaded briefing), and
    `own` (the owner's manifest)."""

    def __init__(self, tmp_path):
        self.mail, self.rows, self.local, self.hosted = {}, [], "", "codex"
        self.private, self.shared, self.posts = tmp_path / "private", {}, []
        self.whole = self.prompt = self.text = self.own = ""

    def use(self, *msgs):
        self.mail = {m["id"]: m for m in msgs}

    def out(self) -> str:
        """All that a hosted model or the resident's account had."""
        return self.prompt + "".join(self.shared.values())

    def go(self):
        self.shared.clear()
        self.whole = self.prompt = self.text = ""
        ce._handle_context_export("ea", "1.2", "1.3")
        return self


@pytest.fixture
def export(env, tmp_path, monkeypatch):  # noqa: F811
    x = Export(tmp_path)
    logging.getLogger("ea-chat-bot").setLevel(logging.CRITICAL)
    client = types.SimpleNamespace(
        get_message_full=lambda mid: x.mail[mid],
        get_attachments=lambda mid: [{"name": f"file-{mid[-2:]}.txt", "size": 3,
                                      "contentBytes": base64.b64encode(b"abc").decode()}])
    import accounts
    monkeypatch.setattr(accounts, "mail", lambda: client)
    file_check_mail.install(monkeypatch, mp)
    monkeypatch.setattr(cx, "check_workspace", lambda p: None)
    monkeypatch.setattr(cx, "find_related_ledger_entries", lambda ids, text: [dict(r) for r in x.rows])

    def run(cmd, *a, **k):
        if "collect" in cmd:
            cx.cmd_collect(types.SimpleNamespace(thread_json=cmd[cmd.index("--thread-json") + 1],
                                                 output_dir=cmd[cmd.index("--output-dir") + 1]))
        elif "package" in cmd:
            out = cx.Path(cmd[cmd.index("--export-dir") + 1])
            x.text, x.own = (out / "briefing.md").read_text(), (out / "manifest.json").read_text()
        else:   # Claude reads the shared manifest and writes the briefing
            x.shared["briefing.md"] = "# By Claude"
        return types.SimpleNamespace(returncode=0, stdout="{}", stderr="")
    monkeypatch.setattr(subprocess, "run", run)

    def hosted(task, prompt, model, *, timeout=None, claude=None):
        if x.hosted == "codex":
            x.prompt = prompt
            return {"text": "# By Codex"}
        return claude(prompt, model, timeout=timeout) if x.hosted else {"text": "", "failed": "No model."}

    def local(prompt, **kw):
        x.whole = prompt
        return x.local
    monkeypatch.setattr(ce, "_hosted_text", types.SimpleNamespace(run=hosted))
    monkeypatch.setattr(ce, "_remote_text", local)
    monkeypatch.setattr(ce, "_resident_io", types.SimpleNamespace(
        make_dir=lambda *a: True, read_text=lambda p: x.shared.get(p.name),
        replace_text=lambda p, text, mode: x.shared.update({p.name: text}) or True))
    monkeypatch.setattr(ce, "_chat", types.SimpleNamespace(private_dir=lambda: x.private))
    thread = lambda *a, **k: [types.SimpleNamespace(is_self=False, is_bot=False, text=f"see {mid}")  # noqa: E731
                              for mid in x.mail]
    for name, value in {
            "FRONTEND": types.SimpleNamespace(post=lambda **k: x.posts.append(k["text"]), upload=lambda **k: None,
                                              thread_replies=thread),
            "EA_DIR": tmp_path / "resident", "EA_BOT_HOME": str(tmp_path), "MODEL": "m", "SCRIPT_DIR": tmp_path,
            "_DISALLOWED_TOOLS": "", "_swap_reaction": lambda *a: None, "_build_claude_md": lambda *a: "",
            "_resident_write_grants": lambda: "", "_sudo_claude_cmd": lambda args: ["claude", *args]}.items():
        monkeypatch.setattr(ce, name, value)
    return x


@pytest.mark.parametrize("hosted", ["codex", "claude"])
def test_a_hosted_model_and_the_shared_folder_get_kept_mail_at_its_level(export, hosted):
    export.hosted = hosted
    export.use(_open_mail(), _kept_mail())
    export.go()
    out = export.out()
    assert "ORDINARY-LINE" in out and "file-01.txt" in out
    assert SECRET not in out and "SECRET-SUBJECT" not in out and LISTED not in out and "file-02.txt" not in out
    assert pr.plain("local") in out and str(export.private) not in out
    # The owner's own copy has all of it, and the export says what it lacks.
    assert SECRET in export.own and "file-02.txt" in export.own
    first, _, rest = export.text.partition("\n\n")
    assert first == "1 email is not here in full: your privacy rules keep its text from hosted models."
    assert rest.startswith("# By ")


@pytest.mark.parametrize("level", ["facts", "summary", "full"])
def test_each_level_is_the_one_a_read_gives(export, env, level):  # noqa: F811
    person = "kim@vendor.example.com"
    _rules({"text": "Kim", "match": f"person:{person}", "level": level})
    msg = _kept_mail(frm=person, subject="Quote")
    _extract(msg, msg["body"]["content"])
    export.use(msg)
    out = export.go().out()
    assert (SECRET in out) == (level == "full")
    assert ("Asks to join the lab." in out) == (level == "summary")
    assert ("kim@vendor.example.com" in out) and ("1 email is" in export.text) == (level != "full")


def test_mail_with_no_kept_message_is_as_it_was(export):
    export.use(_open_mail())
    export.go()
    assert "ORDINARY-LINE" in export.prompt and export.text == "# By Codex"
    assert '"emails_kept": 0' in export.prompt


def test_the_gate_off_keeps_nothing_back(export, env):  # noqa: F811
    _write_cfg(env, mail="off")
    export.use(_kept_mail(), {**_open_mail(), "from": {}})
    assert SECRET in export.go().prompt and "ORDINARY-LINE" in export.prompt and export.text == "# By Codex"


@pytest.mark.parametrize("how", ["no sender", "no thread", "no config", "no rules"])
def test_mail_whose_level_cannot_be_decided_is_kept(export, monkeypatch, how):
    msg = _open_mail()
    if how == "no sender":
        msg["from"] = {}
    elif how == "no thread":
        msg["conversationId"] = ""
    else:
        def broken(*a, **k):
            raise RuntimeError("damaged")
        monkeypatch.setattr(*((mp.remote_llm, "enforcing") if how == "no config" else (mp, "keep_context")), broken)
    export.use(msg)
    out = export.go().out()
    assert "ORDINARY-LINE" not in out and '"subject": "Room"' not in out
    assert export.text.startswith("1 email is") and "ORDINARY-LINE" in export.own


def test_a_thread_is_as_close_as_its_closest_message(export):
    """Neither message has a record yet; the applicant's own words decide."""
    export.use(_full(SAME, "c1", f"Noted. {SECRET}", frm=COLLEAGUE, subject="Fwd"),
               _full(KEPT, "c1", f"{APPLY_BODY} {SECRET}", frm=APPLICANT))
    out = export.go().out()
    assert SECRET not in out and "2 emails are not here in full" in export.text


def test_a_message_in_html_is_decided_from_the_message_itself(export):
    quoted = (f"<p>See you Monday. {SECRET}</p><p>On Mon, Nov 2, 2026 at 9:00 AM Morgan &lt;{APPLICANT}&gt; wrote:</p>"
              f"<blockquote><p>{APPLY_BODY}</p></blockquote>")
    export.use(_full(SAME, "c1", quoted, kind="html", frm=COLLEAGUE, subject="Monday"))
    assert SECRET not in export.go().out() and SECRET in export.own


def test_a_ledger_row_is_no_more_open_than_its_mail(export):
    row = {"type": "response_needed", "status": "open", "date_identified": _iso(NOW)}
    export.rows = [{**row, "id": "r1", "description": f"Row {SECRET}", "conversation_id": "c-kept"},
                   {**row, "id": "r2", "description": "ORDINARY-ROW", "conversation_id": "c-open"},
                   {**row, "id": "r3", "description": f"Undecided {SECRET}", "source_message_id": SAME}]
    export.use(_kept_mail(), {**_full(SAME, "c-x", SECRET, frm=COLLEAGUE), "from": {}})
    out = export.go().out()
    assert SECRET not in out and "ORDINARY-ROW" in out and all(f'"{r}"' in out for r in ("r1", "r2", "r3"))
    assert SECRET in export.own


def test_rows_that_cannot_be_checked_are_left_out(export, monkeypatch):
    import item_context
    export.rows = [{"id": "r1", "description": "ANY-ROW"}]
    monkeypatch.setattr(item_context, "rows_for_lane", lambda rows: 1 / 0)
    export.use(_open_mail())
    assert "ANY-ROW" not in export.go().out() and "ANY-ROW" in export.own


def test_the_local_model_has_the_whole_text_and_shares_none_of_it(export):
    export.local = f"# Local\n{SECRET}"
    export.use(_kept_mail())
    export.go()
    assert SECRET in export.whole and export.text == export.local
    assert export.prompt == "" and export.shared == {}


def test_the_plain_record_is_whole_and_shares_kept_mail_at_its_level(export):
    export.hosted = None
    export.use(_kept_mail())
    export.go()
    assert SECRET in export.text and "privacy rules" not in export.text
    assert SECRET not in "".join(export.shared.values())


def test_with_no_hosted_manifest_nothing_is_handed_over(export, monkeypatch):
    monkeypatch.setattr(cx, "HOSTED_MANIFEST", "elsewhere.json")
    export.use(_open_mail())
    export.go()
    assert "ORDINARY-LINE" not in export.out() and export.shared["manifest.json"] == "{}"
