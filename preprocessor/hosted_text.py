#!/usr/bin/env python3
"""One tool-less hosted call, on Claude or on Codex.

Three routing tasks make a tool-less call to a hosted model:
`thread_state` (web_thread_state: the web chat's conversation states),
`review` (briefing_review: the briefing's pre-send review, and the
still-open audit it falls back to; open_claims_audit: the open-claim
audit's verdict and rewrite of a briefing by a hosted model;
ledger_reconcile: the nightly reconcile; sched_agent: the backstop on
local scheduling writes) and `tagging` (mail_tagger: Outlook categories).
Each one asks `model_for(task)` which hosted model the owner's routing
table names for it, among the models set up on this computer
(model_routing.hosted_model; Claude unless the table says Codex or only
Codex is set up) and runs it:

  claude  mail_privacy._run_claude(prompt, model, "") as the resident,
          as before (the tagger keeps its own owner-side Claude run);
  codex   `codex exec` with every tool off (CODEX_OFF: the shell, the
          image viewer, the browser, the computer and the image maker;
          codex_cli turns off the apps, the plugins, the hooks and the
          web search in every run), read-only, ephemeral, on the
          account's own model. As the resident by
          default, in an empty working folder of its own (TEXT_CWD); with
          `as_owner` as the owner, which the tagger needs: its prompt
          carries the mail text, which never enters the resident's space.

A Codex run that gives no answer (a harness error, a timeout, an empty
reply) hands the call to Claude once (`run`) while Claude is set up here
(model_routing.fallback), and the result says so (`fell_back`), so a
night's reconcile or a tick's states never stop on Codex. With Codex
alone the call ends: the result is the failed run, its rc and its reason,
with `failed`, the line a person can read. The result is _run_claude's
shape: {"text", "cost_usd", "rc", "stderr"}, plus "model_used" (claude |
codex) and "fell_back".

With `"work_record": "on"` each call, its prompt and its answer go to the
work record (item_work.py), owner-private. The callers are owner
processes (the bot, the briefing run, the nightly reconcile, the tagger);
in any other process the record is off and nothing is written.

The call goes by the model's harness (CALLS), never by its name: a second
hosted model on the Codex CLI takes the same call, and a new harness is
one function here and one CALLS entry. Claude is the base
(model_routing.is_base): the caller's own Claude run, and the fallback.

    hosted_text.py probe [--as-owner]   one tool-less Codex call; exit 0 on an answer
"""
from __future__ import annotations

import glob
import hashlib
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Every Codex tool off: a tool-less call reads its prompt and answers, as
# a Claude run with `--tools ""` does. With the shell off the model runs
# no command, so even the owner's run reads nothing the prompt does not
# carry.
CODEX_OFF = ("shell_tool", "unified_exec", "view_image", "browser_use", "browser_use_external",
             "in_app_browser", "computer_use", "image_generation")
# The line before the prompt: it has no tools, and its answer is the text.
CODEX_PREAMBLE = ("Answer from the text below alone. You have no tools: run nothing and read "
                  "nothing. Reply with the answer the text asks for and nothing else.")
CODEX_TIMEOUT_S = 600
# In the owner-private folder: the command whose Codex passed the setup
# step's sandbox check. deploy/enable-codex.sh alone writes it.
CODEX_CHECKED = "codex-checked"
# The tool-less call of each harness besides Claude's own (the caller's
# `claude`): the name of the function in this module, looked up when the
# call is made.
CALLS = {"codex": "codex"}


def _routing():
    import model_routing
    return model_routing


def model_for(task: str) -> str:
    """The hosted model (`claude`, `codex`) the routing table names for
    `task`, among the models set up here; the first of those that can take
    the task when the table cannot be read. Raises SetUpUnread when the
    record of what is set up is not usable."""
    mr = _routing()
    try:
        return mr.hosted_model(task)
    except mr.RoutingRefused:
        raise
    except Exception as e:
        used = mr.choose(task, mr.BASE)
        print(f"hosted_text: the routing table is unread, {task} runs on {used}: {e}", file=sys.stderr)
        return used


def _no_answer(model: str, result: dict) -> dict:
    """The result of a call that ends without an answer: no other model
    takes it. `failed` says why and what to do, in plain words."""
    import hosted_failure
    mr = _routing()
    return {**result, "text": "", "rc": result.get("rc") or 1, "model_used": model, "fell_back": "",
            "failed": hosted_failure.ended(str(result.get("stderr") or ""),
                                           mr.MODEL_NAMES.get(mr.family(model), model), again="try again")}


def is_base(model: str) -> bool:
    """`model` is the base hosted model, whose call is the caller's own
    Claude run."""
    return _routing().is_base(model)


def _call(model: str, prompt: str, **kw) -> dict:
    name = CALLS.get(_routing().harness_of(model), "")
    fn = getattr(sys.modules[__name__], name, None) if name else None
    if fn is None:
        return {"text": "", "cost_usd": None, "rc": 127, "stderr": f"no tool-less call for {model}",
                "usage": {}}
    return fn(prompt, **kw)


def call(model: str, prompt: str, *, task: str = "", **kw) -> dict:
    """One tool-less call on `model`'s harness (CALLS), with `codex`'s
    keywords (`timeout`, `as_owner`). rc 127 and the reason in stderr when
    the harness has no tool-less call here. The call goes to the work
    record under `task` (default: the model's name)."""
    t0 = time.monotonic()
    r = _call(model, prompt, **kw)
    _work_record(task or model, prompt, {**r, "model_used": model}, model=model,
                 seconds=time.monotonic() - t0, timeout=kw.get("timeout"))
    return r


def _work_record(task: str, prompt: str, result: dict, *, model: str, seconds: float,
                 timeout=None) -> None:
    """The call, its prompt and its answer in the work record (item_work.py),
    when the owner turned it on. Never raises."""
    try:
        import item_work
        if item_work.enabled():
            harness = ""
            try:
                harness = _routing().harness_of(str(result.get("model_used") or model))
            except Exception:
                pass
            item_work.hosted_call(task, prompt, result, model=model, seconds=seconds,
                                  timeout=timeout, harness=harness)
    except Exception:
        pass


def _resident():
    import codex_harness
    return codex_harness


def text_cwd() -> Path:
    """The resident's empty working folder for tool-less Codex calls:
    Codex cannot start in the read-only deployed tree, and in the
    resident's home it would see every file there."""
    return _resident().BOT_HOME / ".ea" / "state" / "codex-text"


def _ensure_text_cwd(runner=None) -> None:
    """Make TEXT_CWD as the resident, mode 750 like the rest of the state
    (this process starts Codex from inside it, through the group); never
    raises."""
    cmd = _resident()._bot_env() + ["install", "-d", "-m", "750", str(text_cwd())]
    run = runner or (lambda c: subprocess.run(c, capture_output=True, text=True, timeout=30))
    try:
        run(cmd)
    except Exception:
        pass


def owner_binary() -> str:
    """The owner's codex: EA_CODEX_BIN or `codex` on PATH, else the one
    Codex's own installer links in ~/.local/bin or the newest one an nvm
    install put under ~/.nvm (cron's PATH has neither), the first of these
    first on a Mac and last on Linux; '' when there is none."""
    import codex_cli
    found = codex_cli.binary()
    if found:
        return found
    direct = Path.home() / ".local" / "bin" / "codex"
    linked = [str(direct)] if os.access(direct, os.X_OK) else []
    paths = sorted(glob.glob(str(Path.home() / ".nvm" / "versions" / "node" / "*" / "bin" / "codex")))
    found = linked + paths[-1:] if sys.platform == "darwin" else paths[-1:] + linked
    return found[0] if found else ""


def owner_checked(exe: str) -> bool:
    """On a Mac, whether `exe` is the owner's Codex that the setup step
    checked last (preprocessor/codex_confined.py), it passed, and it has not
    changed since. The step removes CODEX_CHECKED before a check and writes
    it after a pass: `<sha256>  <path>` for the owner's command, and for the
    program that npm's launcher starts. False when there is no record or it
    cannot be read, when a file is not the one it names, and when the
    resident has no Codex. True on Linux."""
    if sys.platform != "darwin":
        return True
    import owner_trust
    try:
        record = (owner_trust.private_dir() / CODEX_CHECKED).read_text(encoding="utf-8")
        files = [line.split("  ", 1) for line in record.splitlines()]
        if not files or any(len(f) != 2 or not os.path.isabs(f[1]) for f in files):
            return False
        if os.path.realpath(files[0][1]) != os.path.realpath(exe):
            return False
        for sha, path in files:
            got = hashlib.sha256()
            with open(path, "rb") as fh:
                while chunk := fh.read(1 << 20):
                    got.update(chunk)
            if got.hexdigest() != sha:
                return False
    except (OSError, ValueError):
        return False
    return os.path.exists(owner_trust.resident_home() / ".local" / "bin" / "codex")


def codex(prompt: str, *, timeout: float = CODEX_TIMEOUT_S, as_owner: bool = False,
          runner=None, scratch_runner=None) -> dict:
    """One tool-less Codex call. Returns {"text", "cost_usd", "rc",
    "stderr", "usage"}: rc 0 with the text on an answer, else rc 1 and
    the reason in stderr."""
    import codex_cli
    run = runner or codex_cli.run
    text = f"{CODEX_PREAMBLE}\n\n{prompt}"
    kw = {"sandbox": "read-only", "timeout": int(timeout), "ephemeral": True, "disable": CODEX_OFF}
    if as_owner:
        exe = owner_binary()
        if not exe:
            return {"text": "", "cost_usd": None, "rc": 127, "stderr": "codex not found for the owner",
                    "usage": {}}
        # On a Mac only the program that passed the step's check starts.
        if not owner_checked(exe):
            return {"text": "", "cost_usd": None, "rc": 127,
                    "stderr": f"no checked Codex on this Mac at {exe} (run: bash deploy/enable-codex.sh)",
                    "usage": {}}
        # An nvm install's codex is a node script: its own folder holds node.
        env = {**os.environ, "PATH": f"{Path(exe).parent}{os.pathsep}{os.environ.get('PATH', '')}"}
        with tempfile.TemporaryDirectory(prefix="ea-codex-text-") as td:
            res = run(text, cwd=td, codex_bin=exe, env=env, **kw)
    else:
        g = _resident()
        _ensure_text_cwd(runner=scratch_runner)
        res = run(text, cwd=text_cwd(), prefix=g._bot_env({"EA_BOT_HOME": str(g.BOT_HOME)}),
                  last_message_dir=g.BOT_HOME / ".local" / "state" / "ea-lanes", **kw)
    err = res.get("harness_error") or ""
    if not err and res.get("tool_calls"):
        err = "codex ran a tool in a tool-less call"
    out = str(res.get("output") or "").strip()
    if err or not out:
        return {"text": "", "cost_usd": None, "rc": 1,
                "stderr": (err or "codex gave no answer")[-300:], "usage": res.get("usage") or {}}
    return {"text": out, "cost_usd": None, "rc": 0, "stderr": "", "usage": res.get("usage") or {}}


def run(task: str, prompt: str, model: str, *, timeout: float | None = None,
        claude=None, codex_call=None) -> dict:
    """One tool-less call for `task` on the hosted model the table names:
    `model` is the Claude model, which another hosted model does not use
    (Codex runs on the account's own). A run on another hosted model with
    no answer hands the call to Claude once, while Claude is set up here;
    else the call ends with that run's reason. No model is called when the
    one to call is not set up. `codex_call` stands in for that model's
    call in tests."""
    if claude is None:
        import mail_privacy

        def claude(p, m, **kw):
            return mail_privacy._run_claude(p, m, "", **kw)
    ckw = {"timeout": timeout} if timeout else {}
    t0 = time.monotonic()
    out = _run(task, prompt, model, claude, codex_call, ckw)
    _work_record(task, prompt, out, model=model, seconds=time.monotonic() - t0, timeout=timeout)
    return out


def _run(task: str, prompt: str, model: str, claude, codex_call, ckw: dict) -> dict:
    mr = _routing()
    base = mr.BASE
    try:
        used = model_for(task)
        mr.need_set_up(used, task)
    except mr.RoutingRefused as e:
        print(f"hosted_text: {task} did not start: {e.tech}", file=sys.stderr)
        return {"text": "", "cost_usd": None, "rc": 127, "stderr": e.tech[-300:], "usage": {},
                "model_used": "", "fell_back": "", "failed": str(e)}
    if not is_base(used):
        r = codex_call(prompt, **ckw) if codex_call else _call(used, prompt, **ckw)
        if not r.get("rc") and r.get("text"):
            return {**r, "model_used": used, "fell_back": ""}
        why = str(r.get("stderr") or "no answer")[:200]
        if not mr.fallback(used):
            print(f"hosted_text: {used} did not answer for {task} ({why}); no other model is set up here",
                  file=sys.stderr)
            return _no_answer(used, r)
        print(f"hosted_text: {used} did not answer for {task} ({why}); Claude answers", file=sys.stderr)
        out = claude(prompt, model, **ckw)
        return {**out, "model_used": base, "fell_back": why}
    return {**claude(prompt, model, **ckw), "model_used": base, "fell_back": ""}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("probe", help="one tool-less Codex call; exit 0 on an answer")
    p.add_argument("--as-owner", action="store_true")
    a = ap.parse_args(argv)
    r = codex('Reply with exactly the word OK and nothing else.', timeout=180, as_owner=a.as_owner)
    print(r["text"] or r["stderr"])
    return 0 if r["rc"] == 0 and "OK" in r["text"].upper() else 1


if __name__ == "__main__":
    raise SystemExit(main())
