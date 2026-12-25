#!/usr/bin/env python3
"""Put the ready-built Tacitus.app on this Mac and keep it the one this
release names (docs/macos-native-accounts.md, "The helper").

Tacitus.app is the helper that reads the Mac's own mail, calendars and
contacts. GitHub builds it once for each change of its source
(.github/workflows/mac-helper.yml). `deploy/macos/tacitus-native/helper.json`
in the signed release names that one build: its size, its sha256 and the
code hash of each processor's half. macOS ties each permission to the code
hash, so the app on disk is left alone until the record names another one.

Runs as the owner, never as root, with the standard library:

    native_app.py install          fetch it, check it, place it, start it
    native_app.py ensure           what the hourly updater runs: nothing on a
                                   Mac whose owner did not ask for the app,
                                   nothing when it is the recorded one
    native_app.py status [--json]  the recorded, the installed and the running app
    native_app.py remove           stop it and take it away

The launch agent's file in ~/Library/LaunchAgents, when it starts a
Tacitus.app, is the record that the owner asked for the app. The working folder is
~/Library/Application Support/Tacitus/app (mode 0700): the lock, what this
script remembers (state.json) and one place for a second app. That second
app is the new one before the swap and the old one after it.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from xml.parsers.expat import ExpatError

REPO = "arpg/tacitus"
ASSET = "Tacitus.app.zip"
APP_SOURCE = "deploy/macos/tacitus-native/app"
RECORD_PATH = "deploy/macos/tacitus-native/helper.json"
LABEL = "org.ea-system.tacitus-native"
ARCHES = ("arm64", "x86_64")
MAX_ZIP_BYTES = 50 * 1024 * 1024
FETCH_TIMEOUT_S = 300
# The old app looks at the disk between two requests, so it can finish one
# first, and a search in Mail takes up to 105 seconds. One that still runs
# after this long keeps the exchange open for the next run.
OLD_WAIT_S = 180
# With the old app gone, the new one starts within this time, or the old one
# comes back.
START_WAIT_S = 90
# The same process must still be there after this long.
STABLE_S = 3
# After a failed fetch the hourly run waits this many hours (scripts/update.py
# PIN_BACKOFF_H).
BACKOFF_H = (1, 2, 4, 8, 16, 24)
CURL, DITTO, CODESIGN = "/usr/bin/curl", "/usr/bin/ditto", "/usr/bin/codesign"
LAUNCHCTL, PS = "/bin/launchctl", "/bin/ps"


class AppError(Exception):
    """A step that did not work, in words for the owner."""


# ── the record ───────────────────────────────────────────────────────

def _one_of_each(pairs):
    doc = dict(pairs)
    if len(doc) != len(pairs):
        raise ValueError("a field is there twice")
    return doc


def parse_record(text: str) -> dict:
    """The fields of helper.json, or ValueError. A field that is missing, not
    known or in another form refuses the whole record."""
    try:
        doc = json.loads(text, object_pairs_hook=_one_of_each)
    except RecursionError:
        raise ValueError("not a record")
    if not isinstance(doc, dict) or set(doc) != {"release", "sha256", "size", "cdhash", "source"}:
        raise ValueError("its fields are not release, sha256, size, cdhash and source")

    def hexes(value, length, what):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{%d}" % length, value):
            raise ValueError(f"{what} is not {length} hexadecimal digits")

    hexes(doc["source"], 40, "source")
    hexes(doc["sha256"], 64, "sha256")
    if doc["release"] != release_name(doc["source"]):
        raise ValueError("release does not name the source")
    if type(doc["size"]) is not int or not 0 < doc["size"] <= MAX_ZIP_BYTES:
        raise ValueError("size is not a size of the app")
    if not isinstance(doc["cdhash"], dict) or set(doc["cdhash"]) != set(ARCHES):
        raise ValueError("cdhash does not name the two processors")
    for arch in ARCHES:
        hexes(doc["cdhash"][arch], 40, f"cdhash {arch}")
    return doc


def release_name(source: str) -> str:
    """The GitHub release that holds the build of one source."""
    return f"mac-helper-{source[:12]}"


def read_record(tree: Path) -> dict | None:
    """The record in a release's own tree; None when it has none."""
    path = Path(tree) / RECORD_PATH
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as e:
        raise AppError(f"{path} could not be read ({type(e).__name__})")
    try:
        return parse_record(text)
    except ValueError as e:
        raise AppError(f"{path} is not a record of the app: {e}")


# ── the programs of macOS this script starts ─────────────────────────

def run(*cmd, timeout: float = 60) -> subprocess.CompletedProcess:
    try:
        return subprocess.run([str(c) for c in cmd], stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AppError(f"{Path(str(cmd[0])).name} did not finish in {int(timeout)} seconds")
    except OSError as e:
        raise AppError(f"{cmd[0]} could not start: {e.strerror or e}")


def _said(r: subprocess.CompletedProcess) -> str:
    lines = [line.strip() for line in (r.stderr or r.stdout or "").splitlines() if line.strip()]
    return (lines[-1] if lines else f"exit {r.returncode}")[:300]


def fetch(release: str, dest: Path, *, name: str = ASSET, limit: int = MAX_ZIP_BYTES) -> None:
    """One file of a GitHub release, over https at every step."""
    url = f"https://github.com/{REPO}/releases/download/{release}/{name}"
    r = run(CURL, "-q", "--fail", "--silent", "--show-error", "--location", "--max-redirs", "5",
            "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2", "--connect-timeout", "20",
            "--max-time", FETCH_TIMEOUT_S, "--max-filesize", limit, "--output", dest, url,
            timeout=FETCH_TIMEOUT_S + 30)
    if r.returncode != 0:
        dest.unlink(missing_ok=True)
        raise AppError(f"the app could not be downloaded: {_said(r)}")


def check_file(path: Path, record: dict) -> None:
    """The recorded size and sha256, or the file is deleted and AppError."""
    try:
        size, digest = path.stat().st_size, hashlib.sha256()
        with open(path, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
    except OSError as e:
        raise AppError(f"the download could not be read: {e.strerror or e}")
    what = "size" if size != record["size"] else "sha256" if digest.hexdigest() != record["sha256"] else ""
    if what:
        path.unlink(missing_ok=True)
        raise AppError(f"the download is not the app this release names (another {what})")


def is_recorded(app: Path, cdhash: dict) -> bool:
    """Is the app at a path whole, and one with these code hashes?"""
    if app.is_symlink() or not app.is_dir():
        return False
    rule = " or ".join(f'cdhash H"{cdhash[arch]}"' for arch in ARCHES)
    r = run(CODESIGN, "--verify", "--strict", "--all-architectures", "-R", f"={rule}", app, timeout=120)
    if r.returncode in (0, 1, 3):      # 1: not whole; 3: whole, and another app
        return r.returncode == 0
    raise AppError(f"codesign did not answer: {_said(r)}")


def code_hashes(app: Path) -> dict | None:
    """The code hash of each processor's half, as the signature has them."""
    out = {}
    for arch in ARCHES:
        if not app.is_dir():
            return None
        found = re.search(r"^CDHash=([0-9a-f]{40})$", run(CODESIGN, "-d", "-vvv", "--arch", arch, app).stderr, re.M)
        if not found:
            return None
        out[arch] = found.group(1)
    return out


def swap(one: Path, other: Path) -> None:
    """Exchange two folders in one step, so there is a whole app at the path
    at every moment (renamex_np with RENAME_SWAP)."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(one), os.fsencode(other), ctypes.c_uint(2)) != 0:
        raise AppError(f"the new app could not take the old one's place: {os.strerror(ctypes.get_errno())}")


# ── this Mac ─────────────────────────────────────────────────────────

def _owner_home() -> Path:
    """The home folder of the account's own record, where the app looks too."""
    import pwd
    return Path(pwd.getpwuid(os.getuid()).pw_dir)


def _queue_dir() -> Path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
    import native_accounts
    import owner_trust
    return owner_trust.private_dir() / native_accounts.QUEUE_DIR


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _delete(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _write(path: Path, data: bytes, mode: int) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


class Mac:
    """The places the app, its launch agent and this script's folder have, and
    each step on them."""

    def __init__(self, *, tree: Path | None = None, home: Path | None = None, queue: Path | None = None,
                 domain: str | None = None):
        self.tree = Path(tree) if tree else Path(__file__).resolve().parent.parent
        self.home = Path(home) if home else _owner_home()
        self.queue = Path(queue) if queue else _queue_dir()
        self.domain = domain or f"gui/{os.getuid()}"
        self.app = self.home / "Applications" / "Tacitus.app"
        self.program = self.app / "Contents" / "MacOS" / "Tacitus"
        self.agent = self.home / "Library" / "LaunchAgents" / f"{LABEL}.plist"
        support = self.home / "Library" / "Application Support" / "Tacitus"
        self.helper = support / "helper"       # the running app's own folder
        self.work = support / "app"            # this script's
        self.other = self.work / "Tacitus.app"
        self.state_file = self.work / "state.json"

    # what this script remembers

    def state(self) -> dict:
        try:
            doc = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return doc if isinstance(doc, dict) else {}

    def keep(self, **changes) -> dict:
        """state.json with these fields set; None takes a field away."""
        doc = {k: v for k, v in {**self.state(), **changes}.items() if v is not None}
        _write(self.state_file, (json.dumps(doc, indent=1, sort_keys=True) + "\n").encode(), 0o600)
        return doc

    @contextlib.contextmanager
    def locked(self):
        self.work.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.work, 0o700)
        with open(self.work / "lock", "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise AppError("another run of native_app.py is at work; try again in a few minutes")
            yield

    # the launch agent

    def asked(self) -> bool:
        """Did the owner ask for the app here? The launch agent's file says so
        when the program it starts is a Tacitus.app. A helper built by hand
        from an older release has an agent of the same name: that owner did
        not. A file that cannot be read counts as asked, so the doctor speaks."""
        if not self.agent.is_file():
            return False
        try:
            program = plistlib.loads(self.agent.read_bytes())["ProgramArguments"][0]
        except (OSError, ValueError, LookupError, TypeError, ExpatError):
            return True
        return str(program).endswith("/Tacitus.app/Contents/MacOS/Tacitus")

    def logged_in(self) -> bool:
        return run(LAUNCHCTL, "print", self.domain).returncode == 0

    def loaded(self) -> bool:
        return run(LAUNCHCTL, "print", f"{self.domain}/{LABEL}").returncode == 0

    def agent_bytes(self) -> bytes:
        template = self.tree / "deploy" / "macos" / "tacitus-native" / f"{LABEL}.plist.in"

        def filled(value):
            if isinstance(value, str):
                return value.replace("@OWNER_HOME@", str(self.home)).replace("@QUEUE@", str(self.queue))
            if isinstance(value, list):
                return [filled(v) for v in value]
            if isinstance(value, dict):
                return {k: filled(v) for k, v in value.items()}
            return value
        try:
            doc = plistlib.loads(template.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException) as e:
            raise AppError(f"{template} could not be read ({type(e).__name__})")
        return plistlib.dumps(filled(doc))

    def place_agent(self, loaded: bool) -> None:
        """Write the launch agent's file when it is another one. state.json
        first says that a loaded one is to be loaded again: a run that ends
        before that is finished by the next one."""
        data = self.agent_bytes()
        try:
            if self.agent.read_bytes() == data:
                return
        except OSError:
            pass
        if loaded:
            self.keep(reload=True)
        self.agent.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        _write(self.agent, data, 0o644)

    def unload(self) -> None:
        run(LAUNCHCTL, "bootout", f"{self.domain}/{LABEL}")
        deadline = time.monotonic() + 30
        while self.loaded():
            if time.monotonic() > deadline:
                raise AppError("macOS did not stop the running app in 30 seconds")
            time.sleep(0.5)

    def load(self) -> None:
        # launchd refuses a label it is still taking down.
        for left in range(4, -1, -1):
            r = run(LAUNCHCTL, "bootstrap", self.domain, self.agent)
            if r.returncode == 0 or self.loaded():
                return
            if left:
                time.sleep(2)
        raise AppError(f"macOS did not start the launch agent: {_said(r)}. If Tacitus is off in System Settings > "
                       "General > Login Items & Extensions, turn it on there")

    # the running app

    def running(self) -> dict | None:
        """helper/running.json with `alive`: is its process still this app?"""
        try:
            doc = json.loads((self.helper / "running.json").read_text(encoding="utf-8"))
            pid = doc["pid"]
            if type(pid) is not int or pid <= 1 or not isinstance(doc["code_hash"], str):
                return None
        except (OSError, ValueError, KeyError, TypeError):
            return None
        r = run(PS, "-o", "comm=", "-p", pid)
        doc["alive"] = r.returncode == 0 and r.stdout.strip() == str(self.program)
        return doc

    def _starts(self, cdhash: dict) -> str:
        """"yes": an app with these code hashes runs, and stays. "busy":
        another one still runs. "no": neither."""
        began = old_gone = time.monotonic()
        seen, since = None, 0.0
        while True:
            now, at = self.running(), time.monotonic()
            pid = now["pid"] if now and now["alive"] else None
            if pid and now["code_hash"] not in cdhash.values():
                if at - began >= OLD_WAIT_S:
                    return "busy"
                pid, old_gone = None, at
            if pid is None or pid != seen:
                seen, since = pid, at
            elif at - since >= STABLE_S:
                return "yes"
            if at - old_gone >= START_WAIT_S:
                return "no"
            time.sleep(0.5)

    def _last_line(self) -> str:
        try:
            with open(self.helper / "helper.log", "rb") as fh:
                fh.seek(max(0, os.fstat(fh.fileno()).st_size - 4096))
                lines = fh.read().decode("utf-8", "replace").strip().splitlines()
        except OSError:
            return ""
        # Another line is the app's before it, on its way out.
        return lines[-1][:300] if lines and "not started" in lines[-1] else ""

    # one app in the place of another

    def get(self, record: dict) -> None:
        """The recorded app, fetched, checked and unpacked beside the old one."""
        for left in (self.other, *self.work.glob("fetch-*")):
            _delete(left)
        fetched = Path(tempfile.mkdtemp(prefix="fetch-", dir=str(self.work)))
        try:
            fetch(record["release"], fetched / ASSET, limit=record["size"])
            check_file(fetched / ASSET, record)
            r = run(DITTO, "-x", "-k", fetched / ASSET, fetched / "unpacked", timeout=120)
            if r.returncode != 0:
                raise AppError(f"the app could not be unpacked: {_said(r)}")
            if not is_recorded(fetched / "unpacked" / "Tacitus.app", record["cdhash"]):
                raise AppError("the unpacked app does not have the code hashes this release names")
            os.rename(fetched / "unpacked" / "Tacitus.app", self.other)
        finally:
            shutil.rmtree(fetched, ignore_errors=True)

    def put(self, record: dict) -> None:
        """The app at `other` into its place. state.json says so first: a run
        that ends here is finished by the next one (settle)."""
        self.app.parent.mkdir(mode=0o755, exist_ok=True)
        self.keep(swap={"cdhash": record["cdhash"]}, error=None)
        if os.path.lexists(self.app):
            swap(self.other, self.app)
        else:
            os.rename(self.other, self.app)

    def settle(self) -> str:
        """Finish a swap: "" when none is open, "waiting" while nobody can
        start the new app, "busy" while the old one still runs, "running"
        when the new one runs, "back" when it did not start and the old one,
        if there was one, is in its place again."""
        doing = self.state().get("swap")
        if not doing:
            _delete(self.other)
            return ""
        cdhash = doing["cdhash"]
        placed = is_recorded(self.app, cdhash)
        if not placed and not doing.get("failed"):      # it ended before the swap
            self.keep(swap=None)
            _delete(self.other)
            return ""
        if not doing.get("failed"):
            if not self.logged_in() or not self.loaded():
                return "waiting"
            starts = self._starts(cdhash)
            if starts == "busy":
                return "busy"
            if starts == "yes":
                self.keep(swap=None, refused=None, error=None)
                _delete(self.other)
                return "running"
            last = self._last_line()
            self.keep(swap=dict(doing, failed=True), refused=cdhash, error={
                "at": _now(), "why": f"the new app did not start in {START_WAIT_S} seconds"
                + (f"; its last line: {last}" if last else "")})
        if placed and self.other.is_dir():
            swap(self.other, self.app)
            error = self.state()["error"]
            self.keep(error=dict(error, why=error["why"] + "; the old app is back"))
        self.keep(swap=None)
        _delete(self.other)
        return "back"

    def bring_up(self, *, asked: bool) -> str:
        """The recorded app in its place and running, and one line about it.
        `asked`: the owner runs `install`, which loads the launch agent and
        tries again what the hourly run waits with."""
        with self.locked():
            record = read_record(self.tree)
            if record is None:
                if asked:
                    raise AppError("This release has no ready-built Mac app yet.")
                return ""
            for folder in (self.helper, self.queue) if asked else (self.helper,):
                folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            came = self.settle()
            if not asked and (came == "busy" or came == "waiting" and not self.state().get("reload")):
                return self._line(came)
            if came == "busy":      # a person does not wait for it a second time
                self.keep(reload=True)
            new = False
            if came not in ("waiting", "busy") and not is_recorded(self.app, record["cdhash"]):
                state = self.state()
                if not asked and state.get("refused") == record["cdhash"]:
                    return self._line(came)
                wait = state.get("fetch") or {}
                tries = wait.get("tries", 0) if wait.get("cdhash") == record["cdhash"] else 0
                if not asked and tries and time.time() < wait.get("retry_at", 0):
                    return self._line(came)
                try:
                    self.get(record)
                    self.put(record)
                except (AppError, OSError) as e:
                    self.keep(error={"at": _now(), "why": str(e)[:400]}, fetch={
                        "cdhash": record["cdhash"], "tries": tries + 1,
                        "retry_at": time.time() + BACKOFF_H[min(tries, len(BACKOFF_H) - 1)] * 3600})
                    raise
                self.keep(fetch=None)
                new, came = True, "waiting"
            logged_in = self.logged_in()
            loaded = logged_in and self.loaded()
            self.place_agent(loaded)
            if not logged_in:
                return "The Tacitus app is in place. It starts at the next login on this Mac's screen."
            again = self.state().get("reload")
            if again and loaded:
                self.unload()
            if again or asked and not loaded:
                self.load()
                self.keep(reload=None)
            elif not loaded:
                return self._line(came)
            if asked and not new and not self.state().get("swap"):
                if self._starts(record["cdhash"]) != "yes":
                    raise AppError(f"the Tacitus app does not run; {self.helper / 'helper.log'} says why")
                self.keep(error=None, refused=None)
                return "The Tacitus app is the one this release names, and it runs."
            return self._line(self.settle() or came)

    def _line(self, came: str) -> str:
        if came == "back":
            raise AppError(self.state()["error"]["why"])
        return {"running": "The new Tacitus app runs. macOS asks for the permissions it has not given to "
                           "this one: open Mail, then run python3 preprocessor/native_accounts.py request-access",
                "waiting": "The new Tacitus app is in place. It starts at the next login.",
                "busy": "The new Tacitus app is in place. It starts when the old one has finished its "
                        "work."}.get(came, "")

    def status(self) -> dict:
        """What the doctor reads; it changes nothing."""
        state, out = self.state(), {"asked": self.asked(), "error": None}
        try:
            record = read_record(self.tree)
        except AppError as e:
            record, out["error"] = None, {"at": _now(), "why": str(e)}
        out["recorded"] = {"release": record["release"], "cdhash": record["cdhash"]} if record else None
        out["installed"] = code_hashes(self.app)
        out["running"] = self.running()
        out["logged_in"] = self.logged_in()
        out["waiting"] = bool(state.get("swap"))
        out["error"] = out["error"] or state.get("error")
        return out

    def remove(self) -> str:
        with self.locked():
            if self.logged_in() and self.loaded():
                self.unload()
            for path in (self.agent, self.app, self.helper / "running.json"):
                _delete(path)
        shutil.rmtree(self.work, ignore_errors=True)
        return ("The Tacitus app and its launch agent are gone. The list of accounts "
                "(~/.ea-private/native-accounts.json) and the app's log stay.")


# ── the doctor ───────────────────────────────────────────────────────

def doctor_row(doc: dict) -> dict | None:
    """The doctor's row for what status() says; None on a Mac whose owner did
    not ask for the app."""
    if not doc["asked"]:
        return None
    now, why = doc["running"], (doc["error"] or {}).get("why", "")
    again = "python3 scripts/native_app.py install"

    def row(status, detail, fix=""):
        return {"status": status, "name": "the Tacitus app", "detail": detail, "fix": fix}
    if not now or not now["alive"]:
        if not doc["logged_in"]:
            return row("FAIL", "it does not run: nobody is logged in at this Mac's screen",
                       "log in to this Mac as its owner; the app starts by itself")
        return row("FAIL", "it does not run" + (f": {why}" if why else ""),
                   f"{again}; ~/Library/Application Support/Tacitus/helper/helper.log has the app's own words")
    if doc["recorded"] and now["code_hash"] not in doc["recorded"]["cdhash"].values():
        return row("WARN", "it runs, and this release names another one" + (f": {why}" if why else ""),
                   f"the hourly update brings it, or run {again}")
    return row("PASS", "it runs" + (", the one this release names" if doc["recorded"] else
                                    "; this release names none"))


# ── the command ──────────────────────────────────────────────────────

def _print_status(doc: dict) -> None:
    def hashes(value):
        return " ".join(f"{arch} {value[arch][:12]}" for arch in ARCHES) if value else "none"
    now = doc["running"]
    print("asked for:  " + ("yes" if doc["asked"] else "no (native_app.py install)"))
    print("recorded:   " + (f"{hashes(doc['recorded']['cdhash'])} ({doc['recorded']['release']})"
                            if doc["recorded"] else "none in this release"))
    print("installed:  " + hashes(doc["installed"]))
    print("running:    " + (f"{now['code_hash'][:12]} (process {now['pid']})" if now and now["alive"] else "no"))
    if not doc["logged_in"]:
        print("nobody is logged in at this Mac's screen; the app starts at the next login")
    if doc["error"]:
        print(f"last error: {doc['error'].get('why')} ({doc['error'].get('at')})")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The ready-built Tacitus app on this Mac (run as the owner)",
                                 allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("install", "ensure", "remove"):
        sub.add_parser(name, allow_abbrev=False)
    sub.add_parser("status", allow_abbrev=False).add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if sys.platform != "darwin":
        print("native_app.py: macOS only", file=sys.stderr)
        return 0 if a.cmd == "ensure" else 1
    if os.geteuid() == 0:
        print("native_app.py: run it as the Mac's owner, without sudo", file=sys.stderr)
        return 1
    try:
        mac = Mac()
        if a.cmd == "status":
            doc = mac.status()
            print(json.dumps(doc, indent=1, sort_keys=True)) if a.json else _print_status(doc)
            return 0
        if a.cmd == "ensure" and not mac.asked():
            return 0
        line = mac.remove() if a.cmd == "remove" else mac.bring_up(asked=a.cmd == "install")
    except (AppError, OSError) as e:
        print(f"native_app.py: {e}", file=sys.stderr)
        return 1
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
