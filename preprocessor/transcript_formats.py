#!/usr/bin/env python3
"""Meeting transcripts in the forms recorder apps write, read into one shape.

A transcript here is a list of turns, each `Turn(speaker, start, end,
text)`: who spoke (empty when the form names nobody), when the turn starts
and ends in seconds from the start of the recording (None when the form
gives no time), and what was said. Code alone reads a file; no model is
asked.

The parser table
----------------

PARSERS holds one `Parser` per form, tried in order for the file's
extension; the first that returns turns wins. Each parser is a plain
function `text -> list[Turn]` that returns [] for a text it does not read.

  webvtt          .vtt   WEBVTT cues; the speaker from a `<v Name>` tag or a
                         `Name: ` prefix (Zoom's cloud transcript)
  srt             .srt   numbered SubRip cues; the speaker from a `Name: `
                         or `[Name]` prefix
  bracket_header  .txt .md   `[Name] 14:02:11` on its own line, the words
                         below it (Zoom's saved captions)
  name_time       .txt .md   `Name  00:03` or `Name (0:03)` on its own line,
                         the words below it (the form Otter and Zoom's web
                         transcript download write; a Markdown heading or
                         bold name is read the same way)
  inline          .txt .md   one turn per line: `Speaker 1: words`,
                         `[00:01:02] Name: words`, `00:01 Name: words`,
                         `Name (00:01): words`, `**Name:** words`; a line
                         that starts no turn continues the one before
  json_segments   .json  a list of segments, at the top or under
                         `segments`, `utterances`, `transcript`, `turns`,
                         `entries`, `results`, `items` or `monologues`, each
                         with the words (`text`, `content`, ...), the speaker
                         (`speaker`, `speaker_label`, `name`, ...) and the
                         times (`start`/`end` in seconds, `start_ms`, or
                         `00:01:02.5` text)

To add a recorder's form: write a function that reads its text into turns
(the helpers `seconds`, `name_like` and `merge` do the common work), and
call `register(Parser("<name>", (".ext",), fn))` here, before the generic
parsers when its form would also read as one of theirs. Add a made-up
sample to tests/fixtures/transcripts/ and a test in
tests/test_transcript_formats.py. docs/transcripts.md, "Adding a form",
says the same for a reader of the docs.

What counts as a transcript (detect)
------------------------------------

The name: an extension the table knows (EXTENSIONS); not a hidden file;
not a download in progress (`.part`, `.crdownload`, `.download`, `.tmp`,
`~$...`); not a chat log by name (`chat` as a word in it, as Zoom names
its chat file); a size from MIN_BYTES to MAX_BYTES.

The content: a parser reads it into at least MIN_TURNS turns with at least
MIN_SPEAKERS named speakers who take turns, or, for a timed caption form
(webvtt, srt) that names nobody, at least MIN_CUES cues over at least
MIN_UNNAMED_SPAN_S seconds. A chat log (`10:02:11 From Ana to Everyone:`)
is not a transcript, nor is a dictation with one speaker.

CLI (made-up samples, for a check by hand):

    python3 transcript_formats.py read <file>      the turns, as JSON
    python3 transcript_formats.py detect <file>    transcript or not, and why
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

EXTENSIONS = (".vtt", ".srt", ".txt", ".md", ".markdown", ".json")
MIN_BYTES = 120
MAX_BYTES = 5 * 1024 * 1024
MIN_TURNS = 4
MIN_SPEAKERS = 2
MIN_CUES = 6
MIN_UNNAMED_SPAN_S = 120
# A first time stamp later than this reads as a clock time (14:02:11), not
# an offset from the start of the recording, which starts near zero.
CLOCK_AFTER_S = 600
# Lines before the first turn of a line-based form: a title, a date, a
# list of who came. More than this and the file is notes, not a transcript.
MAX_HEADER_LINES = 15

PARTIAL_SUFFIXES = (".part", ".partial", ".crdownload", ".download", ".tmp", ".temp", ".swp")
_CHAT_NAME_RE = re.compile(r"(?:^|[^a-z])chat(?:[^a-z]|$)")

# Labels that start a line of meeting notes ("Agenda: ...") and never a
# speaker's turn.
STOP_LABELS = frozenset({
    "agenda", "attendees", "participants", "present", "absent", "date", "time", "when",
    "where", "location", "subject", "topic", "title", "summary", "notes", "note", "minutes",
    "action items", "action item", "actions", "next steps", "decisions", "decision",
    "todo", "to do", "follow up", "follow-up", "re", "to", "from", "cc", "bcc", "link",
    "links", "meeting", "meeting id", "passcode", "recording", "transcript", "duration",
    "outline", "overview", "keywords", "highlights", "questions", "warning", "error",
    "speaker", "speakers", "host", "organizer", "url", "http", "https",
})
_PARTICLES = frozenset({"de", "da", "del", "della", "der", "den", "di", "du", "la", "le",
                        "van", "von", "bin", "binti", "al", "el", "y", "e", "dos", "das",
                        "ter", "ten", "st", "st."})
_GENERIC_SPEAKER_RE = re.compile(
    r"^(?:speaker|spk|participant|person|guest|voice|user)[ _-]?(?:\d{1,3}|[a-z])$", re.I)

_TIME = r"\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?"
_TIME_RE = re.compile(rf"^{_TIME}$")
_CUE_RE = re.compile(rf"^\s*(?P<a>(?:\d+:)?\d{{1,2}}:\d{{2}}[.,]\d{{1,3}})\s*-->\s*"
                     rf"(?P<b>(?:\d+:)?\d{{1,2}}:\d{{2}}[.,]\d{{1,3}})")
_TAG_RE = re.compile(r"<[^>]{0,80}>")
_VOICE_RE = re.compile(r"^<v(?:\.[\w.-]+)?\s+([^>]{1,60})>")
_CHAT_LINE_RE = re.compile(rf"^\s*\[?{_TIME}\]?\s+From\s+.{{1,80}}?(?:\s+to\s+.{{1,80}}?)?\s*:", re.I)


@dataclass(frozen=True)
class Turn:
    speaker: str
    start: float | None
    end: float | None
    text: str

    def as_dict(self) -> dict:
        return {"speaker": self.speaker, "start": self.start, "end": self.end, "text": self.text}


@dataclass
class Transcript:
    form: str
    turns: list[Turn]
    timed: bool = False
    # Seconds after local midnight of the first turn, when the form's time
    # stamps are clock times (Zoom's saved captions), else None.
    clock_start: float | None = None
    clock_end: float | None = None

    @property
    def speakers(self) -> list[str]:
        out: list[str] = []
        for t in self.turns:
            if t.speaker and t.speaker not in out:
                out.append(t.speaker)
        return out

    @property
    def duration_s(self) -> float | None:
        starts = [t.start for t in self.turns if t.start is not None]
        ends = [t.end if t.end is not None else t.start for t in self.turns
                if t.end is not None or t.start is not None]
        if not starts or not ends:
            return None
        span = max(ends) - min(starts)
        return span if span > 0 else None

    def as_json(self) -> list[dict]:
        return [t.as_dict() for t in self.turns]


@dataclass(frozen=True)
class Parser:
    name: str
    extensions: tuple[str, ...]
    parse: Callable[[str], list[Turn]]
    # A caption form whose cues carry times: with no speaker named it still
    # counts by its cues and its span.
    timed: bool = False
    # Time stamps that may be clock times rather than offsets.
    may_be_clock: bool = False


# ── helpers a parser builds on ────────────────────────────────────────

def seconds(value) -> float | None:
    """Seconds from a time stamp: `01:02:03.456`, `1:02:03,4`, `02:03`
    (minutes and seconds), a number; None for anything else."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value >= 0 else None
    s = str(value).strip()
    if not s:
        return None
    try:
        return float(s) if re.fullmatch(r"\d+(?:\.\d+)?", s) else _clock_seconds(s)
    except ValueError:
        return None


def _clock_seconds(s: str) -> float | None:
    m = re.fullmatch(r"(?:(\d+):)?(\d{1,2}):(\d{2})(?:[.,](\d{1,3}))?", s)
    if not m:
        return None
    h, mi, se, frac = m.groups()
    if int(se) >= 60 or (h is not None and int(mi) >= 60):
        return None
    total = int(h or 0) * 3600 + int(mi) * 60 + int(se)
    return round(total + (int(frac) / (10 ** len(frac)) if frac else 0.0), 3)


def name_like(s: str) -> bool:
    """Whether a label reads as a speaker's name: `Speaker 2`,
    `SPEAKER_01`, or one to five words that each start with a capital
    letter (a particle such as `van` or `de` may be lower case), forty
    characters at most, and no label of meeting notes (`Agenda`)."""
    s = (s or "").strip()
    if not s or len(s) > 40 or s.lower() in STOP_LABELS:
        return False
    if any(c in s for c in ":?!;<>[]{}|=@/\\") or "http" in s.lower():
        return False
    if _GENERIC_SPEAKER_RE.match(s):
        return True
    words = s.split()
    if not 1 <= len(words) <= 5:
        return False
    capped = 0
    for w in words:
        first = w[0]
        if w.lower() in _PARTICLES:
            continue
        if first.isdigit() and len(w) <= 3:
            continue
        if not first.isalpha() or first.islower():
            return False
        capped += 1
    return capped >= 1


def merge(turns: list[Turn]) -> list[Turn]:
    """Consecutive turns of one named speaker as one turn (a caption form
    cuts a long turn into several cues)."""
    out: list[Turn] = []
    for t in turns:
        if out and t.speaker and out[-1].speaker == t.speaker:
            prev = out[-1]
            end = t.end if t.end is not None else (t.start if t.start is not None else prev.end)
            out[-1] = Turn(prev.speaker, prev.start, end, f"{prev.text} {t.text}".strip())
        else:
            out.append(t)
    return out


def _clean_text(s: str) -> str:
    return " ".join(_TAG_RE.sub("", s).replace("&nbsp;", " ").replace("&amp;", "&").split())


def _speaker_prefix(text: str) -> tuple[str, str]:
    """(`Name`, rest) when the text opens with `Name: ` or `[Name] `, else
    ('', text)."""
    m = re.match(r"^\s*(?:-\s*)?\[([^\]]{1,40})\]\s*:?\s*(.*)$", text)
    if m and name_like(m.group(1)):
        return m.group(1).strip(), m.group(2).strip()
    m = re.match(r"^\s*(?:-\s*)?([^:]{1,40}?)\s*:\s+(.*)$", text)
    if m and name_like(m.group(1)):
        return m.group(1).strip(), m.group(2).strip()
    return "", text.strip()


# ── the parsers ───────────────────────────────────────────────────────

def _blocks(text: str) -> list[list[str]]:
    out, cur = [], []
    for ln in text.splitlines():
        if ln.strip():
            cur.append(ln.rstrip())
        elif cur:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def _cues(text: str) -> list[Turn]:
    turns: list[Turn] = []
    for block in _blocks(text):
        idx = next((i for i, ln in enumerate(block) if "-->" in ln), None)
        if idx is None:
            continue
        m = _CUE_RE.match(block[idx])
        if not m:
            continue
        start, end = seconds(m.group("a")), seconds(m.group("b"))
        raw = " ".join(block[idx + 1:]).strip()
        speaker = ""
        vm = _VOICE_RE.match(raw)
        if vm:
            speaker = vm.group(1).strip()
            raw = raw[vm.end():]
        words = _clean_text(raw)
        if not speaker:
            speaker, words = _speaker_prefix(words)
        if words:
            turns.append(Turn(speaker, start, end, words))
    return turns


def parse_webvtt(text: str) -> list[Turn]:
    if not text.lstrip("\ufeff").lstrip().startswith("WEBVTT"):
        return []
    return merge(_cues(text))


def parse_srt(text: str) -> list[Turn]:
    head = text.lstrip("\ufeff").lstrip().splitlines()[:3]
    if not head or not head[0].strip().isdigit() or not any("-->" in ln for ln in head):
        return []
    return merge(_cues(text))


def _header_form(text: str, header: Callable[[str], tuple[str, str] | None]) -> list[Turn]:
    """A form whose turns open with a header line (a name and a time) and
    hold the words on the lines below it. `header(line)` gives (name,
    time) for a header line, else None."""
    turns: list[Turn] = []
    cur: dict | None = None
    before = 0
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        got = header(s)
        if got and name_like(_strip_md(got[0])):
            if cur and cur["words"]:
                turns.append(Turn(cur["name"], cur["start"], None, " ".join(cur["words"])))
            cur = {"name": _strip_md(got[0]), "start": seconds(got[1]), "words": []}
            continue
        if cur is None:
            before += 1
            if before > MAX_HEADER_LINES:
                return []
            continue
        cur["words"].append(_clean_text(_strip_md(s)))
    if cur and cur["words"]:
        turns.append(Turn(cur["name"], cur["start"], None, " ".join(cur["words"])))
    return _with_ends(merge(turns))


def _strip_md(s: str) -> str:
    s = re.sub(r"^#{1,6}\s*", "", s.strip())
    return s.replace("**", "").replace("__", "").strip()


def _with_ends(turns: list[Turn]) -> list[Turn]:
    """Each turn ends where the next one starts, when the form gives only
    start times."""
    out = []
    for i, t in enumerate(turns):
        end = t.end
        if end is None and t.start is not None and i + 1 < len(turns):
            nxt = turns[i + 1].start
            end = nxt if nxt is not None and nxt >= t.start else None
        out.append(Turn(t.speaker, t.start, end, t.text))
    return out


_BRACKET_HEADER_RE = re.compile(rf"^\[(?P<name>[^\]]{{1,60}})\]\s+(?P<time>{_TIME})$")
_NAME_TIME_RE = re.compile(
    rf"^(?P<name>(?:#{{1,6}}\s*)?(?:\*\*|__)?[^\d\s:\[\]()][^:\[\]()]{{0,58}}?(?:\*\*|__)?)"
    rf"\s*(?:\((?P<ptime>{_TIME})\)|\[(?P<btime>{_TIME})\]|(?P<time>{_TIME}))$")


def _bracket_header(line: str) -> tuple[str, str] | None:
    m = _BRACKET_HEADER_RE.match(line)
    return (m.group("name"), m.group("time")) if m else None


def _name_time_header(line: str) -> tuple[str, str] | None:
    m = _NAME_TIME_RE.match(line)
    if not m:
        return None
    return m.group("name"), m.group("ptime") or m.group("btime") or m.group("time")


def parse_bracket_header(text: str) -> list[Turn]:
    return _header_form(text, _bracket_header)


def parse_name_time(text: str) -> list[Turn]:
    return _header_form(text, _name_time_header)


_INLINE_RES = (
    # [00:01:02] Name: words   /   00:01:02 Name: words   /  00:01 - Name: words
    re.compile(rf"^\[?(?P<time>{_TIME})\]?\s*[-\u2013]?\s*(?P<name>[^:]{{1,44}}?)\s*:\s+(?P<text>.+)$"),
    # Name (00:01:02): words   /   Name [00:01]: words
    re.compile(rf"^(?:[-*]\s+)?(?P<name>[^:()\[\]]{{1,44}}?)\s*[(\[](?P<time>{_TIME})[)\]]\s*:\s+(?P<text>.+)$"),
    # **Name:** words   /   **Name**: words   /   - **Name**: words
    re.compile(r"^(?:[-*]\s+)?\*\*(?P<name>[^*:]{1,44}?):?\*\*\s*:?\s+(?P<text>.+)$"),
    # Name: words
    re.compile(r"^(?:[-*]\s+)?(?P<name>[^:]{1,44}?)\s*:\s+(?P<text>.+)$"),
)


def parse_inline(text: str) -> list[Turn]:
    turns: list[Turn] = []
    before = chats = 0
    for ln in text.splitlines():
        s = ln.strip()
        if not s:
            continue
        if _CHAT_LINE_RE.match(s):
            chats += 1
        hit = None
        for rx in _INLINE_RES:
            m = rx.match(s)
            if m and name_like(_strip_md(m.group("name"))):
                hit = m
                break
        if hit is not None:
            groups = hit.groupdict()
            start = seconds(groups.get("time")) if groups.get("time") else None
            turns.append(Turn(_strip_md(hit.group("name")), start, None,
                              _clean_text(hit.group("text"))))
            continue
        if not turns:
            before += 1
            if before > MAX_HEADER_LINES:
                return []
            continue
        prev = turns[-1]
        turns[-1] = Turn(prev.speaker, prev.start, prev.end,
                         f"{prev.text} {_clean_text(_strip_md(s))}".strip())
    if chats and chats * 5 >= max(len(turns), 1):
        return []
    return _with_ends(merge(turns))


_LIST_KEYS = ("segments", "utterances", "transcript", "turns", "entries", "results", "items",
              "monologues", "captions", "lines")
_TEXT_KEYS = ("text", "content", "transcript", "utterance", "sentence", "words", "line")
_SPEAKER_KEYS = ("speaker", "speaker_name", "speakerName", "speaker_label", "speakerLabel",
                 "name", "participant", "author", "user", "speaker_id", "speakerId")
_START_KEYS = ("start", "start_time", "startTime", "begin", "offset", "from", "time")
_END_KEYS = ("end", "end_time", "endTime", "stop", "to")


def _segment_list(doc, depth: int = 0):
    if isinstance(doc, list) and doc and all(isinstance(x, dict) for x in doc[:20]):
        return doc
    if isinstance(doc, dict) and depth < 3:
        for k in _LIST_KEYS:
            if k in doc:
                got = _segment_list(doc[k], depth + 1)
                if got:
                    return got
    return None


def _seg_text(seg: dict) -> str:
    for k in _TEXT_KEYS:
        v = seg.get(k)
        if isinstance(v, str) and v.strip():
            return _clean_text(v)
        if isinstance(v, list) and v and all(isinstance(w, dict) for w in v):
            words = [str(w.get("text") or w.get("word") or "") for w in v]
            joined = " ".join(w.strip() for w in words if w.strip())
            if joined:
                return _clean_text(joined)
    return ""


def _seg_speaker(seg: dict) -> str:
    for k in _SPEAKER_KEYS:
        v = seg.get(k)
        if isinstance(v, dict):
            v = v.get("name") or v.get("label") or v.get("id")
        if isinstance(v, bool) or v is None or v == "":
            continue
        if isinstance(v, int):
            return f"Speaker {v}"
        s = " ".join(str(v).split())[:40]
        if s:
            return s
    return ""


def _seg_time(seg: dict, keys: tuple[str, ...]) -> float | None:
    for k in keys:
        for name, scale in ((f"{k}_ms", 1000.0), (f"{k}Ms", 1000.0), (k, 1.0)):
            if name in seg:
                v = seg.get(name)
                if isinstance(v, dict):
                    continue
                s = seconds(v)
                if s is not None:
                    return s / scale
    return None


def parse_json_segments(text: str) -> list[Turn]:
    try:
        doc = json.loads(text)
    except ValueError:
        return []
    segs = _segment_list(doc)
    if not segs:
        return []
    turns = []
    for seg in segs:
        words = _seg_text(seg)
        if not words:
            continue
        turns.append(Turn(_seg_speaker(seg), _seg_time(seg, _START_KEYS),
                          _seg_time(seg, _END_KEYS), words))
    return merge(turns)


PARSERS: list[Parser] = [
    Parser("webvtt", (".vtt",), parse_webvtt, timed=True),
    Parser("srt", (".srt",), parse_srt, timed=True),
    Parser("bracket_header", (".txt", ".md", ".markdown"), parse_bracket_header, may_be_clock=True),
    Parser("name_time", (".txt", ".md", ".markdown"), parse_name_time, may_be_clock=True),
    Parser("inline", (".txt", ".md", ".markdown"), parse_inline, may_be_clock=True),
    Parser("json_segments", (".json",), parse_json_segments),
]


def register(parser: Parser, *, first: bool = True) -> None:
    """Add a parser to the table: first (tried before the generic ones) by
    default. A parser of the same name is replaced."""
    PARSERS[:] = [p for p in PARSERS if p.name != parser.name]
    if first:
        PARSERS.insert(0, parser)
    else:
        PARSERS.append(parser)


# ── reading a file ────────────────────────────────────────────────────

def extension(name: str) -> str:
    return Path(str(name)).suffix.lower()


def name_refusal(name: str, size: int | None = None) -> str:
    """Why a file name (and size) is not a transcript's, or '' when it may
    be one."""
    base = Path(str(name)).name
    low = base.lower()
    if not base or base.startswith(".") or low.startswith("~$"):
        return "hidden or temporary file"
    if low.endswith(PARTIAL_SUFFIXES):
        return "a download or a write in progress"
    if extension(base) not in EXTENSIONS:
        return "not a transcript's extension"
    if _CHAT_NAME_RE.search(low):
        return "a chat log by its name"
    if size is not None and size < MIN_BYTES:
        return "too small"
    if size is not None and size > MAX_BYTES:
        return "too large"
    return ""


def decode(data: bytes) -> str | None:
    """The text of a file's bytes: UTF-8 (a BOM dropped), UTF-16 with its
    BOM, else None for bytes that are not text."""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    return text


def parse(name: str, text: str) -> Transcript | None:
    """The transcript the first parser for the file's extension reads, or
    None when no parser reads it."""
    ext = extension(name)
    for p in PARSERS:
        if ext not in p.extensions:
            continue
        try:
            turns = p.parse(text)
        except (ValueError, TypeError, KeyError, IndexError, RecursionError):
            turns = []
        if turns:
            tr = Transcript(p.name, turns, timed=p.timed)
            if p.may_be_clock:
                _set_clock(tr)
            return tr
    return None


def _set_clock(tr: Transcript) -> None:
    """A form whose first time stamp is past CLOCK_AFTER_S wrote clock
    times: keep them as the clock span and make the turns' times offsets
    from the first one."""
    starts = [t.start for t in tr.turns if t.start is not None]
    if not starts or starts[0] <= CLOCK_AFTER_S:
        return
    base = starts[0]
    last = base

    def shift(v):
        nonlocal last
        if v is None:
            return None
        off = v - base
        if off < -6 * 3600:          # past midnight
            off += 86400
        last = max(last, base + off)
        return off
    tr.turns = [Turn(t.speaker, shift(t.start), shift(t.end), t.text) for t in tr.turns]
    tr.clock_start = base
    tr.clock_end = last


def content_refusal(tr: Transcript | None) -> str:
    """Why a parsed text is not a meeting transcript, or ''."""
    if tr is None:
        return "no transcript form read it"
    speakers = tr.speakers
    if len(speakers) >= MIN_SPEAKERS:
        if len(tr.turns) < MIN_TURNS:
            return f"only {len(tr.turns)} turns"
        return ""
    if speakers:
        return "one speaker (a dictation, not a meeting)"
    if tr.timed and len(tr.turns) >= MIN_CUES and (tr.duration_s or 0) >= MIN_UNNAMED_SPAN_S:
        return ""
    return "no named speakers"


def detect(name: str, data: bytes) -> tuple[Transcript | None, str]:
    """(the transcript, '') when the file is a meeting transcript by name
    and content, else (None, why not)."""
    why = name_refusal(name, len(data))
    if why:
        return None, why
    text = decode(data)
    if text is None:
        return None, "not text"
    tr = parse(name, text)
    why = content_refusal(tr)
    return (tr, "") if not why else (None, why)


def _stamp(sec: float | None) -> str:
    sec = max(0.0, float(sec or 0.0))
    h, rest = divmod(int(round(sec * 1000)), 3600 * 1000)
    m, rest = divmod(rest, 60 * 1000)
    s, ms = divmod(rest, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def as_webvtt(tr: Transcript) -> str:
    """The transcript as WebVTT, one cue per turn with its speaker in a
    `<v Name>` tag: the form every reader of cues takes as a transcript
    (the dropped-file filing reads it so). A turn with no time gets the
    one before it."""
    out = ["WEBVTT", ""]
    last = 0.0
    for i, t in enumerate(tr.turns, 1):
        start = t.start if t.start is not None else last
        end = t.end if t.end is not None and t.end >= start else start
        last = end
        words = " ".join(t.text.replace("-->", "->").split())
        who = t.speaker.replace(">", "").replace("<", "").strip()
        out += [str(i), f"{_stamp(start)} --> {_stamp(end)}",
                f"<v {who}>{words}" if who else words, ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2 or argv[0] not in ("read", "detect"):
        print(__doc__)
        return 2
    path = Path(argv[1])
    try:
        data = path.read_bytes()
    except OSError as e:
        print(json.dumps({"error": str(e)}))
        return 1
    tr, why = detect(path.name, data)
    if argv[0] == "detect":
        print(json.dumps({"transcript": tr is not None, "why": why,
                          "form": tr.form if tr else "",
                          "speakers": tr.speakers if tr else [],
                          "turns": len(tr.turns) if tr else 0,
                          "duration_s": tr.duration_s if tr else None}))
        return 0
    if tr is None:
        print(json.dumps({"error": why}))
        return 1
    print(json.dumps({"form": tr.form, "turns": tr.as_json()}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
