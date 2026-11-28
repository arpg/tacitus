#!/usr/bin/env python3
"""autonomy_tiers.py: a task's autonomy tier.

    autonomy_tiers.py promote --task <task> --tier <tier> [--contact <addr>] --quote "<the user's words>"
    autonomy_tiers.py inbox-completion --enabled on|off --quote "<the user's words>"
    autonomy_tiers.py show [--task <task>]

A promotion is the user's, in chat ("for LoR uploads, just do them and
tell me"; "for scheduling with Dr. Smith, just send it"): the quote is
their words. With --contact the task gets a per-contact override, which
the task must allow (`promotable_per_contact`); without it the task's own
tier changes. A button-required task is never promoted, and no task is
promoted to button-required: the buttons are code, not a tier.
`inbox-completion` turns off (or on again) the rule that an archived
mail closes its item (ledger_sync), on the user's words the same way.

The tiers are a policy, so the owner holds them: `autonomy-tiers.json` in
the owner-private directory (STORE_NAME) is the one an owner process reads
and changes. ~/.ea/config/autonomy-tiers.json (TIERS_FILE) is the copy the
resident reads (the prompts, letters_work.tier); the owner rewrites it
after every change and keeps it in step after chat turns (sync_view), so
an edit made there does nothing for long and nothing in an owner process.
The first owner read adopts the copy as it is (adopt()); setup writes
both (save()).

In an owner process (the owner's shell, setup) `promote` changes the
store at once. In any other process (a chat turn on any model, a
scheduled run, a plugin) it checks the promotion and stages it
(owner_staged.py): the bot applies it after the turn only when --quote
holds the user's own words from that turn's message. The file tools of
a Claude lane no longer reach the copy (resident_write_paths).
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import json
import os
import sys
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import owner_trust as _owner_trust  # noqa: E402
import resident_io as _resident_io  # noqa: E402

EA_DIR = Path(os.environ.get("EA_DIR", Path.home() / ".ea"))
TIERS_FILE = EA_DIR / "config" / "autonomy-tiers.json"
STORE_NAME = "autonomy-tiers.json"
STORE_LOCK = ".autonomy-tiers.lock"
TIERS = ("button-required", "ask-first", "do-and-tell", "fire-and-forget")
# Tasks the code knows that an older config may lack. A promotion of one
# adds it with this default first, so an install from before the task
# existed can still promote it in chat.
DEFAULT_TASKS = {
    "draft_letter": {"tier": "ask-first",
                     "note": "Draft a letter someone asked the owner to write, ahead of its date, "
                             "without the owner asking in that turn (docs/ea/letters.md)."},
    "draft_review": {"tier": "ask-first",
                     "note": "Draft a review's report from the owner's points, ahead of its date. "
                             "His recommendation and scores stay his (docs/ea/reviews.md)."},
    "fill_form": {"tier": "ask-first",
                  "note": "Fill in a form from the owner's records. A signature or a fact about him "
                          "stays his; he submits it (docs/ea/forms.md)."},
    "draft_report": {"tier": "ask-first",
                     "note": "Draft a report or a section the owner owes, ahead of its date "
                             "(docs/ea/reports.md)."},
    "deliver_case_work": {"tier": "button-required",
                          "note": "Return a review, submit a form or deliver a report: the Send "
                                  "button, or the owner's click on the portal or the form card."},
}
SOURCES = ("chat", "edit")


def _owner() -> bool:
    return bool(_owner_trust.is_owner_process())


def store_path() -> Path:
    return _owner_trust.private_dir() / STORE_NAME


def _read_copy(path: Path | None = None) -> dict:
    path = TIERS_FILE if path is None else path
    text = _resident_io.read_text(path)
    if not text:
        raise OSError(f"autonomy_tiers: could not read {path}")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"autonomy_tiers: {path} is not a JSON object")
    return data


def _render(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def read_store() -> dict | None:
    """The owner's tiers, or None when there are none yet (owner process)."""
    try:
        raw = json.loads(_owner_trust.read_owner_file(store_path()))
    except FileNotFoundError:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"autonomy_tiers: {store_path()} is not a JSON object")
    return raw


@contextmanager
def _store_lock():
    d = _owner_trust.private_dir()
    _owner_trust.check_owner_dir(d)
    fd = os.open(str(d / STORE_LOCK), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _write_store(data: dict) -> None:
    _owner_trust.write_owner_file(store_path(), _render(data).encode(), mode=0o600)


def write_view(data: dict) -> bool:
    """The copy the resident reads, written with the resident's access."""
    return _resident_io.replace_text(TIERS_FILE, _render(data))


def adopt() -> dict:
    """Make the owner's tiers from the copy as it is (the first owner read
    after the move); the store lock is held by the caller."""
    data = _read_copy()
    data.setdefault("_adopted", {"at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                                 "from": str(TIERS_FILE.name)})
    _write_store(data)
    return data


def owner_load() -> dict:
    """The owner's tiers, adopted from the copy on the first read."""
    data = read_store()
    if data is not None:
        return data
    with _store_lock():
        data = read_store()
        return data if data is not None else adopt()


def load(path: Path | None = None) -> dict:
    """The tiers: the file at `path` when given, the owner's tiers in an
    owner process, the copy in any other."""
    if path is not None:
        return _read_copy(path)
    return owner_load() if _owner() else _read_copy()


def save(data: dict) -> None:
    """Replace the tiers (setup): the owner's store and the copy. Owner
    process only."""
    if not _owner():
        raise PermissionError("the tiers change only in the owner's process")
    with _store_lock():
        _write_store(data)
    write_view(data)


def sync_view() -> bool:
    """Rewrite the copy when it differs from the owner's tiers (owner
    process; a no-op elsewhere or before the first adoption). True when it
    was rewritten."""
    if not _owner():
        return False
    data = read_store()
    if data is None:
        return False
    text = _render(data)
    if _resident_io.read_text(TIERS_FILE) == text:
        return False
    return _resident_io.replace_text(TIERS_FILE, text)


def tier_of(task: str, copy_path: Path | None = None) -> str:
    """The task's tier ('' when the tiers name none): the owner's tiers in
    an owner process, the copy (at `copy_path` when given) in any other."""
    try:
        data = owner_load() if _owner() else _read_copy(copy_path)
        row = (data.get("task_tiers") or {}).get(task)
    except (OSError, ValueError, AttributeError, _owner_trust.OwnerTrustError):
        return ""
    return str(row.get("tier") or "") if isinstance(row, dict) else ""


def promote_in(data: dict, *, task: str, tier: str, contact: str = "", quote: str = "",
               source: str = "chat", today: str = "") -> dict:
    """Change `data` in place; returns what changed. ValueError when the
    promotion is not one the config allows."""
    tasks = data.get("task_tiers") or {}
    if task not in tasks and task in DEFAULT_TASKS:
        tasks = data.setdefault("task_tiers", tasks)
        tasks[task] = dict(DEFAULT_TASKS[task])
    if task not in tasks or not isinstance(tasks[task], dict):
        raise ValueError(f"no task {task!r}; tasks: {', '.join(k for k in tasks if not k.startswith('_'))}")
    if tier not in TIERS:
        raise ValueError(f"no tier {tier!r}; tiers: {', '.join(TIERS)}")
    row = tasks[task]
    if row.get("tier") == "button-required" or tier == "button-required":
        raise ValueError(f"{task} is button-required: a button is code, not a tier, and cannot be promoted or set")
    quote = " ".join((quote or "").split())
    if not quote:
        raise ValueError("--quote is required: the user's words")
    stamp = {"on": today or date.today().isoformat(), "quote": quote, "source": source}
    if contact:
        if not row.get("promotable_per_contact"):
            raise ValueError(f"{task} has no per-contact tier (promotable_per_contact is not set)")
        addr = contact.strip().lower()
        overrides = data.setdefault("per_contact_overrides", {})
        entry = overrides.get(addr)
        if not isinstance(entry, dict):
            entry = overrides[addr] = {}
        before = entry.get(task)
        entry[task] = tier
        entry.setdefault("_promoted", {})[task] = stamp
        return {"task": task, "contact": addr, "tier": tier, "was": before}
    before = row.get("tier")
    row["tier"] = tier
    row["promoted"] = dict(stamp, **{"from": before})
    return {"task": task, "tier": tier, "was": before}


def inbox_completion_in(data: dict, *, enabled: bool, quote: str = "", source: str = "chat",
                        today: str = "") -> dict:
    """Turn the archive-closes-the-item rule on or off in `data`; returns
    what changed. ValueError with no quote."""
    quote = " ".join((quote or "").split())
    if not quote:
        raise ValueError("--quote is required: the user's words")
    block = data.get("inbox_as_completion")
    if not isinstance(block, dict):
        block = data["inbox_as_completion"] = {}
    before = block.get("enabled", True)
    block["enabled"] = bool(enabled)
    block["changed"] = {"on": today or date.today().isoformat(), "quote": quote, "source": source,
                        "from": before}
    return {"inbox_as_completion": bool(enabled), "was": before}


def _change(mutator, path: Path | None = None):
    """`mutator(data)` written: to the file at `path` when given (under
    resident_io's lock), else to the owner's tiers and then the copy.
    PermissionError outside an owner process with no `path`."""
    if path is not None:
        box: dict = {}

        def fn(text: str) -> str:
            data = json.loads(text) if text.strip() else {}
            box["result"] = mutator(data)
            return _render(data)
        if not _resident_io.update_text(path, fn):
            raise OSError(f"autonomy_tiers: could not update {path}")
        return box["result"]
    if not _owner():
        raise PermissionError("a tier changes only in the owner's process; it is staged and applied "
                              "after the turn when the words are the user's")
    with _store_lock():
        data = read_store()
        if data is None:
            data = adopt()
        result = mutator(data)
        _write_store(data)
    write_view(data)
    return result


def promote(path: Path | None = None, **kw) -> dict:
    """The promotion written (_change)."""
    return _change(lambda d: promote_in(d, **kw), path)


def _owner_staged():
    try:
        import owner_staged
    except ModuleNotFoundError:
        from preprocessor import owner_staged
    return owner_staged


def _staged_or(mutator, argv: list[str], key: str) -> int:
    """Run a change: in the owner's process at once; in any other, checked
    on a scratch copy (a change the tiers refuse is refused now) and staged
    for the owner's process, which applies it after the turn on the user's
    own words."""
    try:
        if not _owner():
            try:
                current = _read_copy()
            except (OSError, ValueError):
                current = {}
            mutator(copy.deepcopy(current))
            rec = _owner_staged().stage("autonomy", argv)
            print(json.dumps({"status": "staged", "file": str(_owner_staged().STAGED_FILE),
                              "run_id": rec["run_id"],
                              "note": "a tier changes only on the user's own words: it is applied after "
                                      "this turn when --quote holds the user's words from this message"}))
            return 0
        res = _change(mutator)
    except ValueError as e:
        print(json.dumps({"error": str(e)}))
        return 2
    print(json.dumps({key: res, "file": str(store_path())}, ensure_ascii=False))
    return 0


def _cmd_promote(args, argv: list[str]) -> int:
    kw = dict(task=args.task, tier=args.tier, contact=args.contact or "", quote=args.quote, source=args.source)
    return _staged_or(lambda d: promote_in(d, **kw), argv, "promoted")


def _cmd_inbox_completion(args, argv: list[str]) -> int:
    on = args.enabled == "on"
    return _staged_or(lambda d: inbox_completion_in(d, enabled=on, quote=args.quote, source=args.source),
                      argv, "changed")


def _cmd_show(args, argv: list[str]) -> int:
    data = load()
    tasks = {k: v for k, v in (data.get("task_tiers") or {}).items() if not k.startswith("_")}
    for name, row in DEFAULT_TASKS.items():
        tasks.setdefault(name, dict(row, default=True))
    if args.task:
        if args.task not in tasks:
            print(json.dumps({"error": f"no task {args.task!r}"}))
            return 2
        tasks = {args.task: tasks[args.task]}
    overrides = {k: v for k, v in (data.get("per_contact_overrides") or {}).items() if not k.startswith("_")}
    print(json.dumps({"task_tiers": tasks, "per_contact_overrides": overrides}, indent=2, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="A task's autonomy tier", allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("promote", help="change a task's tier, or a contact's tier for it", allow_abbrev=False)
    p.add_argument("--task", required=True)
    p.add_argument("--tier", required=True, choices=TIERS)
    p.add_argument("--contact", help="a per-contact override for this task")
    p.add_argument("--quote", required=True, help="the user's exact words")
    p.add_argument("--source", default="chat", choices=SOURCES)
    p = sub.add_parser("inbox-completion", help="whether an archived mail closes its item", allow_abbrev=False)
    p.add_argument("--enabled", required=True, choices=("on", "off"))
    p.add_argument("--quote", required=True, help="the user's exact words")
    p.add_argument("--source", default="chat", choices=SOURCES)
    p = sub.add_parser("show", help="the tiers on file", allow_abbrev=False)
    p.add_argument("--task")
    argv = list(sys.argv[1:] if argv is None else argv)
    args = ap.parse_args(argv)
    return {"promote": _cmd_promote, "inbox-completion": _cmd_inbox_completion,
            "show": _cmd_show}[args.cmd](args, argv)


if __name__ == "__main__":
    sys.exit(main())
