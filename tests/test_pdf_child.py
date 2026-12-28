"""A sender's PDF is read away from the mail token, at a level chosen before
any byte leaves the owner process (#662).

The mail extraction (mail_privacy.attachments_of), the mail question
(`mail_actions.py ask`) and the preprocessor's attachment hints read the
text of a sender's PDF in owner processes, and they read kept mail, whose
files never go to the resident. No PDF reader runs in those processes: a
guard fails the test if one runs in this (owner) process, and on a
sandboxed host the answers are today's for the same files. Each path goes
through the reader of the level its process chose: the confined child
(sandboxed), pdftotext in a separated child (separated; as the assistant
account only for a file the keep gate would hand it), or nothing, with a
fixed line in the answer (not read). Any error in the choice is not read.

The confined child starts with an empty environment, bounds itself, and on
Linux with Landlock and seccomp (macOS: sandbox-exec) reads nothing outside
the system and the Python folders, writes nothing and opens no socket; a
child that cannot confine itself reads nothing. The owner takes from it
only a clean, bounded frame of UTF-8 text from a confined child. Made-up
files and addresses only.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-pdfchild-"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import file_check_mail  # noqa: E402
import host_tools  # noqa: E402
import mail_ask  # noqa: E402
import mail_privacy as mp  # noqa: E402
import owner_trust  # noqa: E402
import pdf_child  # noqa: E402
import pdf_fallback  # noqa: E402
import pdf_utils  # noqa: E402
import remote_llm as rl  # noqa: E402
from test_mail_ask import CONV, MID2, OFFICER, ORGANIZER, Chat, FakeGraph, _thread, env  # noqa: E402,F401
from test_pdf_utils import _pdf_with_text  # noqa: E402

CALL_TEXT = "Submit your application to apply@grants.example.org no later than March 3, 2027."
FORM_TEXT = "Return the form to forms@dept.example.edu."
CALL = _pdf_with_text(CALL_TEXT)
FORM = _pdf_with_text(FORM_TEXT)
BROKEN = b"not a pdf"
FILES = [("call.pdf", CALL), ("form.pdf", FORM), ("broken.pdf", BROKEN)]
TEXTS = {CALL: CALL_TEXT, FORM: FORM_TEXT}
FULL = "landlock-8+seccomp"

needs_reader = pytest.mark.skipif(not pdf_utils.HAS_PDF, reason="no PDF reader on this host")


@pytest.fixture(autouse=True)
def _fresh_level(monkeypatch):
    """Each test chooses its level afresh and logs afresh."""
    monkeypatch.setattr(pdf_child, "_CHOICE", None)
    monkeypatch.setattr(pdf_child, "_CHOICE_AT", 0.0)
    monkeypatch.setattr(pdf_child, "_USED", set())


@pytest.fixture
def sandboxed_host():
    """This host's own choice; the test skips, naming why, below the sandbox."""
    c = pdf_child.choose(refresh=True)
    if c["level"] != pdf_child.SANDBOXED:
        pytest.skip(f"this host reads at {c['level']} ({c.get('confined') or c.get('why')})")
    return c


def _atts():
    return [{"@odata.type": "#microsoft.graph.fileAttachment", "id": f"att{i}", "name": name,
             "contentType": "application/pdf", "size": len(data), "isInline": False,
             "contentBytes": base64.b64encode(data).decode()} for i, (name, data) in enumerate(FILES)]


class Graph:
    def __init__(self):
        self.listed = []

    def get_attachments(self, mid):
        self.listed.append(mid)
        return _atts()


def _today(monkeypatch, fn):
    """`fn()` as it ran before: every read in this process."""
    with monkeypatch.context() as m:
        m.setattr(pdf_utils, "_owner_process", lambda: False)
        return fn()


def _guard(monkeypatch):
    """This process is an owner process, and any PDF reader step that runs
    in it fails the test, as does a PDF tool it starts itself."""
    def ran(*a, **k):
        raise AssertionError("a PDF reader ran in the owner process")
    monkeypatch.setattr(pdf_utils, "_owner_process", lambda: True)
    for name in ("extract_here", "_extract_with_library", "_extract_with_pdftotext", "load_readers"):
        monkeypatch.setattr(pdf_utils, name, ran)
    real = subprocess.Popen.__init__

    def popen(self, args, *a, **k):
        first = os.path.basename(str(args[0] if isinstance(args, (list, tuple)) else args).split()[0])
        if first in ("pdftotext", "pdftohtml"):
            raise AssertionError(f"the owner process started {first} itself")
        return real(self, args, *a, **k)
    monkeypatch.setattr(subprocess.Popen, "__init__", popen)


def _level(monkeypatch, level, user="assistant-made-up"):
    """This process reads at `level`; each level's reader is a stand-in
    that notes what reached it: ("sandboxed" | "separated", bytes, user)."""
    calls = []
    monkeypatch.setattr(pdf_child, "_CHOICE", {"level": level, "confined": "no-landlock+seccomp"
                                               if level != pdf_child.SANDBOXED else FULL,
                                               "tool": "/usr/bin/pdftotext", "user": user, "why": "made up"})
    monkeypatch.setattr(pdf_child, "_CHOICE_AT", time.monotonic())

    def sandboxed(data, max_pages=10, *, runner=None):
        calls.append(("sandboxed", bytes(data), ""))
        return (TEXTS[data], "ok") if data in TEXTS else ("", "failed: the PDF reader gave no valid answer")

    def separated(data, max_pages, *, tool_path, user="", runner=None):
        assert tool_path == "/usr/bin/pdftotext"
        calls.append(("separated", bytes(data), user))
        return (TEXTS[data], "ok", "nnp+seccomp") if data in TEXTS else (
            "", "failed: pdftotext could not read the PDF (exit 1)", "nnp+seccomp")
    monkeypatch.setattr(pdf_child, "read_sandboxed", sandboxed)
    monkeypatch.setattr(pdf_fallback, "read", separated)
    return calls


# ── on a sandboxed host: no reader where the token is; the same answers ──

@needs_reader
def test_the_extraction_reads_the_same_text_with_no_reader_in_the_owner_process(monkeypatch, sandboxed_host):
    msg = {"id": "m1", "hasAttachments": True}
    today = _today(monkeypatch, lambda: mp.attachments_of(msg, Graph()))
    assert "apply@grants.example.org" in today[1] and "forms@dept.example.edu" in today[1]
    _guard(monkeypatch)
    assert mp.attachments_of(msg, Graph()) == today


@needs_reader
def test_the_briefing_hints_are_the_same_with_no_reader_in_the_owner_process(monkeypatch, sandboxed_host):
    import preprocess
    monkeypatch.setattr(preprocess, "graph", Graph())

    def hints():
        # each reader that failed is named, and the child sees no package of
        # the user's own folder: the reasons differ where pypdf is only there
        [item] = preprocess.enrich_with_attachment_hints([{"has_attachments": True, "message_id": "m1"}])
        for f in item["attachment_hints"]["unreadable_attachments"]:
            assert f.pop("reason").startswith("failed: ")
        return [item]
    today = _today(monkeypatch, hints)
    assert "apply@grants.example.org" in today[0]["attachment_hints"]["submission_emails"]
    assert today[0]["attachment_hints"]["unreadable_attachments"][0]["name"] == "broken.pdf"
    _guard(monkeypatch)
    assert hints() == today


def _ask_with_files(monkeypatch=None, change=None):
    class WithFiles(FakeGraph, file_check_mail.CheckMail):
        def __init__(self, msgs):
            FakeGraph.__init__(self, msgs)
            file_check_mail.CheckMail.__init__(self, msgs)

        def get_attachments(self, mid):
            super().get_attachments(mid)
            return _atts() if mid == MID2 else []

    msgs = _thread(officer_in_thread=False)
    msgs[1]["body"]["content"] = "The call is attached."
    msgs[1]["hasAttachments"] = True
    if change:
        change(msgs)
    chat = Chat("Apply by March 3.")
    out = mail_ask.ask("When is the call due?", conversation_id=CONV, graph=WithFiles(msgs),
                       chat=chat, cfg=rl.config())
    return out, chat.calls and chat.calls[0]["messages"]


@needs_reader
def test_the_mail_question_reads_the_same_files_with_no_reader_in_the_owner_process(env, monkeypatch,
                                                                                    sandboxed_host):
    today = _today(monkeypatch, _ask_with_files)
    assert "[Attachment call.pdf]" in today[1][1]["content"]
    _guard(monkeypatch)
    assert _ask_with_files() == today


def test_no_reader_library_loads_and_no_pdf_tool_starts_in_an_owner_process():
    """The owner process finds the library but never imports it, and never
    starts pdftotext itself, at whatever level this host reads."""
    code = ("import json, os, subprocess, sys\n"
            f"sys.path.insert(0, {str(ROOT / 'preprocessor')!r})\n"
            f"sys.path.insert(0, {str(ROOT / 'tests')!r})\n"
            "import mail_mediation\n"
            "os.environ[mail_mediation.OWNER_SIDE_ENV] = '1'\n"
            "started = []\n"
            "real = subprocess.Popen.__init__\n"
            "def spy(self, args, *a, **k):\n"
            "    started.append(os.path.basename(str(args[0])))\n"
            "    return real(self, args, *a, **k)\n"
            "subprocess.Popen.__init__ = spy\n"
            "import pdf_utils, pdf_child, mail_privacy\n"
            "from test_pdf_utils import _pdf_with_text\n"
            "t, s = pdf_utils.extract_text_from_pdf(_pdf_with_text('Room 3460'))\n"
            "print(json.dumps({'loaded': [m for m in ('pypdf', 'PyPDF2') if m in sys.modules],"
            " 'status': s, 'level': pdf_child.choose()['level'], 'started': started}))\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, EA_DIR=os.environ["EA_DIR"]))
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["loaded"] == [], r.stderr
    assert not {"pdftotext", "pdftohtml"} & set(out["started"]), out
    if out["level"] == pdf_child.NOT_READ:
        assert out["status"] == pdf_utils.NOT_READ
    elif out["level"] == pdf_child.SEPARATED or pdf_utils.HAS_PDF:
        assert out["status"] == pdf_utils.OK, r.stderr


# ── each path at each level, with no reader in the owner process ────

def _extraction():
    return mp.attachments_of({"id": "m1", "hasAttachments": True}, Graph())


def _hints(monkeypatch):
    import preprocess
    monkeypatch.setattr(preprocess, "graph", Graph())
    return preprocess.enrich_with_attachment_hints([{"has_attachments": True, "message_id": "m1"}])


@pytest.mark.parametrize("level", [pdf_child.SANDBOXED, pdf_child.SEPARATED])
def test_the_extraction_reads_through_the_level_its_process_chose(monkeypatch, level):
    calls = _level(monkeypatch, level)
    _guard(monkeypatch)
    atts, text = _extraction()
    assert [c[:2] for c in calls] == [(level, CALL), (level, FORM)]
    assert CALL_TEXT in text and FORM_TEXT in text
    assert all(c[2] == "" for c in calls)      # the resident may hold these only when the caller says so


@pytest.mark.parametrize("level", [pdf_child.SANDBOXED, pdf_child.SEPARATED])
def test_the_briefing_hints_read_through_the_level_their_process_chose(monkeypatch, level):
    calls = _level(monkeypatch, level)
    _guard(monkeypatch)
    hints = _hints(monkeypatch)[0]["attachment_hints"]
    assert [c[:2] for c in calls] == [(level, CALL), (level, FORM), (level, BROKEN)]
    assert sorted(hints["submission_emails"]) == ["apply@grants.example.org", "forms@dept.example.edu"]
    assert hints["unreadable_attachments"][0]["name"] == "broken.pdf"


@pytest.mark.parametrize("level", [pdf_child.SANDBOXED, pdf_child.SEPARATED])
def test_the_mail_question_reads_through_the_level_its_process_chose(env, monkeypatch, level):
    calls = _level(monkeypatch, level)
    _guard(monkeypatch)
    _out, messages = _ask_with_files()
    assert [c[:2] for c in calls] == [(level, CALL), (level, FORM)]
    assert CALL_TEXT in messages[1]["content"]


def test_at_not_read_each_path_reads_nothing_and_says_so(env, monkeypatch):
    """No reader runs, and the answer says the PDF was not read, never as
    if it held no text."""
    calls = _level(monkeypatch, pdf_child.NOT_READ)
    _guard(monkeypatch)
    atts, text = _extraction()
    assert calls == []
    assert [a.get("error") for a in atts] == [pdf_utils.NOT_READ_LINE] * 3
    assert text.count(f"({pdf_utils.NOT_READ_LINE})") == 3 and "[Attachment call.pdf]" in text
    hints = _hints(monkeypatch)[0]["attachment_hints"]
    assert [u["reason"] for u in hints["unreadable_attachments"]] == [pdf_utils.NOT_READ_LINE] * 3
    assert "submission_emails" not in hints
    _out, messages = _ask_with_files()
    assert f"[Attachment call.pdf]\n({pdf_utils.NOT_READ_LINE})" in messages[1]["content"]
    assert calls == []


# ── the assistant account reads only what the keep gate hands it ────

def test_the_separated_child_runs_as_the_assistant_only_for_files_it_may_hold(env, monkeypatch):
    calls = _level(monkeypatch, pdf_child.SEPARATED)
    _guard(monkeypatch)
    mp.attachments_of({"id": "m1", "hasAttachments": True}, Graph(), resident_ok=True)
    assert {c[2] for c in calls} == {"assistant-made-up"}
    calls.clear()
    mp.attachments_of({"id": "m1", "hasAttachments": True}, Graph(), resident_ok=False)
    assert {c[2] for c in calls} == {""}

    for may in (True, False):
        calls.clear()
        monkeypatch.setattr(mp, "message_files_reach_resident", lambda mid, **k: may)
        _hints(monkeypatch)
        assert {c[2] for c in calls} == {"assistant-made-up" if may else ""}
        calls.clear()
        _ask_with_files()
        assert {c[2] for c in calls} == {"assistant-made-up" if may else ""}

    # The assistant account is used only where the level found one.
    calls = _level(monkeypatch, pdf_child.SEPARATED, user="")
    mp.attachments_of({"id": "m1", "hasAttachments": True}, Graph(), resident_ok=True)
    assert {c[2] for c in calls} == {""}


def test_the_extraction_asks_the_keep_decision_whether_the_assistant_may_hold_the_files(env, monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def attachments_of(msg, graph, html="", *, resident_ok=False):
        seen["resident_ok"] = resident_ok
        raise Stop

    monkeypatch.setattr(mp, "attachments_of", attachments_of)
    msg = {"id": "m1", "conversationId": CONV, "hasAttachments": True, "subject": "Call",
           "from": {"emailAddress": {"address": "sam.organizer@consortium.example.org"}}}
    for kept, want in ((True, False), (False, True)):
        monkeypatch.setattr(mp, "keep_decision", lambda *a, **k: ({}, {
            "level": "full", "reason": "", "rule": "", "files_kept": kept}))
        for level in (pdf_child.SEPARATED, pdf_child.SANDBOXED):
            _level(monkeypatch, level)
            for thread in ([], [_older(OFFICER)], [_older(ORGANIZER, quotes=OFFICER)]):
                box = file_check_mail.install(monkeypatch, mp, [msg, *thread])
                box.get_message_full = lambda mid: {"body": {"contentType": "text", "content": "See the call."}}
                with pytest.raises(Stop):
                    mp.process(msg, graph=box, cfg=rl.config())
                assert box.calls == [], "asked when there is a PDF, not before"
                assert seen["resident_ok"]() is (want and level == pdf_child.SEPARATED and not thread)
                assert bool(box.calls) is (want and level == pdf_child.SEPARATED)


def _older(frm, quotes=""):
    text = f"FYI\n\nFrom: Made Up <{quotes}>\nSent: Monday\n\nThe call." if quotes else "The call."
    return {"id": "m0", "conversationId": CONV, "subject": "Call", "receivedDateTime": "2026-11-01T16:00:00Z",
            "isDraft": False, "from": {"emailAddress": {"address": frm}},
            "body": {"contentType": "text", "content": text}}


def test_the_mail_question_asks_the_gates_own_decision_for_the_assistant_account(env, monkeypatch):
    calls = _level(monkeypatch, pdf_child.SEPARATED)
    _guard(monkeypatch)
    _ask_with_files()
    assert {c[2] for c in calls} == {"assistant-made-up"}
    calls.clear()
    monkeypatch.setattr(mp, "_FILE_THREADS", {})
    out, asked = _ask_with_files(change=lambda msgs: msgs[1].update(
        bccRecipients=[{"emailAddress": {"address": OFFICER}}]))
    assert out["error"] == mail_ask.LOCAL_REFUSAL and not asked and calls == []


def test_a_mail_question_about_a_thread_that_quotes_a_kept_person_reads_no_file(env, monkeypatch):
    calls = _level(monkeypatch, pdf_child.SEPARATED)
    _guard(monkeypatch)
    quoting = _older(ORGANIZER, quotes=OFFICER)["body"]["content"]
    out, asked = _ask_with_files(change=lambda msgs: msgs[2]["body"].update(content=quoting))
    assert out["error"] == mail_ask.LOCAL_REFUSAL and not asked and calls == []


def test_the_assistant_account_is_asked_about_once_for_a_message():
    asked = []
    mp.attachments_of({"id": "m1", "hasAttachments": True}, Graph(), resident_ok=lambda: asked.append(1) or False)
    assert asked == [1]
    mp.attachments_of({"id": "m1", "hasAttachments": False}, Graph(), resident_ok=lambda: asked.append(1))
    assert asked == [1]


def test_files_reach_the_assistant_as_the_keep_gate_hands_them(env, monkeypatch):
    cfg = rl.config()
    assert rl.enforcing("mail", cfg)
    assert mp.files_reach_resident({"files_kept": False}, cfg) is True
    assert mp.files_reach_resident({"files_kept": True}, cfg) is False
    assert mp.files_reach_resident({}, cfg) is False
    assert mp.files_reach_resident(["not a decision"], cfg) is False
    off = dict(cfg, mail="off")
    assert mp.files_reach_resident({"files_kept": True}, off) is True

    rec = {"id": "m1", "from": "sam.organizer@consortium.example.org"}
    monkeypatch.setattr(mp, "load_index", lambda: {"by_id": {"m1": rec}, "by_conv": {}, "by_key": {}})
    mail = [{"id": mid, "conversationId": f"c-{mid}", "subject": "Call", "receivedDateTime": "2026-11-03T16:00:00Z",
             "from": {"emailAddress": {"address": "sam.organizer@consortium.example.org"}}}
            for mid in ("m1", "m-unread")]
    file_check_mail.install(monkeypatch, mp, mail)
    for kept in (True, False):
        monkeypatch.setattr(mp, "decision_of", lambda r, **k: {"level": "full", "reason": "", "files_kept": kept})
        assert mp.message_files_reach_resident("m1") is (not kept)
    assert mp.message_files_reach_resident("m-unread") is True      # no record: the message itself decides
    assert mp.message_files_reach_resident("m-unknown") is False    # nothing to decide it from
    assert mp.message_files_reach_resident("") is False
    assert mp.message_files_reach_resident("m1", cfg=off) is True

    def broken():
        raise OSError("made up")
    monkeypatch.setattr(mp, "load_index", broken)
    assert mp.message_files_reach_resident("m1") is False


# ── the level: chosen before a byte leaves, closed on any error ─────

@pytest.mark.parametrize("word, whole", [
    ("landlock-8+seccomp", True), ("landlock-1+seccomp", True), ("sandbox-exec", True),
    ("sandbox-exec+unbounded-as", True), ("landlock-6+seccomp+unbounded-core", True),
    ("no-landlock+seccomp", False), ("landlock-8+no-seccomp", False), ("landlock-8", False),
    ("seccomp", False), ("no-sandbox-exec", False), ("no-sandbox", False), ("", False),
    ("landlock-x+seccomp", False), ("sandbox-exec+no-seccomp", False),
])
def test_only_the_whole_sandbox_counts_as_sandboxed(word, whole):
    assert pdf_child.full(word) is whole


def _choice(monkeypatch, probe, tool="/usr/bin/pdftotext", user="assistant-made-up"):
    probes = []

    def fake_probe():
        probes.append(1)
        if isinstance(probe, BaseException):
            raise probe
        return probe

    def fake_tool():
        if isinstance(tool, BaseException):
            raise tool
        return tool

    def fake_user(t):
        if isinstance(user, BaseException):
            raise user
        return user
    monkeypatch.setattr(pdf_child, "_probe", fake_probe)
    monkeypatch.setattr(pdf_fallback, "tool", fake_tool)
    monkeypatch.setattr(pdf_fallback, "resident_user", fake_user)
    return probes


def test_the_level_follows_the_sandbox_then_the_tool(monkeypatch):
    _choice(monkeypatch, FULL)
    assert pdf_child.choose(refresh=True)["level"] == pdf_child.SANDBOXED
    _choice(monkeypatch, "no-landlock+seccomp")
    c = pdf_child.choose(refresh=True)
    assert (c["level"], c["tool"], c["user"]) == (pdf_child.SEPARATED, "/usr/bin/pdftotext", "assistant-made-up")
    _choice(monkeypatch, "no-sandbox-exec", user="")
    c = pdf_child.choose(refresh=True)
    assert (c["level"], c["user"]) == (pdf_child.SEPARATED, "")
    _choice(monkeypatch, "no-landlock+no-seccomp", tool="")
    c = pdf_child.choose(refresh=True)
    assert c["level"] == pdf_child.NOT_READ and "no pdftotext" in c["why"]


@pytest.mark.parametrize("probe, tool, user", [
    (pdf_child.ProbeError("the sandbox check gave no valid answer (exit 1)"), "/usr/bin/pdftotext", "u"),
    (RuntimeError("made up"), "/usr/bin/pdftotext", "u"),
    ("no-landlock+seccomp", OSError("made up"), "u"),
    ("no-landlock+seccomp", "/usr/bin/pdftotext", ValueError("made up")),
    ("not a word!", "/usr/bin/pdftotext", "u"),
])
def test_any_error_in_choosing_the_level_reads_nothing(monkeypatch, probe, tool, user):
    _choice(monkeypatch, probe, tool, user)
    if probe == "not a word!":
        monkeypatch.setattr(pdf_child, "_choose", lambda: {"level": "made-up"})
    c = pdf_child.choose(refresh=True)
    assert c["level"] == pdf_child.NOT_READ and c["why"]

    def ran(*a, **k):
        raise AssertionError("a reader ran at not-read")
    monkeypatch.setattr(pdf_child, "read_sandboxed", ran)
    monkeypatch.setattr(pdf_fallback, "read", ran)
    assert pdf_child.extract(CALL, 6, resident_ok=True) == ("", pdf_utils.NOT_READ)


def test_the_level_is_chosen_once_per_process(monkeypatch):
    probes = _choice(monkeypatch, FULL)
    read = []
    monkeypatch.setattr(pdf_child, "read_sandboxed",
                        lambda data, max_pages=10, runner=None: read.append(data) or ("x", "ok"))
    for _ in range(3):
        pdf_child.extract(CALL, 6)
    assert len(probes) == 1 and len(read) == 3
    pdf_child.choose(refresh=True)
    assert len(probes) == 2
    # A long-running process chooses again after the hour.
    monkeypatch.setattr(pdf_child, "_CHOICE_AT", time.monotonic() - pdf_child.CHOICE_TTL_S - 1)
    pdf_child.extract(CALL, 6)
    assert len(probes) == 3


def test_the_probe_reads_no_pdf_and_gets_nothing_of_the_owner(monkeypatch):
    """The level comes from a child that never saw a byte of mail, so a
    PDF cannot answer for it (no child that parsed one picks a weaker
    level for its own bytes)."""
    seen = {}

    def run(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return SimpleNamespace(returncode=0, stdout=b"landlock-8+seccomp\n", stderr=b"")
    monkeypatch.setenv("EA_MADE_UP_TOKEN", "not-a-real-token")
    monkeypatch.setattr(pdf_child.subprocess, "run", run)
    assert pdf_child._probe() == FULL
    assert seen["cmd"][-1] == "--confined" and "input" not in seen
    assert seen["env"] == pdf_child.ENV and seen["cwd"] == "/" and seen["close_fds"] is True


@pytest.mark.parametrize("answer", [
    SimpleNamespace(returncode=1, stdout=b"landlock-8+seccomp\n", stderr=b"boom"),
    SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
    SimpleNamespace(returncode=0, stdout=b"landlock 8 and seccomp\n", stderr=b""),
])
def test_a_probe_with_no_clean_answer_is_an_error(monkeypatch, answer):
    monkeypatch.setattr(pdf_child.subprocess, "run", lambda cmd, **kw: answer)
    with pytest.raises(pdf_child.ProbeError):
        pdf_child._probe()
    assert pdf_child.choose(refresh=True)["level"] == pdf_child.NOT_READ


def test_a_child_that_cannot_confine_itself_reads_nothing(monkeypatch, capsys):
    monkeypatch.setattr(pdf_child, "confine", lambda: "no-landlock+seccomp")
    monkeypatch.setattr(pdf_utils, "load_readers", lambda: None)

    class Unread:
        def read(self, *a):
            raise AssertionError("the child read the PDF")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=Unread()))
    assert pdf_child.child(1) == 3
    assert "not confined" in capsys.readouterr().err


# ── what was used: one line, and the record the status light reads ──

def test_a_weaker_level_is_logged_once_and_recorded(monkeypatch, capsys, tmp_path):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    _level(monkeypatch, pdf_child.SEPARATED)
    pdf_child.extract(CALL, 6)
    pdf_child.extract(FORM, 6)
    err = capsys.readouterr().err
    assert err.count("no sandbox on this computer") == 1 and "owner:nnp+seccomp" in err
    rec = pdf_child.recorded(json.loads(owner_trust.read_owner_file(private / pdf_child.RECORD)))
    assert (rec["level"], rec["how"]) == (pdf_child.SEPARATED, "owner:nnp+seccomp")

    monkeypatch.setattr(pdf_child, "_USED", set())
    _level(monkeypatch, pdf_child.NOT_READ)
    pdf_child.extract(CALL, 6)
    assert "the PDF was not read on this computer" in capsys.readouterr().err
    rec2 = pdf_child.recorded(json.loads(owner_trust.read_owner_file(private / pdf_child.RECORD)))
    assert rec2["level"] == pdf_child.NOT_READ and rec2["since"] >= rec["since"]


def test_the_record_keeps_since_for_a_level_and_writes_again_only_after_an_hour():
    t = 1_800_000_000.0
    first = pdf_child._recorded_text("", pdf_child.SEPARATED, "owner:nnp+seccomp", t)
    assert pdf_child._recorded_text(first, pdf_child.SEPARATED, "owner:nnp+seccomp", t + 60) is None
    later = pdf_child._recorded_text(first, pdf_child.SEPARATED, "owner:nnp+seccomp", t + 4000)
    assert json.loads(later)["since"] == t and json.loads(later)["last"] == t + 4000
    other = pdf_child._recorded_text(first, pdf_child.SEPARATED, "assistant:nnp+seccomp", t + 60)
    assert json.loads(other)["since"] == t
    back = pdf_child._recorded_text(other, pdf_child.SANDBOXED, FULL, t + 120)
    assert json.loads(back)["since"] == t + 120
    assert pdf_child._recorded_text("not json", pdf_child.NOT_READ, "none", t)


@pytest.mark.parametrize("doc", [
    None, [], {"version": 2, "level": "separated", "how": "x", "since": 1, "last": 1},
    {"version": 1, "level": "made-up", "how": "x", "since": 1, "last": 1},
    {"version": 1, "level": "separated", "how": "Bad How!", "since": 1, "last": 1},
    {"version": 1, "level": "separated", "how": "x", "since": "soon", "last": 1},
    {"version": 1, "level": "separated", "how": "x", "since": True, "last": 1},
])
def test_a_record_that_is_not_one_is_none(doc):
    assert pdf_child.recorded(doc) is None


def test_the_check_names_the_level(monkeypatch, capsys):
    _choice(monkeypatch, FULL)
    assert pdf_child.main(["--check"]) == 0
    assert capsys.readouterr().out.strip() == f"sandboxed ({FULL})"
    _choice(monkeypatch, "no-landlock+seccomp")
    monkeypatch.setattr(pdf_fallback, "probe", lambda user="", runner=None: "nnp+seccomp")
    pdf_child.main(["--check"])
    out = capsys.readouterr().out
    assert out.startswith("separated fallback: no sandbox here (no-landlock+seccomp)")
    assert "as the assistant account (assistant-made-up)" in out and "nnp+seccomp" in out
    _choice(monkeypatch, "no-sandbox-exec", tool="")
    pdf_child.main(["--check"])
    assert capsys.readouterr().out.startswith("not read: no sandbox here and no pdftotext")


# ── the child ────────────────────────────────────────────────────────

@needs_reader
def test_the_child_reads_a_pdf_and_says_why_it_could_not(sandboxed_host):
    text, status = pdf_child.read_sandboxed(CALL, 6)
    assert status == pdf_utils.OK and "apply@grants.example.org" in text
    text, status = pdf_child.read_sandboxed(BROKEN, 6)
    assert text == "" and status.startswith("failed:")


def test_the_child_starts_with_nothing_of_the_owner(monkeypatch):
    seen = {}

    def runner(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return SimpleNamespace(returncode=0, stderr=b"", stdout=pdf_child.FRAME + json.dumps(
            {"status": "ok", "bytes": 5, "confined": FULL}).encode() + b"\nhello")
    monkeypatch.setenv("EA_MADE_UP_TOKEN", "not-a-real-token")
    assert pdf_child.read_sandboxed(CALL, 6, runner=runner) == ("hello", "ok")
    assert seen["env"] == pdf_child.ENV and "EA_MADE_UP_TOKEN" not in seen["env"]
    assert seen["cwd"] == "/" and seen["close_fds"] is True and seen["input"] == CALL
    assert seen["timeout"] == pdf_child.TIMEOUT_S and seen["cap"] == pdf_child.MAX_FRAME_BYTES
    assert seen["cmd"][-5:] == ["-I", "-B", str(Path(pdf_child.__file__).resolve()), "--child", "6"]


def _frame(meta: dict, body: bytes) -> bytes:
    return pdf_child.FRAME + json.dumps(meta).encode() + b"\n" + body


@pytest.mark.parametrize("rc, out", [
    (1, _frame({"status": "ok", "bytes": 2, "confined": "x"}, b"hi")),          # an exit that is not clean
    (0, b"hi"),                                                                  # no frame
    (0, _frame({"status": "ok", "bytes": 3, "confined": "x"}, b"hi")),          # a length it does not hold
    (0, _frame({"status": "ok", "bytes": 2, "confined": "x", "more": 1}, b"hi")),  # a field more
    (0, _frame({"status": "ok", "bytes": 2, "confined": "x y"}, b"hi")),        # a word it may not say
    (0, _frame({"status": "done", "bytes": 2, "confined": "x"}, b"hi")),        # a status pdf_utils never gives
    (0, _frame({"status": "failed: a\nb", "bytes": 0, "confined": "x"}, b"")),   # a reason with a line break
    (0, _frame({"status": "ok", "bytes": 0, "confined": "x"}, b"")),            # ok with no text
    (0, _frame({"status": "empty", "bytes": 2, "confined": "x"}, b"hi")),       # empty with text
    (0, _frame({"status": "ok", "bytes": 2, "confined": "x"}, b"\xff\xfe")),    # not UTF-8
    (0, _frame({"status": "ok", "bytes": pdf_child.MAX_TEXT_BYTES + 1, "confined": "x"},
               b"a" * (pdf_child.MAX_TEXT_BYTES + 1))),                          # too long
])
def test_the_owner_takes_only_a_clean_bounded_frame(rc, out):
    def runner(cmd, **kw):
        return SimpleNamespace(returncode=rc, stdout=out, stderr=b"")
    text, status = pdf_child.read_sandboxed(CALL, 6, runner=runner)
    assert text == "" and status.startswith("failed: the PDF reader gave no valid answer")


def test_the_owner_takes_no_text_from_a_child_that_was_not_confined():
    def runner(cmd, **kw):
        return SimpleNamespace(returncode=0, stderr=b"", stdout=_frame(
            {"status": "ok", "bytes": 2, "confined": "no-landlock+seccomp"}, b"hi"))
    assert pdf_child.read_sandboxed(CALL, 6, runner=runner) == (
        "", "failed: the PDF reader was not confined (no-landlock+seccomp)")


def test_a_child_that_hangs_floods_or_cannot_start_is_a_failed_read():
    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    def gone(cmd, **kw):
        raise FileNotFoundError(cmd[0])

    def capped(problem):
        return lambda cmd, **kw: SimpleNamespace(returncode=-9, stdout=b"PDFTEXT-OK ", stderr=b"", problem=problem)
    want = f"failed: the PDF reader ran past {pdf_child.TIMEOUT_S} s"
    assert pdf_child.read_sandboxed(CALL, 6, runner=slow) == ("", want)
    assert pdf_child.read_sandboxed(CALL, 6, runner=capped("timeout")) == ("", want)
    assert pdf_child.read_sandboxed(CALL, 6, runner=gone)[1].startswith("failed: the PDF reader did not start")
    assert pdf_child.read_sandboxed(CALL, 6, runner=capped("start: FileNotFoundError"))[1] == (
        "failed: the PDF reader did not start (FileNotFoundError)")
    assert pdf_child.read_sandboxed(CALL, 6, runner=capped("flood"))[1] == (
        "failed: the PDF reader gave no valid answer (its answer ran past the bound)")
    assert pdf_child.extract(b"x" * (pdf_child.MAX_INPUT_BYTES + 1), 6) == (
        "", "failed: the PDF is too large to read")


# ── the memory bound on macOS (#847) ─────────────────────────────────

SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


def test_the_watch_ends_a_child_past_its_bound_and_the_read_fails(monkeypatch):
    """macOS refuses RLIMIT_AS, so the owner watches the child's memory and
    ends its process group past the bound. A reader that says the child
    holds twice the bound stands in for a child that grew; on a Mac the
    next test grows a real one."""
    monkeypatch.setattr(pdf_child, "_watch_here", lambda: True)
    monkeypatch.setattr(pdf_child, "group_memory", lambda pid: 2 * pdf_child.MEMORY_BYTES)
    monkeypatch.setattr(pdf_child, "command", lambda max_pages: list(SLEEPER))
    started = time.monotonic()
    assert pdf_child.read_sandboxed(CALL, 6) == ("", pdf_child.MEMORY_FAILED)
    assert time.monotonic() - started < 10
    # Under the bound, or with nothing read, the watch lets the child run.
    assert pdf_child.memory_watch(bound=100, reader=lambda pid: 100)(1) == ""
    assert pdf_child.memory_watch(bound=100, reader=lambda pid: None)(1) == ""
    assert pdf_child.memory_watch(bound=100, reader=lambda pid: 101)(1) == "memory"


def test_the_watch_runs_only_where_the_kernel_holds_no_limit(monkeypatch):
    seen = {}

    def runner(cmd, **kw):
        seen.update(kw)
        return SimpleNamespace(returncode=0, stderr=b"", stdout=_frame(
            {"status": "ok", "bytes": 2, "confined": FULL}, b"hi"))
    pdf_child.read_sandboxed(CALL, 6, runner=runner)
    assert ("watch" in seen) is (sys.platform == "darwin")
    monkeypatch.setattr(pdf_child, "_watch_here", lambda: False)
    seen.clear()
    pdf_child.read_sandboxed(CALL, 6, runner=runner)
    assert "watch" not in seen
    assert pdf_child.watches_memory() is (sys.platform == "darwin")


@pytest.mark.parametrize("word, held", [
    ("sandbox-exec+unbounded-as", "sandbox-exec+rss-watch"),
    ("sandbox-exec+unbounded-as.cpu", "sandbox-exec+unbounded-cpu+rss-watch"),
    ("sandbox-exec", "sandbox-exec"),
    ("landlock-8+seccomp", "landlock-8+seccomp"),
    ("no-sandbox-exec+unbounded-as", "no-sandbox-exec+rss-watch"),
])
def test_the_word_names_the_watch_in_place_of_the_refused_limit(word, held):
    assert pdf_child.with_watch(word) == held
    assert pdf_child.full(held) is pdf_child.full(word)


def test_the_level_names_the_watch_where_the_owner_watches(monkeypatch, capsys):
    _choice(monkeypatch, "sandbox-exec+unbounded-as")
    monkeypatch.setattr(pdf_child, "watches_memory", lambda: True)
    assert pdf_child.main(["--check"]) == 0
    assert capsys.readouterr().out.strip() == "sandboxed (sandbox-exec+rss-watch)"
    monkeypatch.setattr(pdf_child, "watches_memory", lambda: False)
    pdf_child.main(["--check"])
    assert capsys.readouterr().out.strip() == "sandboxed (sandbox-exec+unbounded-as)"


GROW = "import sys, time; x = b'x' * (int(sys.argv[1]) << 20); time.sleep(30)"


@pytest.mark.skipif(sys.platform != "darwin", reason="the memory watch is macOS's")
@pytest.mark.parametrize("via_grandchild", [False, True])
def test_on_macos_a_child_that_grows_past_the_bound_is_ended(monkeypatch, via_grandchild):
    """A stand-in child writes 600 MB under a 200 MB bound; the read fails
    with the memory status within seconds. A child that leaves the growing
    to a program it starts is ended too: the watch adds up the group."""
    grow = [sys.executable, "-c", GROW, "600"]
    cmd = ([sys.executable, "-c", "import subprocess, sys; subprocess.run(sys.argv[1:])", *grow]
           if via_grandchild else grow)
    monkeypatch.setattr(pdf_child, "MEMORY_BYTES", 200 << 20)
    monkeypatch.setattr(pdf_child, "command", lambda max_pages: list(cmd))
    started = time.monotonic()
    assert pdf_child.read_sandboxed(CALL, 6) == ("", pdf_child.MEMORY_FAILED)
    assert time.monotonic() - started < 20


@pytest.mark.skipif(sys.platform != "darwin", reason="libproc is macOS's")
def test_on_macos_the_owner_reads_a_childs_memory_without_privilege():
    p = subprocess.Popen([sys.executable, "-c", GROW, "300"], start_new_session=True)
    try:
        deadline = time.monotonic() + 20
        used = 0
        while time.monotonic() < deadline and used < (300 << 20):
            used = pdf_child.group_memory(p.pid) or 0
            time.sleep(0.2)
        assert used >= 300 << 20
        assert p.pid in pdf_child.group_pids(p.pid)
        assert pdf_child.process_memory(p.pid) >= 300 << 20
    finally:
        p.kill()
        p.wait()


CPU_SPIN = r"""
import sys
sys.path.insert(0, {here!r})
import pdf_child
pdf_child.CPU_SECONDS = 1
pdf_child.confine()
while True:
    pass
"""


def test_the_cpu_bound_ends_a_child_that_spins():
    """RLIMIT_CPU holds on Linux and on macOS: the kernel ends a child past
    its CPU time (SIGXCPU, or SIGKILL at the hard limit)."""
    import signal
    r = subprocess.run([sys.executable, "-I", "-c", CPU_SPIN.format(here=str(ROOT / "preprocessor"))],
                       capture_output=True, timeout=60, cwd="/")
    assert r.returncode in (-signal.SIGXCPU, -signal.SIGKILL), r


PROBE = r"""
import json, os, resource, socket, sys
sys.path.insert(0, {here!r})
import pdf_child
confined = pdf_child.confine()
out = {{"confined": confined, "limits": {{n: resource.getrlimit(getattr(resource, n))[0]
                                       for n in ("RLIMIT_CPU", "RLIMIT_NOFILE", "RLIMIT_FSIZE")}}}}
def tried(fn):
    try:
        fn()
        return "done"
    except OSError:
        return "refused"
out["read_secret"] = tried(lambda: open({secret!r}).read())
out["write"] = tried(lambda: open({written!r}, "w").write("x"))
out["unix_socket"] = tried(lambda: socket.socket(socket.AF_UNIX).connect({sock!r}))
out["tcp"] = tried(lambda: socket.create_connection(("127.0.0.1", {port}), timeout=5))
out["read_code"] = tried(lambda: open({code!r}).read())
sys.stdout.write(json.dumps(out))
"""


def test_the_child_reads_and_writes_nothing_of_the_owner_and_opens_no_socket(tmp_path):
    """A folder of the owner's (here, the test's own temp folder) stands in
    for the private folder and the token files, a listening Unix socket in
    it for the mail gate, and a listening local port for the network: an
    unconfined child reaches all three."""
    import shutil
    import socket
    secret = tmp_path / "token.json"
    secret.write_text("made-up")
    short = Path(tempfile.mkdtemp(prefix="pc-", dir="/tmp"))   # a Unix socket path stays short
    gate = socket.socket(socket.AF_UNIX)
    gate.bind(str(short / "g.sock"))
    gate.listen(1)
    port = socket.socket()
    port.bind(("127.0.0.1", 0))
    port.listen(1)
    code = PROBE.format(here=str(ROOT / "preprocessor"), secret=str(secret),
                        written=str(tmp_path / "out.txt"), sock=str(short / "g.sock"),
                        port=port.getsockname()[1],
                        code=str(ROOT / "preprocessor" / "pdf_utils.py"))
    cmd = pdf_child.command(1)[:-3] + ["-c", code]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd="/",
                           env=dict(pdf_child.ENV, PATH=host_tools.guard() + os.pathsep + pdf_child.ENV["PATH"]))
    finally:
        gate.close()
        port.close()
        shutil.rmtree(short, ignore_errors=True)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["limits"] == {"RLIMIT_CPU": pdf_child.CPU_SECONDS, "RLIMIT_NOFILE": pdf_child.OPEN_FILES,
                             "RLIMIT_FSIZE": 0}
    assert out["read_code"] == "done"
    if sys.platform.startswith("linux"):
        if "no-landlock" in out["confined"]:
            pytest.skip(f"this kernel offers no Landlock ({out['confined']})")
        assert out["confined"].startswith("landlock-") and "+seccomp" in out["confined"], out
    elif sys.platform == "darwin":
        assert out["confined"].startswith("sandbox-exec"), out
    else:
        pytest.skip(f"no confinement on {sys.platform}")
    assert pdf_child.full(out["confined"])
    assert out["read_secret"] == "refused" and out["write"] == "refused", out
    assert out["unix_socket"] == "refused" and out["tcp"] == "refused", out
    assert not (tmp_path / "out.txt").exists()


def test_the_mac_profile_keeps_homebrews_service_data_out():
    """On the test Mac the profile read all of /opt/homebrew, var/ and etc/
    included: the data and settings of the services Homebrew runs for the
    owner (there, an agent's settings). Linux reads /etc only for the files
    it names. Now var/ and etc/ are denied after the grants (but etc/fonts
    and etc/poppler, as /etc/fonts and /etc/poppler on Linux)."""
    prof = pdf_child._sbpl(["/made/up/python"])
    deny = prof.index("(deny process-exec file-read*")
    assert prof.index("(allow file-read*") < deny < prof.index('(subpath "/opt/homebrew/etc/fonts")')
    for prefix in pdf_child.BREW_PREFIXES:
        for d in ("var", "etc"):
            assert f'(subpath "{prefix}/{d}")' in prof[deny:]
    assert prof.rstrip().endswith("(deny network*)")


@pytest.mark.skipif(not os.path.exists(pdf_child.SANDBOX_EXEC), reason="sandbox-exec is macOS's")
def test_on_macos_the_child_reads_a_prefix_but_not_its_var_or_etc(tmp_path):
    """The profile, built for a made-up Homebrew prefix, run by sandbox-exec."""
    brew = tmp_path / "brew"
    files = {"Cellar/tool/lib.txt": True, "var/db/data.txt": False, "etc/agent.cfg": False,
             "etc/fonts/fonts.conf": True}
    for rel in files:
        (brew / rel).parent.mkdir(parents=True, exist_ok=True)
        (brew / rel).write_text("made-up\n")
    real = os.path.realpath(brew)
    prof = pdf_child._sbpl(pdf_child._python_dirs(), brew_prefixes=(real,))
    for rel, readable in files.items():
        r = subprocess.run([pdf_child.SANDBOX_EXEC, "-p", prof, "/bin/cat", f"{real}/{rel}"],
                           capture_output=True, text=True)
        assert (r.returncode == 0) is readable, (rel, r.stderr)


@pytest.mark.skipif(not os.path.exists(pdf_child.SANDBOX_EXEC), reason="sandbox-exec is macOS's")
def test_on_macos_the_level_is_sandboxed():
    """A Mac as it ships has sandbox-exec, so it reads in the sandbox, and
    the owner's watch holds the memory bound the kernel refuses."""
    c = pdf_child.choose(refresh=True)
    assert c["level"] == pdf_child.SANDBOXED and c["confined"].startswith("sandbox-exec"), c
    assert "rss-watch" in c["confined"].split("+") and "unbounded-as" not in c["confined"], c
