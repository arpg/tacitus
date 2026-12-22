#!/usr/bin/env python3
"""An editing pass over the Markdown docs with the install's local model.

The pass gives each prose section of a document to the on-prem model named
in the owner's remote-llm.json (preprocessor/remote_llm.py) with an
editor's brief: rewrite in plain English, keep every fact, add none. Apart
from the rewrite, the model lists what looks contradictory, duplicated or
out of date, and the questions a careful reader would still have. The
result is a base for a person's edit, never the authority: a reviewer
checks it against the code before any of it goes into the tree.

    python3 scripts/dev/doc_edit_pass.py split docs/plugins.md          # the sections and blocks; no model
    python3 scripts/dev/doc_edit_pass.py run --out <dir> README.md docs/plugins.md
    python3 scripts/dev/doc_edit_pass.py run --out <dir> --max-calls 20 docs/updates.md
    python3 scripts/dev/doc_edit_pass.py run --out <dir> --cache-only docs/updates.md   # rebuild; no model

For each file the run writes, under `--out`, the rewritten Markdown at the
file's own path, `<path>.notes.md` (per section: the statements that look
contradictory, duplicated or out of date, and the reader's open
questions) and `<path>.log.json` (per chunk: rewritten, kept and why).
A cache in the same folder lets a run that stops resume where it left off.

What the model never sees or changes:
  - fenced and indented code blocks, tables, HTML blocks and comments,
    block quotes, ASCII diagrams, image-only paragraphs, command lines,
    link definitions, front matter and every heading (a heading is an anchor other pages link to);
  - in the prose it sees, the code spans, link targets, images, URLs and
    HTML tags must come back byte for byte, and so must every number,
    path, setting name, flag, identifier and issue or pull request
    number, and every phrase a test pins (pinned_phrases: a string literal
    of tests/*.py the document holds), which also stays on one line. The
    check is mechanical (check_segment): a rewrite that loses one, adds a
    number, drops a negation or a limit word ("only",
    "unless", "must"), changes the count of list items or writes an
    em-dash is rejected and asked for once more with the reason, then
    the original text is kept.

The model call: only an owner process can use it, and only with the
model the install's config names; the script takes no model name, so it
never asks the shared server for another (which would make the server
load a different model for every caller). The request has the shape
remote_llm.chat() sends: thinking off, temperature 0, a JSON schema.
Calls go strictly one at a time with a pause between them, each in one of
the install's request slots (the existing lock files, opened read-only),
and wait while the server loads the model. A failure the server causes
backs off and tries again; when failures persist the run stops and says
so. The script writes nothing to the owner's private dir or the EA tree:
it keeps no call log there, and its own output goes under `--out` only.

Only text from the repository's tracked public docs is sent: an input
must be a Markdown file tracked by git in this checkout, outside
`.claude/` and `docs/_local/`, and not the operating file `CLAUDE.md`.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

CHUNK_CHARS = 3500      # prose characters per model call, at most (a paragraph is never split)
PAUSE_S = 3.0           # between two model calls
MIN_PAUSE_S = 1.0
TIMEOUT_S = 330         # one request's read timeout (remote_llm.TIMEOUT_S)
BACKOFF_S = (60, 120, 240, 480, 600)   # waits after a failure the server caused
SLOT_WAIT_S = 15 * 60   # the longest wait for a free request slot
LOAD_WAIT_MAX_S = 330   # the longest single wait while the server loads the model
MAX_ATTEMPTS = 2        # per chunk: the first ask and one more with the reasons
REFUSED_DIRS = (".claude/", "docs/_local/")
REFUSED_FILES = ("CLAUDE.md",)

EM_DASH = chr(0x2014)

# ── blocks ────────────────────────────────────────────────────────────

PROSE = "prose"
BLANK = "blank"
HEADING = "heading"

_FENCE_OPEN = re.compile(r"^(\s*)(`{3,}|~{3,})")
_HEADING = re.compile(r"^#{1,6}(\s|$)")
_HTML_START = re.compile(r"^\s{0,3}</?[A-Za-z][\w-]*(\s|>|/>|$)")
_COMMENT_START = re.compile(r"^\s{0,3}<!--")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")
_LINKDEF = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*\S")
_LIST_MARK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_BOX = re.compile(r"[─-╿▀-▟■-◿←-⇿]")
_IMAGE_ONLY = re.compile(r"^\s*(?:!\[[^\]]*\]\([^)]*\)\s*)+$")


@dataclass
class Block:
    kind: str
    text: str           # the block's lines, each with its newline

    @property
    def protected(self) -> bool:
        return self.kind not in (PROSE, BLANK)


def _is_diagram(lines: list[str]) -> bool:
    """A paragraph drawn rather than written: box-drawing or arrow
    characters, or mostly the punctuation an ASCII diagram is made of."""
    text = "".join(lines)
    if _BOX.search(text):
        return True
    chars = [c for c in text if not c.isspace()]
    if len(chars) < 8:
        return False
    drawn = sum(1 for c in chars if c in "|+-=<>/\\_^v*.:")
    return drawn / len(chars) > 0.45 and len(lines) > 1


def _classify_paragraph(lines: list[str]) -> str:
    first = lines[0]
    if all(len(ln) - len(ln.lstrip(" ")) >= 4 or not ln.strip() for ln in lines) \
            and not _LIST_MARK.match(first):
        return "indented"
    if first.lstrip().startswith(">"):
        return "quote"
    if _IMAGE_ONLY.match("".join(lines).replace("\n", " ")):
        return "image"
    if all(ln.lstrip().startswith(("$ ", "# ", "> $")) for ln in lines if ln.strip()) \
            and first.lstrip().startswith("$ "):
        return "command"
    if _is_diagram(lines):
        return "diagram"
    return PROSE


def split_blocks(text: str) -> list[Block]:
    """The document as blocks whose texts, joined, give it back byte for
    byte."""
    lines = text.splitlines(keepends=True)
    blocks: list[Block] = []
    i, n = 0, len(lines)
    if lines and lines[0].rstrip("\n") == "---":
        j = 1
        while j < n and lines[j].rstrip("\n") != "---":
            j += 1
        if j < n:
            blocks.append(Block("frontmatter", "".join(lines[:j + 1])))
            i = j + 1

    def starts_block(k: int) -> bool:
        ln = lines[k]
        return bool(_FENCE_OPEN.match(ln) or _HEADING.match(ln) or _COMMENT_START.match(ln)
                    or _HTML_START.match(ln) or ln.lstrip().startswith("|")
                    or (k + 1 < n and "|" in ln and _TABLE_SEP.match(lines[k + 1])))

    while i < n:
        ln = lines[i]
        if not ln.strip():
            blocks.append(Block(BLANK, ln))
            i += 1
            continue
        m = _FENCE_OPEN.match(ln)
        if m:
            fence = m.group(2)
            j = i + 1
            while j < n:
                s = lines[j].strip()
                if s.startswith(fence[0] * len(fence)) and not s.lstrip(fence[0]).strip():
                    break
                j += 1
            blocks.append(Block("fence", "".join(lines[i:j + 1])))
            i = j + 1
            continue
        if _HEADING.match(ln):
            blocks.append(Block(HEADING, ln))
            i += 1
            continue
        if _COMMENT_START.match(ln):
            j = i
            while j < n and "-->" not in lines[j]:
                j += 1
            blocks.append(Block("comment", "".join(lines[i:j + 1])))
            i = j + 1
            continue
        if _HTML_START.match(ln):
            j = i
            while j < n and lines[j].strip():
                j += 1
            blocks.append(Block("html", "".join(lines[i:j])))
            i = j
            continue
        if ln.lstrip().startswith("|") or (i + 1 < n and "|" in ln and _TABLE_SEP.match(lines[i + 1])):
            j = i
            while j < n and lines[j].strip() and "|" in lines[j]:
                j += 1
            blocks.append(Block("table", "".join(lines[i:j])))
            i = j
            continue
        if _LINKDEF.match(ln):
            j = i
            while j < n and _LINKDEF.match(lines[j]):
                j += 1
            blocks.append(Block("linkdef", "".join(lines[i:j])))
            i = j
            continue
        j = i + 1
        while j < n and lines[j].strip() and not starts_block(j) and not _LINKDEF.match(lines[j]):
            j += 1
        para = lines[i:j]
        blocks.append(Block(_classify_paragraph(para), "".join(para)))
        i = j
    return blocks


@dataclass
class Section:
    heading: str            # the heading line without its newline ("" for the text before the first)
    blocks: list[Block] = field(default_factory=list)

    @property
    def title(self) -> str:
        return self.heading.lstrip("#").strip() or "(before the first heading)"


def split_sections(text: str) -> list[Section]:
    """The blocks grouped under the heading above them; the heading itself
    is the section's first block."""
    sections = [Section("")]
    for b in split_blocks(text):
        if b.kind == HEADING:
            sections.append(Section(b.text.rstrip("\n"), [b]))
        else:
            sections[-1].blocks.append(b)
    if not sections[0].blocks:
        sections.pop(0)
    return sections


def chunks(section: Section, limit: int = CHUNK_CHARS) -> list[list[Block]]:
    """The section's blocks in runs of at most `limit` prose characters
    each, cut only between blocks. A run with no prose is still a run
    (it is copied, never sent)."""
    out: list[list[Block]] = [[]]
    size = 0
    for b in section.blocks:
        if b.kind == PROSE and size and size + len(b.text) > limit:
            out.append([])
            size = 0
        out[-1].append(b)
        if b.kind == PROSE:
            size += len(b.text)
    return [c for c in out if c]


# ── the tokens a rewrite keeps ────────────────────────────────────────

_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1", re.S)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_LINK_TARGET = re.compile(r"\]\(([^)]*)\)")
_LINK_TEXT_OPEN = re.compile(r"(?<!!)\[")
_URL = re.compile(r"<?https?://[^\s)>\]]+>?")
_TAG = re.compile(r"</?[A-Za-z][\w-]*(?:\s[^<>]*)?/?>")
_ISSUE = re.compile(r"(?<![\w&])#\d+\b")
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,:]\d+)*(?:\.\d+)?")
_PATH = re.compile(r"(?<![\w/])(?:~|\.{1,2})?/?(?:[\w.@-]+/)+[\w.@-]*|\b[\w-]+\.(?:py|md|json|jsonl|sh|txt|toml|yml|yaml|plist|service|timer|env|conf|lock|db|sqlite|html|js|css|svg|png|pdf|cfg|ini|desktop)\b")
_FLAG = re.compile(r"(?<![\w-])--?[a-zA-Z][\w-]*")
_IDENT = re.compile(r"\b(?:[A-Z][A-Z0-9]*_[A-Z0-9_]+|[a-z][a-z0-9]*_[a-z0-9_]+|[a-z]+[A-Z][A-Za-z0-9]*)\b")
_NEGATION = re.compile(r"\b(?:not|never|no|cannot|none|nothing|nor|neither|without)\b|n't\b", re.I)
_LIMIT_WORDS = ("only", "unless", "except", "must", "until", "at most", "at least")
_NUMBER_WORDS = {w: str(i) for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}


def _strip_spans(text: str) -> tuple[str, dict[str, list[str]]]:
    """The text with code spans, images, link targets, URLs and tags cut
    out, and those spans by kind."""
    spans: dict[str, list[str]] = {"code": [], "image": [], "target": [], "url": [], "tag": []}

    def cut(kind: str, rx: re.Pattern, s: str, keep_group: int = 0) -> str:
        def repl(m: re.Match) -> str:
            spans[kind].append(m.group(keep_group))
            return " "
        return rx.sub(repl, s)

    s = cut("code", _CODE, text)
    s = cut("image", _IMAGE, s)
    s = cut("target", _LINK_TARGET, s, 1)
    s = cut("url", _URL, s)
    s = cut("tag", _TAG, s)
    return s, spans


def kept_tokens(text: str) -> dict[str, list[str]]:
    """Every token a rewrite must keep, by kind."""
    rest, spans = _strip_spans(text)
    toks = dict(spans)
    toks["issue"] = _ISSUE.findall(rest)
    no_issue = _ISSUE.sub(" ", rest)
    toks["path"] = [p for p in _PATH.findall(no_issue) if "/" in p.strip("/") or "." in p]
    no_path = _PATH.sub(" ", no_issue)
    toks["flag"] = _FLAG.findall(no_path)
    toks["ident"] = _IDENT.findall(no_path)
    toks["number"] = _NUMBER.findall(no_path)
    return toks


def _counts(items: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for it in items:
        out[it] = out.get(it, 0) + 1
    return out


def _limit_count(text: str, word: str) -> int:
    return len(re.findall(r"\b" + re.escape(word) + r"\b", text, re.I))


def _norm(text: str) -> str:
    return " ".join(text.split())


def pinned_phrases(text: str, tests_dir: Path) -> tuple[str, ...]:
    """The phrases a test pins in this document: each string literal of the
    test files, 12 characters or more with a space in it, that the document
    holds (white space aside). A rewrite keeps each one word for word and
    on one line, since a test reads the text with its line breaks."""
    import ast
    doc = _norm(text)
    found: set[str] = set()
    for f in sorted(tests_dir.glob("*.py")):
        try:
            tree = ast.parse(f.read_text())
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                lit = _norm(node.value)
                if len(lit) >= 12 and " " in lit and "\n" not in node.value and lit in doc:
                    found.add(lit)
    return tuple(sorted(found, key=len, reverse=True))


def check_segment(original: str, rewrite: str, pinned: tuple[str, ...] = ()) -> list[str]:
    """The reasons a rewrite of one prose segment is refused; [] when it
    keeps everything it must, a phrase a test pins among it."""
    reasons: list[str] = []
    if not rewrite.strip():
        return ["the rewrite is empty"]
    o_norm, n_norm = _norm(original), _norm(rewrite)
    for p in pinned:
        if p in o_norm and p not in n_norm:
            reasons.append(f"lost a phrase a test pins: {p!r}")
    orig, new = kept_tokens(original), kept_tokens(rewrite)
    for kind in ("code", "image", "target", "url", "tag", "issue", "path", "flag", "ident", "number"):
        have = _counts(new[kind])
        for tok, k in _counts(orig[kind]).items():
            if have.get(tok, 0) < k:
                reasons.append(f"lost {kind} {tok!r}")
    for kind in ("code", "image", "target", "url", "tag", "path", "issue"):
        extra = sorted(set(new[kind]) - set(orig[kind]))
        if extra:
            reasons.append(f"added {kind} {', '.join(repr(e) for e in extra[:3])}")
    worded = {_NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", original.lower()) if w in _NUMBER_WORDS}
    added = sorted(set(new["number"]) - set(orig["number"]) - worded)
    if added:
        reasons.append(f"added number {', '.join(added[:3])}")
    o_prose, n_prose = _strip_spans(original)[0], _strip_spans(rewrite)[0]
    if len(_NEGATION.findall(n_prose)) < len(_NEGATION.findall(o_prose)):
        reasons.append("dropped a negation (not, never, no, without...)")
    for word in _LIMIT_WORDS:
        if _limit_count(n_prose, word) < _limit_count(o_prose, word):
            reasons.append(f"dropped the limit word {word!r}")
    if EM_DASH in n_prose:
        reasons.append("wrote an em-dash")
    o_items = sum(1 for ln in original.splitlines() if _LIST_MARK.match(ln))
    n_items = sum(1 for ln in rewrite.splitlines() if _LIST_MARK.match(ln))
    if o_items != n_items:
        reasons.append(f"changed the list items from {o_items} to {n_items}")
    ratio = len(rewrite) / max(1, len(original))
    if ratio < 0.5 or ratio > 1.8:
        reasons.append(f"changed the length by a factor of {ratio:.1f}")
    return reasons


_UNBREAKABLE = re.compile(r"(`+)(?:(?!\1).)+?\1|!?\[[^\]]*\]\([^)]*\)", re.S)
_GLUE = "\x00"


def _words(line: str, pinned: tuple[str, ...] = ()) -> list[str]:
    """The words of a line, a code span, link, image or pinned phrase
    counted as part of the word it touches, so none is broken and no space
    is added."""
    glued = _UNBREAKABLE.sub(lambda m: m.group(0).replace(" ", _GLUE), _norm(line))
    for p in pinned:
        if p in glued:
            glued = glued.replace(p, p.replace(" ", _GLUE))
    return [w.replace(_GLUE, " ") for w in glued.split()]


def _width(original: str) -> int:
    """The line width the original is wrapped at (72 when it is one line)."""
    lines = [ln for ln in original.splitlines() if ln.strip()]
    if len(lines) < 2:
        return 72
    return max(60, min(100, max(len(ln) for ln in lines)))


def rewrap(text: str, width: int, pinned: tuple[str, ...] = ()) -> str:
    """Markdown prose filled to `width`: each paragraph and list item is one
    logical line, joined and refilled; a code span, link or image is never
    broken, also one that crossed a line break before."""
    out: list[str] = []
    logical: list[tuple[str, str, list[str]]] = []   # (first indent, next indent, raw lines)
    for ln in text.splitlines():
        if not ln.strip():
            logical.append(("", "", []))
            continue
        m = _LIST_MARK.match(ln)
        if m or not logical or not logical[-1][2]:
            lead = ln[:len(ln) - len(ln.lstrip(" "))]
            nxt = " " * len(m.group(0)) if m else lead
            logical.append((lead, nxt, []))
        logical[-1][2].append(ln.strip())
    for first, nxt, raw in logical:
        words = _words(" ".join(raw), pinned)
        if not words:
            out.append("")
            continue
        line = first + words[0]
        for w in words[1:]:
            if len(line) + 1 + len(w) > width and line.strip():
                out.append(line)
                line = nxt + w
            else:
                line += " " + w
        out.append(line)
    return "\n".join(out)


def _fit_newlines(original: str, rewrite: str, pinned: tuple[str, ...] = ()) -> str:
    """The rewrite filled to the original's width, with the original's
    leading indentation and trailing newlines, so it drops back into place."""
    if " ".join(rewrite.split()) == " ".join(original.split()):
        return original
    body = rewrite.strip("\n")
    lead = original[:len(original) - len(original.lstrip(" "))]
    if lead and not body.startswith(lead):
        body = lead + body.lstrip(" ")
    body = rewrap(body, _width(original), pinned)
    tail = original[len(original.rstrip("\n")):]
    return body + tail


# ── the model ─────────────────────────────────────────────────────────

BRIEF = """You are a technical editor. You edit one section of a software project's documentation.

Rewrite each prose segment you are given in clear, plain English:
- short sentences, active voice, one idea per sentence;
- no idioms, no figures of speech, no em-dashes (use a comma, a colon or a new sentence);
- define a term before you use it, when the segment uses a term it does not define;
- keep the Markdown: the same paragraphs, the same list items with the same markers, bold and italics where they were.

Keep every fact exactly. Keep every number, name of a file, path, setting, command, flag, identifier,
issue or pull request number, warning and limit. Copy every `code span`, link target ](...), URL,
image and HTML tag character for character. Keep every negation and every limit word (not, never,
no, only, unless, except, must, until, at most, at least). Do not add a fact, an example, a number
or an opinion. When a segment is already clear, return it unchanged.

Apart from the rewrite, as a reviewer:
(a) list statements in this section that look contradictory, duplicated or out of date (quote a few words of each);
(b) list questions a careful reader would still have after reading it (missing detail).
Write each item as one short sentence. Return empty lists when there is nothing to say.

Answer with JSON only, in the schema given."""


SCHEMA = {
    "type": "object",
    "properties": {
        "segments": {"type": "array", "items": {
            "type": "object",
            "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
            "required": ["id", "text"], "additionalProperties": False}},
        "contradictions": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["segments", "contradictions", "questions"],
    "additionalProperties": False,
}


class PassAborted(RuntimeError):
    """The server keeps failing: the run stops and says so."""


class ChunkFailed(RuntimeError):
    """This chunk cannot be asked (a bad request, an answer that is not
    the schema); its text is kept and the run goes on."""


_KIND_NAMES = {"fence": "a code block", "indented": "a code block", "table": "a table",
               "diagram": "a diagram", "quote": "a quoted example", "html": "HTML",
               "image": "an image", "command": "a command line", "linkdef": "link definitions",
               "comment": "a comment", "frontmatter": "front matter"}


def build_prompt(doc: str, section: Section, run: list[Block], reasons: list[str] | None = None) -> tuple[str, list[int]]:
    """The user message for one run of blocks, and the indexes of the
    blocks it asks to rewrite (its prose blocks, in order)."""
    parts = [f"Document: {doc}", f"Section: {section.title}", "",
             "The section, in order. Segments marked S<n> are prose to rewrite. Items marked B<n> stand "
             "for code, tables or diagrams that stay as they are: do not return them.", ""]
    asked: list[int] = []
    b_no = 0
    for i, b in enumerate(run):
        if b.kind == BLANK or b.kind == HEADING:
            continue
        if b.kind == PROSE:
            asked.append(i)
            parts.append(f"[S{len(asked)}]\n{b.text.rstrip()}\n")
        else:
            b_no += 1
            parts.append(f"[B{b_no}: {_KIND_NAMES.get(b.kind, b.kind)}, not shown]\n")
    if reasons:
        parts += ["", "Your last answer was refused, for these reasons. Fix them; keep everything else:",
                  *[f"- {r}" for r in reasons]]
    parts += ["", 'Return {"segments": [{"id": "S1", "text": "..."}, ...], "contradictions": [...], '
              '"questions": [...]}, one segment per S<n>, in order.']
    return "\n".join(parts), asked


def _sleep(s: float) -> None:
    time.sleep(s)


class LocalModel:
    """The install's own model through preprocessor/remote_llm.py: its
    config resolves the endpoint and the model name, its key, its request
    helper and its error forms. Takes no model name."""

    TRANSIENT = ("reloaded", "switching", "switcher", "timeout", "connection", "server-error",
                 "refused", "dns", "other")

    def __init__(self, sleep=_sleep, clock=time.time, rl=None):
        if rl is None:
            sys.path.insert(0, str(ROOT / "preprocessor"))
            import remote_llm as rl  # noqa: PLC0415
        self.rl = rl
        if not rl._owner():
            raise SystemExit("doc_edit_pass: the local model is for the install owner's account only")
        cfg = rl.config()
        if not cfg.get("endpoint") or not cfg.get("model"):
            raise SystemExit("doc_edit_pass: remote-llm.json names no endpoint and model")
        self.cfg = cfg
        self.model = cfg["model"]
        self.key = rl.api_key()
        if not self.key:
            raise SystemExit(f"doc_edit_pass: {rl.SECRET_NAME} is not in the private secrets.env")
        self.sleep, self.clock = sleep, clock
        self.calls = 0
        self.waited_s = 0.0

    def _wait_for_load(self) -> None:
        """While the reload state shows the server loading the model, wait
        for its estimate (read only; this script never writes the state)."""
        rl = self.rl
        for _ in range(4):
            now = self.clock()
            ep = rl.live_episode(rl.reload_state(), now)
            if not ep or rl._down(ep, now):
                return
            wait = min(LOAD_WAIT_MAX_S, max(30.0, (ep.get("until") or now) - now))
            print(f"  the server is loading the model; waiting {wait:.0f} s", file=sys.stderr)
            self.waited_s += wait
            self.sleep(wait)

    def _slot(self) -> int | None:
        """One of the install's request slots, from the lock files that
        exist (opened read-only, never created). None when there are none."""
        rl = self.rl
        paths = [rl.store_dir() / f"endpoint-{i}.lock" for i in range(rl.max_parallel(self.cfg))]
        paths = [p for p in paths if p.is_file() and not p.is_symlink()]
        if not paths:
            return None
        deadline = self.clock() + SLOT_WAIT_S
        while True:
            for p in paths:
                fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return fd
                except BlockingIOError:
                    os.close(fd)
            if self.clock() >= deadline:
                raise PassAborted("no free request slot for 15 minutes; the install's own lanes are busy")
            self.sleep(1.0)

    def payload(self, messages: list[dict], max_tokens: int) -> dict:
        """The request, in the shape remote_llm.chat() sends."""
        return {"model": self.model, "messages": messages, "max_tokens": max_tokens,
                "temperature": 0.0, "chat_template_kwargs": {"enable_thinking": False},
                "response_format": {"type": "json_schema", "json_schema": {
                    "name": "doc_edit", "schema": SCHEMA, "strict": True}}}

    def complete(self, messages: list[dict], max_tokens: int) -> str:
        rl = self.rl
        payload = self.payload(messages, max_tokens)
        for attempt in range(len(BACKOFF_S) + 1):
            self._wait_for_load()
            fd = self._slot()
            try:
                self.calls += 1
                data = rl._post(self.cfg["endpoint"] + "/chat/completions", self.key, payload, TIMEOUT_S)
            except rl.RemoteLLMError as e:
                err = str(e)
                form, _hint = rl.error_form(err)
                if form == "auth":
                    raise PassAborted(f"the server refused the key: {err[:120]}") from None
                if rl._client_fault(e):
                    raise ChunkFailed(f"bad request: {err[:160]}") from None
                if attempt >= len(BACKOFF_S):
                    raise PassAborted(f"the server kept failing ({form}): {err[:160]}") from None
                wait = BACKOFF_S[attempt]
                print(f"  model call failed ({form}); trying again in {wait} s", file=sys.stderr)
                self.waited_s += wait
                self.sleep(wait)
                continue
            finally:
                if fd is not None:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    finally:
                        os.close(fd)
            if "error" in data:
                raise ChunkFailed(f"server error: {str(data['error'])[:160]}")
            if str(data.get("model") or "") != self.model:
                raise PassAborted(f"answered by {data.get('model')!r}, not the configured model")
            choice = (data.get("choices") or [{}])[0]
            content = ((choice.get("message") or {}).get("content") or "").strip()
            if not content:
                raise ChunkFailed(f"empty answer (finish: {choice.get('finish_reason')})")
            return content
        raise PassAborted("the server kept failing")


# ── the pass ──────────────────────────────────────────────────────────

def _parse(content: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip())
    try:
        obj = json.loads(text)
    except ValueError:
        raise ChunkFailed("the answer is not JSON") from None
    if not isinstance(obj, dict) or not isinstance(obj.get("segments"), list):
        raise ChunkFailed("the answer is not in the schema")
    return obj


def _max_tokens(prompt: str) -> int:
    return int(min(8192, max(1024, len(prompt) / 2.2)))


@dataclass
class ChunkResult:
    texts: list[str]                 # the run's blocks after the edit
    status: str                      # copied | rewritten | partial | kept | failed
    reasons: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)


def edit_run(doc: str, section: Section, run: list[Block], model, pause: float,
             pinned: tuple[str, ...] = ()) -> ChunkResult:
    """One run of blocks through the model. Each prose segment is checked
    on its own: one that keeps everything is taken, one that loses
    something is asked again with the reasons, then kept as it was."""
    texts = [b.text for b in run]
    if not any(b.kind == PROSE for b in run):
        return ChunkResult(texts, "copied")
    reasons: list[str] = []
    pending: set[int] | None = None
    notes: dict = {"contradictions": [], "questions": []}
    taken = 0
    for attempt in range(MAX_ATTEMPTS):
        prompt, asked = build_prompt(doc, section, run, reasons if attempt else None)
        if pending is None:
            pending = set(asked)
        try:
            obj = _parse(model.complete([{"role": "system", "content": BRIEF},
                                         {"role": "user", "content": prompt}], _max_tokens(prompt)))
        except ChunkFailed as e:
            reasons = [str(e)]
            _sleep_between(model, pause)
            continue
        if attempt == 0 or not (notes["contradictions"] or notes["questions"]):
            notes["contradictions"] = [str(x) for x in obj.get("contradictions") or [] if str(x).strip()]
            notes["questions"] = [str(x) for x in obj.get("questions") or [] if str(x).strip()]
        by_id = {str(s.get("id") or "").strip().strip("[]"): str(s.get("text") or "")
                 for s in obj["segments"] if isinstance(s, dict)}
        reasons = []
        for k, idx in enumerate(asked, start=1):
            if idx not in pending:
                continue
            new = by_id.get(f"S{k}")
            if new is None:
                reasons.append(f"S{k}: missing from the answer")
                continue
            why = check_segment(run[idx].text, new, pinned)
            if why:
                reasons += [f"S{k}: {w}" for w in why]
                continue
            texts[idx] = _fit_newlines(run[idx].text, new, pinned)
            pending.discard(idx)
            taken += 1
        if not pending:
            break
        _sleep_between(model, pause)
    total = sum(1 for b in run if b.kind == PROSE)
    status = ("rewritten" if taken == total else "partial" if taken else
              "failed" if reasons and all(not r.startswith("S") for r in reasons) else "kept")
    return ChunkResult(texts, status, reasons, notes["contradictions"], notes["questions"])


def _sleep_between(model, pause: float) -> None:
    s = getattr(model, "sleep", _sleep)
    s(max(MIN_PAUSE_S, pause))


def _key(doc: str, section: Section, run: list[Block]) -> str:
    h = hashlib.sha256()
    h.update(BRIEF.encode())
    h.update(doc.encode() + b"\0" + section.heading.encode() + b"\0")
    for b in run:
        h.update(b.kind.encode() + b"\0" + b.text.encode() + b"\0")
    return h.hexdigest()


def check_input(path: Path, root: Path = ROOT) -> str:
    """The path relative to the checkout, when the file is a tracked public
    Markdown doc; else SystemExit with the reason."""
    try:
        rel = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        raise SystemExit(f"doc_edit_pass: {path} is not in this checkout") from None
    if not rel.endswith(".md"):
        raise SystemExit(f"doc_edit_pass: {rel} is not a Markdown file")
    if rel in REFUSED_FILES or rel.startswith(REFUSED_DIRS):
        raise SystemExit(f"doc_edit_pass: {rel} is left out of the pass")
    # Only a file git tracks is sent. A tree that is no git checkout (the
    # Docker image, a tarball install) or a host without git sends nothing.
    def git(*args: str) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                                  timeout=60, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return None
    inside = git("rev-parse", "--is-inside-work-tree")
    if inside is None or inside.returncode != 0 or inside.stdout.strip() != "true":
        raise SystemExit(f"doc_edit_pass: {root} is not a git checkout, or git is missing; "
                         "the pass sends only docs git tracks, so it sends nothing here")
    tracked = git("ls-files", "--error-unmatch", "--", rel)
    if tracked is None or tracked.returncode != 0:
        raise SystemExit(f"doc_edit_pass: {rel} is not tracked by git; only tracked docs are sent")
    return rel


def edit_file(rel: str, text: str, model, out: Path, *, pause: float = PAUSE_S,
              chunk_chars: int = CHUNK_CHARS, budget: list[int] | None = None,
              pinned: tuple[str, ...] = ()) -> dict:
    """The pass over one document; writes the rewrite, the notes and the
    log under `out`, and returns the log."""
    cache_path = out / ".cache" / (rel.replace("/", "__") + ".json")
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        cache = json.loads(cache_path.read_text())
    except (OSError, ValueError):
        cache = {}
    pieces: list[str] = []
    notes: list[str] = [f"# Notes on {rel}", ""]
    log: dict = {"file": rel, "chunks": [], "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    stopped = ""
    for section in split_sections(text):
        sec_notes: dict = {"contradictions": [], "questions": []}
        for n_run, run in enumerate(chunks(section, chunk_chars), start=1):
            key = _key(rel, section, run)
            res: ChunkResult | None = None
            if key in cache:
                c = cache[key]
                # The cache keeps the edited texts; each is fitted to its
                # place again, so a fix to the fitting reaches it with no call.
                texts = [_fit_newlines(b.text, t, pinned) if b.kind == PROSE and t != b.text else t
                         for b, t in zip(run, c["texts"])]
                res = ChunkResult(texts, c["status"], c.get("reasons", []),
                                  c.get("contradictions", []), c.get("questions", []))
            elif model is None and any(b.kind == PROSE for b in run):
                res = ChunkResult([b.text for b in run], "not-asked", ["cache only: not in the cache"])
            elif stopped or (budget is not None and budget[0] <= 0 and any(b.kind == PROSE for b in run)):
                res = ChunkResult([b.text for b in run], "not-asked", [stopped or "the call budget is spent"])
            else:
                try:
                    res = edit_run(rel, section, run, model, pause, pinned)
                except PassAborted as e:
                    stopped = str(e)
                    res = ChunkResult([b.text for b in run], "not-asked", [stopped])
                if res.status != "not-asked":
                    if budget is not None and res.status != "copied":
                        budget[0] -= 1
                    cache[key] = res.__dict__
                    cache_path.write_text(json.dumps(cache))
                    if res.status != "copied":
                        _sleep_between(model, pause)
            pieces += res.texts
            sec_notes["contradictions"] += res.contradictions
            sec_notes["questions"] += res.questions
            log["chunks"].append({"section": section.title, "run": n_run, "status": res.status,
                                  "reasons": res.reasons[:8]})
        if sec_notes["contradictions"] or sec_notes["questions"]:
            notes.append(f"## {section.title}")
            notes.append("")
            if sec_notes["contradictions"]:
                notes.append("Contradictory, duplicated or out of date:")
                notes += [f"- {x}" for x in sec_notes["contradictions"]]
                notes.append("")
            if sec_notes["questions"]:
                notes.append("A reader would still ask:")
                notes += [f"- {x}" for x in sec_notes["questions"]]
                notes.append("")
    result = "".join(pieces)
    if result.count("```") != text.count("```"):
        raise RuntimeError(f"{rel}: the fences do not match the original; nothing written")
    dest = out / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(result)
    Path(str(dest) + ".notes.md").write_text("\n".join(notes).rstrip() + "\n")
    counts: dict[str, int] = {}
    for c in log["chunks"]:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    log.update(finished=time.strftime("%Y-%m-%dT%H:%M:%S"), counts=counts, stopped=stopped,
               calls=getattr(model, "calls", None))
    Path(str(dest) + ".log.json").write_text(json.dumps(log, indent=1) + "\n")
    return log


def cmd_split(args) -> int:
    for path in args.files:
        text = Path(path).read_text()
        for s in split_sections(text):
            runs = chunks(s, args.chunk_chars)
            kinds = _counts([b.kind for b in s.blocks if b.kind != BLANK])
            prose = sum(len(b.text) for b in s.blocks if b.kind == PROSE)
            print(f"{s.title[:60]:60}  runs={len(runs)}  prose={prose}  {kinds}")
    return 0


def cmd_run(args) -> int:
    out = Path(args.out).resolve()
    if str(out).startswith(str(ROOT.resolve()) + os.sep):
        raise SystemExit("doc_edit_pass: --out must be outside the checkout")
    rels = [check_input(Path(f)) for f in args.files]
    model = None if args.cache_only else LocalModel()
    budget = [args.max_calls] if args.max_calls else None
    code = 0
    for rel in rels:
        t0 = time.time()
        text = (ROOT / rel).read_text()
        log = edit_file(rel, text, model, out, pause=args.pause, chunk_chars=args.chunk_chars,
                        budget=budget, pinned=pinned_phrases(text, ROOT / "tests"))
        print(f"{rel}: {log['counts']} in {time.time() - t0:.0f} s"
              + (f"; STOPPED: {log['stopped']}" if log["stopped"] else ""), flush=True)
        if log["stopped"]:
            code = 3
            break
    if model is not None:
        print(f"model calls: {model.calls}; waited {model.waited_s:.0f} s for the server")
    return code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("split", help="print each section's runs and blocks; no model")
    sp.add_argument("files", nargs="+")
    sp.add_argument("--chunk-chars", type=int, default=CHUNK_CHARS)
    rp = sub.add_parser("run", help="the editing pass over the files, one model call at a time")
    rp.add_argument("files", nargs="+")
    rp.add_argument("--out", required=True, help="a folder outside the checkout for the results")
    rp.add_argument("--pause", type=float, default=PAUSE_S, help=f"seconds between calls (at least {MIN_PAUSE_S:g})")
    rp.add_argument("--chunk-chars", type=int, default=CHUNK_CHARS)
    rp.add_argument("--max-calls", type=int, default=0, help="stop asking after this many runs (0: no limit)")
    rp.add_argument("--cache-only", action="store_true",
                    help="write the results from the cache alone; no model, nothing asked")
    args = ap.parse_args(argv)
    if getattr(args, "pause", PAUSE_S) < MIN_PAUSE_S:
        ap.error(f"--pause is at least {MIN_PAUSE_S:g} seconds")
    return {"split": cmd_split, "run": cmd_run}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
