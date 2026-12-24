#!/usr/bin/env python3
"""Packs: the kind of work an install does, as data (docs/SETUP.md, "Packs").

A pack is a directory packs/<id>/ in the repository:

  pack.json             who the pack is for, and what it turns on: id,
                        title, for, description, aliases, mode, vocabulary,
                        examples, first_questions, guides, skills, add_ons
  role-vocabulary.json  the role vocabulary an install of this kind starts
                        from (role_vocabulary.py): the tagger's words, the
                        funder and agency keywords, the confirmation and
                        automated senders, the house-style lines
  prompts.json          the prompt fragments: the role sentence each lane's
                        prompt opens with, and the few clauses that name
                        the kind of work ({"fragments": {key: text}})
  lists.json            word lists code reads: the roles that make a reply
                        the user's decision, the kinds of confidential mail
                        ({"lists": {key: [words]}})
  questions.json        the first-week questions only this kind of work
                        needs, and this pack's wording of shared ones
  prompts/<name>.txt    a whole prompt only this pack's lanes use
  guides/<file>.md      a topic guide only this pack carries
  skills/<name>.md      a skill only this pack carries

Two ship. `general` is the engine's default: a person with mail, meetings
and paperwork (an independent professional, an office worker). It defines
every fragment and list; any other pack sets the ones it words its own way
and takes the rest from general. `academic` is everything the engine
carried for a professor before packs existed.

The keys pack.json shares with the product front's starting packs
(id, title, for, mode, add_ons, first_questions, vocabulary, examples,
guides) mean what they mean there: `mode` and `vocabulary` and `examples`
are what the front shows and suggests, and the engine does not act on
them; `first_questions` orders the first-week questions; `guides` names
the optional topic guides (OPTIONAL_GUIDES) the assistant loads. A front
pack names an engine pack by an alias: professor is academic, independent
and office are general.

Which pack an install runs: the install's choice, `pack-choice.json`
({"pack": "<id or alias>"}). In an owner process
(owner_trust.is_owner_process: the crons, the bot, the mediator) it is the
file in the owner-private directory, which the resident cannot write; in
any other process the copy in the EA tree, ~/.ea/config/pack-choice.json.
The pack picks prompts, the senders whose mail closes items and the words
that make a reply a decision, so an owner process takes the choice from
nothing in the resident's space on trust (docs/security-model.md, Owner trust
rules) and never opens the copy. `sync_view` (the bot, through
owner_staged.sync_views, and `choose`) rewrites the copy from the owner's
file for the resident's own lanes. The pack's own files are in the
repository, which neither the owner's choice nor the resident can change.

No choice recorded: an install whose profile shows an academic address
(role_vocabulary.academic_signal) runs the academic pack, as it ran the
academic words before packs existed; any other install runs general. The
profile is in the resident's space, so the most it can do is pick between
the two packs the repository ships.

Setup asks "What kind of work do you do?" and records the answer; a later
change is one command, `packs.py choose <id>`, run as the owner.

Nothing here raises into a caller over a file: a choice that cannot be
read or names no pack is left out with one stderr line (naming the file,
never the content), and a fragment a pack lacks comes from general.

Usage:
    python3 packs.py list [--json]       the packs the repository ships
    python3 packs.py show [--json]       the pack this install runs and why
    python3 packs.py choose ID           record the install's choice (owner: the private file and the copy)
    python3 packs.py sync                (owner) rewrite the EA tree's copy from the owner's file
    python3 packs.py check [DIR ...]     the problems of each pack directory, exit 1 when any
    python3 packs.py skill-path NAME     the skill file the install's pack gives NAME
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
except ImportError:  # imported as preprocessor.packs
    from preprocessor import owner_trust  # type: ignore

REPO = Path(__file__).resolve().parent.parent
PACKS_DIR = REPO / "packs"
CORE_GUIDES = REPO / "docs" / "ea"
CORE_SKILLS = REPO / "skills"
DEFAULT = "general"
ACADEMIC = "academic"
FILE_NAME = "pack-choice.json"
MAX_FILE_BYTES = 64 * 1024

SLUG = re.compile(r"^[a-z][a-z0-9-]{1,39}$")
MODES = ("reviewer", "assistant", "collaborator")

# The fragments code asks for, each with the placeholders its text may
# hold (left in place for the prompt's own formatting, or filled by
# fragment(..., **values)). The general pack defines every one.
FRAGMENTS: dict[str, tuple[str, ...]] = {
    "briefing.morning": (),         # remote_briefing: the morning planner's role sentence
    "briefing.afternoon": (),       # the afternoon update's
    "briefing.backlog": (),         # the reply backlog's
    "briefing.audit": (),           # the pre-send audit's
    "rail.senior": (),              # who a reply never goes to without the user: the rail's words
    "review.role": ("what",),       # briefing_review: the pre-send review's role sentences
    "review.others": (),            # whose work an item may be instead of the user's
    "audit.role": (),               # remote_audit: the weekly audit's role sentence
    "audit.waiting": (),            # who waiting makes an item critical
    "audit.handoff": (),            # a reply that needs more than the facts
    "reconcile.role": (),           # ledger_reconcile: the nightly reconcile's role sentence
    "reconcile.user": (),           # who "the user" is there
    "record.role": (),              # mail_privacy: the mail record's role sentence
    "record.sensitive": (),         # what makes a message confidential
    "record.people": (),            # the roles a person on a message may have
    "record.letter_for": (),        # who a letter may be written for
    "record.counterpart": (),       # who asks for work
    "record.item": (),              # what an item's own id is
    "digest.list": (),              # remote_digests: the list digest's role sentence
    "digest.eligibility": (),       # what decides whether an award is open to the user
    "profile.none": ("who",),       # the profile line when the profile says nothing
    "profile.bio": (),              # the label of the profile's bio line
    "ask.role": (),                 # mail_ask: the mail question's role sentence
    "commute.reader": (),           # commute: who the document is read for
    "deadline.institution": (),     # preprocess: the deadline category of the institution's mail
    "admissions.who": (),           # remote_digests: who the admissions profile line names
    "admissions.program": (),       # the program applicants apply to, when the profile names none
}
LISTS: dict[str, str] = {
    "rail_roles": "roles on a message that make a reply the user's decision (remote_briefing)",
    "sensitive_kinds": "the kinds a confidential message may be (mail_privacy's record schema)",
}
# Topic guides an install loads only when its pack names them; every other
# guide in docs/ea is the core's and always loads.
OPTIONAL_GUIDES = ("letters", "reviews", "reports", "overleaf", "admissions-inquiries")
# The first-week question fields a pack may word its own way.
QUESTION_FIELDS = ("topic", "question", "why", "example")

_WARNED: set[str] = set()
_CACHE: dict = {}


def _warn_once(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"packs: {msg}", file=sys.stderr)


def ea_dir() -> Path:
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
    return owner_trust.private_dir() / FILE_NAME


def install_file(base: Path | None = None) -> Path:
    """The file this process reads as the install's choice."""
    return owner_file() if _owner() else copy_file(base)


# ── reading files ────────────────────────────────────────────────────

def _read_json(path: Path):
    """The parsed file, None when there is no file, or a str naming why it
    cannot be used. The last name is never followed."""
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
        data = os.read(fd, MAX_FILE_BYTES + 1)
    except OSError:
        return "cannot be read"
    finally:
        os.close(fd)
    if len(data) > MAX_FILE_BYTES:
        return f"is larger than {MAX_FILE_BYTES} bytes"
    if not data.strip():
        return None
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "is not valid JSON"


def _read_owner_json(path: Path):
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


# ── the packs the repository ships ───────────────────────────────────

def _text_problem(v, cap: int, lines: bool = False) -> str | None:
    if not isinstance(v, str):
        return "is not text"
    if not v.strip():
        return "is empty"
    if len(v) > cap:
        return f"is longer than {cap} characters"
    if any((ord(c) < 32 and not (lines and c in "\n\t")) or ord(c) == 127 for c in v):
        return "holds a control character"
    return None


def _slugs_problem(v, cap: int = 40) -> str | None:
    if not isinstance(v, list) or len(v) > cap:
        return f"is not a list of at most {cap} words"
    bad = [x for x in v if not (isinstance(x, str) and SLUG.match(x))]
    if bad:
        return "names something that is not a lowercase word"
    if len(set(v)) != len(v):
        return "names a word twice"
    return None


_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")


def _fragment_problem(key: str, text) -> str | None:
    why = _text_problem(text, 1200)
    if why:
        return why
    allowed = FRAGMENTS[key]
    names = _PLACEHOLDER.findall(text)
    if any(n not in allowed for n in names) or text.count("{") != len(names) \
            or text.count("}") != len(names):
        return ("holds a brace that is not one of its placeholders "
                f"({', '.join(allowed) or 'none'})")
    return None


def check_dir(path: Path) -> list[str]:
    """The problems of one pack directory; empty when it is sound."""
    problems: list[str] = []
    meta = _read_json(path / "pack.json")
    if not isinstance(meta, dict):
        return [f"pack.json {meta or 'is missing'}"]
    if meta.get("id") != path.name or not SLUG.match(str(meta.get("id"))):
        problems.append("pack.json id is not the directory's name")
    for key, cap in (("title", 60), ("for", 200), ("description", 600)):
        why = _text_problem(meta.get(key), cap)
        if why:
            problems.append(f"pack.json {key} {why}")
    if meta.get("mode") not in MODES:
        problems.append(f"pack.json mode is not one of {', '.join(MODES)}")
    for key in ("aliases", "first_questions", "guides", "skills"):
        why = _slugs_problem(meta.get(key, []))
        if why:
            problems.append(f"pack.json {key} {why}")
    voc = meta.get("vocabulary", {})
    if not isinstance(voc, dict) or any(_text_problem(v, 60) for v in voc.values()):
        problems.append("pack.json vocabulary is not an object of short words")
    ex = meta.get("examples", [])
    if not isinstance(ex, list) or len(ex) > 6 or any(_text_problem(e, 160) for e in ex):
        problems.append("pack.json examples is not a list of at most six short sentences")
    if not isinstance(meta.get("add_ons", []), list):
        problems.append("pack.json add_ons is not a list")
    unknown = sorted(k for k in meta if not k.startswith("_") and k not in (
        "id", "title", "for", "description", "aliases", "mode", "vocabulary", "examples",
        "first_questions", "guides", "skills", "add_ons"))
    if unknown:
        problems.append(f"pack.json names unknown keys: {', '.join(unknown)}")
    for g in meta.get("guides") or []:
        if isinstance(g, str) and not ((path / "guides" / f"{g}.md").is_file()
                                       or (CORE_GUIDES / f"{g}.md").is_file()):
            problems.append(f"guide {g} is neither in the pack nor in docs/ea")
    for s in meta.get("skills") or []:
        if isinstance(s, str) and not (path / "skills" / f"{s}.md").is_file():
            problems.append(f"skill {s} is not in the pack's skills/")
    prompts = _read_json(path / "prompts.json")
    if prompts is not None:
        frags = prompts.get("fragments") if isinstance(prompts, dict) else None
        if not isinstance(frags, dict):
            problems.append("prompts.json has no fragments object")
        else:
            for key, text in frags.items():
                if key not in FRAGMENTS:
                    problems.append(f"prompts.json fragment {key[:40]} is not one code asks for")
                    continue
                why = _fragment_problem(key, text)
                if why:
                    problems.append(f"prompts.json fragment {key} {why}")
    lists = _read_json(path / "lists.json")
    if lists is not None:
        ls = lists.get("lists") if isinstance(lists, dict) else None
        if not isinstance(ls, dict):
            problems.append("lists.json has no lists object")
        else:
            for key, words in ls.items():
                if key not in LISTS:
                    problems.append(f"lists.json list {key[:40]} is not one code reads")
                elif not isinstance(words, list) or len(words) > 60 or any(
                        _text_problem(w, 60) or w != w.lower() for w in words):
                    problems.append(f"lists.json list {key} is not lowercase words")
    q = _read_json(path / "questions.json")
    if q is not None:
        problems += [f"questions.json {p}" for p in _questions_problems(q)]
    return problems


def _questions_problems(q) -> list[str]:
    if not isinstance(q, dict):
        return ["is not an object"]
    out = []
    ov = q.get("wording", {})
    if not isinstance(ov, dict):
        out.append("wording is not an object of question id: fields")
    else:
        for qid, fields in ov.items():
            if not isinstance(fields, dict) or any(
                    f not in QUESTION_FIELDS or _text_problem(t, 400) for f, t in fields.items()):
                out.append(f"wording of {qid[:40]} sets a field that is not "
                           f"{', '.join(QUESTION_FIELDS)}, or is not text")
    add = q.get("questions", [])
    if not isinstance(add, list) or any(not isinstance(x, dict) or not SLUG.match(str(x.get("id")))
                                        for x in add):
        out.append("questions is not a list of questions with ids")
    return out


def _load_pack(name: str) -> dict | None:
    """The pack's files, checked; None when the directory is not a sound
    pack (logged once)."""
    path = PACKS_DIR / name
    if not SLUG.match(name) or not (path / "pack.json").is_file():
        return None
    problems = check_dir(path)
    if problems:
        _warn_once(f"pack {name} is left out: {problems[0]}")
        return None
    meta = _read_json(path / "pack.json")
    prompts = _read_json(path / "prompts.json") or {}
    lists = _read_json(path / "lists.json") or {}
    questions = _read_json(path / "questions.json") or {}
    return {"meta": meta, "fragments": dict(prompts.get("fragments") or {}),
            "lists": dict(lists.get("lists") or {}), "questions": questions, "dir": path}


def _pack(name: str) -> dict | None:
    sig = _signature([PACKS_DIR / name / f for f in
                      ("pack.json", "prompts.json", "lists.json", "questions.json")])
    hit = _CACHE.get(("pack", name))
    if hit and hit[0] == sig:
        return hit[1]
    p = _load_pack(name)
    _CACHE[("pack", name)] = (sig, p)
    return p


def names() -> list[str]:
    """The ids of the packs the repository ships, general first."""
    try:
        found = sorted(p.name for p in PACKS_DIR.iterdir() if (p / "pack.json").is_file())
    except OSError:
        found = []
    return sorted(found, key=lambda n: (n != DEFAULT, n))


def resolve_name(value) -> str | None:
    """A pack id from an id or an alias; None when it names no pack."""
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    if v in names() and _pack(v):
        return v
    for n in names():
        p = _pack(n)
        if p and v in (p["meta"].get("aliases") or []):
            return n
    return None


# ── which pack the install runs ──────────────────────────────────────

def _signature(paths) -> tuple:
    out = []
    for p in paths:
        try:
            st = os.lstat(p)
            out.append((str(p), st.st_mtime_ns, st.st_size, st.st_ino))
        except OSError:
            out.append((str(p), None))
    return tuple(out)


def recorded(base: Path | None = None) -> str | None:
    """The pack the install chose, or None when it chose none (or its
    choice cannot be read or names no pack, logged once)."""
    base = base or ea_dir()
    owner = _owner()
    path = install_file(base)
    doc = _read_owner_json(path) if owner else _read_json(path)
    if doc is None:
        return None
    if isinstance(doc, str):
        _warn_once(f"{path} {doc}; it is left out")
        return None
    name = resolve_name(doc.get("pack") if isinstance(doc, dict) else None)
    if name is None:
        _warn_once(f"{path} names no pack the repository ships; it is left out")
    return name


def _academic_signal(base: Path) -> bool:
    try:
        try:
            import role_vocabulary as _rv
        except ImportError:
            from preprocessor import role_vocabulary as _rv  # type: ignore
        return bool(_rv.academic_signal(base))
    except Exception:
        return False


def chosen(base: Path | None = None) -> tuple[str, str]:
    """(pack id, why): "chosen" (the install's choice), "academic-profile"
    (no choice, an academic profile) or "default"."""
    base = base or ea_dir()
    owner = _owner()
    sig = _signature([install_file(base), base / "config" / "user-profile.json"])
    key = ("chosen", owner, str(base))
    hit = _CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    try:
        name = recorded(base)
        if name:
            res = (name, "chosen")
        elif _academic_signal(base) and _pack(ACADEMIC):
            res = (ACADEMIC, "academic-profile")
        else:
            res = (DEFAULT, "default")
    except Exception as e:  # never into a caller
        _warn_once(f"cannot tell the install's pack ({type(e).__name__}); general is used")
        res = (DEFAULT, "default")
    _CACHE[key] = (sig, res)
    return res


def current(base: Path | None = None) -> str:
    return chosen(base)[0]


def _packs_in_order(base: Path | None = None) -> list[dict]:
    """The install's pack, then general behind it."""
    out = []
    for n in dict.fromkeys([current(base), DEFAULT]):
        p = _pack(n)
        if p:
            out.append(p)
    return out


def fragment(key: str, base: Path | None = None, **values) -> str:
    """The install's pack's text for a prompt fragment, else general's.
    `values` fill the fragment's own placeholders (FRAGMENTS); a placeholder
    not given stays for the prompt's own formatting."""
    if key not in FRAGMENTS:
        raise KeyError(f"no fragment {key!r} (packs.FRAGMENTS)")
    for p in _packs_in_order(base):
        text = p["fragments"].get(key)
        if isinstance(text, str):
            for name, v in values.items():
                if name in FRAGMENTS[key]:
                    text = text.replace("{" + name + "}", str(v))
            return text
    _warn_once(f"no pack defines the fragment {key}; it is left empty")
    return ""


_MARK = re.compile(r"<<([a-z][a-z0-9_.]*)>>")


def fill(template: str, base: Path | None = None) -> str:
    """`template` with each <<key>> mark replaced by fragment(key). A
    prompt names its fragments in place, so the text reads whole; the
    fragments' own placeholders ({what}) stay for the prompt's formatting."""
    return _MARK.sub(lambda m: fragment(m.group(1), base), template)


def words_pattern(key: str, base: Path | None = None) -> "re.Pattern":
    """The word list as one pattern of whole words, any case; with no
    words, a pattern that matches nothing."""
    ws = words(key, base)
    if not ws:
        return re.compile(r"(?!)")
    return re.compile(r"\b(" + "|".join(re.escape(w) for w in ws) + r")\b", re.I)


def words(key: str, base: Path | None = None) -> list[str]:
    """The install's pack's word list, else general's."""
    if key not in LISTS:
        raise KeyError(f"no list {key!r} (packs.LISTS)")
    for p in _packs_in_order(base):
        got = p["lists"].get(key)
        if isinstance(got, list):
            return list(got)
    return []


def prompt_text(name: str, base: Path | None = None) -> str | None:
    """A whole prompt only the install's pack carries (prompts/<name>.txt),
    or None."""
    p = _pack(current(base))
    if not p or not SLUG.match(name):
        return None
    try:
        text = (p["dir"] / "prompts" / f"{name}.txt").read_text(encoding="utf-8")
    except OSError:
        return None
    return text[:-1] if text.endswith("\n") else text


def guides(base: Path | None = None) -> set[str]:
    """The optional topic guides (OPTIONAL_GUIDES) the install's pack loads."""
    p = _pack(current(base))
    return {g for g in (p["meta"].get("guides") or []) if g in OPTIONAL_GUIDES} if p else set()


def loads_guide(file_name: str, base: Path | None = None) -> bool:
    """Does the install load the topic guide `file_name` (letters.md)? A
    core guide always; an optional one when the pack names it."""
    stem = file_name[:-3] if file_name.endswith(".md") else file_name
    return stem not in OPTIONAL_GUIDES or stem in guides(base)


def guide_path(file_name: str, base: Path | None = None, topic_dir: Path | None = None) -> Path:
    """Where the topic guide `file_name` is read from: the install's
    pack's guides/ when it carries it, else `topic_dir` (docs/ea)."""
    p = _pack(current(base))
    if p and topic_dir is None:
        own = p["dir"] / "guides" / file_name
        if own.is_file():
            return own
    return (topic_dir or CORE_GUIDES) / file_name


def skill_path(name: str, base: Path | None = None) -> Path:
    """The skill file for `name`: the install's pack's skills/ when it
    carries it, else the core's skills/ (which may not hold it either)."""
    p = _pack(current(base))
    if p and SLUG.match(name) and name in (p["meta"].get("skills") or []):
        return p["dir"] / "skills" / f"{name}.md"
    return CORE_SKILLS / f"{name}.md"


def meta(base: Path | None = None) -> dict:
    """The install's pack.json (a copy)."""
    p = _pack(current(base))
    return json.loads(json.dumps(p["meta"])) if p else {}


def first_week_questions(bank: list[dict], base: Path | None = None) -> list[dict]:
    """The shared first-week questions in `bank` with the install's pack's
    wording, then its own questions, in its `first_questions` order (a
    question it does not list is not asked; with no list, bank order)."""
    p = _pack(current(base))
    if not p:
        return bank
    q = p["questions"] or {}
    wording = q.get("wording") or {}
    out = []
    for row in bank:
        row = dict(row)
        row.update({f: t for f, t in (wording.get(row.get("id")) or {}).items()
                    if f in QUESTION_FIELDS})
        out.append(row)
    ids = {r.get("id") for r in out}
    out += [dict(r) for r in q.get("questions") or [] if r.get("id") not in ids]
    order = p["meta"].get("first_questions")
    if order:
        by_id = {r.get("id"): r for r in out}
        out = [by_id[i] for i in order if i in by_id]
    return out


# ── recording the choice ─────────────────────────────────────────────

VIEW_DOC = ("A copy of the owner's pack choice (packs.py), kept for the resident's lanes. "
            "The owner's processes never read it: an edit here changes nothing they do and "
            "is overwritten.")


def _choice_text(name: str, doc: str) -> str:
    return json.dumps({"_doc": doc, "pack": name}, indent=2) + "\n"


def _resident_io():
    try:
        import resident_io as _rio
    except ImportError:
        from preprocessor import resident_io as _rio  # type: ignore
    return _rio


def choose(value: str, base: Path | None = None) -> dict:
    """Record `value` (a pack id or alias) as the install's pack: in an
    owner process the private file, then the copy; elsewhere the copy,
    which is then the install's own. Returns {"written", "pack", "why",
    "path"}."""
    base = base or ea_dir()
    name = resolve_name(value)
    path = install_file(base)
    res = {"written": False, "pack": name, "path": str(path)}
    if name is None:
        return {**res, "why": f"{str(value)[:40]!r} names no pack ({', '.join(names())})"}
    text = _choice_text(name, "The kind of work this install does (packs.py). Change it with "
                              "packs.py choose <id>; docs/SETUP.md, \"Packs\".")
    try:
        if _owner():
            owner_trust.write_owner_file(path, text, mode=0o600)
            ok = True
        else:
            if not (base / "config").is_dir():
                return {**res, "why": "no config directory"}
            ok = bool(_resident_io().replace_text(path, text, 0o664))
        _CACHE.clear()
        if ok:
            sync_view(base)
        return {**res, "written": ok, "why": "written" if ok else "the write was refused"}
    except Exception as e:
        return {**res, "why": type(e).__name__}


def sync_view(base: Path | None = None) -> bool:
    """Rewrite the EA tree's copy from the owner's file when it differs
    (owner process; a no-op elsewhere and when the owner chose nothing).
    True when it was rewritten. Never raises."""
    if not _owner():
        return False
    try:
        doc = _read_owner_json(owner_file())
        name = resolve_name(doc.get("pack")) if isinstance(doc, dict) else None
        if name is None:
            return False
        text = _choice_text(name, VIEW_DOC)
        rio = _resident_io()
        path = copy_file(base)
        if rio.read_text(path) == text:
            return False
        return bool(rio.replace_text(path, text, 0o664))
    except Exception as e:
        _warn_once(f"the copy in the EA tree was not written ({type(e).__name__})")
        return False


# ── command line ─────────────────────────────────────────────────────

def _summary(n: str) -> dict:
    p = _pack(n)
    m = p["meta"] if p else {}
    return {"id": n, "title": m.get("title"), "for": m.get("for"), "aliases": m.get("aliases", [])}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("list", "show"):
        sp = sub.add_parser(name)
        sp.add_argument("--json", action="store_true")
    ch = sub.add_parser("choose")
    ch.add_argument("pack")
    sub.add_parser("sync")
    ck = sub.add_parser("check")
    ck.add_argument("dirs", nargs="*")
    sk = sub.add_parser("skill-path")
    sk.add_argument("name")
    args = ap.parse_args(argv)
    if args.cmd == "list":
        rows = [_summary(n) for n in names()]
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
        else:
            for r in rows:
                print(f"{r['id']}: {r['title']} ({r['for']})")
        return 0
    if args.cmd == "show":
        name, why = chosen()
        if args.json:
            print(json.dumps({"pack": name, "why": why, "meta": meta()}, indent=2,
                             ensure_ascii=False))
        else:
            print(f"pack: {name} ({why})")
        return 0
    if args.cmd == "choose":
        res = choose(args.pack)
        print(json.dumps(res))
        return 0 if res["written"] else 1
    if args.cmd == "sync":
        print(json.dumps({"rewritten": sync_view()}))
        return 0
    if args.cmd == "skill-path":
        print(skill_path(args.name))
        return 0
    bad = 0
    for d in args.dirs or [str(PACKS_DIR / n) for n in names()]:
        problems = check_dir(Path(d))
        for p in problems:
            print(f"{d}: {p}")
        if not problems:
            print(f"{d}: ok")
        bad += bool(problems)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
