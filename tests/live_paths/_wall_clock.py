"""The wall's moved clock: every process a test file starts reads the wall
clock WALL_CLOCK_SHIFT later (tests/run_wall.py --shift, through
sitecustomize.py beside this file).

A test that passes only on the day it was written, or a product read of
the real clock where a caller passed one, fails under it: run the wall at
+1, +7, +40 and +400 days and each such test shows. The monotonic clock
and sleeps are left alone, so waits and timeouts behave as always.

This module moves a Python process's clock: time.time and
time.time_ns, the struct_time and text calls with no time given
(localtime, gmtime, ctime, asctime, strftime), datetime.datetime.now,
utcnow and today, and datetime.date.today. datetime.datetime and
datetime.date then become subclasses whose instance checks take the real
types, so every check reads as before; a compiled module sees the real
types while it loads. Another program's clock (git, sh's `date`,
sqlite's 'now') stays real, and so does a Python process started without
the hook: each reads one clock with its file times, never a mix, so no
sweep of old files (tests/_tmp_retention.py) takes a new one.

The file times a Python process reads move with the clock
(os.stat, os.lstat, os.fstat and os.scandir's entries), and os.utime's
given times move back, so a file written now is not a shift old and a
time set on a file reads as it was set.

WALL_CLOCK_SHIFT is a number of days, hours, minutes or seconds with its
unit: 7d, -1d, 36h, 90m, 600s; a bare number is seconds."""
import os
import sys

_UNITS = {"d": 86400.0, "h": 3600.0, "m": 60.0, "s": 1.0}


def parse(raw: str) -> float:
    """Seconds for a WALL_CLOCK_SHIFT text; ValueError for any other."""
    text = (raw or "").strip().lower()
    unit = _UNITS.get(text[-1:], None) if text else None
    number = text[:-1] if unit is not None else text
    return float(number) * (unit or 1.0)


def _move_clock(seconds: float) -> None:
    import datetime as _dt
    import time as _time

    real_time, real_time_ns = _time.time, _time.time_ns
    shift_ns = int(round(seconds * 1e9))

    def time():
        return real_time() + seconds

    def time_ns():
        return real_time_ns() + shift_ns

    _time.time, _time.time_ns = time, time_ns
    for name in ("localtime", "gmtime", "ctime"):
        real = getattr(_time, name)

        def moved(secs=None, _real=real):
            return _real(time() if secs is None else secs)
        setattr(_time, name, moved)
    real_asctime, real_strftime = _time.asctime, _time.strftime

    def asctime(t=None):
        return real_asctime(_time.localtime() if t is None else t)

    def strftime(fmt, t=None):
        return real_strftime(fmt, _time.localtime() if t is None else t)
    _time.asctime, _time.strftime = asctime, strftime

    real_date, real_datetime = _dt.date, _dt.datetime

    class _DateMeta(type):
        def __instancecheck__(cls, obj):
            return isinstance(obj, real_date)

        def __subclasscheck__(cls, sub):
            return issubclass(sub, real_date)

    class _DatetimeMeta(_DateMeta):
        def __instancecheck__(cls, obj):
            return isinstance(obj, real_datetime)

        def __subclasscheck__(cls, sub):
            return issubclass(sub, real_datetime)

    class date(real_date, metaclass=_DateMeta):
        @classmethod
        def today(cls):
            return cls.fromtimestamp(time())

    class datetime(real_datetime, metaclass=_DatetimeMeta):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(time(), tz)

        @classmethod
        def today(cls):
            return cls.fromtimestamp(time())

        @classmethod
        def utcnow(cls):
            return cls.fromtimestamp(time(), _dt.timezone.utc).replace(tzinfo=None)

    for fake, real in ((date, real_date), (datetime, real_datetime)):
        fake.__module__, fake.__qualname__ = "datetime", fake.__name__
        # the real type's repr, "datetime.datetime(...)", not the subclass's
        fake.__repr__ = lambda self, _r=real: "datetime." + _r.__repr__(self)
    _dt.date, _dt.datetime = date, datetime
    # A compiled module sets up with the real types in view: one that
    # subclasses datetime at init (pandas) crashes on a Python subclass.
    try:
        from importlib.machinery import ExtensionFileLoader
    except ImportError:
        ExtensionFileLoader = None
    for name in ("create_module", "exec_module") if ExtensionFileLoader else ():
        real_step = getattr(ExtensionFileLoader, name)

        def step(self, *a, _real=real_step):
            shown = _dt.date, _dt.datetime
            _dt.date, _dt.datetime = real_date, real_datetime
            try:
                return _real(self, *a)
            finally:
                _dt.date, _dt.datetime = shown
        setattr(ExtensionFileLoader, name, step)
    try:
        import sqlite3
        for real, fake in ((real_date, date), (real_datetime, datetime)):
            adapt = sqlite3.adapters.get((real, sqlite3.PrepareProtocol))
            if adapt is not None:
                sqlite3.register_adapter(fake, adapt)
    except Exception:
        pass


def _move_file_times(seconds: float) -> None:
    shift_ns = int(round(seconds * 1e9))
    names = ("st_atime", "st_mtime", "st_ctime", "st_birthtime")
    names_ns = tuple(n + "_ns" for n in names)
    rest = ("st_blksize", "st_blocks", "st_rdev", "st_flags", "st_gen", "st_file_attributes",
            "st_reparse_tag", "st_fstype", "st_rsize", "st_creator", "st_type")

    def move(r):
        fields = list(r)
        for i in (7, 8, 9):
            fields[i] = int(fields[i] + seconds)
        extra = {n: getattr(r, n) + seconds for n in names if hasattr(r, n)}
        extra.update({n: getattr(r, n) + shift_ns for n in names_ns if hasattr(r, n)})
        extra.update({n: getattr(r, n) for n in rest if hasattr(r, n)})
        return os.stat_result(fields, extra)

    def moved_stat(real):
        def stat(*a, **k):
            return move(real(*a, **k))
        return stat
    os.stat, os.lstat, os.fstat = moved_stat(os.stat), moved_stat(os.lstat), moved_stat(os.fstat)
    real_utime, real_scandir = os.utime, os.scandir

    def utime(path, times=None, *, ns=None, **k):
        if times is not None:
            times = (times[0] - seconds, times[1] - seconds)
        if ns is not None:
            return real_utime(path, times, ns=(ns[0] - shift_ns, ns[1] - shift_ns), **k)
        return real_utime(path, times, **k)

    class Entry:
        __slots__ = ("_e",)

        def __init__(self, e):
            self._e = e

        def __getattr__(self, name):
            return getattr(self._e, name)

        def __fspath__(self):
            return self._e.__fspath__()

        def __repr__(self):
            return repr(self._e)

        def stat(self, *, follow_symlinks=True):
            return move(self._e.stat(follow_symlinks=follow_symlinks))

    class Scan:
        def __init__(self, it):
            self._it = it

        def __iter__(self):
            return self

        def __next__(self):
            return Entry(next(self._it))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self._it.close()

        def close(self):
            self._it.close()

    def scandir(*a, **k):
        return Scan(real_scandir(*a, **k))
    os.utime, os.scandir = utime, scandir


def install(seconds: float) -> None:
    """Move this process's clock and the file times it reads by `seconds`."""
    _move_clock(seconds)
    _move_file_times(seconds)


def install_from_env() -> None:
    raw = os.environ.get("WALL_CLOCK_SHIFT", "")
    if not raw.strip():
        return
    try:
        seconds = parse(raw)
    except ValueError:
        sys.stderr.write(f"WALL_CLOCK_SHIFT={raw!r} is not a shift (7d, -1d, 36h, 600s)\n")
        raise SystemExit(2)
    install(seconds)
