#!/usr/bin/env python3
"""The one builder for a non-interactive Codex run (`codex exec`), the
Codex twin of claude_cli for the lanes and tests that can run on either
harness.

Codex loads no CLAUDE.md, so a prompt built for it carries the operating
instructions itself (prompt_logic.build_claude_md with nothing
discovered). It runs model commands in its own sandbox: `read-only`
reads anywhere and writes nowhere; `workspace-write` writes only under
the working root (`-C`), the `--add-dir` directories and the temp dirs
(/tmp and $TMPDIR, or the `tmp_dir` a run names in their place). A lane
that must write the EA state passes that directory, never the code tree.
Network is off inside the sandbox (codex_confined.py shows that it holds
on this computer); the hosted `web_search` tool (`search=True`)
runs on the provider's side and needs none.

Every command line, a first run and a resumed one, states its own limits
(limit_flags), over what the account's ~/.codex/config.toml, its rules or
a `.codex` folder in the working folder says. The model, the reasoning
effort and the provider still come from that config.toml.

    codex_cli.py probe            exit 0 when codex answers a trivial prompt
    codex_cli.py version          the installed version, or exit 1
    codex_cli.py accepts          exit 0 when codex knows the options of a turn; no model call

`run()` returns the same shape provider._invoke_claude returns, so an
eval or a release case reads either harness's result the same way.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CODEX_BIN = os.environ.get("EA_CODEX_BIN", "codex")
PROBE_TIMEOUT_S = 120
SANDBOXES = ("read-only", "workspace-write")
# Features off in every run: the account's apps, its plugins, its hooks and
# Codex's own memories. EA work goes through the EA's own scripts, and what
# one run learns reaches the next one only through the EA's own stores.
RUN_OFF = ("apps", "plugins", "hooks", "memories")
# What Codex says at start-up, before any turn, about a feature name that
# its version does not have.
UNKNOWN_FEATURE_RE = re.compile(r"^Error: Unknown feature flag: ([\w.-]+)\s*$", re.M)
# The names a program on this computer stopped at (run), by whether it runs
# as the resident and its name: its next run leaves them out at once.
_unknown_features: dict[tuple, set[str]] = {}
# The variables a command reads its temp dir from (temp_flags).
TEMP_VARS = ("TMPDIR", "TMP", "TEMP")
# The folder in this user's home a probe starts in (probe_root).
PROBE_DIR_NAME = ".ea-codex-probe"


def binary() -> str | None:
    """The codex binary on PATH (or EA_CODEX_BIN), None when absent. In a
    container it is the image's own (codex_confined.image_program)."""
    import codex_confined
    return codex_confined.image_program() or shutil.which(CODEX_BIN)


def resident_program() -> str:
    """The codex a run behind a prefix (as the resident) starts: `codex` on
    the PATH the prefix sets. On a Mac that PATH also holds Homebrew's
    folders, where the owner's Codex can be, so there it is the resident's
    own copy by its path: the one deploy/enable-codex.sh checked. An
    EA_CODEX_BIN that is a path is used as it is. In a container it is the
    image's own by its path (codex_confined.image_program): the one the
    check at the start tried."""
    import codex_confined
    if own := codex_confined.image_program():
        return own
    if sys.platform != "darwin" or "/" in CODEX_BIN:
        return CODEX_BIN
    import owner_trust
    return str(owner_trust.resident_home() / ".local" / "bin" / CODEX_BIN)


def version() -> str:
    b = binary()
    if not b:
        return ""
    try:
        r = subprocess.run([b, "--version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return (r.stdout or "").strip()


def temp_flags(tmp_dir) -> list[str]:
    """The config overrides that give a workspace-write run `tmp_dir` as its
    temp dir in place of the shared ones.

    By default the sandbox makes /tmp and $TMPDIR writable roots too, and
    in every writable root it mounts `.git`, `.agents`, `.codex` and `.aws`
    read-only, making an empty folder for each one that is missing and
    removing it when the command ends. A command that does not end cleanly
    (its process group killed) leaves those folders, and an empty `.git`
    makes Claude Code and Codex take its folder for a project root for
    every run below it, whoever owns the run (Codex then loads the skills in
    the `.agents` beside it). With these flags /tmp and $TMPDIR are no
    roots, and the commands get `tmp_dir` as TMPDIR, TMP and TEMP; the
    caller passes `tmp_dir` as a root (build does)."""
    d = json.dumps(str(tmp_dir))
    flags = ["-c", "sandbox_workspace_write.exclude_slash_tmp=true",
             "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true"]
    for var in TEMP_VARS:
        flags += ["-c", f"shell_environment_policy.set.{var}={d}"]
    return flags


def shell_flags() -> list[str]:
    """On a Mac, no login shell for the commands: one runs macOS's
    path_helper (/etc/zprofile), which puts /usr/bin and its Python 3.9
    before the PATH the run was given."""
    return ["-c", "allow_login_shell=false"] if sys.platform == "darwin" else []


def _toml(value) -> str:
    """A string as a TOML basic string, for a `-c` value or a quoted key."""
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")


def limit_flags(*, cwd, sandbox: str, roots=(), search: bool = False, servers=()) -> list[str]:
    """The limits a run states for itself, over what any config file says:

    - its commands have no network, and a workspace-write run writes only
      in `roots` and the working root;
    - no command leaves the sandbox: there is nobody to ask, and the
      account's rules files are left out (`--ignore-rules`);
    - the hosted web search is off, or live when the caller asks for it;
    - Codex starts no program when a turn ends (`notify`), and none of
      `servers`, the MCP servers the account's config names;
    - the working folder is not a trusted project, so a `.codex` folder in
      it configures nothing and an AGENTS.md there is not read (a prompt
      carries its own instructions)."""
    flags = ["-c", "sandbox_workspace_write.network_access=false"]
    if sandbox == "workspace-write":
        flags += ["-c", f"sandbox_workspace_write.writable_roots=[{', '.join(_toml(d) for d in roots)}]"]
    flags += ["-c", 'approval_policy="never"', "--ignore-rules",
              "-c", f'web_search="{"live" if search else "disabled"}"',
              "-c", "notify=[]"]
    if servers:
        off = ", ".join(f"{_toml(name)}={{enabled=false}}" for name in servers)
        flags += ["-c", f"mcp_servers={{{off}}}"]
    folders = dict.fromkeys((str(cwd), os.path.realpath(cwd)))
    untrusted = ", ".join(f'{_toml(d)}={{trust_level="untrusted"}}' for d in folders)
    return flags + ["-c", f"projects={{{untrusted}}}"]


def config_path(prefix=(), env=None) -> Path:
    """The config.toml of the account a run is made as: the resident's
    behind a prefix, else the one the run's own environment names."""
    if prefix:
        import owner_trust
        return owner_trust.resident_home() / ".codex" / "config.toml"
    env = os.environ if env is None else env
    home = env.get("CODEX_HOME") or Path(env.get("HOME") or Path.home()) / ".codex"
    return Path(home) / "config.toml"


def config_servers(path, *, resident: bool = False) -> list[str] | None:
    """The MCP servers that config.toml names. None when they are not
    known: the file is missing, cannot be read or is no TOML, or it names
    some and this Python has no TOML reader (3.10). The resident's file is
    read with the resident's own access (resident_io), this user's own as
    any file."""
    if resident:
        import resident_io
        data = resident_io.read_bytes(path)
    else:
        try:
            data = Path(path).read_bytes()
        except OSError:
            data = None
    if data is None:
        return None
    try:
        text = data.decode("utf-8")
        try:
            import tomllib
        except ImportError:
            return None if "mcp_servers" in text else []
        servers = tomllib.loads(text).get("mcp_servers", {})
    except ValueError:
        return None
    return sorted(servers) if isinstance(servers, dict) else None


def build(*, cwd, model: str = "", sandbox: str = "read-only", add_dirs=(),
          last_message_file=None, ephemeral: bool = True, resume: str = "",
          disable=(), codex_bin: str = "", tmp_dir=None, search: bool = False,
          servers=(), own_config: bool = True, unknown=()) -> list[str]:
    """The command line for one run. The prompt goes on stdin (`-`), so
    no instruction text ever sits in a process listing. `disable` names
    Codex features to turn off for the run besides RUN_OFF (hosted_text
    turns every tool off); `unknown` names the ones this Codex does not
    have and would stop at. `codex_bin` names the binary (default: the one
    on PATH). `search` and `servers` go to limit_flags. `own_config` False
    leaves the account's config.toml out (run, when its MCP servers are
    not known).

    `resume` names a thread from an earlier run (its `thread_id`): the
    command is then `codex exec resume <id>`, which keeps that thread's
    working root and sandbox (resume takes no --sandbox, -C or --add-dir),
    so the process cwd is the thread's root and the sandbox is restated
    as config overrides. A thread meant to be resumed is started with
    ephemeral=False.

    `tmp_dir`, for a workspace-write run, is a writable root that stands in
    for /tmp and $TMPDIR (temp_flags); a read-only run writes nowhere and
    ignores it."""
    if sandbox not in SANDBOXES:
        raise ValueError(f"sandbox must be one of {SANDBOXES}")
    add_dirs = [Path(d) for d in add_dirs]
    tmp_dir = Path(tmp_dir) if tmp_dir and sandbox == "workspace-write" else None
    if tmp_dir is not None and tmp_dir not in add_dirs:
        add_dirs.append(tmp_dir)
    if resume:
        cmd = [codex_bin or binary() or CODEX_BIN, "exec", "resume", str(resume), "--skip-git-repo-check", "--json",
               "-c", f'sandbox_mode="{sandbox}"']
    else:
        cmd = [codex_bin or binary() or CODEX_BIN, "exec", "--skip-git-repo-check", "--color", "never",
               "--json", "--sandbox", sandbox, "-C", str(cwd)]
        for d in add_dirs:
            cmd += ["--add-dir", str(d)]
    cmd += limit_flags(cwd=cwd, sandbox=sandbox, roots=add_dirs, search=search, servers=servers)
    if not own_config:
        cmd.append("--ignore-user-config")
    for feature in dict.fromkeys((*RUN_OFF, *disable)):
        if feature not in unknown:
            cmd += ["--disable", str(feature)]
    if tmp_dir is not None:
        cmd += temp_flags(tmp_dir)
    cmd += shell_flags()
    if ephemeral:
        cmd.append("--ephemeral")
    if model:
        cmd += ["-m", model]
    if last_message_file:
        cmd += ["-o", str(last_message_file)]
    cmd.append("-")
    return cmd


def parse_events(stdout: str, *, elapsed: dict | None = None, summarize=None) -> dict:
    """What the JSONL event stream says: the agent's messages in order,
    the commands it ran and the hosted web searches it made (`tool`
    "web_search", the query as its input), the files it changed, the
    usage, and any error items that are not the enterprise-config
    notices codex prints on every run. `failed` is why the turn ended
    without completing (a
    `turn.failed` or a stream `error` event: a usage limit, a dropped
    connection), empty when it did not say.

    A command keeps the end of its output. `elapsed` maps an item id to
    the seconds its command ran (the streaming read measures it; the
    events carry no clock), kept as `elapsed_s`. `summarize(command,
    output)` is the caller's short reading of a command's whole output,
    kept as `summary` when it gives one."""
    messages, tool_calls, files, errors = [], [], [], []
    usage: dict = {}
    turns = 0
    thread_id = ""
    failed = ""
    for line in (stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        t = ev.get("type")
        if t == "thread.started":
            thread_id = str(ev.get("thread_id") or "")
            continue
        if t == "turn.completed":
            turns += 1
            usage = ev.get("usage") or usage
            continue
        if t in ("turn.failed", "error"):
            err = ev.get("error") if isinstance(ev.get("error"), dict) else ev
            failed = str(err.get("message") or failed or "the turn failed")
            continue
        if t != "item.completed":
            continue
        item = ev.get("item") or {}
        kind = item.get("type")
        if kind == "agent_message":
            messages.append(str(item.get("text") or ""))
        elif kind == "command_execution":
            command = str(item.get("command") or "")
            output = str(item.get("aggregated_output") or "")
            call = {"tool": "Bash", "input": {"command": command},
                    "exit_code": item.get("exit_code"), "output": output[-2000:]}
            secs = (elapsed or {}).get(item.get("id"))
            if secs is not None:
                call["elapsed_s"] = round(float(secs), 2)
            if summarize is not None:
                try:
                    summary = summarize(command, output)
                except Exception:
                    summary = None
                if summary:
                    call["summary"] = str(summary)
            tool_calls.append(call)
        elif kind == "web_search":
            # The hosted search runs on the provider's side: a read with
            # no command and no output, kept so a trace shows it.
            tool_calls.append({"tool": "web_search", "input": {"query": str(item.get("query") or "")},
                               "exit_code": None, "output": ""})
        elif kind == "file_change":
            files += [str(c.get("path") or "") for c in item.get("changes") or []]
        elif kind == "error":
            msg = str(item.get("message") or "")
            if "requirements layers" not in msg:
                errors.append(msg)
    return {"messages": messages, "tool_calls": tool_calls, "files": files,
            "usage": usage, "turns": turns, "errors": errors, "thread_id": thread_id, "failed": failed}


class _Done:
    def __init__(self, stdout: str, stderr: str, returncode: int, elapsed: dict | None = None):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode
        self.elapsed = elapsed or {}


def clock_command(ev, started: dict, elapsed: dict, now: float) -> None:
    """Note one event's arrival at `now`: a command item's start goes in
    `started`, and its end puts the seconds between the two in `elapsed`,
    both by item id."""
    if not isinstance(ev, dict):
        return
    item = ev.get("item") or {}
    iid = item.get("id")
    if not iid or item.get("type") != "command_execution":
        return
    if ev.get("type") == "item.started":
        started[iid] = now
    elif ev.get("type") == "item.completed" and iid in started:
        elapsed[iid] = now - started.pop(iid)


def _run_streaming(cmd, prompt: str, *, timeout: int, cwd: str, env, on_event,
                   on_process=None) -> "_Done":
    """The same run, read line by line: each JSONL event goes to on_event
    as it arrives, and each command's run time is measured from its start
    and end events (`_Done.elapsed`). A run past its timeout is ended and
    reported as subprocess.run would (TimeoutExpired)."""
    import threading
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, cwd=cwd, env=env)
    if on_process is not None:
        on_process(p)

    def feed():
        try:
            p.stdin.write(prompt)
            p.stdin.close()
        except (OSError, ValueError):
            pass
    threading.Thread(target=feed, daemon=True).start()
    expired = threading.Event()

    def stop():
        expired.set()
        try:
            p.terminate()
            p.wait(timeout=10)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass
    timer = threading.Timer(timeout, stop)
    timer.daemon = True
    timer.start()
    lines = []
    started: dict = {}
    elapsed: dict = {}
    try:
        for line in p.stdout:
            lines.append(line)
            s = line.strip()
            if not s.startswith("{"):
                continue
            try:
                ev = json.loads(s)
            except ValueError:
                continue
            clock_command(ev, started, elapsed, time.monotonic())
            if on_event is not None:
                try:
                    on_event(ev)
                except Exception:
                    pass
        p.wait()
    finally:
        timer.cancel()
    if expired.is_set():
        raise subprocess.TimeoutExpired(cmd, timeout)
    err = ""
    try:
        err = p.stderr.read() if p.stderr else ""
    except (OSError, ValueError):
        pass
    return _Done("".join(lines), err, p.returncode, elapsed)


def _new_unknown(r, unknown, turned_off) -> str:
    """The name in `turned_off` this Codex stopped at before its turn, ''
    when the run did not end that way or the name is already left out."""
    if not r.returncode or (r.stdout or "").strip():
        return ""
    m = UNKNOWN_FEATURE_RE.search(r.stderr or "")
    name = m.group(1) if m else ""
    return name if name in turned_off and name not in unknown else ""


def run(prompt: str, *, cwd, model: str = "", sandbox: str = "read-only", add_dirs=(),
        timeout: int = 600, env: dict | None = None, prefix=(), last_message_dir=None,
        ephemeral: bool = True, resume: str = "", on_event=None, disable=(),
        codex_bin: str = "", tmp_dir=None, search: bool = False, summarize=None,
        on_process=None) -> dict:
    """One non-interactive run. Returns {"output", "tool_calls",
    "exit_code", "duration_s", "harness_error", "num_turns", "usage",
    "files", "stderr", "thread_id"}: `output` is the agent's final message
    (the `-o` file, else the last agent_message event); `harness_error`
    names why the run was not measured (no binary, a non-zero exit with no
    message, a timeout, an error item); `thread_id` is the Codex thread,
    which a later run continues with `resume=` (started with
    ephemeral=False, or Codex keeps nothing); `stream` is the run's JSONL
    events as codex wrote them, for the work record (item_work).

    `prefix` goes before the command (`sudo -u ea-bot env ...` runs codex
    as the resident; the binary is then the resident's
    (resident_program), so the owner's `binary()` check is skipped);
    `last_message_dir` is where the `-o` file goes, a directory that user
    can write (the owner's temp dir is not). `on_event`, when given, gets
    each JSONL event as it arrives (the turn's progress line reads the
    command items), and each command keeps its run time (`elapsed_s`);
    without it the run is read whole at the end and no command is timed.
    `summarize` is parse_events'. `tmp_dir` is the run's temp dir in place
    of /tmp (build, temp_flags); the caller makes it. `search` turns on the
    hosted `web_search` tool (live results; the provider runs it, so the
    sandbox still has no network). `on_process` receives the child before
    it reads the prompt, so the caller can cancel it.

    The run states its limits (limit_flags). The MCP servers it turns off
    are the ones the account's config.toml names (config_servers); when
    they are not known, the run leaves that file out. A Codex without one
    of the features the run turns off stops before the turn and names it:
    the run then starts again without that name, and says so on stderr.

    In a container nothing starts before the check of Codex's own sandbox
    has passed there (codex_confined.container_refusal).

    What the result says about the account's sign-in is kept for the doctor
    and the sentinel (codex_login.note)."""
    import codex_confined
    if refused := codex_confined.container_refusal():
        return {"output": "", "tool_calls": [], "exit_code": 126, "duration_s": 0.0,
                "harness_error": refused, "num_turns": 0,
                "usage": {}, "files": [], "stderr": refused}
    prefix = list(prefix or ())
    b = codex_bin or binary()
    if not b and not prefix:
        return {"output": "", "tool_calls": [], "exit_code": 127, "duration_s": 0.0,
                "harness_error": f"codex not found ({CODEX_BIN})", "num_turns": 0,
                "usage": {}, "files": [], "stderr": ""}
    # The -o file: the owner's temp dir when codex runs as the owner; a file
    # under `last_message_dir` (which the run's user can write and this
    # process can read) when a prefix runs it as another user.
    td_ctx = None if last_message_dir else tempfile.TemporaryDirectory(prefix="ea-codex-")
    try:
        if last_message_dir:
            last = Path(last_message_dir) / f"last-message-{os.getpid()}-{int(time.time())}.txt"
        else:
            last = Path(td_ctx.name) / "last-message.txt"
        servers = config_servers(config_path(prefix, env), resident=bool(prefix))
        unknown = _unknown_features.setdefault((bool(prefix), resident_program() if prefix else b), set())

        def attempt():
            cmd = build(cwd=cwd, model=model, sandbox=sandbox, add_dirs=add_dirs,
                        last_message_file=last, ephemeral=ephemeral, resume=resume,
                        tmp_dir=tmp_dir, disable=disable, codex_bin=codex_bin, search=search,
                        servers=servers or (), own_config=servers is not None, unknown=unknown)
            if prefix:
                cmd = prefix + [resident_program()] + cmd[1:]
            # cwd is the thread's root: a resumed thread takes it from the
            # process (resume has no -C), and sudo keeps it for the child.
            if on_event is None and on_process is None:
                return subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                                      timeout=timeout, cwd=str(cwd), env=env)
            return _run_streaming(cmd, prompt, timeout=timeout, cwd=str(cwd), env=env,
                                  on_event=on_event, on_process=on_process)

        start = time.time()
        try:
            r = attempt()
            while name := _new_unknown(r, unknown, (*RUN_OFF, *disable)):
                unknown.add(name)
                print(f"[codex_cli] this Codex has no feature {name!r}; the run goes on without turning it off",
                      file=sys.stderr)
                r = attempt()
        except subprocess.TimeoutExpired:
            return {"output": "", "tool_calls": [], "exit_code": -1, "duration_s": float(timeout),
                    "harness_error": f"codex timed out after {timeout}s", "num_turns": 0,
                    "usage": {}, "files": [], "stderr": ""}
        except OSError as e:
            return {"output": "", "tool_calls": [], "exit_code": 126, "duration_s": 0.0,
                    "harness_error": f"codex could not start: {e}", "num_turns": 0,
                    "usage": {}, "files": [], "stderr": ""}
        duration = time.time() - start
        parsed = parse_events(r.stdout, elapsed=getattr(r, "elapsed", None), summarize=summarize)
        output = ""
        try:
            output = last.read_text().strip()
        except OSError:
            pass
        if not output and parsed["messages"]:
            output = parsed["messages"][-1].strip()
    finally:
        if td_ctx is not None:
            td_ctx.cleanup()
    # An error item ends the run only when no final message came out of
    # it: codex also reports advisories as error items (unknown model
    # metadata, a fallback), and a run that still answered was measured.
    # A turn that failed, or a run that exited non-zero with no turn
    # completed, did not answer either: the last message it left is a
    # note on work it never finished, not its reply.
    harness_error = ""
    if parsed["failed"] or (output and r.returncode != 0 and not parsed["turns"]):
        harness_error = ("codex turn failed: " + (parsed["failed"] or f"exit {r.returncode}"))[:300]
    elif not output:
        if parsed["errors"]:
            harness_error = "codex error: " + "; ".join(parsed["errors"])[:300]
        elif r.returncode != 0:
            harness_error = f"codex exit {r.returncode}: {(r.stderr or '').strip()[-300:]}"
        else:
            harness_error = "codex produced no final message"
    result = {"output": "" if harness_error else output, "tool_calls": parsed["tool_calls"],
              "exit_code": r.returncode, "duration_s": duration, "harness_error": harness_error,
              "warnings": parsed["errors"] if output else [],
              "num_turns": parsed["turns"], "usage": parsed["usage"], "files": parsed["files"],
              "stderr": (r.stderr or "")[-500:], "thread_id": parsed["thread_id"],
              "stream": r.stdout or ""}
    import codex_login
    codex_login.note(codex_login.ASSISTANT if prefix else codex_login.OWNER, result)
    return result


def _others_can_write_above(d: Path) -> str:
    """'' when no user but this one and root can write a folder above `d`,
    else the first that fails."""
    me = os.geteuid()
    for a in d.parents:
        try:
            st = os.lstat(a)
        except OSError as e:
            return f"{a}: {e.strerror}"
        if st.st_uid not in (me, 0) or st.st_mode & 0o022:
            return f"{a} is writable by another user"
    return ""


def probe_root(home=None) -> Path:
    """The folder a probe starts in: PROBE_DIR_NAME in `home`, by default
    this user's passwd home (not $HOME), made 0700. Codex takes the folder
    of a `.git` above its working directory for the project root and loads
    the skills in the `.agents` beside it, and any user can make both in
    the system temp dir; here only this user and root can write the folder
    and every folder above it. RuntimeError when it is a link, not this
    user's, or another user can write a folder above it."""
    if home is None:
        import pwd
        home = pwd.getpwuid(os.geteuid()).pw_dir
    root = Path(home) / PROBE_DIR_NAME
    try:
        root.mkdir(mode=0o700, exist_ok=True)
        st = os.lstat(root)
    except OSError as e:
        raise RuntimeError(f"cannot make {root}: {e}") from e
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid():
        raise RuntimeError(f"{root} is not a plain folder of this user's")
    if st.st_mode & 0o077:
        os.chmod(root, 0o700)
    why = _others_can_write_above(root)
    if why:
        raise RuntimeError(why)
    return root


def probe(timeout: int = PROBE_TIMEOUT_S) -> tuple[bool, str]:
    """(ok, detail): whether codex answers a trivial prompt, read-only, in
    an empty directory under probe_root. The detail names the version or
    the failure."""
    if not binary():
        return False, f"codex not on PATH ({CODEX_BIN})"
    try:
        root = probe_root()
    except RuntimeError as e:
        return False, f"probe refused: {e}"
    with tempfile.TemporaryDirectory(prefix="ea-codex-probe-", dir=root) as td:
        res = run("Reply with exactly the word OK and nothing else.", cwd=td,
                  sandbox="read-only", timeout=timeout)
    if res["harness_error"]:
        return False, res["harness_error"]
    if "OK" not in res["output"].upper():
        return False, f"unexpected answer: {res['output'][:80]!r}"
    return True, version() or "codex"


def accepts(codex_bin: str = "") -> tuple[bool, str]:
    """(ok, detail): this Codex knows every option of a turn's command line,
    a new one's and a resumed one's. `--help` stands where the prompt goes,
    so Codex reads the line, answers and ends: no model and no sign-in."""
    b = codex_bin or binary()
    if not b:
        return False, f"codex not found ({CODEX_BIN})"
    for resume in ("", "check"):
        line = build(cwd=Path.cwd(), sandbox="workspace-write", tmp_dir=Path.cwd(), codex_bin=b, resume=resume,
                     last_message_file="last-message")
        try:
            r = subprocess.run(line[:-1] + ["--help"], capture_output=True, text=True, errors="replace",
                               timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            return False, str(e)[:200]
        if r.returncode:
            return False, (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[0][:200]
    return True, "it knows the options of a turn"


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["accepts"]:
        ok, detail = accepts()
        print(json.dumps({"ok": ok, "detail": detail}))
        return 0 if ok else 1
    if argv[:1] == ["probe"]:
        ok, detail = probe()
        print(json.dumps({"ok": ok, "detail": detail}))
        return 0 if ok else 1
    if argv[:1] == ["version"]:
        v = version()
        print(v or "codex not found")
        return 0 if v else 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
