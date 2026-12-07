#!/usr/bin/env python3
"""A file the owner dropped with no conversation chosen: what it is, which
project it belongs to, and how sure that is. Code only; no model reads the
file here.

  inspect(path, name)     read the file (doc_text.py for documents; a .vtt
                          or .srt as cues, each speaker's cues joined and the
                          times dropped), say its kind (KINDS) by cheap
                          rules, and give a one-line gist, its title, its
                          speakers and the head of its text. `clean` also
                          writes a transcript's turns beside the file
                          (<file>.turns.txt), the text a model reads.
  salient(info, typed)    the part of it a project match reads: the file
                          name, the words typed with it, the speakers, the
                          title and the head of the text.
  decide(hits)            the filing rule over project_store.match_projects
                          hits: file at once, or ask (FILE_AT, LEAD,
                          OFFER_AT below).
  match(info, typed)      salient, then match_projects, then decide.
  meeting_hint(...)       when a transcript's meeting was, as far as the file
                          name and the drop time tell, for the calendar
                          lookup.
  inspect_file(...)       inspect, run as the resident when the caller is an
                          owner process: the parsers (zip, XML, PDF) never
                          run where the tokens are, and what comes back is
                          data, checked before use.

The kinds: `transcript` (speaker turns and timestamps: a .vtt or .srt, or
text where two or more speakers each speak at least twice, with three
timestamps or more), `spreadsheet` (.xlsx .xlsm .csv .tsv), `image`,
`document` (any other text doc_text reads, or a file that is plain UTF-8),
`unknown` (nothing here can read it).

CLI (the bot runs it as the resident):
    python3 file_intake.py inspect --path=<file under ~/.ea/uploads> [--name=<name>] [--clean]
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import doc_text  # noqa: E402

KINDS = ("transcript", "document", "spreadsheet", "image", "unknown")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".tif", ".tiff",
                  ".bmp", ".svg"}
SHEET_SUFFIXES = {".xlsx", ".xlsm", ".csv", ".tsv"}
CUE_SUFFIXES = {".vtt", ".srt"}
DOC_SUFFIXES = {".docx", ".pdf"} | doc_text.SHEET_SUFFIXES | doc_text.TEXT_SUFFIXES

# How much of a file the rules read, and how much of its text the match reads.
MAX_READ_BYTES = 8 << 20
SNIFF_BYTES = 8192
HEAD_CHARS = 1500

# A transcript in text: this many speakers who each speak at least twice
# (turns with words, one speaker's lines in a row being one turn), this
# many timestamps.
MIN_SPEAKERS = 2
MIN_STAMPS = 3
TURNS_SUFFIX = ".turns.txt"

# The filing rule, over project_store.match_projects scores (its own
# threshold 3 is "a deliberate signal": the project's id, a name-like
# alias, its full name, or two weaker ones such as three of its people):
FILE_AT = 3      # the least score that files without asking
LEAD = 2         # ...and its lead over the next project
OFFER_AT = 1     # the least score that makes a project one of the choices
MAX_CHOICES = 3

INSPECT_TIMEOUT_S = 90
MAX_CHILD_OUT = 256 * 1024

_TS = r"\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?"
_CUE_RE = re.compile(r"^\s*(" + _TS + r")\s*-->\s*(" + _TS + r")")
_TS_ONLY_RE = re.compile(r"^\s*[\[(]?(" + _TS + r")[\])]?\s*$")
_LEAD_TS_RE = re.compile(r"^\s*[\[(]?(" + _TS + r")[\])]?\s*[-–:]?\s+")
_HEADER_BRACKET_RE = re.compile(r"^\s*\[([^\]]{2,48})\]\s+[\[(]?(" + _TS + r")[\])]?\s*$")
_HEADER_NAME_TS_RE = re.compile(r"^\s*(\S.{0,47}?)\s+[\[(]?(" + _TS + r")[\])]?\s*$")
_LABEL_RE = re.compile(r"^\s*([^:]{1,48}?)\s*:\s+(\S.*)$")
_VOICE_RE = re.compile(r"^\s*<v(?:\.[\w.-]+)*\s+([^>]{1,60})>")
_TAG_RE = re.compile(r"<[^>]{0,80}>")
_GENERIC_SPEAKER_RE = re.compile(r"(?:unknown\s+)?(?:speaker|participant|guest)(?:\s*\d+)?", re.I)

# Words that end in a colon at the start of a line in a memo or in notes,
# never a speaker's name.
LABELS = frozenset("""
    to from cc bcc date subject re fw fwd note notes agenda action actions decision decisions
    attendees present absent apologies location where when time summary topic title question
    answer owner status update sent phone tel fax email dear hi hello thanks ps nb warning
    important tip example source link url see figure table step result results goal goals
    outcome outcomes todo context background purpose scope risk risks budget cost total item
    items q a
""".split()) | {"next steps", "action item", "action items", "to do", "follow up", "follow-up"}
PARTICLES = frozenset("de da del della der den di du van von la le bin al el dos das y".split())

_WHY = {"alias": "an alias", "name": "its name", "id": "its id", "member": "its people"}


class Unreadable(Exception):
    pass


# ── reading ───────────────────────────────────────────────────────────

def _secs(ts: str) -> float:
    parts = ts.replace(",", ".").split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return 0.0
    while len(nums) < 3:
        nums.insert(0, 0.0)
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def generic_speaker(who: str) -> bool:
    """`Speaker 1`, `Unknown Speaker`, `Guest`: a label, not a name."""
    return bool(_GENERIC_SPEAKER_RE.fullmatch(who.strip()))


def name_ok(who: str) -> bool:
    """Whether a label before a colon (or a line's lone words before a time)
    reads as a speaker: one to four words, each capitalised (or a particle
    such as `van`), no digits or address, not a memo's own label (LABELS).
    A generic label (generic_speaker) counts too."""
    w = (who or "").strip()
    if generic_speaker(w):
        return True
    if not w or len(w) > 48 or any(c.isdigit() for c in w) or "@" in w or "http" in w.lower():
        return False
    if w.lower().rstrip(".") in LABELS:
        return False
    words = w.split()
    if not 1 <= len(words) <= 4 or not words[0][:1].isupper():
        return False
    return all(x[:1].isupper() or x.lower() in PARTICLES for x in words)


def _label(line: str) -> tuple[str, str] | None:
    m = _LABEL_RE.match(line)
    if m and name_ok(m.group(1)):
        return m.group(1).strip(), m.group(2).strip()
    return None


def merge_turns(turns) -> list[tuple[str, str]]:
    """Consecutive turns of one speaker as one; turns with no words dropped."""
    out: list[list[str]] = []
    for who, said in turns:
        said = " ".join(str(said or "").split())
        if not said:
            continue
        if out and out[-1][0] == who:
            out[-1][1] += " " + said
        else:
            out.append([who, said])
    return [(w, s) for w, s in out]


def cue_turns(text: str) -> tuple[list[tuple[str, str]], list[float]]:
    """A .vtt or .srt: (turns, the cues' end times). A cue's speaker is its
    `<v Name>` voice tag or a `Name:` label; a cue with neither continues
    the speaker before it. Every other tag is dropped, and so are the times."""
    turns: list[tuple[str, str]] = []
    ends: list[float] = []
    current = ""
    for block in re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n")):
        lines = block.split("\n")
        at = next((i for i, line in enumerate(lines) if _CUE_RE.match(line)), None)
        if at is None:
            continue  # WEBVTT, NOTE, STYLE, REGION, a stray number
        ends.append(_secs(_CUE_RE.match(lines[at]).group(2)))
        for line in lines[at + 1:]:
            line = line.strip()
            if not line:
                continue
            v = _VOICE_RE.match(line)
            if v:
                current = v.group(1).strip()
                said = _TAG_RE.sub("", line[v.end():])
            else:
                said = _TAG_RE.sub("", line)
                lab = _label(said)
                if lab:
                    current, said = lab
            turns.append((current, said))
    return merge_turns(turns), ends


def text_turns(text: str) -> tuple[list[tuple[str, str]], list[float]]:
    """Speaker turns in plain text: `Name: words` lines (a time may lead
    them), or a header line that is a name and a time (`[Name] 10:02:33`,
    `Name  0:03`) with the words on the lines below. (turns, every time
    read, in seconds). Lines before the first speaker are no turn."""
    turns: list[list[str]] = []
    stamps: list[float] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _TS_ONLY_RE.match(line)
        if m:
            stamps.append(_secs(m.group(1)))
            continue
        m = _HEADER_BRACKET_RE.match(line) or _HEADER_NAME_TS_RE.match(line)
        if m and name_ok(m.group(1)):
            stamps.append(_secs(m.group(2)))
            turns.append([m.group(1).strip(), ""])
            continue
        body = line
        m = _LEAD_TS_RE.match(line)
        if m:
            stamps.append(_secs(m.group(1)))
            body = line[m.end():]
        lab = _label(body)
        if lab:
            turns.append([lab[0], lab[1]])
        elif turns:
            turns[-1][1] = (turns[-1][1] + " " + body).strip()
    return merge_turns(turns), stamps


def is_transcript(turns, stamps) -> bool:
    """Speaker turns and timestamps: MIN_SPEAKERS speakers who each speak
    at least twice, and MIN_STAMPS times. The turns are merged ones
    (merge_turns), so a run of one speaker's lines counts once."""
    if len(stamps) < MIN_STAMPS:
        return False
    counts = Counter(w for w, s in turns if w and s.strip())
    return sum(1 for n in counts.values() if n >= 2) >= MIN_SPEAKERS


def clean_text(turns) -> str:
    return "\n".join(f"{w}: {s}" if w else s for w, s in turns)


def speakers_of(turns) -> list[str]:
    """Each speaker once, in the order they first speak."""
    return list(dict.fromkeys(w for w, _s in turns if w))


def _duration(stamps: list[float]) -> int:
    """The span of a transcript's times, when they run forward and stay
    under twelve hours; 0 otherwise."""
    if len(stamps) < 2 or any(b < a for a, b in zip(stamps, stamps[1:])):
        return 0
    span = stamps[-1] - stamps[0]
    return int(span) if 0 < span < 12 * 3600 else 0


def _body(text: str, disk_name: str) -> str:
    """doc_text's text without its own header lines (`# <file> (...)`, the
    tracked-changes and compiled-letter notes)."""
    lines = text.splitlines()
    while lines and (not lines[0].strip() or lines[0].startswith(f"# {disk_name}")
                     or lines[0].startswith(("Tracked changes:", "Built by compile_letter.py"))):
        lines.pop(0)
    return "\n".join(lines)


_HEADER_FIELD_RE = re.compile(r"^\s*([A-Za-z][A-Za-z -]{0,20}?)\s*:\s*(.*)$")


def _title(body: str) -> str:
    """A document's subject line when it has one, else its first line
    with words that is not a memo's header field (To:, From:, Date:)."""
    first = ""
    for line in body.splitlines()[:80]:
        m = _HEADER_FIELD_RE.match(line)
        if m and m.group(1).strip().lower() in ("subject", "re", "title"):
            if sum(c.isalpha() for c in m.group(2)) >= 3:
                return " ".join(m.group(2).split())[:80]
            continue
        if m and m.group(1).strip().lower() in LABELS:
            continue
        t = line.strip().strip("#*-|> \t").strip()
        if not first and sum(c.isalpha() for c in t) >= 3:
            first = " ".join(t.split())[:80]
    return first


def _blank(name: str) -> dict:
    return {"name": name, "kind": "unknown", "readable": False, "error": "", "title": "",
            "speakers": [], "duration_s": 0, "words": 0, "gist": "", "head": "", "text_path": ""}


def _list_names(names: list[str], most: int = 4) -> str:
    shown = names[:most]
    if len(names) > most:
        shown = shown + [f"{len(names) - most} more"]
    if len(shown) <= 2:
        return " and ".join(shown)
    return ", ".join(shown[:-1]) + " and " + shown[-1]


def gist_of(info: dict, sheets: str = "") -> str:
    """One line: what the file is."""
    kind = info["kind"]
    if kind == "transcript":
        bits = ["A meeting transcript"]
        if info["duration_s"] >= 60:
            bits.append(f"about {round(info['duration_s'] / 60)} minutes")
        named = [s for s in info["speakers"] if not generic_speaker(s)]
        if info["speakers"]:
            n = len(info["speakers"])
            bits.append(f"{n} speaker{'s' if n != 1 else ''}"
                        + (f": {_list_names(named)}" if named else ""))
        return ", ".join(bits) + "."
    if kind == "spreadsheet":
        return (f"{info['title']} (a spreadsheet{', ' + sheets if sheets else ''})." if info["title"]
                else f"A spreadsheet{', ' + sheets if sheets else ''}.")
    if kind == "document":
        size = f"{info['words']} words"
        return f"{info['title']} (a document, {size})." if info["title"] else f"A document, {size}."
    if kind == "image":
        return "An image."
    return ""


def inspect(path, name: str = "", *, clean: bool = False, ea_dir: Path | None = None) -> dict:
    """What the file is: {"name", "kind", "readable", "error", "title",
    "speakers", "duration_s", "words", "gist", "head", "text_path"}. A file
    nothing here can read is `readable` False with the reason in `error`, in
    plain words; an image is readable with no text. The path must be under
    the EA's document folders (doc_text.allowed_path)."""
    info = _blank(name or Path(str(path)).name)
    try:
        p = doc_text.allowed_path(str(path), ea_dir)
    except doc_text.DocError as e:
        info["error"] = str(e)
        return info
    suffix = p.suffix.lower()
    if suffix in IMAGE_SUFFIXES:
        info.update(kind="image", readable=True)
        info["gist"] = gist_of(info)
        return info
    sheets = ""
    try:
        if suffix in CUE_SUFFIXES:
            raw = p.read_bytes()[:MAX_READ_BYTES].decode("utf-8", "replace")
            turns, ends = cue_turns(raw)
            if not turns:
                raise Unreadable("it has no captions in it")
            info.update(kind="transcript", duration_s=int(max(ends)) if ends else 0)
            body = clean_text(turns)
        else:
            if suffix in DOC_SUFFIXES:
                text = doc_text.document_text(p)
            else:
                data = p.read_bytes()[:MAX_READ_BYTES]
                if b"\x00" in data[:SNIFF_BYTES]:
                    raise Unreadable(f"I cannot read a {suffix or 'file with no ending'} file")
                try:
                    text = data.decode("utf-8")
                except UnicodeDecodeError:
                    raise Unreadable(f"I cannot read a {suffix or 'file with no ending'} file") from None
            m = re.match(r"# .*\((?:xlsx|xlsm), (\d+ sheets?)", text)
            sheets = m.group(1) if m else ""
            body = _body(text, p.name)
            if not body.strip():
                raise Unreadable("it has no text in it")
            turns, stamps = ([], []) if suffix in SHEET_SUFFIXES else text_turns(body)
            if turns and is_transcript(turns, stamps):
                info.update(kind="transcript", duration_s=_duration(stamps))
                body = clean_text(turns)
            else:
                turns = []
                info["kind"] = "spreadsheet" if suffix in SHEET_SUFFIXES else "document"
                info["title"] = _title(body)
                info["words"] = len(body.split())
    except Unreadable as e:
        info["error"] = str(e)
        return info
    except doc_text.DocError as e:
        info["error"] = f"I could not read its text ({e})"
        return info
    except (ET.ParseError, zipfile.BadZipFile, OSError, ValueError, KeyError, RuntimeError) as e:
        info["error"] = f"I could not read its text ({type(e).__name__})"
        return info
    info["readable"] = True
    if info["kind"] == "transcript":
        info["speakers"] = speakers_of(turns)
    info["head"] = body[:HEAD_CHARS]
    info["gist"] = gist_of(info, sheets)
    if clean and info["kind"] == "transcript":
        out = p.with_name(p.name + TURNS_SUFFIX)
        try:
            out.write_text(body + "\n", encoding="utf-8")
            info["text_path"] = str(out)
        except OSError:
            pass
    return info


# ── matching ──────────────────────────────────────────────────────────

_STAMP_PREFIX_RE = re.compile(r"^\d{8}-\d{6}_")


def salient(info: dict, typed: str = "", exclude=()) -> str:
    """What the project match reads: the file name's words (the saved
    copy's time stamp left out), the words typed with the drop, the
    speakers, the title and the head of the text. Each name in `exclude`
    (the owner's own, who speaks in every meeting and is in many projects)
    is taken out first."""
    stem = _STAMP_PREFIX_RE.sub("", Path(str(info.get("name") or "")).stem)
    parts = [re.sub(r"[_.]+", " ", stem), typed or "",
             " ".join(s for s in info.get("speakers") or [] if not generic_speaker(s)),
             info.get("title") or "", info.get("head") or ""]
    text = "\n".join(p for p in parts if p)
    for name in exclude or ():
        name = " ".join(str(name or "").split())
        if len(name) >= 4:
            text = re.sub(re.escape(name), " ", text, flags=re.I)
    return text


def decide(hits: list) -> dict:
    """The filing rule. `hits` are match_projects' [{id, score, by}], best
    first. {"confidence": "high", "project", "score", "by", "candidates"}
    when the best scores FILE_AT or more and leads the next by LEAD or more
    (the candidates are the runners-up, for a correction); else
    {"confidence": "ask", "project": "", "candidates"}: every project at
    OFFER_AT or more, at most MAX_CHOICES. Nothing is filed on a guess."""
    hits = sorted((h for h in hits or [] if (h.get("score") or 0) > 0),
                  key=lambda h: -h["score"])
    offered = [h for h in hits if h["score"] >= OFFER_AT]
    top = hits[0] if hits else None
    second = hits[1]["score"] if len(hits) > 1 else 0
    if top and top["score"] >= FILE_AT and top["score"] - second >= LEAD:
        return {"confidence": "high", "project": top["id"], "score": top["score"],
                "by": list(top.get("by") or []), "candidates": offered[1:MAX_CHOICES]}
    return {"confidence": "ask", "project": "", "score": top["score"] if top else 0, "by": [],
            "candidates": offered[:MAX_CHOICES]}


def why(by) -> str:
    """`by` (match_projects' kinds of evidence) in words: "its people and
    its name"."""
    words = [_WHY[k] for k in ("id", "alias", "name", "member") if k in (by or [])]
    return " and ".join(words)


def match(info: dict, typed: str = "", exclude=(), conn=None) -> dict:
    try:
        import project_store as _ps
    except ModuleNotFoundError:  # imported as preprocessor.file_intake
        from preprocessor import project_store as _ps
    text = salient(info, typed, exclude)
    hits = _ps.match_projects(text, conn) if text.strip() else []
    return decide(hits)


# ── when the meeting was ──────────────────────────────────────────────

_ZOOM_GMT_RE = re.compile(r"GMT(\d{4})(\d{2})(\d{2})-(\d{2})(\d{2})(\d{2})")
_DATE_RE = re.compile(r"(?<!\d)(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})(?:[ T_.-]?(\d{2})[.:_-]?(\d{2}))?(?!\d)")


def meeting_hint(name: str, dropped_at: datetime, duration_s: int = 0) -> str:
    """What the file says about when its meeting was, for the calendar
    lookup: a Zoom cloud name's start time (GMT20261205-170102, in UTC),
    else a date (and time) in the name, else the drop time (the meeting
    ended before it). Times in the process's own zone."""
    stem = _STAMP_PREFIX_RE.sub("", Path(name or "").name)
    local = dropped_at.astimezone()
    zone = local.strftime("%Z") or "local time"
    said = ""
    m = _ZOOM_GMT_RE.search(stem)
    if m:
        try:
            began = datetime(*map(int, m.groups()), tzinfo=timezone.utc).astimezone()
            said = f"The file name says it began at {began:%Y-%m-%d %H:%M} {zone}."
        except ValueError:
            said = ""
    if not said:
        m = _DATE_RE.search(stem)
        if m:
            y, mo, d, hh, mm = m.groups()
            try:
                datetime(int(y), int(mo), int(d))
                when = f"{y}-{mo}-{d}" + (f" {hh}:{mm}" if hh and mm and int(hh) < 24 and int(mm) < 60 else "")
                said = f"The file name carries the date {when}."
            except ValueError:
                said = ""
    if not said:
        said = f"It was dropped at {local:%Y-%m-%d %H:%M} {zone}; the meeting ended before that."
    if duration_s >= 60:
        said += f" It runs about {round(duration_s / 60)} minutes."
    return said


# ── run as the resident ───────────────────────────────────────────────

def resident_cmd(path, name: str, *, user: str, home, ea_dir, path_env: str) -> list[str]:
    """`inspect` as the resident: sudo to its user with only HOME, EA_DIR
    and PATH set, its own tree's copy of this file, isolated mode (-I: no
    PYTHON* variables, no user site, the script's directory not first on
    sys.path), from /."""
    script = Path(home) / "ea-system" / "preprocessor" / "file_intake.py"
    return ["sudo", "-n", "-u", user, "env", f"HOME={home}", f"EA_DIR={ea_dir}", f"PATH={path_env}",
            "python3", "-I", str(script), "inspect", f"--path={path}", f"--name={name}", "--clean"]


def _str(v, most: int) -> str:
    return " ".join(str(v).split())[:most] if isinstance(v, str) else ""


def checked(data, name: str, uploads: Path | None = None) -> dict:
    """A child's answer as data: only the known keys, each of its type and
    size; a text path only under `uploads`."""
    info = _blank(name)
    if not isinstance(data, dict):
        info["error"] = "the reader gave no answer"
        return info
    kind = data.get("kind")
    info["kind"] = kind if kind in KINDS else "unknown"
    info["readable"] = data.get("readable") is True
    info["error"] = _str(data.get("error"), 300)
    info["title"] = _str(data.get("title"), 80)
    info["gist"] = _str(data.get("gist"), 300)
    info["head"] = str(data.get("head"))[:HEAD_CHARS] if isinstance(data.get("head"), str) else ""
    sp = data.get("speakers")
    info["speakers"] = [_str(s, 60) for s in sp[:40] if isinstance(s, str) and s.strip()] \
        if isinstance(sp, list) else []
    for key in ("duration_s", "words"):
        v = data.get(key)
        info[key] = v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10**8 else 0
    tp = data.get("text_path")
    if isinstance(tp, str) and tp and uploads is not None and ".." not in tp \
            and tp.startswith(str(uploads).rstrip("/") + "/") and tp.endswith(TURNS_SUFFIX):
        info["text_path"] = tp
    return info


def inspect_file(path, name: str = "", *, resident: dict | None = None, uploads: Path | None = None,
                 runner=subprocess.run, timeout: float = INSPECT_TIMEOUT_S,
                 ea_dir: Path | None = None) -> dict:
    """inspect(path, name, clean=True) for the bot. `resident` is
    {"user", "home", "ea_dir", "path_env"} when the caller is an owner
    process: the reading runs in a child as that user (resident_cmd) and
    its JSON is taken as data (checked). Without it, in this process."""
    name = name or Path(str(path)).name
    if resident is None:
        return inspect(path, name, clean=True, ea_dir=ea_dir)
    cmd = resident_cmd(path, name, user=resident["user"], home=resident["home"],
                       ea_dir=resident["ea_dir"], path_env=resident["path_env"])
    info = _blank(name)
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=timeout, cwd="/")
    except subprocess.TimeoutExpired:
        info["error"] = "reading it took too long"
        return info
    except OSError as e:
        info["error"] = f"the reader did not start ({type(e).__name__})"
        return info
    if r.returncode != 0:
        tail = (r.stderr or "").strip().splitlines()
        info["error"] = f"the reader stopped ({_str(tail[-1], 200) if tail else 'exit ' + str(r.returncode)})"
        return info
    try:
        data = json.loads((r.stdout or "")[:MAX_CHILD_OUT])
    except ValueError:
        data = None
    return checked(data, name, uploads)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="What a dropped file is.", allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("inspect", allow_abbrev=False)
    p.add_argument("--path", required=True)
    p.add_argument("--name", default="")
    p.add_argument("--clean", action="store_true", help="write a transcript's turns beside it")
    a = ap.parse_args(argv)
    print(json.dumps(inspect(a.path, a.name, clean=a.clean)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
