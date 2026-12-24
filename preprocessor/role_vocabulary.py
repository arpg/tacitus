#!/usr/bin/env python3
"""The role vocabulary: the words the engine uses for the kind of work an
install does.

Five places read it instead of a constant:

  mail_tagger.py       whose mail it labels (`mail_owner`), the line used
                       when the profile cannot be read (`profile_fallback`),
                       the domain words (`domains`) and the topic tags with
                       what each means (`topics`)
  mail_privacy.py, mail_tuning.py, project_store.py
                       the same domain words, so a project, a mail record
                       and a category agree
  preprocess.py        the grant and agency words that mark a dropped
                       thread as grant work (`grant_keywords`), and the
                       publisher domains and subject phrases of automated
                       mail added to the built-in ones
                       (`automated_sender_domains`, `automated_subjects`)
  closure_scrubber.py  the review, conference and funder systems whose mail
                       confirms a submission, added to the built-in ones
                       (`confirmation_senders`)
  prompt_logic.py      the install's own house-style lines, set between the
                       product's drafting rules (`style_rules`)

Sources, key by key: the install's own file, else its pack's file
(packs/<id>/role-vocabulary.json, when the install chose a pack; packs.py),
else the shipped default packs/general/role-vocabulary.json (neutral: a
person with mail, meetings and paperwork). packs/academic/ holds the
academic set.

The install's own file: in an owner process (owner_trust.is_owner_process:
the crons, the bot, the mediator) `role-vocabulary.json` in the
owner-private directory, which the resident cannot write; in any other
process the copy in the EA tree, ~/.ea/config/role-vocabulary.json. The
words steer owner decisions: the confirmation senders close ledger rows,
the automated senders and subjects keep mail out of the ledger, the domain
and topic words become categories that route mail to plugins. So an owner
process takes none of them from the resident's space (docs/security-model.md,
Owner trust rules) and never opens the copy; a change made to the copy
changes nothing an owner process does. `sync_view` (the bot, through
owner_staged.sync_views, and `adopt`) rewrites the copy from the owner's
file, for the resident's own lanes.

An install set up before the vocabulary existed has no file and chose no
pack. When its profile shows an academic address (`academic_signal`), it
reads the academic pack's words and the house-style lines every install
had then (packs/academic/earlier-installs.json), so it keeps the words it
had; with no choice recorded, an install with its own file reads it over
the default alone, as it did before packs existed. The profile is in the resident's space, so the most it can do is pick
between the two sets the repository ships; it adds no value of its own.
`adopt` writes that choice as the install's own file, once: setup runs it
after the identity answers and run-agent.sh before each run. It never
replaces a file that is there. When the EA tree already holds a copy
(setup wrote it for a new install), the earlier house-style lines are left
out.

A file that cannot be read, is not a JSON object or is too large is left
out whole; a key whose value fails its check is left out alone. Either way
one stderr line names the file and the key, never the content, and the
caller gets the fallback. Nothing here raises into a caller.

Usage:
    python3 role_vocabulary.py show [--json]      the effective vocabulary and its source
    python3 role_vocabulary.py check FILE         the problems a file has, exit 1 when any
    python3 role_vocabulary.py adopt [--quiet]    write the academic file once, when it applies
    python3 role_vocabulary.py sync               (owner) rewrite the EA tree's copy from the owner's file
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import re
import stat
import sys
from pathlib import Path

try:
    import owner_trust
except ImportError:  # imported as preprocessor.role_vocabulary
    from preprocessor import owner_trust  # type: ignore

FILE_NAME = "role-vocabulary.json"
REPO = Path(__file__).resolve().parent.parent
PACKS_DIR = REPO / "packs"
DEFAULT_FILE = PACKS_DIR / "general" / FILE_NAME
ACADEMIC_FILE = PACKS_DIR / "academic" / FILE_NAME
EARLIER_FILE = PACKS_DIR / "academic" / "earlier-installs.json"

MAX_FILE_BYTES = 64 * 1024

# The tagger's own words: a domain or topic may not take one of them.
RESERVED = frozenset({"needs-reply", "todo", "decide", "scheduling", "awaiting-reply",
                      "fyi", "deadline", "auto-tagged"})
SLUG = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
# Grant keywords join into one regular expression, as they always have. The
# characters are limited so a keyword is plain text: a dot is the one
# pattern character, and it matches any one character ("no.cost").
KEYWORD = re.compile(r"^[A-Za-z0-9 .'&/-]{2,60}$")
HOST = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")
SENDER = re.compile(r"^[a-z0-9._+-]*@[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}$")

# The neutral words, used when the shipped default cannot be read. The
# shipped file holds the same (tests/test_role_vocabulary.py).
BUILTIN: dict = {
    "mail_owner": "the user's",
    "profile_fallback": "The user handles their own mail, meetings and paperwork.",
    "domains": ["work", "admin", "professional", "personal"],
    "topics": {
        "purchasing": "quotes, orders, invoices, receipts.",
        "hiring": "taking on staff, contractors or volunteers.",
        "paperwork": "forms, applications, renewals, filings.",
        "travel": "trips, tickets, itineraries, lodging.",
    },
    "grant_keywords": [],
    "confirmation_senders": [],
    "automated_sender_domains": [],
    "automated_subjects": [],
    "style_rules": [],
}
KEYS = tuple(BUILTIN)

_WARNED: set[str] = set()
_CACHE: dict = {}


def _warn_once(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"role_vocabulary: {msg}", file=sys.stderr)


def ea_dir() -> Path:
    """The EA tree, read at call time so a lane or test that sets EA_DIR
    sees its own."""
    return Path(os.environ.get("EA_DIR", str(Path.home() / ".ea")))


def _owner() -> bool:
    """True in an owner process: the only kind that reads the owner's file."""
    try:
        return owner_trust.is_owner_process()
    except Exception:
        return False


def copy_file(base: Path | None = None) -> Path:
    """The copy in the EA tree: the resident's lanes read it."""
    return (base or ea_dir()) / "config" / FILE_NAME


def owner_file() -> Path:
    """The install's own file in the owner-private directory."""
    return owner_trust.private_dir() / FILE_NAME


def install_file(base: Path | None = None) -> Path:
    """The file this process reads as the install's own."""
    return owner_file() if _owner() else copy_file(base)


# ── checks ───────────────────────────────────────────────────────────

def _text(v, cap: int, lines: bool = False) -> str | None:
    if not isinstance(v, str):
        return "is not text"
    if not v.strip():
        return "is empty"
    if len(v) > cap:
        return f"is longer than {cap} characters"
    bad = [c for c in v if (ord(c) < 32 and not (lines and c == "\n")) or ord(c) == 127]
    if bad:
        return "holds a control character" if lines else "holds a line break or control character"
    return None


def _strings(v, cap_items: int, check) -> str | None:
    if not isinstance(v, list):
        return "is not a list"
    if len(v) > cap_items:
        return f"has more than {cap_items} entries"
    for i, item in enumerate(v):
        why = check(item)
        if why:
            return f"entry {i + 1} {why}"
    return None


def _check_domains(v) -> str | None:
    why = _strings(v, 8, lambda s: None if isinstance(s, str) and SLUG.match(s)
                   and s not in RESERVED else "is not a lowercase word the tagger may use")
    if why:
        return why
    if len(v) < 2:
        return "needs at least two words"
    if len(set(v)) != len(v):
        return "names a word twice"
    return None


def _check_topics(v, domains) -> str | None:
    if not isinstance(v, dict):
        return "is not an object of tag: meaning"
    if len(v) > 12:
        return "has more than 12 tags"
    for tag, means in v.items():
        if not SLUG.match(tag) or tag in RESERVED:
            return f"tag {tag[:32]!r} is not a lowercase word the tagger may use"
        if tag in domains:
            return f"tag {tag!r} is also a domain word"
        why = _text(means, 200)
        if why:
            return f"meaning of {tag!r} {why}"
    return None


def _check_key(key: str, v, domains) -> str | None:
    if key == "mail_owner":
        return _text(v, 80)
    if key == "profile_fallback":
        return _text(v, 300)
    if key == "domains":
        return _check_domains(v)
    if key == "topics":
        return _check_topics(v, domains)
    if key == "grant_keywords":
        return _strings(v, 60, lambda s: None if isinstance(s, str) and KEYWORD.match(s)
                        else "is not 2 to 60 letters, digits, spaces or . ' & / -")
    if key == "confirmation_senders":
        # Each entry is matched inside a sender's address, and a match can
        # close an open item, so a short or partial entry is refused.
        return _strings(v, 60, lambda s: None if isinstance(s, str) and 6 <= len(s) <= 80
                        and SENDER.match(s) else "is not an address or an @domain")
    if key == "automated_sender_domains":
        return _strings(v, 60, lambda s: None if isinstance(s, str) and len(s) <= 80
                        and HOST.match(s) else "is not a domain name")
    if key == "automated_subjects":
        return _strings(v, 60, lambda s: None if isinstance(s, str) and 3 <= len(s.strip())
                        and not _text(s, 80) and s == s.lower()
                        else "is not a lowercase phrase of 3 to 80 characters")
    if key == "style_rules":
        return _strings(v, 12, lambda s: _text(s, 800, lines=True))
    return "is not a known key"


def validate(doc, fallback: dict | None = None) -> tuple[dict, list[str]]:
    """The keys of `doc` that pass their checks, and one problem line per
    key that does not. Keys starting with '_' are notes and are skipped;
    unknown keys are problems. `fallback` supplies the domain words a
    topic list is checked against when `doc` sets none of its own."""
    if not isinstance(doc, dict):
        return {}, ["is not a JSON object"]
    clean: dict = {}
    problems: list[str] = []
    domains = list((fallback or BUILTIN)["domains"])
    if "domains" in doc:
        why = _check_key("domains", doc["domains"], ())
        if why:
            problems.append(f"domains {why}")
        else:
            clean["domains"] = list(doc["domains"])
            domains = clean["domains"]
    for key, v in doc.items():
        if key.startswith("_") or key == "domains":
            continue
        if key not in BUILTIN:
            problems.append(f"{key[:40]} is not a known key")
            continue
        why = _check_key(key, v, domains)
        if why:
            problems.append(f"{key} {why}")
        else:
            clean[key] = dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v
    return clean, problems


# ── reading ──────────────────────────────────────────────────────────

def _read_json(path: Path):
    """The parsed file, None when there is no file, or a str naming why it
    cannot be used. The last name is never followed, and only a plain
    file of at most MAX_FILE_BYTES is read."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        return None
    except OSError as e:
        return "is a link" if e.errno == errno.ELOOP else "cannot be opened"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return "is not a plain file"
        if st.st_size > MAX_FILE_BYTES:
            return f"is larger than {MAX_FILE_BYTES} bytes"
        data = b""
        while len(data) <= MAX_FILE_BYTES:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            data += chunk
        if len(data) > MAX_FILE_BYTES:
            return f"is larger than {MAX_FILE_BYTES} bytes"
    except OSError:
        return "cannot be read"
    finally:
        os.close(fd)
    if not data.strip():
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "is not valid JSON"


def _read_owner_json(path: Path):
    """As _read_json, for a file in the owner-private directory, after the
    owner checks on the directory and the file (owner_trust)."""
    try:
        data = owner_trust.read_owner_file(path)
    except FileNotFoundError:
        return None
    except (OSError, owner_trust.OwnerTrustError):
        return "fails the owner checks"
    if len(data) > MAX_FILE_BYTES:
        return f"is larger than {MAX_FILE_BYTES} bytes"
    if not data.strip():
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "is not valid JSON"


def _read_install(path: Path, owner: bool):
    return _read_owner_json(path) if owner else _read_json(path)


def _layer(path: Path, base: dict, owner: bool = False) -> dict:
    """The checked keys of the file at `path` (empty when it is missing or
    unusable); problems are logged once."""
    doc = _read_install(path, owner)
    if doc is None:
        return {}
    if isinstance(doc, str):
        _warn_once(f"{path} {doc}; it is left out")
        return {}
    clean, problems = validate(doc, base)
    for p in problems:
        _warn_once(f"{path}: {p}; that key is left out")
    return clean


def _profile(base: Path) -> dict:
    try:
        data = json.loads((base / "config" / "user-profile.json").read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _academic_domain(value) -> bool:
    if not isinstance(value, str):
        return False
    d = value.strip().lower().rsplit("@", 1)[-1].strip(".")
    labels = d.split(".")
    if len(labels) < 2 or not all(labels):
        return False
    # The templates' placeholders (you@example.edu) are not an answer.
    if "example" in labels or labels[-1] in ("test", "invalid", "localhost"):
        return False
    if labels[-1] == "edu":
        return True
    return len(labels) >= 3 and labels[-2] in ("edu", "ac") and len(labels[-1]) == 2


def academic_signal(base: Path | None = None) -> bool:
    """True when the install's profile names an academic mail domain: the
    user's own address, or a domain of the `institution` block, under .edu,
    .edu.<cc> or .ac.<cc>. Example domains do not count. Every install had
    the academic words before the vocabulary existed; this keeps them for
    the ones that are academic."""
    prof = _profile(base or ea_dir())
    values = [prof.get("email")]
    inst = prof.get("institution")
    if isinstance(inst, dict):
        doms = inst.get("domains")
        values += doms if isinstance(doms, list) else [doms]
        values.append(inst.get("safety_rail_domain"))
    return any(_academic_domain(v) for v in values)


def _signature(paths) -> tuple:
    out = []
    for p in paths:
        try:
            st = os.lstat(p)
            out.append((str(p), st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            out.append((str(p), None))
    return tuple(out)


def _shipped() -> dict:
    """The shipped default over BUILTIN."""
    out = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
           for k, v in BUILTIN.items()}
    out.update(_layer(DEFAULT_FILE, out))
    return out


def _packs():
    """preprocessor/packs.py. With preprocessor/ off sys.path and the
    repository root on it, `import packs` finds the root's packs/ directory
    (a namespace package, the pack data); the module is then
    preprocessor.packs."""
    try:
        import packs as mod
    except ImportError:
        mod = None
    if mod is None or not hasattr(mod, "recorded"):
        if mod is not None:
            sys.modules.pop("packs", None)
        from preprocessor import packs as mod  # type: ignore
    return mod


def _recorded_pack(base: Path) -> str | None:
    """The pack the install chose (packs.recorded), or None."""
    try:
        return _packs().recorded(base)
    except Exception:
        return None


def _pack_choice_file(base: Path) -> Path:
    try:
        return _packs().install_file(base)
    except Exception:
        return base / "config" / "pack-choice.json"


def _earlier_install(base: Path) -> bool:
    """No copy in the EA tree: nothing since the vocabulary existed wrote
    one (setup writes it for a new install), so the install is older."""
    return not os.path.lexists(copy_file(base))


def resolve(base: Path | None = None) -> tuple[dict, str]:
    """The effective vocabulary and where it comes from: "install" (the
    install's file), "pack:<id>" (no file, the pack the install chose),
    "academic-earlier" or "academic" (no file and no choice, an academic
    profile) or "default"."""
    base = base or ea_dir()
    owner = _owner()
    own = install_file(base)
    choice = _pack_choice_file(base)
    sig = _signature([own, copy_file(base), base / "config" / "user-profile.json", choice,
                      DEFAULT_FILE, ACADEMIC_FILE, EARLIER_FILE])
    key = f"{'owner' if owner else 'tree'}:{base}"
    hit = _CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1], hit[2]
    try:
        vocab = _shipped()
        pack = _recorded_pack(base)
        if pack and pack != "general":
            pack_file = PACKS_DIR / pack / FILE_NAME
            if pack_file.is_file():
                vocab.update(_layer(pack_file, vocab))
        if _read_install(own, owner) is not None:
            vocab.update(_layer(own, vocab, owner))
            src = "install"
        elif pack:
            src = "default" if pack == "general" else f"pack:{pack}"
        elif academic_signal(base):
            earlier = not owner or _earlier_install(base)
            for layer in ((ACADEMIC_FILE, EARLIER_FILE) if earlier else (ACADEMIC_FILE,)):
                vocab.update(_layer(layer, vocab))
            src = "academic-earlier" if earlier else "academic"
        else:
            src = "default"
        # A topic list that names a domain word of a later layer is unusable.
        if _check_topics(vocab["topics"], vocab["domains"]):
            _warn_once("the topics name a domain word; the shipped topics are used")
            vocab["topics"] = {k: v for k, v in _shipped()["topics"].items()
                               if k not in vocab["domains"]}
    except Exception as e:  # never into a caller
        _warn_once(f"cannot build the vocabulary ({type(e).__name__}); the built-in words are used")
        vocab, src = {k: v for k, v in BUILTIN.items()}, "default"
    _CACHE[key] = (sig, vocab, src)
    return vocab, src


def load(base: Path | None = None) -> dict:
    """The effective vocabulary (a fresh copy; callers may change it)."""
    vocab, _ = resolve(base)
    return json.loads(json.dumps(vocab))


def get(key: str, base: Path | None = None):
    return load(base)[key]


def domains(base: Path | None = None) -> tuple[str, ...]:
    return tuple(get("domains", base))


def topics(base: Path | None = None) -> dict:
    return get("topics", base)


# ── adopt: the one-time write ────────────────────────────────────────

def adoption_doc(earlier: bool = True) -> dict | None:
    """What `adopt` writes: the academic example, with the earlier house
    style when `earlier`. None when the example cannot be read."""
    doc = _read_json(ACADEMIC_FILE)
    if not isinstance(doc, dict):
        return None
    out = {"_doc": ("Written once by role_vocabulary.py adopt from "
                    "packs/academic/: this install's profile shows an academic "
                    "address. Edit it freely; nothing rewrites it. A key you remove comes "
                    "from packs/general/role-vocabulary.json.")}
    out.update({k: v for k, v in doc.items() if not k.startswith("_")})
    if earlier:
        extra = _read_json(EARLIER_FILE)
        if isinstance(extra, dict) and isinstance(extra.get("style_rules"), list):
            out["style_rules"] = extra["style_rules"]
    return out


def _default_writer(path: Path, text: str) -> bool:
    """An owner process writes into the resident's tree with the resident's
    access (resident_io); any other process writes the file itself."""
    try:
        try:
            import resident_io as _rio
        except ImportError:
            from preprocessor import resident_io as _rio  # type: ignore
        return bool(_rio.replace_text(path, text, 0o664))
    except Exception:
        return False


def adopt(base: Path | None = None, *, earlier: bool | None = None, writer=None) -> dict:
    """Write the academic example as the install's own role-vocabulary.json
    (the owner's file in an owner process, else the EA tree's) when the
    install has none, its profile is academic and it chose no other pack. `earlier` adds the
    house-style lines older installs had; None: when the EA tree holds no
    copy yet. Never replaces an entry at that name, a link or an empty
    file included. Returns {"written": bool, "why": str, "path": str}."""
    base = base or ea_dir()
    owner = _owner()
    path = install_file(base)
    res = {"written": False, "path": str(path)}
    if earlier is None:
        earlier = _earlier_install(base)
    try:
        try:
            os.lstat(path)
            return {**res, "why": "the install has its own file"}
        except FileNotFoundError:
            pass
        if not (base / "config").is_dir():
            return {**res, "why": "no config directory"}
        if not academic_signal(base):
            return {**res, "why": "the profile shows no academic address"}
        pack = _recorded_pack(base)
        if pack and pack != "academic":
            return {**res, "why": f"the install chose the {pack} pack"}
        doc = adoption_doc(earlier)
        if doc is None:
            return {**res, "why": f"{ACADEMIC_FILE} cannot be read"}
        clean, problems = validate(doc)
        if problems:
            return {**res, "why": "the academic example fails its checks: " + "; ".join(problems)}
        text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
        try:
            os.lstat(path)
            return {**res, "why": "the install has its own file"}
        except FileNotFoundError:
            pass
        if owner:
            owner_trust.write_owner_file(path, text, mode=0o600)
            ok = True
        else:
            ok = (writer or _default_writer)(path, text)
        _CACHE.clear()
        if ok and owner:
            sync_view(base)
        return {**res, "written": bool(ok), "why": "written" if ok else "the write was refused"}
    except Exception as e:
        return {**res, "why": f"{type(e).__name__}"}


VIEW_DOC = ("A copy of the owner's role vocabulary (role_vocabulary.py), kept for the "
            "resident's lanes. The owner's processes never read it: an edit here changes "
            "nothing they do and is overwritten.")


def sync_view(base: Path | None = None) -> bool:
    """Rewrite the EA tree's copy from the owner's file when it differs
    (owner process; a no-op elsewhere, and when the owner has no file).
    True when it was rewritten. Never raises."""
    if not _owner():
        return False
    try:
        doc = _read_owner_json(owner_file())
        if not isinstance(doc, dict):
            return False
        text = json.dumps({"_doc": VIEW_DOC, **{k: v for k, v in doc.items()
                                                 if not k.startswith("_")}},
                          indent=2, ensure_ascii=False) + "\n"
        try:
            import resident_io as _rio
        except ImportError:
            from preprocessor import resident_io as _rio  # type: ignore
        path = copy_file(base)
        if _rio.read_text(path) == text:
            return False
        return bool(_rio.replace_text(path, text, 0o664))
    except Exception as e:
        _warn_once(f"the copy in the EA tree was not written ({type(e).__name__})")
        return False


# ── command line ─────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sh = sub.add_parser("show")
    sh.add_argument("--json", action="store_true")
    ck = sub.add_parser("check")
    ck.add_argument("file")
    ad = sub.add_parser("adopt")
    ad.add_argument("--quiet", action="store_true")
    ad.add_argument("--new-install", action="store_true",
                    help="leave out the house style earlier installs had")
    sub.add_parser("sync")
    args = ap.parse_args(argv)
    if args.cmd == "show":
        vocab, src = resolve()
        if args.json:
            print(json.dumps({"source": src, "vocabulary": vocab}, indent=2, ensure_ascii=False))
        else:
            print(f"source: {src}")
            for k in KEYS:
                print(f"{k}: {json.dumps(vocab[k], ensure_ascii=False)}")
        return 0
    if args.cmd == "check":
        doc = _read_json(Path(args.file))
        if doc is None or isinstance(doc, str):
            print(f"{args.file}: {doc or 'is missing or empty'}")
            return 1
        _, problems = validate(doc)
        for p in problems:
            print(f"{args.file}: {p}")
        if not problems:
            print(f"{args.file}: ok")
        return 1 if problems else 0
    if args.cmd == "sync":
        print(json.dumps({"rewritten": sync_view()}))
        return 0
    res = adopt(earlier=False if args.new_install else None)
    if not args.quiet or res["written"]:
        print(json.dumps(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
