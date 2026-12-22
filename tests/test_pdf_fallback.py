"""The separated fallback: on a host with no sandbox, pdftotext reads a
sender's PDF in a separate, limited child of the owner process (#662).

What the child gets: a fixed environment with no owner variable, no
descriptor but its pipes, a private temporary folder it may not write to
and that is gone after the read, no_new_privs and no network where the
platform gives them without root, and bounds on memory, CPU time, file
size and processes. What the owner takes back: untrusted text, bounded in
size and time, with the child's own line saying what held. As the
assistant account, the child runs through sudo with only that environment.
Tool stand-ins (shell and Python scripts) play pdftotext: one that hangs,
one that spins, one that floods, one that reports what it can see. Made-up
files only; nothing here runs as another account.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import owner_trust  # noqa: E402
import pdf_child  # noqa: E402
import pdf_fallback as F  # noqa: E402
from test_pdf_utils import _pdf_with_text  # noqa: E402

CALL = _pdf_with_text("Submit your application to apply@grants.example.org no later than March 3, 2027.")
LINUX = sys.platform.startswith("linux")
# The Python stand-ins run this interpreter: macOS's /usr/bin/python3 is a
# launcher that starts the real one, which the process limit refuses.
PY = sys.executable or ""
needs_py = pytest.mark.skipif(not PY or " " in PY or len(PY) > 120,
                              reason="no interpreter path a script's first line can name")
needs_tool = pytest.mark.skipif(not F.tool(), reason="no pdftotext on this host")


def stand_in(tmp_path: Path, name: str, body: str) -> str:
    d = tmp_path / "tools"
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(body)
    p.chmod(0o755)
    return str(p)


# ── a real read ──────────────────────────────────────────────────────

@needs_tool
def test_pdftotext_reads_a_pdf_and_says_why_it_could_not():
    text, status, how = F.read(CALL, 6, tool_path=F.tool())
    assert status == "ok" and "apply@grants.example.org" in text
    assert how and F._HOW.fullmatch(how)
    text, status, _how = F.read(b"not a pdf", 6, tool_path=F.tool())
    assert text == "" and status.startswith("failed: pdftotext could not read the PDF")
    assert F.read(CALL, 6, tool_path="") == ("", "failed: no pdftotext on this computer", "")


# ── what the child gets ──────────────────────────────────────────────

SEES = r'''#!PYTHON -I
import json, os, resource, socket, sys
data = sys.stdin.buffer.read()
out = {"env": dict(os.environ), "cwd": os.getcwd(), "args": sys.argv[1:], "stdin": len(data)}
fds = []
for name in os.listdir("/dev/fd"):
    try:
        st = os.fstat(int(name))
        fds.append([int(name), st.st_dev, st.st_ino])
    except (OSError, ValueError):
        pass
out["fds"] = fds
tmp = os.environ.get("TMPDIR", "")
out["tmp_mode"] = oct(os.stat(tmp).st_mode & 0o777) if tmp else ""
def tried(fn):
    try:
        fn()
        return "done"
    except OSError:
        return "refused"
out["write"] = tried(lambda: os.write(os.open(os.path.join(tmp, "x"), os.O_WRONLY | os.O_CREAT), b"0123456789"))
out["socket"] = tried(lambda: socket.socket(socket.AF_INET).close())
out["tcp"] = tried(lambda: socket.create_connection(("127.0.0.1", PORT), timeout=3).close())
out["limits"] = {n: resource.getrlimit(getattr(resource, "RLIMIT_" + n.upper()))[0]
                 for n in ("cpu", "fsize", "nofile", "nproc", "core")}
out["nnp"] = ""
try:
    for line in open("/proc/self/status"):
        if line.startswith("NoNewPrivs:"):
            out["nnp"] = line.split()[1]
except OSError:
    pass
sys.stdout.write(json.dumps(out))
'''


@needs_py
def test_the_child_gets_no_secret_no_token_path_and_no_descriptor_of_the_owner(tmp_path, monkeypatch):
    private = tmp_path / ".ea-private"
    private.mkdir(mode=0o700)
    cache = private / "auth" / "made-up-token-cache.json"
    cache.parent.mkdir()
    cache.write_text('{"made": "up"}')
    secrets = {"EA_MADE_UP_TOKEN": "not-a-real-token-0123456789",
               "MSAL_TOKEN_CACHE": str(cache), "EA_PRIVATE_DIR": str(private),
               "GRAPH_ACCESS_TOKEN": "made-up-access-token", "SSH_AUTH_SOCK": str(tmp_path / "agent.sock")}
    for k, v in secrets.items():
        monkeypatch.setenv(k, v)
    marker = os.open(cache, os.O_RDONLY)
    os.set_inheritable(marker, True)
    listen = socket.socket()
    listen.bind(("127.0.0.1", 0))
    listen.listen(1)
    tool = stand_in(tmp_path, "sees", SEES.replace("PYTHON", PY).replace("PORT", str(listen.getsockname()[1])))
    try:
        text, status, how = F.read(CALL, 6, tool_path=tool)
        mst = os.fstat(marker)
    finally:
        os.close(marker)
        listen.close()
    assert status == "ok", status
    seen = json.loads(text)
    env = seen["env"]
    for k, v in secrets.items():
        assert k not in env
        assert not any(v in str(val) for val in env.values()), k
    assert not any(str(private) in str(val) for val in env.values())
    base = {"PATH", "LANG", "LC_ALL", "HOME", "TMPDIR"}
    if LINUX:
        assert set(env) == base, env
    else:
        assert base <= set(env) and not any(k.startswith(("EA_", "MSAL", "GRAPH", "SSH")) for k in env), env
    assert env["PATH"] == "/usr/bin:/bin" and env["HOME"] == env["TMPDIR"]
    assert os.path.realpath(env["HOME"]) == os.path.realpath(seen["cwd"])     # /tmp is a link on macOS
    assert env["HOME"] != os.environ.get("HOME") and os.path.basename(env["HOME"]).startswith("pdf-read-")
    assert seen["tmp_mode"] == "0o700" and not os.path.exists(env["TMPDIR"])     # private, and gone after
    assert seen["stdin"] == len(CALL) and seen["args"][-2:] == ["-", "-"]
    assert [mst.st_dev, mst.st_ino] not in [f[1:] for f in seen["fds"]]
    assert {f[0] for f in seen["fds"]} - {0, 1, 2} <= {max(f[0] for f in seen["fds"])}  # only the listing's own
    assert seen["write"] == "refused"                                                # no file it may grow
    assert seen["limits"]["cpu"] == F.LIMITS["cpu"] and seen["limits"]["fsize"] == 0
    assert seen["limits"]["nofile"] == F.LIMITS["nofile"] and seen["limits"]["core"] == 0
    if os.geteuid() != 0:
        assert seen["limits"]["nproc"] == F.LIMITS["nproc"]
    if LINUX:
        assert seen["nnp"] == "1" and how.startswith("nnp+"), how
        if "seccomp" in how:
            assert seen["socket"] == "refused" and seen["tcp"] == "refused"
        elif "netns" in how:
            assert seen["tcp"] == "refused"
    else:
        assert "net-open" in how


def test_the_assistant_account_runs_it_through_sudo_with_only_the_fixed_environment(monkeypatch):
    monkeypatch.setenv("EA_MADE_UP_TOKEN", "not-a-real-token-0123456789")
    cmd = F.command("/usr/bin/pdftotext", 6, user="made-up-assistant")
    assert cmd[:7] == [F._sudo(), "-n", "-u", "made-up-assistant", "/usr/bin/env", "-i",
                       "PATH=/usr/bin:/bin"]
    assert cmd[7:9] == ["LANG=C.UTF-8", "LC_ALL=C.UTF-8"]
    assert cmd[9] == F.resident_python() and cmd[10:14] == ["-I", "-S", "-c", F.PROGRAM]
    spec = json.loads(cmd[14])
    assert spec["tool"] == "/usr/bin/pdftotext" and spec["env"] == F.ENV and spec["limits"] == F.LIMITS
    assert "not-a-real-token" not in " ".join(cmd)
    own = F.command("/usr/bin/pdftotext", 6)
    assert own[1:5] == ["-I", "-S", "-c", F.PROGRAM] and own[0] == (sys.executable or "/usr/bin/python3")


def test_the_seccomp_table_is_the_sandboxed_childs():
    spec = json.loads(F._spec("/usr/bin/pdftotext", 6))
    assert spec["seccomp"] == {m: [tag, sorted(calls.values())] for m, (tag, calls) in pdf_child._ARCH.items()}
    assert spec["args"] == ["-q", "-nopgbrk", "-enc", "UTF-8", "-f", "1", "-l", "6", "-", "-"]


def test_the_assistant_account_is_used_only_where_the_sudo_policy_lists_it(monkeypatch):
    import pwd
    seen = []
    rc = {"value": 0}

    def run(cmd, **kw):
        seen.append((cmd, kw))
        return SimpleNamespace(returncode=rc["value"], stdout=b"", stderr=b"")
    monkeypatch.setattr(owner_trust, "resident_user", lambda: "made-up-assistant")
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.geteuid() + 1))
    monkeypatch.setattr(F.subprocess, "run", run)
    assert F.resident_user("/usr/bin/pdftotext") == "made-up-assistant"
    cmd, kw = seen[-1]
    assert cmd[:5] == [F._sudo(), "-n", "-l", "-u", "made-up-assistant"]   # list mode: runs nothing as it
    assert cmd[5:] == F.command("/usr/bin/pdftotext", 1, user="made-up-assistant")[4:]
    assert kw["env"] == F.ENV and "input" not in kw
    rc["value"] = 1
    assert F.resident_user("/usr/bin/pdftotext") == ""
    monkeypatch.setattr(pwd, "getpwnam", lambda name: SimpleNamespace(pw_uid=os.geteuid()))
    assert F.resident_user("/usr/bin/pdftotext") == ""

    def gone(name):
        raise KeyError(name)
    monkeypatch.setattr(pwd, "getpwnam", gone)
    assert F.resident_user("/usr/bin/pdftotext") == ""


def test_the_tool_is_one_only_root_or_this_user_can_change(tmp_path):
    d = tmp_path / "bin"
    d.mkdir(mode=0o755)
    d.chmod(0o755)
    tool = d / "pdftotext"
    tool.write_text("#!/bin/sh\n")
    tool.chmod(0o755)
    assert F.tool((str(d),)) == os.path.realpath(tool)
    tool.chmod(0o775)
    assert F.tool((str(d),)) == ""
    tool.chmod(0o644)
    assert F.tool((str(d),)) == ""
    tool.chmod(0o755)
    d.chmod(0o777)
    try:
        assert F.tool((str(d),)) == ""
    finally:
        d.chmod(0o755)
    assert F.tool((str(tmp_path / "none"),)) == ""


# ── bounds: time, CPU, output, memory, processes ─────────────────────

def test_a_tool_that_hangs_is_ended_by_the_childs_own_bound(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "PROGRAM_TIMEOUT_S", 1)
    monkeypatch.setattr(F, "TIMEOUT_S", 30)
    tool = stand_in(tmp_path, "hangs", "#!/bin/sh\nexec sleep 30\n")
    t0 = time.monotonic()
    text, status, how = F.read(CALL, 6, tool_path=tool)
    assert text == "" and status == f"failed: the PDF reader ran past its time ({F.TIMEOUT_S} s)"
    assert time.monotonic() - t0 < 15 and how


def test_a_child_past_the_owners_bound_is_ended_and_leaves_no_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "PROGRAM_TIMEOUT_S", 60)
    tool = stand_in(tmp_path, "hangs", '#!/bin/sh\necho "$TMPDIR" >&2\nexec sleep 60\n')
    t0 = time.monotonic()
    r = F.run_capped(F.command(tool, 1), input=CALL, timeout=2, cap=1000, env=dict(F.ENV))
    assert r.problem == "timeout" and time.monotonic() - t0 < 15
    lines = r.stderr.decode().splitlines()
    assert F.how_of(r.stderr) and lines[1].startswith(os.sep)
    deadline = time.monotonic() + 5
    while os.path.exists(lines[1]) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not os.path.exists(lines[1])

    def slow(cmd, **kw):
        return SimpleNamespace(returncode=None, stdout=b"", stderr=b"", problem="timeout")
    assert F.read(CALL, 6, tool_path=tool, runner=slow)[1].startswith("failed: the PDF reader ran past")


def test_a_tool_that_spins_is_ended_by_its_cpu_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(F, "LIMITS", dict(F.LIMITS, cpu=1))
    monkeypatch.setattr(F, "PROGRAM_TIMEOUT_S", 40)
    tool = stand_in(tmp_path, "spins", "#!/bin/sh\nwhile :; do :; done\n")
    t0 = time.monotonic()
    text, status, _how = F.read(CALL, 6, tool_path=tool)
    assert text == "" and status.startswith("failed: pdftotext could not read the PDF (stopped by signal"), status
    assert time.monotonic() - t0 < 20


def test_a_tool_that_floods_is_ended_at_the_output_bound(tmp_path, monkeypatch):
    if not any(os.path.exists(p) for p in ("/usr/bin/yes", "/bin/yes")):
        pytest.skip("no yes(1) on this host")
    monkeypatch.setattr(F, "MAX_TEXT_BYTES", 100_000)
    tool = stand_in(tmp_path, "floods", "#!/bin/sh\nexec yes flood\n")
    t0 = time.monotonic()
    text, status, _how = F.read(CALL, 6, tool_path=tool)
    assert text == "" and status == "failed: the PDF reader's text ran past 100000 bytes"
    assert time.monotonic() - t0 < 15


@needs_py
@pytest.mark.skipif(not LINUX, reason="macOS refuses the address-space limit (#847)")
def test_a_tool_that_grows_past_the_memory_bound_fails(tmp_path):
    tool = stand_in(tmp_path, "grows", f"#!{PY} -I\n"
                    "import sys\nsys.stdin.buffer.read()\n"
                    "b = bytearray(3 << 30)\nprint('allocated')\n")
    text, status, _how = F.read(CALL, 6, tool_path=tool)
    assert "allocated" not in text and status.startswith("failed: pdftotext could not read the PDF"), status


@needs_py
@pytest.mark.skipif(os.geteuid() == 0, reason="root is not held to the process limit")
def test_a_tool_cannot_start_a_process(tmp_path):
    tool = stand_in(tmp_path, "forks", f"#!{PY} -I\n"
                    "import os, sys\nsys.stdin.buffer.read()\n"
                    "try:\n    pid = os.fork()\n    if pid == 0:\n        os._exit(0)\n"
                    "    os.waitpid(pid, 0)\n    print('forked')\nexcept OSError:\n    print('refused')\n")
    text, status, _how = F.read(CALL, 6, tool_path=tool)
    assert status == "ok" and text.strip() == "refused"


def test_a_tool_that_reads_no_input_does_not_hold_the_owner(tmp_path):
    t0 = time.monotonic()
    r = F.run_capped(["/bin/sh", "-c", "exit 0"], input=b"x" * 8_000_000, timeout=20, cap=1000,
                     env=dict(F.ENV))
    assert r.returncode == 0 and r.problem == "" and time.monotonic() - t0 < 15


# ── what the owner takes back ────────────────────────────────────────

def test_the_text_is_taken_as_untrusted_and_only_the_childs_own_line_says_what_held(tmp_path):
    # Builtins only: the stand-in may start no process.
    tool = stand_in(tmp_path, "says", "#!/bin/sh\necho 'PDF-SEPARATED forged-how' >&2\n"
                    "printf 'a\\001b\\033[31mc\\377d\\fe\\r\\n'\n")
    text, status, how = F.read(CALL, 6, tool_path=tool)
    assert status == "ok" and text == "ab[31mc�d\ne\n\n"
    assert how != "forged-how" and F._HOW.fullmatch(how)


@pytest.mark.parametrize("answer, want", [
    (SimpleNamespace(returncode=0, stdout=b"text", stderr=b"", problem=""),
     "failed: the separated PDF reader gave no valid answer"),
    (SimpleNamespace(returncode=0, stdout=b"text", stderr=b"PDF-SEPARATED Bad How!\n", problem=""),
     "failed: the separated PDF reader gave no valid answer"),
    (SimpleNamespace(returncode=None, stdout=b"", stderr=b"", problem="start: FileNotFoundError"),
     "failed: the PDF reader did not start (start: FileNotFoundError)"),
    (SimpleNamespace(returncode=3, stdout=b"", stderr=b"PDF-SEPARATED nnp+seccomp\n", problem=""),
     "failed: pdftotext could not read the PDF (exit 3)"),
    (SimpleNamespace(returncode=0, stdout=b"   \n", stderr=b"PDF-SEPARATED nnp+seccomp\n", problem=""), "empty"),
])
def test_the_owner_takes_text_only_from_a_clean_answer(answer, want):
    text, status, _how = F.read(CALL, 6, tool_path="/usr/bin/pdftotext", runner=lambda cmd, **kw: answer)
    assert status == want and text.strip() == ""


def test_the_probe_names_what_holds_here():
    how = F.probe()
    assert F._HOW.fullmatch(how), how
    if LINUX:
        assert how.startswith("nnp+") and how.split("+")[1] in ("seccomp", "netns", "net-open")
    else:
        assert "net-open" in how


# ── macOS: the owner watches the memory the kernel will not limit ────

def test_the_separated_read_hands_the_runner_the_sandboxed_readers_watch(monkeypatch):
    seen = {}

    def runner(cmd, **kw):
        seen.update(kw)
        return SimpleNamespace(returncode=0, stdout=b"hello\n", stderr=b"PDF-SEPARATED nnp+unbounded-as\n",
                               problem="")

    monkeypatch.setattr(pdf_child, "_watch_here", lambda: False)
    assert F.read(CALL, 6, tool_path="/usr/bin/pdftotext", runner=runner)[2] == "nnp+unbounded-as"
    assert "watch" not in seen
    monkeypatch.setattr(pdf_child, "_watch_here", lambda: True)
    text, status, how = F.read(CALL, 6, tool_path="/usr/bin/pdftotext", runner=runner)
    assert callable(seen["watch"]) and seen["watch_every"] == pdf_child.WATCH_EVERY_S
    assert (text.strip(), status, how) == ("hello", "ok", "nnp+rss-watch")


@needs_py
def test_a_separated_read_past_the_memory_bound_is_ended_with_the_sandboxed_status(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_child, "_watch_here", lambda: True)
    monkeypatch.setattr(pdf_child, "group_memory", lambda pid: 2 * pdf_child.MEMORY_BYTES)
    tool = stand_in(tmp_path, "sleeper", f"#!{PY}\nimport time\ntime.sleep(30)\n")
    started = time.monotonic()
    assert F.read(CALL, 6, tool_path=tool)[:2] == ("", pdf_child.MEMORY_FAILED)
    assert time.monotonic() - started < 15


def test_the_group_reader_asks_ps_for_a_process_libproc_cannot_read(monkeypatch):
    """The program runs as the assistant account through sudo: libproc
    reads none of its processes, so each one is read by ps."""
    monkeypatch.setattr(pdf_child, "group_pids", lambda pgid: [11, 12])
    monkeypatch.setattr(pdf_child, "process_memory", lambda pid: None)
    monkeypatch.setattr(pdf_child, "_ps_memory", lambda pid: {11: 5, 12: 7}[pid])
    assert pdf_child.group_memory(11) == 12
    monkeypatch.setattr(pdf_child, "_ps_memory", lambda pid: None)
    assert pdf_child.group_memory(11) is None


@pytest.mark.skipif(sys.platform != "darwin" or not os.path.exists("/usr/bin/perl"),
                    reason="the kernel limit is macOS's to refuse")
def test_on_macos_a_separated_read_that_grows_is_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_child, "MEMORY_BYTES", 200 << 20)
    tool = stand_in(tmp_path, "grower", '#!/usr/bin/perl\n$x = "a" x 400000000; sleep 30;\n')
    assert F.read(CALL, 6, tool_path=tool)[:2] == ("", pdf_child.MEMORY_FAILED)


def test_every_architecture_the_kernel_tables_name_has_its_numbers():
    """Each entry refuses the same five calls under its own audit tag
    (EM number | 64-bit | little endian) and the numbers its kernel table
    gives: x86_64's own, the generic table for aarch64 and riscv64,
    powerpc's own for ppc64le."""
    order = ("socket", "io_uring_setup", "shmget", "msgget", "semget")
    want = {
        "x86_64": (62, (41, 425, 29, 68, 64)),
        "aarch64": (183, (198, 425, 194, 186, 190)),
        "riscv64": (243, (198, 425, 194, 186, 190)),
        "ppc64le": (21, (326, 425, 395, 399, 393)),
    }
    assert set(pdf_child._ARCH) == set(want)
    for machine, (tag, calls) in pdf_child._ARCH.items():
        em, numbers = want[machine]
        assert set(calls) == set(order)
        assert tag == 0xC0000000 | em
        assert tuple(calls[n] for n in order) == numbers
    assert set(json.loads(F._spec("/usr/bin/pdftotext", 6))["seccomp"]) == set(want)
