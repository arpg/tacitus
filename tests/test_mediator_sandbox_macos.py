"""The mail mediator's sandbox on macOS (#846).

On Linux ea-mail-mediator.service writes only to the resident's home, /tmp,
the owner-private folder and its staging root, and cannot see the owner's
~/.ssh and ~/.gnupg (deploy/mediator-sandbox.sh). On a Mac the mediator ran
with no confinement. It now runs under a sandbox-exec profile with the same
roots (deploy/macos/mediator-sandbox.sh). On the test Mac (macOS 26) a
sandboxed process could not start sudo or apply a sandbox of its own, so
sudo is the one program the profile starts outside itself, and the PDF
reader's child is reached through a root-owned wrapper the owner runs
through sudo. These cases pin the profile, the wrapper, the launcher's
refusals, the PDF reader's command line inside the sandbox and the
doctor's line; the ones that need sandbox-exec run on the macOS wall.
Made-up homes and values only.
"""
from __future__ import annotations

import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import pdf_child  # noqa: E402

SANDBOX_SH = ROOT / "deploy" / "macos" / "mediator-sandbox.sh"
LINUX_SH = ROOT / "deploy" / "mediator-sandbox.sh"
LAUNCHER = ROOT / "deploy" / "macos" / "ea-service-run.sh"
INSTALL = ROOT / "deploy" / "macos" / "install-services.sh"
OWNER, BOT = "/Users/owner-made-up", "/Users/ea-bot"
needs_sandbox_exec = pytest.mark.skipif(not os.path.exists("/usr/bin/sandbox-exec"),
                                        reason="sandbox-exec is macOS's")


def _sh(call: str) -> str:
    r = subprocess.run(["bash", "-c", f'. "{SANDBOX_SH}"; {call}'], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout


def _profile(owner=OWNER, bot=BOT, *more) -> str:
    args = " ".join(shlex.quote(a) for a in (owner, bot, *more))
    return _sh(f"mediator_sandbox_profile {args}")


# ── the profile ──────────────────────────────────────────────────────

def test_the_profile_writes_where_the_linux_unit_writes_and_hides_ssh_and_gnupg():
    prof = _profile(OWNER, BOT, "/private/var/folders/x/T", "/private/var/folders/x/C")
    # Linux's write roots, each with its macOS form.
    linux = _linux_roots()
    assert linux == ["$2", "/tmp", "$1/.ea-private", "$1/.ea-mediator-staging"], linux
    mac = {"$2": BOT, "/tmp": "/private/tmp", "$1/.ea-private": f"{OWNER}/.ea-private",
           "$1/.ea-mediator-staging": f"{OWNER}/.ea-mediator-staging"}
    grants = prof[prof.index("(allow file-write*"):prof.index("(deny file-read* file-write*")]
    for root in linux:
        assert f'(subpath "{mac[root]}")' in grants, root
    assert '(subpath "/private/var/folders/x/T")' in grants and '(subpath "/dev")' in grants
    # Every write is denied first; the grants follow, the hidden folders last.
    assert prof.index('(deny file-write* (subpath "/"))') < prof.index("(allow file-write*") \
        < prof.index("(deny file-read* file-write*")
    hidden = prof[prof.index("(deny file-read* file-write*"):]
    assert f'(subpath "{OWNER}/.ssh")' in hidden and f'(subpath "{OWNER}/.gnupg")' in hidden
    assert prof.startswith("(version 1)") and "(allow default)" in prof
    # The one program it starts outside itself.
    assert re.findall(r"\(with no-sandbox\)", prof) == ["(with no-sandbox)"]
    assert '(allow process-exec (literal "/usr/bin/sudo") (with no-sandbox))' in prof
    assert '(subpath "/")' not in grants and OWNER + '")' not in grants


def _linux_roots() -> list[str]:
    text = LINUX_SH.read_text()
    line = re.search(r"^ReadWritePaths=(\$2 .*)$", text, re.M).group(1)
    return line.split()


def test_a_home_with_a_quote_stays_one_string():
    prof = _profile('/Users/o"w\\n', BOT)
    assert '(subpath "/Users/o\\"w\\\\n/.ssh")' in prof


# ── the profile, run (macOS) ─────────────────────────────────────────

@needs_sandbox_exec
def test_on_macos_the_profile_refuses_writes_outside_its_roots(tmp_path):
    owner, bot = tmp_path / "owner", tmp_path / "ea-bot"
    for d in (owner / ".ea-private", owner / ".ea-mediator-staging", owner / ".ssh", bot):
        d.mkdir(parents=True)
    (owner / ".ssh" / "id_made_up").write_text("made-up key\n")
    prof = tmp_path / "mediator.sb"
    prof.write_text(_profile(os.path.realpath(owner), os.path.realpath(bot)))

    def ran(cmd: str) -> bool:
        return subprocess.run(["/usr/bin/sandbox-exec", "-f", str(prof), "/bin/sh", "-c", cmd],
                              capture_output=True).returncode == 0
    assert ran(f"touch {owner}/.ea-private/ok") and ran(f"touch {owner}/.ea-mediator-staging/ok")
    assert ran(f"touch {bot}/ok")
    assert not ran(f"touch {owner}/not-a-root")
    assert not ran(f"touch {tmp_path}/beside")
    assert not ran(f"cat {owner}/.ssh/id_made_up") and not ran(f"touch {owner}/.ssh/planted")
    assert not ran(f"mkdir {owner}/.gnupg")
    assert ran("echo made-up > /dev/null")
    assert not (owner / "not-a-root").exists() and not (owner / ".ssh" / "planted").exists()


@needs_sandbox_exec
@pytest.mark.skipif(subprocess.run(["sudo", "-n", "true"], capture_output=True).returncode != 0,
                    reason="needs sudo with no password, as a CI runner has")
def test_on_macos_sudo_runs_from_inside_the_profile(tmp_path):
    """A sandboxed process may not start a setuid program; sudo is let out
    (`with no-sandbox`), so the resident-side copies run."""
    prof = tmp_path / "mediator.sb"
    prof.write_text(_profile(os.path.realpath(tmp_path), os.path.realpath(tmp_path)))
    r = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(prof), "/usr/bin/sudo", "-n", "true"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    bare = tmp_path / "bare.sb"
    bare.write_text("(version 1)\n(allow default)\n")
    r = subprocess.run(["/usr/bin/sandbox-exec", "-f", str(bare), "/usr/bin/sudo", "-n", "true"],
                       capture_output=True, text=True)
    assert r.returncode != 0, "without the exception sudo does not start"


# ── the PDF reader's wrapper ─────────────────────────────────────────

def _wrapper(tmp_path, py=sys.executable, live=ROOT, profile=None) -> Path:
    profile = profile or tmp_path / "pdf.sb"
    w = tmp_path / "ea-pdf-read"
    w.write_text(_sh("pdf_read_wrapper " + " ".join(shlex.quote(str(a)) for a in (py, live, profile))))
    w.chmod(0o755)
    return w


@pytest.mark.parametrize("arg", ["", "0", "1000", "6; touch x", "--child", "-c", "6 7"])
def test_the_wrapper_takes_a_page_count_or_the_probe_and_nothing_else(tmp_path, arg):
    w = _wrapper(tmp_path)
    assert w.read_text().startswith("#!/bin/bash -p\n")
    r = subprocess.run([str(w), *([arg] if arg else [])], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 2 and "usage: ea-pdf-read" in r.stderr
    assert not (tmp_path / "x").exists()


def test_the_wrapper_starts_the_child_with_no_environment_under_its_profile(tmp_path):
    text = _wrapper(tmp_path, py="/made up/python3", live="/opt/ea-system", profile="/l/ea-pdf-child.sb").read_text()
    assert "exec /usr/bin/env -i PATH=" in text
    assert "/usr/bin/sandbox-exec -f /l/ea-pdf-child.sb /made\\ up/python3 -I -B /opt/ea-system/preprocessor/pdf_child.py" in text


@needs_sandbox_exec
def test_on_macos_the_wrapper_runs_the_child_confined(tmp_path):
    prof = tmp_path / "pdf.sb"
    out = subprocess.run([sys.executable, "-I", str(ROOT / "preprocessor" / "pdf_child.py"), "--profile"],
                         capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.startswith("(version 1)")
    prof.write_text(out.stdout)
    w = _wrapper(tmp_path, profile=prof)
    r = subprocess.run([str(w), "--confined"], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip().startswith("sandbox-exec") and pdf_child.full(r.stdout.strip())


# ── the PDF reader inside the mediator's sandbox ─────────────────────

def test_inside_the_sandbox_the_child_starts_through_the_wrapper(monkeypatch):
    import pwd
    me = pwd.getpwuid(os.geteuid()).pw_name
    monkeypatch.setattr(pdf_child, "_wrapped", lambda: True)
    assert pdf_child.command(6) == ["/usr/bin/sudo", "-n", "-u", me, pdf_child.PDF_READ_WRAPPER, "6"]
    assert pdf_child.command(1, confined=True)[-1] == "--confined"
    monkeypatch.setattr(pdf_child, "_wrapped", lambda: False)
    assert pdf_child.command(6)[-5:] == ["-I", "-B", str(Path(pdf_child.__file__).resolve()), "--child", "6"]
    assert pdf_child.command(1, confined=True)[-1] == "--confined"


def test_the_wrapper_is_used_only_on_a_mac_in_a_sandbox_with_the_wrapper_installed(monkeypatch):
    monkeypatch.setattr(pdf_child.os.path, "exists", lambda p: True)
    monkeypatch.setattr(pdf_child, "_sandboxed_darwin", lambda: True)
    assert pdf_child._wrapped() is (sys.platform == "darwin")
    monkeypatch.setattr(pdf_child, "_sandboxed_darwin", lambda: False)
    assert pdf_child._wrapped() is False


def test_the_profile_reads_the_live_trees_releases(monkeypatch, tmp_path, capsys):
    live, rel = tmp_path / "live", tmp_path / "live.releases"
    live.mkdir()
    rel.mkdir()
    monkeypatch.setattr(pdf_child, "LIVE_DIRS", (str(live), str(rel), str(tmp_path / "absent")))
    assert pdf_child.main(["--profile"]) == 0
    prof = capsys.readouterr().out
    assert f'(subpath "{live}")' in prof and f'(subpath "{rel}")' in prof
    assert "absent" not in prof and prof.rstrip().endswith("(deny network*)")


# ── the launcher ─────────────────────────────────────────────────────

def _launch(tmp_path, *args):
    return subprocess.run(["bash", str(LAUNCHER), *args, "--", "/bin/echo", "ran"], capture_output=True,
                          text=True)


def test_the_launcher_will_not_run_the_service_with_its_profile_missing(tmp_path):
    r = _launch(tmp_path, "--sandbox", str(tmp_path / "missing.sb"))
    assert r.returncode == 78 and "is missing" in r.stderr and "ran" not in r.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="the launcher reads BSD stat")
@pytest.mark.skipif(os.geteuid() == 0, reason="the test's own file must not be root's")
def test_on_macos_the_launcher_will_not_run_the_service_with_a_loose_profile(tmp_path):
    prof = tmp_path / "mediator.sb"
    prof.write_text("(version 1)\n(allow default)\n")
    r = _launch(tmp_path, "--sandbox", str(prof))
    assert r.returncode == 78 and "must be root's" in r.stderr and "ran" not in r.stdout
    assert _launch(tmp_path).stdout.strip() == "ran", "with no --sandbox it runs as before"


# ── what install-services.sh writes ──────────────────────────────────

def test_the_mediator_job_names_its_sandbox_and_sudo_lets_out_only_the_wrapper():
    src = INSTALL.read_text()
    assert '<string>--sandbox</string><string>$MED_PROFILE</string>' in src
    assert 'MED_PROFILE=/usr/local/libexec/ea-mail-mediator.sb' in src
    assert '$OWNER ALL=($OWNER) NOPASSWD: $PDF_WRAPPER' in src
    assert f'PDF_WRAPPER={pdf_child.PDF_READ_WRAPPER}' in src
    # The bot's job gets no sandbox (it has none on Linux either).
    assert re.search(r'write_plist "\$BOT" ea-chat-bot\.py "" 10 ;;', src)
    assert '"$MED_PROFILE" "$PDF_WRAPPER" "$PDF_PROFILE" "$SUDOERS"' in src   # --remove takes them


# ── the doctor ───────────────────────────────────────────────────────

def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_mediator_sandbox", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_doctor_names_the_sandbox_or_says_it_is_missing(tmp_path):
    doctor = _doctor()
    base = ["/bin/bash", "/usr/local/libexec/ea-service-run.sh", "--env", "/x/bot.env"]
    tail = ["--", "/made/up/python3", "/opt/ea-system/preprocessor/mail_mediator.py"]
    assert doctor._launchd_sandbox(base + tail).startswith("runs with no sandbox")
    assert "is missing" in doctor._launchd_sandbox(base + ["--sandbox", str(tmp_path / "none.sb")] + tail)
    mine = tmp_path / "mine.sb"
    mine.write_text("x")
    if os.geteuid() != 0:
        assert "not root's alone" in doctor._launchd_sandbox(base + ["--sandbox", str(mine)] + tail)
    roots = next((p for p in ("/etc/hosts", "/etc/passwd") if os.path.isfile(p)
                  and os.lstat(p).st_uid == 0 and not os.lstat(p).st_mode & 0o022), None)
    if roots:
        assert doctor._launchd_sandbox(base + ["--sandbox", roots] + tail) == roots
