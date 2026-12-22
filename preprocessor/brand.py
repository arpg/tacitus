#!/usr/bin/env python3
"""The brand: the names a person meets (docs/brand.md).

Five plain strings:

  product    the name of the thing: the app's title, its Home Screen name,
             "A new version of <product> is ready"
  assistant  the name the assistant goes by: the label on its messages,
             "Ask <assistant>", "<assistant> replied"
  engine     the engine's name, "Tacitus" in practice: the "Powered by
             <engine>" line, shown only when the product has another name
  tagline    one line that says what the product does
  home_url   the product's web page (https)

Where each key comes from, in order (a key that is missing or refused
takes the next source's value):

  1. The file EA_BRAND_FILE names, when it is set (install time, tests).
     Else the install's own file: in an owner process `brand.json` in the
     owner-private directory (owner_trust.private_dir()), which the
     resident cannot write; in any other process the copy in the EA tree,
     `<EA_DIR>/config/brand.json`. A process that is not the owner's never
     opens a file in the owner-private directory, EA_BRAND_FILE or not.
  2. The engine's default in the repository, config/brand.json.
  3. DEFAULT below (the same values), when that file cannot be read.

The copy: an owner process takes nothing from the resident's space on
trust (docs/security-model.md, Owner trust rules), so the bot, the crons and the
mediator read the brand only from the private file. The resident's lanes
need the names for their own wording (the install overlay, a reply that
names the assistant) and cannot read that file, so an owner process writes
them into the EA tree with the resident's access (sync_view: at the bot's
start and after chat turns, through owner_staged.sync_views), as the tiers
copy and the privacy rules' view are kept. A change made to the copy
changes nothing an owner process shows and is overwritten.

Every value reaches HTML (as text), push notifications and chat text, so
each one is checked: a name is 1 to 24 characters of letters, digits,
space, hyphen, apostrophe or period, and starts with a letter; the tagline
is 1 to 80 characters with no angle bracket and no control character;
home_url is https, at most 200 characters, with no user name or password.
A refused value falls back for that key alone, with one stderr line per
process. Nothing here raises into a caller.

load() reads the brand once per process and keeps it (reset() forgets it,
for tests). A module that builds its text at import keeps the names it saw
then, so a change to the brand shows from the bot's next start.

    brand.py show [--json]      the brand this process sees
    brand.py check FILE         check a brand file; exit 1 when a value is refused
    brand.py install FILE       (owner) check FILE and make it the install's brand
    brand.py sync               (owner) rewrite the copy in the EA tree when it differs
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import unicodedata
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

try:
    import owner_trust
except ModuleNotFoundError:  # imported as preprocessor.brand
    from preprocessor import owner_trust

FILE_NAME = "brand.json"
ENV_FILE = "EA_BRAND_FILE"
KEYS = ("product", "assistant", "engine", "tagline", "home_url")
NAME_KEYS = ("product", "assistant", "engine")
NAME_MAX = 24
TAGLINE_MAX = 80
URL_MAX = 200
# Beside letters, the characters a name may hold.
NAME_MARKS = frozenset("0123456789 -'.")
# Characters a URL never carries here: it may be written into an attribute.
URL_REFUSED = frozenset("<>\"'`\\{}|^")
REPO_DEFAULT = Path(__file__).resolve().parents[1] / "config" / FILE_NAME
VIEW_DOC = ("A copy of the install's brand for the assistant's own wording. The brand in force is "
            "brand.json in the owner's private folder; a change to this file does nothing and is "
            "overwritten. docs/brand.md.")


@dataclass(frozen=True)
class Brand:
    product: str
    assistant: str
    engine: str
    tagline: str
    home_url: str

    def powered_by(self) -> str:
        """"Powered by <engine>", or "" when the product goes by the
        engine's own name."""
        return "" if self.product == self.engine else f"Powered by {self.engine}"

    def as_dict(self) -> dict[str, str]:
        return {k: getattr(self, k) for k in KEYS}


DEFAULT = Brand(product="Tacitus", assistant="Tacitus", engine="Tacitus",
                tagline="Email, scheduling and paperwork, off your plate.",
                home_url="https://arpg.github.io/tacitus/")

_CACHE: dict[str, Brand] = {}
_WARNED: set[str] = set()


def _warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"brand: {msg}", file=sys.stderr)


# ── the checks ────────────────────────────────────────────────────────

def check_name(value) -> str | None:
    """`value` as a name (NFC), or None when it is not 1 to NAME_MAX
    letters, digits, spaces, hyphens, apostrophes or periods starting with
    a letter."""
    if not isinstance(value, str):
        return None
    v = unicodedata.normalize("NFC", value)
    if not 1 <= len(v) <= NAME_MAX or not v[0].isalpha():
        return None
    return v if all(c.isalpha() or c in NAME_MARKS for c in v) else None


def check_tagline(value) -> str | None:
    """`value` as a tagline (NFC), or None when it is empty, longer than
    TAGLINE_MAX, or holds an angle bracket or a control character."""
    if not isinstance(value, str):
        return None
    v = unicodedata.normalize("NFC", value)
    if not v.strip() or len(v) > TAGLINE_MAX:
        return None
    if any(c in "<>" or unicodedata.category(c).startswith("C") for c in v):
        return None
    return v


def check_url(value) -> str | None:
    """`value` as the home page's address, or None unless it is an https
    URL with a host, no user name or password, at most URL_MAX printable
    ASCII characters and none of URL_REFUSED."""
    if not isinstance(value, str) or not 1 <= len(value) <= URL_MAX:
        return None
    if any(not 0x20 < ord(c) < 0x7f or c in URL_REFUSED for c in value):
        return None
    try:
        p = urllib.parse.urlsplit(value)
        host = p.hostname
    except ValueError:
        return None
    if p.scheme != "https" or not host or p.username is not None or p.password is not None:
        return None
    return value


CHECKS = {"product": check_name, "assistant": check_name, "engine": check_name,
          "tagline": check_tagline, "home_url": check_url}


def check(doc: dict) -> tuple[dict[str, str], list[str]]:
    """(the keys of `doc` whose values pass, the keys whose values do not).
    Keys outside KEYS (`_doc` among them) are left out of both."""
    good: dict[str, str] = {}
    bad: list[str] = []
    for key in KEYS:
        if key in doc:
            v = CHECKS[key](doc[key])
            if v is None:
                bad.append(key)
            else:
                good[key] = v
    return good, bad


def merge(base: Brand, doc: dict | None, where: str = "") -> Brand:
    """`base` with each key `doc` gives a valid value for; a refused value
    keeps the base's and is logged once."""
    if not doc:
        return base
    good, bad = check(doc)
    for key in bad:
        _warn(f"{key} in {where or 'the brand'} is refused (docs/brand.md has the rules); "
              f"{getattr(base, key)!r} is used")
    return Brand(**{**base.as_dict(), **good})


# ── where it comes from ───────────────────────────────────────────────

def _owner() -> bool:
    """True in an owner process: the only kind that reads the private file."""
    return owner_trust.is_owner_process()


def owner_path() -> Path:
    """The install's brand: owner-private, written only by the owner."""
    return owner_trust.private_dir() / FILE_NAME


def copy_path() -> Path:
    """The copy the resident reads, in the EA tree's config."""
    return owner_trust.ea_dir() / "config" / FILE_NAME


def _resident_io():
    try:
        import resident_io
    except ModuleNotFoundError:  # imported as preprocessor.brand
        from preprocessor import resident_io
    return resident_io


def in_private_dir(path) -> bool:
    """Whether `path` lies in the owner-private directory this process
    names (True when that cannot be told)."""
    try:
        real = Path(os.path.realpath(path))
        priv = Path(os.path.realpath(owner_trust.private_dir()))
    except (OSError, ValueError):
        return True
    return real == priv or real.is_relative_to(priv)


def _parse(data, where: str) -> dict | None:
    try:
        doc = json.loads(data)
    except (ValueError, TypeError) as e:
        _warn(f"{where} is not used: it is not valid JSON ({e})")
        return None
    if not isinstance(doc, dict):
        _warn(f"{where} is not used: it does not hold a JSON object")
        return None
    return doc


def _read_owner(path) -> dict | None:
    """The object in `path` after the owner checks; None when it is absent
    or refused."""
    try:
        data = owner_trust.read_owner_file(path)
    except FileNotFoundError:
        return None
    except (OSError, owner_trust.OwnerTrustError) as e:
        _warn(f"{path} is not used: {e}")
        return None
    return _parse(data, str(path))


def _read_plain(path) -> dict | None:
    """The object in `path`, read with this process's access, a link at
    the name refused; None when it is absent or refused."""
    text = _resident_io().read_text(Path(path))
    return None if text is None else _parse(text, str(path))


def _install_doc() -> tuple[dict | None, str]:
    """The install's own brand file and its name, by the order in the
    module's docstring."""
    owner = _owner()
    named = os.environ.get(ENV_FILE, "").strip()
    if named:
        if owner:
            return _read_owner(named), named
        if not in_private_dir(named):
            return _read_plain(named), named
        _warn(f"{ENV_FILE} names a file in the owner-private directory, which only the owner's "
              f"processes read; the copy in the EA tree is used")
    if owner:
        return _read_owner(owner_path()), str(owner_path())
    return _read_plain(copy_path()), str(copy_path())


def engine_default() -> Brand:
    """The engine's default: config/brand.json in the repository over
    DEFAULT."""
    try:
        doc = _parse(REPO_DEFAULT.read_text(encoding="utf-8"), str(REPO_DEFAULT))
    except OSError:
        doc = None
    return merge(DEFAULT, doc, str(REPO_DEFAULT))


def _load() -> Brand:
    try:
        base = engine_default()
        doc, where = _install_doc()
        return merge(base, doc, where)
    except Exception as e:  # a caller always gets names
        _warn(f"the brand could not be read ({type(e).__name__}: {e}); the engine's default is used")
        return DEFAULT


def load() -> Brand:
    """The brand this process uses, read once and kept."""
    got = _CACHE.get("brand")
    if got is None:
        got = _CACHE["brand"] = _load()
    return got


def reset() -> None:
    """Forget the brand read and the warnings given (tests)."""
    _CACHE.clear()
    _WARNED.clear()


def product() -> str:
    return load().product


def assistant() -> str:
    return load().assistant


def engine() -> str:
    return load().engine


def tagline() -> str:
    return load().tagline


def home_url() -> str:
    return load().home_url


def powered_by() -> str:
    """"Powered by <engine>", or "" when the product is the engine."""
    return load().powered_by()


# ── the copy the resident reads ───────────────────────────────────────

def view_text(b: Brand) -> str:
    return json.dumps({"_doc": VIEW_DOC, **b.as_dict()}, indent=2, ensure_ascii=False) + "\n"


def sync_view() -> bool:
    """Rewrite the copy in the EA tree when a process that reads it would
    see other names than the brand in force (owner process; a no-op
    elsewhere). True when it was rewritten. Never raises."""
    if not _owner():
        return False
    try:
        b = load()
        rio = _resident_io()
        path = copy_path()
        text = rio.read_text(path)
        seen = merge(engine_default(), _parse(text, str(path)) if text else None, str(path))
        if seen == b:
            return False
        return bool(rio.replace_text(path, view_text(b), 0o664))
    except Exception as e:
        _warn(f"the copy in the EA tree was not written: {str(e)[:160]}")
        return False


# ── CLI ───────────────────────────────────────────────────────────────

def _check_file(path: str) -> tuple[dict | None, list[str]]:
    try:
        doc = _parse(Path(path).read_text(encoding="utf-8"), path)
    except OSError as e:
        print(f"brand: cannot read {path}: {e}", file=sys.stderr)
        return None, []
    if doc is None:
        return None, []
    good, bad = check(doc)
    return good, bad


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The names a person meets (docs/brand.md).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("show", help="the brand this process sees")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("check", help="check a brand file")
    p.add_argument("file")
    p = sub.add_parser("install", help="(owner) make FILE the install's brand")
    p.add_argument("file")
    sub.add_parser("sync", help="(owner) rewrite the copy in the EA tree when it differs")
    args = ap.parse_args(argv)
    if args.cmd == "show":
        b = load()
        if args.json:
            print(json.dumps({**b.as_dict(), "powered_by": b.powered_by()}, indent=2,
                             ensure_ascii=False))
        else:
            for key in KEYS:
                print(f"{key}: {getattr(b, key)}")
            if b.powered_by():
                print(b.powered_by())
        return 0
    if args.cmd == "check":
        good, bad = _check_file(args.file)
        if good is None:
            return 1
        for key in bad:
            print(f"refused: {key} (docs/brand.md has the rules)")
        for key, value in good.items():
            print(f"ok: {key} = {value}")
        return 1 if bad else 0
    if not _owner():
        print("brand: this runs only in the owner's own process (the install's owner, at a "
              "terminal)", file=sys.stderr)
        return 2
    if args.cmd == "install":
        good, bad = _check_file(args.file)
        if good is None or bad:
            for key in bad:
                print(f"refused: {key} (docs/brand.md has the rules)", file=sys.stderr)
            print("brand: nothing was written", file=sys.stderr)
            return 1
        owner_trust.write_owner_file(owner_path(), json.dumps(good, indent=2, ensure_ascii=False)
                                     + "\n", mode=0o600)
        reset()
        print(f"wrote {owner_path()}; the bot shows it from its next start")
    reset()
    print("rewrote the copy in the EA tree" if sync_view() else "the copy in the EA tree is in step")
    return 0


if __name__ == "__main__":
    sys.exit(main())
