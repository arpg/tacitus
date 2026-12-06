#!/usr/bin/env python3
"""One listing of the inbox per tick, shared by every scheduled reader.

Five scheduled jobs list the same inbox: the mail tagger every two minutes,
the admissions sweep every five, and the intake, urgent-mail and
meeting-request checks, each of which runs the admissions sweep before its
own read. Each listed the inbox itself, so one minute could ask Microsoft
for the same mail five or more times. A job that turns sharing on
(accounts.share_tick_reads, in its entry point) gets from accounts.mail()
its usual client wrapped in SharedReads, which answers two reads from the
last listing any of these jobs made, when that listing is fresh enough:

- get_messages("inbox", days_back=d) with d up to WINDOW_DAYS, no
  unread_only and no bodies: the listing's messages received in the last
  d days, newest first, as the client lists them;
- list_folder_messages("inbox", top, "receivedDateTime", since) with
  `since` inside the window: the newest `top` of the listing's messages
  received since then, and whether more were.

The listing is the client's own get_messages("inbox",
days_back=WINDOW_DAYS), the widest window a reader asks (the admissions
sweep's three days). The first reader that finds none fresh enough makes
it, holding a lock, so a reader that arrives meanwhile waits for it rather
than making its own. Every other call goes to the client as it is: sent
mail, a thread, one message, a longer window, the whole inbox.

Fresh enough means two things. The listing is younger than the reader's
max_age: MAX_AGE_TICK for the tagger, which lists again on each two-minute
tick unless another job listed within the minute, and MAX_AGE_WINDOW for
the readers on five-minute and slower cadences, which so reuse the last
tick's listing. And no move or other write has happened since it was made:
each write through SharedReads, and each move any owner process makes
(ea_moves.record, on Outlook and on Gmail), retires the listing, so the
next reader lists again and never sees mail it or another job has just
moved. A change made elsewhere, such as an archive in Outlook, shows in
the next listing, at most max_age later: a reader sees the inbox as it was
when the listing was made, as if it had started that much earlier.

On Gmail a listing reads each message of the window one by one, so the
tagger's small read (its list since the last tick) is answered from a
fresh listing when there is one and is otherwise the backend's own small
read: it never makes a listing. The window reads make one, since each of
them reads every message of its window anyway.

Fail-soft: a store that cannot be read or written, a lock not taken within
LOCK_WAIT_S, or a listing that does not parse leaves the read to the
client, as before. A listing that fails raises what the client raised.

Trust: the store is mail-snapshot/ in the owner-private directory (0700,
files 0600), read and written through owner_trust's checks, so the
resident can neither read a listing nor plant one. A resident process
never shares: it holds no mail token, and the mediator reads for it.

    python3 mail_snapshot.py status     # each listing's age and size, listings a day
"""
from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import json
import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

# The widest inbox window a sharing reader asks for (admissions_filter's
# SWEEP_DAYS); a longer read goes to the client.
WINDOW_DAYS = 3
# The folders whose window reads are shared.
FOLDERS = ("inbox",)
# How old a listing a reader takes, in seconds. The tagger runs every two
# minutes and must see the mail of its own tick, so it lists again unless
# another job listed within the last minute. The slower readers take the
# last tick's listing: two minutes and some slack.
MAX_AGE_TICK = 60
MAX_AGE_WINDOW = 150
# How long a reader waits for another job's listing before it reads alone.
LOCK_WAIT_S = 60
DIRNAME = "mail-snapshot"
VERSION = 1
# Client calls that change mail: each retires the listing before and after.
WRITES = frozenset({"move_message", "set_categories", "mark_message_read",
                    "mark_message_unread", "graph_post", "graph_patch", "graph_delete"})
# Days of listing counts kept for `status`.
COUNT_DAYS = 14


def _mod(name: str):
    try:
        return __import__(name)
    except ModuleNotFoundError as e:
        if e.name != name:
            raise
        import importlib
        return importlib.import_module(f"preprocessor.{name}")


def _now() -> float:
    return time.time()


def _warn(msg: str) -> None:
    print(f"mail_snapshot: {msg}", file=sys.stderr)


def parse_time(value) -> datetime | None:
    """An aware datetime from a Graph or Gmail time ("...Z", an offset, or
    fractional seconds); None when it is not one."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _is_resident() -> bool:
    """True in the resident's own process (the euid of the resident user)."""
    try:
        import pwd
        user = _mod("owner_trust").resident_user()
        return os.geteuid() == pwd.getpwnam(user).pw_uid
    except Exception:
        return False


class Store:
    """The listings, the retire token and the fill lock, in one owner
    directory."""

    TOKEN = "token"
    LOCK = "fill.lock"
    COUNTS = "listings.json"

    def __init__(self, root: Path):
        self.root = Path(root)
        self._cache: dict = {}

    @classmethod
    def default(cls, *, create: bool = True) -> "Store | None":
        """The store in the owner-private directory, made when `create` and
        missing; None in a resident process, without a private directory,
        or when a check fails."""
        if _is_resident():
            return None
        ot = _mod("owner_trust")
        try:
            ot.check_owner_dir(ot.private_dir())
            root = ot.private_dir() / DIRNAME
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(root, 0o700)
            ot.check_owner_dir(root)
        except Exception:
            return None
        return cls(root)

    # ── files ─────────────────────────────────────────────────────────

    def _read(self, name: str) -> bytes | None:
        """The bytes of one store file, None when it is missing. Raises when
        it fails the owner checks."""
        try:
            return _mod("owner_trust").read_owner_file(self.root / name)
        except FileNotFoundError:
            return None

    def _write(self, name: str, data) -> None:
        _mod("owner_trust").write_owner_file(self.root / name, data, mode=0o600)

    def token(self) -> str | None:
        """The current retire token ("" before the first retire), or None
        when it cannot be read, which no listing matches."""
        try:
            raw = self._read(self.TOKEN)
        except Exception as e:
            _warn(f"the retire token is unreadable ({str(e)[:120]})")
            return None
        return "" if raw is None else raw.decode("utf-8", "replace").strip()

    def retire(self) -> None:
        """Retire every listing: a new token, which no listing made before
        carries. When the token cannot be written, the listings go."""
        try:
            self._write(self.TOKEN, uuid.uuid4().hex)
            return
        except Exception as e:
            _warn(f"the retire token was not written ({str(e)[:120]}); dropping the listings")
        try:
            for path in self.root.glob("*.json"):
                if path.name != self.COUNTS:
                    with contextlib.suppress(OSError):
                        path.unlink()
        except OSError:
            pass

    def load(self, name: str) -> dict | None:
        """The listing record in `name`, or None when it is missing, fails
        the owner checks or does not have the record's shape."""
        path = self.root / name
        try:
            st = os.lstat(path)
        except OSError:
            return None
        stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        hit = self._cache.get(name)
        if hit and hit[0] == stamp:
            return hit[1]
        try:
            raw = self._read(name)
            rec = json.loads(raw) if raw is not None else None
        except Exception as e:
            _warn(f"listing {name} is unreadable ({str(e)[:120]})")
            return None
        if not _valid(rec):
            return None
        self._cache[name] = (stamp, rec)
        return rec

    def save(self, name: str, rec: dict) -> None:
        self._write(name, json.dumps(rec, separators=(",", ":"), ensure_ascii=False))
        self._cache.pop(name, None)

    def count(self, day: str) -> None:
        """One more listing on `day`. Called holding the fill lock."""
        try:
            raw = self._read(self.COUNTS)
            counts = json.loads(raw) if raw else {}
            counts = counts if isinstance(counts, dict) else {}
        except Exception:
            counts = {}
        counts[day] = int(counts.get(day) or 0) + 1
        keep = sorted(k for k in counts if isinstance(k, str))[-COUNT_DAYS:]
        with contextlib.suppress(Exception):
            self._write(self.COUNTS, json.dumps({k: counts[k] for k in keep}))

    def counts(self) -> dict:
        try:
            raw = self._read(self.COUNTS)
            data = json.loads(raw) if raw else {}
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    @contextlib.contextmanager
    def lock(self, wait: float):
        """Hold the fill lock: yields True once held, or False after `wait`
        seconds without it."""
        cloexec = getattr(os, "O_CLOEXEC", 0)
        try:
            fd = os.open(self.root / self.LOCK,
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | cloexec, 0o600)
        except OSError as e:
            _warn(f"the fill lock cannot be opened ({str(e)[:120]})")
            yield False
            return
        try:
            deadline = time.monotonic() + max(0.0, wait)
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        yield False
                        return
                    time.sleep(0.05)
                except OSError as e:
                    _warn(f"the fill lock cannot be taken ({str(e)[:120]})")
                    yield False
                    return
            yield True
        finally:
            os.close(fd)


def _valid(rec) -> bool:
    return (isinstance(rec, dict) and rec.get("v") == VERSION
            and isinstance(rec.get("key"), str) and rec.get("folder") in FOLDERS
            and rec.get("window_days") == WINDOW_DAYS
            and isinstance(rec.get("asked_at"), (int, float))
            and isinstance(rec.get("covers_from"), (int, float))
            and isinstance(rec.get("token"), str)
            and isinstance(rec.get("rows"), list)
            and all(isinstance(r, dict) for r in rec["rows"]))


def retire_quietly() -> None:
    """Retire the listings after a move made anywhere in an owner process
    (ea_moves.record). Does nothing where no store exists; never raises."""
    try:
        store = Store.default(create=False)
        if store is not None:
            store.retire()
    except Exception:
        pass


def store_key(choice: dict) -> str:
    """The mailbox a listing belongs to: the backend and, hashed, the
    account (no address in a file name)."""
    backend = str((choice or {}).get("backend") or "graph")
    account = str((choice or {}).get("account") or "")
    return f"{backend}-{hashlib.sha256(account.encode()).hexdigest()[:12]}"


class SharedReads:
    """A mail client whose inbox window reads come from the shared listing.
    Every attribute it does not define is the client's own; a write is the
    client's own, with the listing retired around it."""

    _OWN = frozenset({"_client", "_key", "_store", "_max_age", "_fill_small"})

    def __init__(self, client, *, key: str, store: Store, max_age: float,
                 fill_small: bool):
        self._client = client
        self._key = key
        self._store = store
        self._max_age = float(max_age)
        self._fill_small = bool(fill_small)

    def __repr__(self) -> str:
        return f"SharedReads({self._client!r}, max_age={self._max_age:g})"

    def __getattr__(self, name):
        # Only reached for a name the wrapper lacks; its own fields and the
        # special names never go to the client (copy and pickle ask them
        # before __init__ has run).
        if name.startswith("__") or name in self._OWN:
            raise AttributeError(name)
        attr = getattr(self._client, name)
        if name in WRITES and callable(attr):
            return self._writing(attr)
        return attr

    def _writing(self, fn):
        def call(*args, **kwargs):
            self._store.retire()
            try:
                return fn(*args, **kwargs)
            finally:
                self._store.retire()
        return call

    # ── the shared reads ──────────────────────────────────────────────

    @staticmethod
    def _shared(folder) -> str | None:
        name = str(folder or "").strip().lower()
        return name if name in FOLDERS else None

    def get_messages(self, folder: str = "inbox", days_back=None, unread_only: bool = False,
                     full_body: bool = False) -> list:
        name = self._shared(folder)
        if (name and isinstance(days_back, (int, float)) and 0 <= days_back <= WINDOW_DAYS
                and not unread_only and not full_body):
            cutoff = datetime.fromtimestamp(_now(), timezone.utc) - timedelta(days=days_back)
            rows = self._rows(name, cutoff, fill=True)
            if rows is not None:
                return rows
        return self._client.get_messages(folder, days_back=days_back, unread_only=unread_only,
                                         full_body=full_body)

    def list_folder_messages(self, folder: str = "inbox", top: int = 25,
                             order_by: str = "receivedDateTime", since=None) -> tuple:
        name = self._shared(folder)
        cutoff = parse_time(since) if since else None
        if name and order_by == "receivedDateTime" and cutoff is not None:
            rows = self._rows(name, cutoff, fill=self._fill_small)
            if rows is not None:
                return rows[:top], len(rows) > top
        return self._client.list_folder_messages(folder, top=top, order_by=order_by, since=since)

    # ── the listing ───────────────────────────────────────────────────

    def _file(self, folder: str) -> str:
        return f"{folder}-{self._key}.json"

    def _fresh(self, folder: str, cutoff: datetime) -> dict | None:
        """The listing, when it is this mailbox's, carries the current
        token, is younger than max_age and covers `cutoff`; else None."""
        rec = self._store.load(self._file(folder))
        if rec is None or rec["key"] != self._key or rec["folder"] != folder:
            return None
        token = self._store.token()
        if token is None or rec["token"] != token:
            return None
        age = _now() - rec["asked_at"]
        if age < -5 or age > self._max_age:
            return None
        if cutoff.timestamp() < rec["covers_from"]:
            return None
        return rec

    def _fill(self, folder: str, cutoff: datetime) -> dict | None:
        """Make the listing, or take the one a job made while this one
        waited for the lock. None when the lock was not taken."""
        with self._store.lock(LOCK_WAIT_S) as held:
            if not held:
                return None
            rec = self._fresh(folder, cutoff)
            if rec is not None:
                return rec
            token = self._store.token()
            if token is None:
                return None
            asked = _now()
            rows = self._client.get_messages(folder, days_back=WINDOW_DAYS)
            # The client counted its window from its own clock during the
            # call, so the listing covers at most from the end of the call
            # back; a reader's window is taken only when it starts there or
            # later. Its age counts from the start of the call.
            done = _now()
            rec = {"v": VERSION, "key": self._key, "folder": folder,
                   "window_days": WINDOW_DAYS, "asked_at": asked,
                   "covers_from": done - WINDOW_DAYS * 86400, "token": token,
                   "rows": list(rows or [])}
            if not _valid(rec):
                return None
            try:
                self._store.save(self._file(folder), rec)
                self._store.count(datetime.fromtimestamp(asked).date().isoformat())
            except Exception as e:
                _warn(f"the listing was not stored ({str(e)[:120]}); this read uses it alone")
            return rec

    def _rows(self, folder: str, cutoff: datetime, *, fill: bool) -> list | None:
        """The listing's messages received at or after `cutoff`, newest
        first, as copies; None when there is no listing to use. The store's
        own failures read as no listing; a listing the client fails to make
        raises what the client raised, as the reader's own read would."""
        rec = self._fresh(folder, cutoff)
        if rec is None and fill:
            rec = self._fill(folder, cutoff)
        if rec is None:
            return None
        out = []
        for m in rec["rows"]:
            when = parse_time(m.get("receivedDateTime"))
            if when is None:
                return None
            if when >= cutoff:
                out.append(m)
        return copy.deepcopy(out)


def wrap(client, choice: dict, *, max_age: float, store: Store):
    """`client` with its inbox window reads shared (SharedReads). On Gmail
    a small read never makes a listing (the module docstring)."""
    backend = str((choice or {}).get("backend") or "graph")
    return SharedReads(client, key=store_key(choice), store=store, max_age=max_age,
                       fill_small=backend == "graph")


def status() -> dict:
    store = Store.default(create=False)
    if store is None:
        return {"store": None, "listings": [], "listings_a_day": {}}
    now = _now()
    token = store.token()
    out = []
    for path in sorted(store.root.glob("*.json")):
        if path.name == Store.COUNTS:
            continue
        rec = store.load(path.name)
        if rec is None:
            out.append({"file": path.name, "usable": False})
            continue
        age = now - rec["asked_at"]
        out.append({"file": path.name, "folder": rec["folder"], "rows": len(rec["rows"]),
                    "age_s": round(age, 1), "retired": rec["token"] != token,
                    "fresh_for_tick": rec["token"] == token and age <= MAX_AGE_TICK,
                    "fresh_for_window": rec["token"] == token and age <= MAX_AGE_WINDOW})
    return {"store": str(store.root), "listings": out, "listings_a_day": store.counts()}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="each listing's age and size, and listings a day")
    ap.parse_args(argv)
    print(json.dumps(status(), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
