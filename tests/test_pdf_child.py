"""A sender's PDF is read in a confined child of an owner process (#662).

The mail extraction (mail_privacy.attachments_of), the mail question
(`mail_actions.py ask`) and the preprocessor's attachment hints read the
text of a sender's PDF in owner processes, and they read kept mail, whose
files never go to the resident. No PDF reader runs in those processes: a
guard fails the test if one runs in this (owner) process, and the answers
are today's for the same files. The child starts with an empty
environment, bounds itself, and on Linux with Landlock and seccomp (macOS:
sandbox-exec) reads nothing outside the system and the Python folders,
writes nothing and opens no socket. The owner takes from it only a clean,
bounded frame of UTF-8 text. Made-up files and addresses only.
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("EA_DIR", tempfile.mkdtemp(prefix="ea-test-pdfchild-"))

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import host_tools  # noqa: E402
import mail_ask  # noqa: E402
import mail_privacy as mp  # noqa: E402
import pdf_child  # noqa: E402
import pdf_utils  # noqa: E402
import remote_llm as rl  # noqa: E402
from test_mail_ask import CONV, MID2, Chat, FakeGraph, _thread, env  # noqa: E402,F401
from test_pdf_utils import _pdf_with_text  # noqa: E402

CALL = _pdf_with_text("Submit your application to apply@grants.example.org no later than March 3, 2027.")
FORM = _pdf_with_text("Return the form to forms@dept.example.edu.")
BROKEN = b"not a pdf"
FILES = [("call.pdf", CALL), ("form.pdf", FORM), ("broken.pdf", BROKEN)]

needs_reader = pytest.mark.skipif(not pdf_utils.HAS_PDF, reason="no PDF reader on this host")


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
    in it fails the test."""
    def ran(*a, **k):
        raise AssertionError("a PDF reader ran in the owner process")
    monkeypatch.setattr(pdf_utils, "_owner_process", lambda: True)
    for name in ("extract_here", "_extract_with_library", "_extract_with_pdftotext", "load_readers"):
        monkeypatch.setattr(pdf_utils, name, ran)


# ── no reader where the token is; the same answers ───────────────────

@needs_reader
def test_the_extraction_reads_the_same_text_with_no_reader_in_the_owner_process(monkeypatch):
    msg = {"id": "m1", "hasAttachments": True}
    today = _today(monkeypatch, lambda: mp.attachments_of(msg, Graph()))
    assert "apply@grants.example.org" in today[1] and "forms@dept.example.edu" in today[1]
    _guard(monkeypatch)
    assert mp.attachments_of(msg, Graph()) == today


@needs_reader
def test_the_briefing_hints_are_the_same_with_no_reader_in_the_owner_process(monkeypatch):
    import preprocess
    monkeypatch.setattr(preprocess, "graph", Graph())

    def hints():
        return preprocess.enrich_with_attachment_hints([{"has_attachments": True, "message_id": "m1"}])
    today = _today(monkeypatch, hints)
    assert "apply@grants.example.org" in today[0]["attachment_hints"]["submission_emails"]
    assert today[0]["attachment_hints"]["unreadable_attachments"][0]["name"] == "broken.pdf"
    _guard(monkeypatch)
    assert hints() == today


@needs_reader
def test_the_mail_question_reads_the_same_files_with_no_reader_in_the_owner_process(env, monkeypatch):
    class WithFiles(FakeGraph):
        def get_attachments(self, mid):
            super().get_attachments(mid)
            return _atts() if mid == MID2 else []

    def ask():
        msgs = _thread(officer_in_thread=False)
        msgs[1]["body"]["content"] = "The call is attached."
        msgs[1]["hasAttachments"] = True
        chat = Chat("Apply by March 3.")
        out = mail_ask.ask("When is the call due?", conversation_id=CONV, graph=WithFiles(msgs),
                           chat=chat, cfg=rl.config())
        return out, chat.calls[0]["messages"]
    today = _today(monkeypatch, ask)
    assert "[Attachment call.pdf]" in today[1][1]["content"]
    _guard(monkeypatch)
    assert ask() == today


def test_no_reader_library_loads_in_an_owner_process():
    """The owner process finds the library but never imports it."""
    code = ("import json, os, sys\n"
            f"sys.path.insert(0, {str(ROOT / 'preprocessor')!r})\n"
            f"sys.path.insert(0, {str(ROOT / 'tests')!r})\n"
            "import mail_mediation\n"
            "os.environ[mail_mediation.OWNER_SIDE_ENV] = '1'\n"
            "import pdf_utils, mail_privacy\n"
            "from test_pdf_utils import _pdf_with_text\n"
            "t, s = pdf_utils.extract_text_from_pdf(_pdf_with_text('Room 3460'))\n"
            "print(json.dumps({'loaded': [m for m in ('pypdf', 'PyPDF2') if m in sys.modules],"
            " 'status': s}))\n")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                       env=dict(os.environ, EA_DIR=os.environ["EA_DIR"]))
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["loaded"] == [], r.stderr
    if pdf_utils.HAS_PDF:
        assert out["status"] == pdf_utils.OK


# ── the child ────────────────────────────────────────────────────────

@needs_reader
def test_the_child_reads_a_pdf_and_says_why_it_could_not():
    text, status = pdf_child.extract(CALL, 6)
    assert status == pdf_utils.OK and "apply@grants.example.org" in text
    text, status = pdf_child.extract(BROKEN, 6)
    assert text == "" and status.startswith("failed:")


def test_the_child_starts_with_nothing_of_the_owner(monkeypatch):
    seen = {}

    def runner(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return SimpleNamespace(returncode=0, stderr=b"", stdout=pdf_child.FRAME + json.dumps(
            {"status": "ok", "bytes": 5, "confined": "landlock-8+seccomp"}).encode() + b"\nhello")
    monkeypatch.setenv("EA_MADE_UP_TOKEN", "not-a-real-token")
    assert pdf_child.extract(CALL, 6, runner=runner) == ("hello", "ok")
    assert seen["env"] == pdf_child.ENV and "EA_MADE_UP_TOKEN" not in seen["env"]
    assert seen["cwd"] == "/" and seen["close_fds"] is True and seen["input"] == CALL
    assert seen["timeout"] == pdf_child.TIMEOUT_S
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
    text, status = pdf_child.extract(CALL, 6, runner=runner)
    assert text == "" and status.startswith("failed: the PDF reader gave no valid answer")


def test_a_child_that_hangs_or_cannot_start_is_a_failed_read():
    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    def gone(cmd, **kw):
        raise FileNotFoundError(cmd[0])
    assert pdf_child.extract(CALL, 6, runner=slow) == ("", f"failed: the PDF reader ran past {pdf_child.TIMEOUT_S} s")
    assert pdf_child.extract(CALL, 6, runner=gone)[1].startswith("failed: the PDF reader did not start")
    assert pdf_child.extract(b"x" * (pdf_child.MAX_INPUT_BYTES + 1), 6, runner=gone) == (
        "", "failed: the PDF is too large to read")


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
