#!/usr/bin/env python3
"""Codex's sign-ins on this computer: whose they are, whether each still
works, and the command that puts one back.

Two accounts can run Codex, each with a sign-in of its own:

  assistant  ea-bot, whose Codex answers chat turns and scheduled runs;
  owner      this user, whose Codex sorts the mail (hosted_text.codex,
             `as_owner`), and only while the routing table gives that task
             to Codex (owner_used). In the Docker install a person may leave
             this one out (docs/docker.md, Mail sorting).

`codex login status` reads the sign-in file and asks nobody, so a sign-in
that the provider ended still reads as signed in there. The runs
themselves know: codex_cli.run hands every result to `note`, and an owner
process keeps in `codex-runs.json` (the owner's own log folder) when a run
was last turned away for its sign-in, and when the assistant's program
last did not start. A run that answers removes both. A spent limit, a busy
service and a time-out say nothing about a sign-in (hosted_failure.kind)
and change nothing.

`state(account)` is the one answer, for the doctor and the sentinel:

  signed-in    the program says so and no run was turned away since;
  signed-out   the program says that there is no sign-in;
  refused      a run was turned away, and the sign-in file is not newer;
  unknown      the program did not answer (no sudo right, no program).

    codex_login.py status [assistant|owner]    print the states
    codex_login.py sorts-mail                  exit 0 when Codex sorts the mail
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ASSISTANT, OWNER = "assistant", "owner"
ACCOUNTS = (ASSISTANT, OWNER)
SIGNED_IN, SIGNED_OUT, REFUSED, UNKNOWN = "signed-in", "signed-out", "refused", "unknown"
RECORD = "codex-runs.json"
TIMEOUT_S = 30
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


# ── the record of the runs ───────────────────────────────────────────

def _path(record: str = RECORD) -> Path:
    import log_paths
    return log_paths.owner_log(record)


def _parsed(text: str) -> dict:
    try:
        doc = json.loads(text)
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def _records(record: str = RECORD) -> dict:
    """{account: {"refused": stamp, "not_started": stamp}}; {} with none
    and in any process but the owner's. `record`: the file, since Claude's
    runs have one of the same form (claude_login.py)."""
    import owner_trust
    if not owner_trust.is_owner_process():
        return {}
    try:
        return _parsed(owner_trust.read_owner_file(_path(record)).decode("utf-8", errors="replace"))
    except (OSError, owner_trust.OwnerTrustError):
        return {}


def recorded_at(account: str, what: str, record: str = RECORD) -> float | None:
    """When `what` was last recorded for `account`, in epoch seconds."""
    entry = _records(record).get(account)
    stamp = entry.get(what) if isinstance(entry, dict) else None
    try:
        return datetime.strptime(str(stamp), _STAMP).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def not_started_at() -> float | None:
    """When the assistant's Codex last ended before it said anything, for a
    reason that is the program's own; None when a run started since."""
    return recorded_at(ASSISTANT, "not_started")


def _verdict(result: dict) -> str | None:
    """What one run's result (codex_cli.run) says about its account:
    "refused" or "not_started", '' when it answered or worked, None when it
    says nothing either way."""
    import hosted_failure as hf
    error = str(result.get("harness_error") or "")
    if not error or result.get("num_turns"):
        return ""
    kind = hf.kind(error)
    if kind == hf.SIGN_IN:
        return "refused"
    # Codex names its thread before it asks its service anything. A run that
    # a signal ended (a person's Stop) says nothing about the program.
    if kind not in (hf.LIMIT, hf.BUSY, hf.TIMEOUT) and 0 < int(result.get("exit_code") or 0) < 128 \
            and not result.get("thread_id"):
        return "not_started"
    return None


def note(account: str, result: dict) -> None:
    """Keep what one run's result says about its account."""
    keep(account, lambda: _verdict(result))


def keep(account: str, verdict, record: str = RECORD, login=None) -> None:
    """Keep what `verdict` says of one run of `account`: a word as _verdict
    gives it. `login` names the login that a refused run used. In an owner
    process alone; never raises, since a record is no reason to lose an
    answer."""
    try:
        import owner_trust
        if account not in ACCOUNTS or not owner_trust.is_owner_process():
            return
        says = verdict()
        if says is None or (not says and account not in _records(record)):
            return      # nothing to say, or nothing to clear
        used = login() if login and says == "refused" else ""

        def change(old: str) -> str:
            doc = _parsed(old)
            was = doc.pop(account, None)
            if says:
                stamp = datetime.now(timezone.utc).strftime(_STAMP)
                # A program that did not start says nothing about the
                # sign-in; one that was turned away did start.
                kept = was if says == "not_started" and isinstance(was, dict) else {}
                doc[account] = {**kept, says: stamp, **({"login": used} if used else {})}
            return json.dumps(doc, indent=1, sort_keys=True) + "\n"
        owner_trust.update_owner_file(_path(record), change)
    except Exception as e:
        print(f"[{record}] the run's result was not kept: {type(e).__name__}", file=sys.stderr)


# ── the programs ─────────────────────────────────────────────────────

def bounded(cmd: list[str], *, given=None, timeout: float = TIMEOUT_S, **kw) -> subprocess.CompletedProcess | None:
    """Run `cmd` with `given` on its stdin; None when it did not start or
    did not end within `timeout`. A helper that sudo starts is root's, so
    this process cannot end it: it is left behind then, with its pipes
    closed, and never waited for (subprocess.run would wait for ever)."""
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL if given is None else subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd="/", **kw)
    except (OSError, subprocess.SubprocessError):
        return None
    try:
        out, err = proc.communicate(given, timeout=timeout)
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    finally:
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if pipe is not None:
                    pipe.close()
            except OSError:
                pass


def _run(cmd: list[str], env: dict | None = None) -> subprocess.CompletedProcess | None:
    """One short look; None when it did not end. The tests stand in here."""
    return bounded(cmd, env=env, text=True)


def command(account: str) -> tuple[list[str], dict | None]:
    """The start of a command line of `account`'s Codex, with its
    environment; ([], None) when it has no program."""
    if account == ASSISTANT:
        import codex_cli
        import codex_harness
        return codex_harness._bot_env() + [codex_cli.resident_program()], None
    import hosted_text
    exe = hosted_text.owner_binary()
    if not exe:
        return [], None
    # An nvm install's codex is a node script: its own folder holds node.
    return [exe], {**os.environ, "PATH": f"{Path(exe).parent}{os.pathsep}{os.environ.get('PATH', '')}"}


def program_version(account: str) -> str:
    """`codex --version` of the account's program; '' when it did not start."""
    cmd, env = command(account)
    r = _run(cmd + ["--version"], env) if cmd else None
    return " ".join(r.stdout.split())[:60] if r is not None and r.returncode == 0 else ""


def newer(a: str, b: str) -> bool:
    """Of two answers to `codex --version`, `a` is the later release."""
    def key(said: str) -> list[int]:
        m = re.search(r"(\d+)\.(\d+)\.(\d+)", said)
        return [int(n) for n in m.groups()] if m else []
    return bool(key(a) and key(b)) and key(a) > key(b)


def says_signed_in(account: str) -> bool | None:
    """`codex login status` of the account; None when it did not answer."""
    cmd, env = command(account)
    r = _run(cmd + ["login", "status"], env) if cmd else None
    said = f"{r.stdout}\n{r.stderr}".lower() if r is not None else ""
    if "not logged in" in said:
        return False
    return True if "logged in" in said else None


def _owner_folder() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _signed_in_at(account: str) -> float | None:
    """When the account's sign-in file was last written; None unread."""
    if account == OWNER:
        try:
            return (_owner_folder() / "auth.json").stat().st_mtime
        except OSError:
            return None
    import codex_harness
    r = _run(codex_harness._bot_env() + [
        "/usr/bin/python3", "-I", "-c", "import os, sys; print(int(os.stat(sys.argv[1]).st_mtime))",
        str(codex_harness.BOT_HOME / ".codex" / "auth.json")])
    said = r.stdout.strip() if r is not None and r.returncode == 0 else ""
    return float(said) if said.isascii() and said.isdigit() and len(said) < 12 else None


def state(account: str) -> str:
    """SIGNED_IN, SIGNED_OUT, REFUSED or UNKNOWN."""
    says = says_signed_in(account)
    if says is False:
        return SIGNED_OUT
    refused = recorded_at(account, "refused")
    if refused is not None:
        at = _signed_in_at(account)
        if at is None or at <= refused:
            return REFUSED
    return SIGNED_IN if says else UNKNOWN


def in_docker() -> bool:
    """This is the Docker install (compose.yaml sets the name), where a step
    at the computer is a Compose command."""
    return os.environ.get("EA_CONTAINER") == "docker"


def sign_in_command(account: str) -> str:
    """The one command that signs `account` in again. It prints a link and
    a code to type there."""
    if in_docker():
        service = "owner" if account == OWNER else "agent"
        return f"docker compose run --rm {service} codex login --device-auth"
    if account == OWNER:
        return "codex login --device-auth"
    cmd, _ = command(ASSISTANT)
    # Without sudo's -n: the person is there to give the password.
    return "cd / && " + shlex.join([a for a in cmd if a != "-n"] + ["login", "--device-auth"])


def owner_used() -> bool:
    """The owner's own Codex has work: it sorts the mail (sorts_mail). In
    the Docker install that sign-in is the person's choice, so there it
    counts only once it is made, and only in a container that has it."""
    import codex_confined
    return sorts_mail() and not (codex_confined.in_image() and _signed_in_at(OWNER) is None)


def owner_left_out() -> bool:
    """This is the Docker install, and the person made no Codex sign-in of
    their own. False too in a container without the owner-codex volume (the
    bot's): it cannot tell a sign-in that is not made from one it does not
    see."""
    import codex_confined
    return codex_confined.in_image() and os.path.ismount(_owner_folder()) and _signed_in_at(OWNER) is None


def owner_turned_away() -> bool:
    """In a container without the owner-codex volume (the bot's): Codex is to
    sort the mail, and its last run was turned away for the owner's sign-in.
    `state` cannot tell there, since the sign-in is not to be seen."""
    import codex_confined
    return bool(codex_confined.in_image() and not os.path.ismount(_owner_folder()) and sorts_mail()
                and recorded_at(OWNER, "refused") is not None)


def sorts_mail(harness: str = "codex") -> bool:
    """The mail tagger is on, no local model tags, and the routing table
    gives the task to Codex (or to `harness`)."""
    try:
        import mail_tagger
        import model_routing
        return bool(mail_tagger.enabled() and not mail_tagger._remote_mode()
                    and model_routing.harness_of(model_routing.hosted_model("tagging")) == harness)
    except Exception:
        return False


def words(account: str, found: str) -> str:
    """One plain clause for a sign-in that is not there (SIGNED_OUT or
    REFUSED), the same each time it is asked."""
    whose = "ea-bot's Codex" if account == ASSISTANT else "your own Codex, which sorts your mail,"
    return f"{whose} is signed out" + (" (the last run was turned away for its sign-in)" if found == REFUSED else "")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv == ["sorts-mail"]:
        return 0 if sorts_mail() else 1
    if argv[:1] != ["status"] or any(a not in ACCOUNTS for a in argv[1:]):
        print(__doc__)
        return 2
    print(json.dumps({a: state(a) for a in argv[1:] or ACCOUNTS}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
