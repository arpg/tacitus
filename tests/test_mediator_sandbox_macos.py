"""The mail mediator's sandbox on macOS (#846).

On Linux ea-mail-mediator.service writes only to the resident's home, /tmp,
the owner-private folder and its staging root, and cannot see the owner's
~/.ssh and ~/.gnupg (deploy/mediator-sandbox.sh). On a Mac the mediator ran
with no confinement. It now runs under a sandbox-exec profile with the same
roots (deploy/macos/mediator-sandbox.sh). On the test Mac (macOS 26) a
sandboxed process could not start sudo or apply a sandbox of its own, so
sudo is the one program the profile starts outside itself, and the PDF
reader's child is reached through a root-owned wrapper the owner runs
through sudo (shown on the test Mac by hand: the wall runs no sudo). These
cases pin the profile, the wrapper, the launcher's
refusals, the PDF reader's command line inside the sandbox and the
doctor's line; the ones that need sandbox-exec run on the macOS wall.
Made-up homes and values only.
"""
from __future__ import annotations

import importlib.util
import os
import pwd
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
    grants = prof[prof.index("(allow file-write*"):prof.index("(deny file-write*\n")]
    for root in linux:
        assert f'(subpath "{mac[root]}")' in grants, root
    assert '(subpath "/private/var/folders/x/T")' in grants and '(subpath "/dev")' in grants
    # Every write is denied first; the grants follow, then the owner-private
    # files outside services trust, then the hidden credential stores.
    assert prof.index('(deny file-write* (subpath "/"))') < prof.index("(allow file-write*") \
        < prof.index("(deny file-write*\n") < prof.index("(deny file-read* file-write*")
    hidden = prof[prof.index("(deny file-read* file-write*"):prof.index("(deny job-creation)")]
    for name in (".ssh", ".gnupg", ".aws", ".config/gh", ".docker", ".kube", ".claude",
                 "Library/Keychains", "Library/Application Support/Google"):
        assert f'(subpath "{OWNER}/{name}")' in hidden, name
    for name in (".netrc", ".git-credentials", ".claude.json"):
        assert f'(literal "{OWNER}/{name}")' in hidden, name
    assert prof.startswith("(version 1)") and "(allow default)" in prof
    # The one program it starts outside itself.
    assert re.findall(r"\(with no-sandbox\)", prof) == ["(with no-sandbox)"]
    assert '(allow process-exec (literal "/usr/bin/sudo") (with no-sandbox))' in prof
    assert '(subpath "/")' not in grants and OWNER + '")' not in grants


def test_what_services_outside_the_sandbox_trust_is_read_only_to_the_mediator():
    """A fault in the mediator could otherwise write the bot's env file or
    the chat settings, which an owner process with no sandbox loads (#920).
    The Linux unit names the same files as read-only mounts."""
    prof = _profile()
    ro = prof[prof.index("(deny file-write*\n"):prof.index("(deny file-read* file-write*")]
    priv = f"{OWNER}/.ea-private"
    for name in ("bot.env", "secrets.env", "chat.json", "calendars.json", "profile.json", "policy.json",
                 "button-payloads.json", "draft-confirmations.json", "pending-confirmations.json",
                 "identity.json", "closure-policy.json", "owner-decisions.jsonl"):
        assert f'(literal "{priv}/{name}")' in ro, name
    assert f'(prefix "{priv}/webchat")' in ro
    for name in ("plugins.lock.json", "plugins-policy.json", "plugin-integrity-alerts.json"):
        assert f'(literal "{priv}/{name}")' in ro, name
    for name in ("plugins-staging", "plugin-backups", "release-signing", "update"):
        assert f'(subpath "{priv}/{name}")' in ro, name
    linux, mac = _lists()
    assert len(set(linux)) == len(linux) and len(set(mac)) == len(mac), "a name is listed twice"
    for word in mac:
        stem = word.rstrip("/*")
        assert any(w == stem or (word.endswith("*") and w.startswith(stem)) for w in linux), word
    for w in linux:
        assert any(w == m.rstrip("/*") or (m.endswith("*") and w.startswith(m[:-1])) for m in mac), w


def test_the_settings_folder_itself_is_read_only_to_the_mediator():
    """The owner-private folder itself is the owner's, as on Linux. The rule
    names the folder alone and comes after the one that opens the write
    roots: what is in the folder keeps the rules above."""
    prof = _profile()
    rule = f'(deny file-write* (literal "{OWNER}/.ea-private"))\n'
    assert prof.count(rule) == 1
    after = prof[prof.index(rule):]
    assert "allow file-write" not in after
    assert prof.index(f'(subpath "{OWNER}/.ea-private")') < prof.index(rule)


def test_the_mediator_mounts_nothing_on_macos():
    """A mount is refused to the mediator itself, and the system's services
    that make one are out of its reach."""
    prof = _profile()
    assert "\n(deny file-mount file-mount-update file-unmount)\n" in prof
    services = prof[prof.index("(deny mach-lookup"):prof.index("(deny process-exec")]
    for name in ("com.apple.DiskArbitration.", "com.apple.diskimages", "com.apple.storagekitd",
                 "com.apple.filesystems.fskitd", "com.apple.fskit.", "com.apple.netauth."):
        assert f'(global-name-prefix "{name}")' in services, name


def _lists() -> tuple[list[str], list[str]]:
    """(the Linux unit's read-only names, the macOS profile's entries)."""
    linux, mac = (re.search(r'^PRIVATE_READONLY="([^"]*)"', sh.read_text(), re.M).group(1)
                  for sh in (LINUX_SH, SANDBOX_SH))
    return linux.split(), mac.split("\n")


# What owner processes outside the mediator's sandbox write in the
# owner-private folder and read back as settings, as the owner's word, as
# what a button does or as work to carry on with, each with the file that
# names it. "name/" is a folder.
OWNER_WRITTEN = {
    "scripts/update.py": ("update.json", "deploy-pending.json"),
    "preprocessor/accounts.py": ("accounts.json", "native-accounts.json"),
    "preprocessor/brand.py": ("brand.json",),
    "preprocessor/claude_cli.py": ("claude.json", "claude-cli-cache.json"),
    "preprocessor/status_light.py": ("evals.json",),
    "scripts/dev/install_check_scheduled.py": ("install-check-targets.json",),
    "preprocessor/ledger_sync.py": ("ledger-sync.json",),
    "preprocessor/mcp_server.py": ("mcp.json",),
    "preprocessor/outbound_review.py": ("outbound-hosts.json", "outbound-review-seen.json"),
    "preprocessor/owner_rooms.py": ("owner-rooms.json",),
    "preprocessor/packs.py": ("pack-choice.json",),
    "preprocessor/push_notify.py": ("push.json",),
    "preprocessor/role_vocabulary.py": ("role-vocabulary.json",),
    "preprocessor/publish_gate.py": ("sites.json",),
    "preprocessor/chat_notify.py": ("slack_webhooks.json",),
    "preprocessor/state_tidy.py": ("state-tidy.json",),
    "preprocessor/transcript_watch.py": ("transcripts.json", "transcript-watch.json", "transcript-posts.json"),
    "preprocessor/sandbox_proof.py": ("antigravity-net.json",),
    "deploy/enable-codex.sh": ("codex-checked",),
    "preprocessor/gate_passkey_page.py": ("gate-passkey-pending.json",),
    "preprocessor/scheduled_sends.py": ("scheduled-send-rows.json",),
    "preprocessor/chatbot/turns.py": ("bot-inflight.json",),
    "preprocessor/draft_outcomes.py": ("chat-cards.json",),
    "preprocessor/chatbot/cases.py": ("letter-cards.json", "case-cards.json"),
    "preprocessor/chatbot/close_cards.py": ("close-proposal-batches.json",),
    "preprocessor/chatbot/replies.py": ("reply-queue-cards.json", "reply-turns.json", "home-notes.json"),
    "preprocessor/chatbot/event_cards.py": ("guestless-events.json",),
    "preprocessor/persistence_digest.py": ("persistence-digest.json",),
    "preprocessor/house_style.py": ("signature.txt",),
    "scripts/install/setup.sh": ("crontab-template.txt",),
    "preprocessor/owner_runs.py": ("owner-runs.json", "checked-runs/"),
    "preprocessor/owner_staged.py": ("owner-staged.jsonl", "owner-typed-words.jsonl"),
    "preprocessor/chatbot/staged_claims.py": ("event-claims/",),
    "preprocessor/google_signin.py": ("google-signin/",),
    "preprocessor/outlook_signin.py": ("outlook-signin/",),
    "preprocessor/hosted_signin.py": ("hosted-signin/",),
    "preprocessor/chatbot/quick.py": ("failed-turns.json",),
    "preprocessor/commute.py": ("commute/",),
    "preprocessor/case_links.py": ("case-links.json",),
    "preprocessor/project_rename.py": ("project-renames.json",),
    "preprocessor/item_threads.py": ("item-threads.json",),
    "preprocessor/resident_bridge.py": ("resident-pending.json", "resident-router.json"),
}


@pytest.mark.parametrize("source", sorted(OWNER_WRITTEN))
def test_what_an_owner_process_writes_and_trusts_is_in_both_lists(source):
    linux, mac = _lists()
    text = (ROOT / source).read_text()
    for name in OWNER_WRITTEN[source]:
        stem = name.rstrip("/")
        named = f'"{stem}"' if name.endswith("/") else stem
        assert named in text, f"{source} no longer names {name}: move or drop it here and in both lists"
        assert stem in linux and name in mac, name


def test_the_profile_denies_the_macos_services_a_mediator_never_needs():
    prof = _profile()
    for rule in ("(deny job-creation)", "(deny user-preference-write)", "(deny appleevent-send)"):
        assert rule in prof
    services = prof[prof.index("(deny mach-lookup"):prof.index("(deny process-exec")]
    for name in ("com.apple.cfprefsd.agent", "com.apple.SecurityServer", "com.apple.securityd.xpc",
                 "com.apple.coreservices.appleevents"):
        assert f'(global-name "{name}")' in services, name
    tools = prof[prof.index("(deny process-exec"):prof.index("(allow process-exec")]
    for tool in ("/bin/launchctl", "/usr/bin/osascript", "/usr/bin/open", "/usr/bin/defaults", "/usr/bin/security"):
        assert f'(literal "{tool}")' in tools, tool
    assert prof.rstrip().endswith('(allow process-exec (literal "/usr/bin/sudo") (with no-sandbox))')


def test_the_profile_keeps_the_owners_session_out_of_reach():
    """#941 in macOS's terms. A connect to a unix socket is refused except
    the system's own (the name lookup, the log) and those in the
    mediator's own places: the owner's key agents and terminal
    multiplexers sit in /private/tmp, the home and the owner's temporary
    folder, and hiding a folder did not stop a connect on the test Mac. A
    look at another process's program path, working directory or open
    files is refused; the two readings the PDF reader's memory watch
    takes stay."""
    prof = _profile(OWNER, BOT, "/private/var/folders/x/T", "/private/var/folders/x/C")
    deny, allow = "(deny network-outbound (remote unix-socket))\n", "(allow network-outbound\n"
    assert deny in prof and prof.index(deny) < prof.index(allow)      # a later rule wins
    grants = prof[prof.index(allow):prof.index("(deny process-info*)")]
    assert re.findall(r'\(remote unix-socket \(subpath "([^"]+)"\)\)', grants) == [
        "/private/var/run", BOT, f"{OWNER}/.ea-private", f"{OWNER}/.ea-mediator-staging"]
    # Not /private/tmp, the home or the owner's temporary folder.
    for open_place in ('"/private/tmp"', f'"{OWNER}"', "/private/var/folders"):
        assert open_place not in grants, open_place
    lines = prof.splitlines()
    at = lines.index("(deny process-info*)")
    assert lines[at + 1:at + 4] == ["(allow process-info* (target self))", "(allow process-info-listpids)",
                                    "(allow process-info-rusage)"]
    # The network itself stays open, as the Linux unit's.
    assert "(deny network-outbound)" not in prof and "(deny network*" not in prof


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
    for d in (owner / ".ea-private", owner / ".ea-mediator-staging", owner / ".ssh", bot,
              owner / "Library" / "Keychains"):
        d.mkdir(parents=True)
    (owner / ".ssh" / "id_made_up").write_text("made-up key\n")
    (owner / "Library" / "Keychains" / "made-up.keychain-db").write_text("made-up\n")
    (owner / ".ea-private" / "bot.env").write_text("EA_MODEL=made-up\n")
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
    assert not ran(f"cat {owner}/Library/Keychains/made-up.keychain-db")
    assert ran(f"cat {owner}/.ea-private/bot.env >/dev/null")
    assert not ran(f"echo DYLD_INSERT_LIBRARIES=/tmp/x >> {owner}/.ea-private/bot.env")
    assert not ran(f"mv {owner}/.ea-private/bot.env {owner}/.ea-private/moved")
    assert not ran(f"touch {owner}/.ea-private/plugins.lock.json")
    assert ran("echo made-up > /dev/null")
    assert not ran("/usr/bin/osascript -e 1") and not ran("/bin/launchctl list")
    assert not (owner / "not-a-root").exists() and not (owner / ".ssh" / "planted").exists()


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


def _launch_env(tmp_path, *lines):
    env = tmp_path / "priv" / "bot.env"
    env.parent.mkdir(mode=0o700)
    env.write_text("\n".join(lines) + "\n")
    env.chmod(0o600)
    return env


@pytest.mark.skipif(sys.platform != "darwin", reason="the launcher reads BSD stat")
def test_on_macos_the_launcher_exports_only_the_keys_a_service_takes(tmp_path):
    env = _launch_env(tmp_path, "EA_MODEL=made-up", "DYLD_INSERT_LIBRARIES=/tmp/made-up.dylib",
                      "PYTHONPATH=/tmp", "HTTPS_PROXY=http://127.0.0.1:9", "BASH_ENV=/tmp/x")
    r = subprocess.run(["bash", str(LAUNCHER), "--env", str(env), "--", "/usr/bin/env"], capture_output=True,
                       text=True, env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)})   # only what the file adds
    assert r.returncode == 0, r.stderr
    assert "EA_MODEL=made-up" in r.stdout
    for key in ("DYLD_INSERT_LIBRARIES", "PYTHONPATH", "HTTPS_PROXY", "BASH_ENV"):
        assert f"{key}=" not in r.stdout and f"{key} is not a key a service takes" in r.stderr, key


def test_the_launchers_keys_are_the_ones_owner_trust_reads():
    import owner_trust
    src = LAUNCHER.read_text()
    keys = set(re.search(r'^ALLOWED_KEYS="([^"]*)"', src, re.M).group(1).split())
    want = {"CLAUDE_BIN", "EA_MODEL"} | set(owner_trust.SECRET_KEYS) | set(owner_trust.DOTENV_SETTING_KEYS) \
        | set(owner_trust.PRIVATE_SETTING_KEYS)
    assert keys == want


# ── the round trip ───────────────────────────────────────────────────

def test_the_ping_is_a_request_the_mediator_refuses_and_runs_nothing_for():
    import mail_mediation as mm
    import mediator_ping
    req = mediator_ping.REQUEST
    assert not mm.is_allowed(req["tool"], req["verb"], req["argv"], owner=True)
    assert not mm.is_plugin_tool(req["tool"])
    seen = {}

    def answered(argv):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout='{"answered": true, "rc": 2}\n', stderr="")
    assert mediator_ping.ping(5, runner=answered) == (True, "the mediator answered a request within 5 s")
    assert seen["argv"][1:3] == ["-I", "-c"]
    silent = lambda argv: subprocess.CompletedProcess(argv, 0, stdout='{"answered": false}\n', stderr="")  # noqa: E731
    assert mediator_ping.ping(5, runner=silent) == (False, "the mediator did not answer a request within 5 s")
    broken = lambda argv: subprocess.CompletedProcess(argv, 1, stdout="", stderr="boom")  # noqa: E731
    assert mediator_ping.ping(5, runner=broken)[0] is False


def test_the_ping_program_writes_one_request_and_reads_its_answer(tmp_path):
    """The program the resident runs, against a queue folder and a stand-in
    mediator that answers the request it finds."""
    import json as _json
    import threading
    import mediator_ping
    queue = tmp_path / "queue"
    queue.mkdir()

    def mediator():
        import time as _t
        for _ in range(100):
            reqs = list(queue.glob("req-*.json"))
            if reqs:
                rid = reqs[0].name[len("req-"):-len(".json")]
                assert _json.loads(reqs[0].read_text())["tool"] == "mediator"
                reqs[0].unlink()
                (queue / f"resp-{rid}.json").write_text('{"rc": 2}')
                return
            _t.sleep(0.05)
    t = threading.Thread(target=mediator)
    t.start()
    spec = {"queue": str(queue), "timeout": 5, "request": mediator_ping.REQUEST}
    r = subprocess.run([sys.executable, "-I", "-c", mediator_ping.PROGRAM, _json.dumps(spec)],
                       capture_output=True, text=True, timeout=30)
    t.join()
    assert _json.loads(r.stdout) == {"answered": True, "rc": 2}
    assert not list(queue.iterdir())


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
    # After the switch: the mediator must keep its pid and answer, else it
    # goes back to the launcher without the sandbox and the step fails.
    assert "steady_pid" in src and 'mediator_ping.py" --timeout 20' in src
    fallback = src[src.index('if [ -n "${MED_FAILED:-}" ]; then'):]
    assert "it runs again without the sandbox, as before" in fallback
    assert re.search(r'write_plist "\$MED" preprocessor/mail_mediator\.py "\n\s+<key>EA_DIR</key><string>\$EA_TREE</string>" 5\n', fallback)
    assert "ok=0" in fallback


# ── the doctor ───────────────────────────────────────────────────────

def _doctor():
    spec = importlib.util.spec_from_file_location("ea_doctor_mediator_sandbox", ROOT / "scripts" / "ea-doctor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_the_doctor_wants_an_answer_from_the_mediator_in_its_sandbox(monkeypatch, tmp_path):
    doctor = _doctor()
    import plistlib
    me = pwd.getpwuid(os.getuid())
    monkeypatch.setattr(doctor.pwd, "getpwnam", lambda name: me)
    roots = next((p for p in ("/etc/hosts", "/etc/passwd") if os.path.isfile(p)
                  and os.lstat(p).st_uid == 0 and not os.lstat(p).st_mode & 0o022), None)
    if roots is None or os.geteuid() == 0:
        pytest.skip("needs a root-owned file and a test that is not root")
    plist = tmp_path / "med.plist"
    plist.write_bytes(plistlib.dumps({"ProgramArguments": [
        "/bin/bash", "/usr/local/libexec/ea-service-run.sh", "--sandbox", roots, "--",
        "/made/up/python3", "/opt/ea-system/preprocessor/mail_mediator.py"]}))
    monkeypatch.setattr(doctor, "_launchd_jobs", lambda: (("org.ea-system.ea-mail-mediator", False),))
    monkeypatch.setattr(doctor, "LAUNCHD_PLIST", str(plist))   # no {}: every label reads this plist
    st = os.stat(plist)
    root_owned = os.stat_result((st.st_mode & ~0o022, *st[1:4], 0, *st[5:]))

    class RootPlist(type(Path())):
        """The doctor's Path, reading the test's plist as one root owns."""
        def stat(self, **kw):
            return root_owned if str(self) == str(plist) else super().stat(**kw)
    monkeypatch.setattr(doctor, "Path", RootPlist)
    # A profile that is not the one this code writes: the update that added
    # a name reaches the Mac with the root step, and the row says so.
    doctor.RESULTS.clear()
    doctor.check_launchd_hardening(ping=lambda: (True, "the mediator answered a request within 10 s"))
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and "an older list" in row["detail"], row
    assert row["fix"] == "sudo bash deploy/macos/install-services.sh", row
    monkeypatch.setattr(doctor, "_launchd_sandbox_current", lambda profile: True)
    doctor.RESULTS.clear()
    doctor.check_launchd_hardening(ping=lambda: (True, "the mediator answered a request within 10 s"))
    (row,) = doctor.RESULTS
    assert row["status"] == "PASS" and "answered a request" in row["detail"], row
    doctor.RESULTS.clear()
    doctor.check_launchd_hardening(ping=lambda: (False, "the mediator did not answer a request within 10 s"))
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and "did not answer" in row["detail"], row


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


def test_an_installed_profile_is_compared_with_the_one_the_code_writes_now(monkeypatch, tmp_path):
    """The temporary and cache folders only the root step knows do not
    count; a name the installed profile lacks does, wherever it sits."""
    doctor = _doctor()
    home, bot = pwd.getpwuid(os.getuid()).pw_dir, tmp_path / "ea-bot"
    bot.mkdir()
    monkeypatch.setattr(doctor, "_resident_home", lambda: bot)
    prof = tmp_path / "mediator.sb"
    now = _profile(home, os.path.realpath(bot), "/made/up/T", "/made/up/C")
    prof.write_text(now)
    assert doctor._launchd_sandbox_current(str(prof))
    for name in ("update.json", "chat.json", "event-claims"):
        older = "\n".join(ln for ln in now.splitlines() if f'/{name}")' not in ln) + "\n"
        assert older != now, name
        prof.write_text(older)
        assert not doctor._launchd_sandbox_current(str(prof)), name
        prof.write_text(older + f'; (literal "{home}/.ea-private/{name}")\n')
        assert not doctor._launchd_sandbox_current(str(prof)), name
    folder = f'(deny file-write* (literal "{home}/.ea-private"))\n'
    assert folder in now
    prof.write_text(now.replace(folder, ""))
    assert not doctor._launchd_sandbox_current(str(prof)), "the settings folder's own rule"
    prof.write_text("")
    assert not doctor._launchd_sandbox_current(str(prof))
    assert not doctor._launchd_sandbox_current(str(tmp_path / "none.sb"))


def test_what_the_mediator_itself_writes_is_not_read_only_to_it():
    """The mediator's consume-token verb rewrites the plugin card token
    file, and an owner plugin's verbs run in it with the plugin's state
    directory, inside the owner plugins' folder, as their one writable
    place: neither may be a read-only name here or in the Linux unit, or
    the card buttons and those verbs fail once the sandbox is on. The
    plugins' code stays guarded by the lock, which is read-only."""
    import plugin_cards
    import plugin_manifest
    import plugin_registry
    import mail_mediation as mm
    assert "consume-token" in mm.SAFE["plugin_cards"]
    assert tuple(plugin_manifest.DEFAULT_STATE_DIRS) == ("state",)
    prof = _profile()
    ro = prof[prof.index("(deny file-write*\n"):prof.index("(deny file-read* file-write*")]
    priv = f"{OWNER}/.ea-private"
    for name in (plugin_cards.TOKEN_FILE, plugin_cards.TOKEN_FILE + ".lock", plugin_registry.OWNER_PLUGINS_DIRNAME,
                 plugin_registry.OWNER_PLUGINS_DIRNAME + "/example/state/token-cache.json"):
        assert not re.search(r'\((literal|subpath|prefix) "%s/%s"' % (re.escape(priv), re.escape(name)), ro), name
        # a prefix entry covers it, whatever its stem
        for m in re.finditer(r'\(prefix "([^"]+)"\)', ro):
            assert not f"{priv}/{name}".startswith(m.group(1)), (name, m.group(1))
    assert f'(literal "{priv}/{plugin_registry.LOCK_FILE}")' in ro
    linux = re.search(r'^PRIVATE_READONLY="([^"]*)"', LINUX_SH.read_text(), re.M).group(1).split()
    assert plugin_cards.TOKEN_FILE not in linux and plugin_registry.OWNER_PLUGINS_DIRNAME not in linux
    assert plugin_registry.LOCK_FILE in linux
    # Its own stores: what the mail tools in it write.
    for name in ("draft-ledger-links.json", "draft-locks", "draft-owner-edits.json", "offer-holds.json",
                 "calendar-reads.json", "native-queue", "native-drafts.json", "sent-index.db",
                 "style-kept.db", "remote-llm", "logs"):
        assert not any(name == w.rstrip("/*") or (w.endswith("*") and name.startswith(w[:-1]))
                       for words in _lists() for w in words), name
