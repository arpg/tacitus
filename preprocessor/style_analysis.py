#!/usr/bin/env python3
"""Monthly voice measurement from sent mail.

`style_profiles.py` answers "how does the user write to THIS person" at
drafting time. This answers the questions that only a whole corpus can:
how long is a typical email, how often does the user sign off bare, how does
hedging move between a faculty argument and a sponsor report, and,
across months, which of those have drifted away from what the drafting
guide (docs/ea/drafting-voice.md) claims.

The measurement is pure Python and costs no tokens. The judgment of
what a drift means, and whether the style guide should change, is
dispatched to the resident pane, which can read the guide and decide.

    python3 style_analysis.py run                    # measure + snapshot
    python3 style_analysis.py run --dispatch         # + hand to resident
    python3 style_analysis.py run --corpus dump.json # offline, no Graph
    python3 style_analysis.py show                   # last report

Audience segmentation is domain-based by default. Per-address overrides
live in ~/.ea/config/style-audiences.json so the mapping is visible and
editable rather than buried in this file:

    {"chair@example.edu": "leadership/peers", ...}

A pause (ea_config.scheduled_pause) holds the run, since its readers are
models: the resident, and the owner's own model for the kept pairs. A paused
run makes no report. It takes the texts of a finished cycle out of the saved
reports and removes the draft copies that are too old, which needs no model,
and notes that the run is owed (HELD_RUN). The first weekly `style_profiles.py
sync` after the pause makes the owed run (run_held). The copies a paused run
leaves are those since the last report, so that run still pairs them.

Mail kept from hosted models. The report folder is resident space and the
resident's hosted session reads the report, so no text of mail kept below
full goes into it. The monthly run is an owner process (the cron) and asks
the one keep decision (style_profiles._Keep: mail_privacy.row_decision for
each sent message, with the keep list and the owner's rules on each of the
draft's recipients; item_context.view for a hosted reader of a lane that
runs on its own, so the owner's `chat_reads` choice, which needs a chat turn
he started, never applies here):
  * a kept pair stays out of `draft_edits.most_edited`; `draft_edits.kept`
    counts it. With a local model set up (an endpoint, a model and its key)
    the owner's own model reads the kept pairs here and its notes go to the
    owner-private KEPT_NOTES, which `show` prints for the owner; without
    one the pairs are only counted;
  * a kept message gives the corpus figures its numbers and its closing
    word alone (`Thanks`, never `Thanks, Lee`), as in the style profiles;
  * each run first sweeps the saved reports: a pair the keep decision keeps
    now comes out, and in a report saved before the decision existed the
    closing lines, which no longer say whose mail they came from, are cut
    to their closing words once (CHECKED_KEY marks a checked report).
In any other process nothing is decided (the resident cannot read the keep
list or the rules) and the report is what it always was.

The before and after texts. `most_edited` holds the full text of the
drafts and of what the owner sent for one harvest cycle: the resident reads
them after this run, and the owner's pass at the start of the next run
takes `drafted` and `sent` out of every saved report (the figures, the
subject and the recipients stay, so the digest still renders). With the
work record on (item_work.py), the owner's run keeps every pair for good
there first, kept mail's included: an `edit` record (where `sent`: the
draft and the sent text as blobs, the thread and rows, the keep level, the
figures, and whether the owner edited the draft in its Send card). A pair
already there is not written again. With the work record off, the texts
go after the cycle and nothing keeps them.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import style_profiles as sp  # noqa: E402
import atomic_io as _atomic  # noqa: E402
import owner_trust as _owner_trust  # noqa: E402
import privacy_rules as _pr  # noqa: E402
import remote_llm as _rl  # noqa: E402
import resident_io as _rio  # noqa: E402

EA_DIR = _owner_trust.ea_dir()
REPORT_DIR = EA_DIR / "state" / "style-analysis"
LATEST = REPORT_DIR / "latest.json"
AUDIENCE_CONFIG = EA_DIR / "config" / "style-audiences.json"

DEFAULT_DAYS = 90
# Below this a segment's rates are noise, so drift is not reported.
MIN_SEGMENT_MESSAGES = 12
# Report a rate change only past this fraction, so ordinary
# month-to-month wobble does not read as a finding.
DRIFT_FRACTION = 0.25

# Mail kept from hosted models (the module's doc). The purpose the keep
# decision is asked for: the resident's check of the drafts against what
# was sent, a lane that runs on its own.
VIEW_PURPOSE = "review"
# On a saved report whose closing figures the owner's pass has checked.
CHECKED_KEY = "keep_checked"
# The local model's notes on the last run's kept pairs, owner-private.
KEPT_NOTES = "style-analysis-kept.json"
# A run with --dispatch that a pause held, owner-private: when it was due.
HELD_RUN = "style-analysis-held.json"
# How many kept pairs the local model reads (as many as most_edited holds),
# how much of each text, and how many notes are kept.
KEPT_PAIRS_READ = 5
KEPT_TEXT_CHARS = 4000
KEPT_LESSONS_MAX = 8
# The texts of a saved pair, which leave the report after one cycle.
PAIR_TEXTS = ("drafted", "sent")
# The figures of a pair the work record keeps beside its texts.
PAIR_FIGURES = ("subject", "to", "sent_at", "revisions", "draft_words", "sent_words",
                "length_change_pct", "overlap_pct")
# How far back the owner's edits in the card are read: a pair's draft was
# captured within draft_capture.RETENTION_DAYS, and edited after that.
CARD_EDIT_DAYS = 62


# ---------------------------------------------------------------------------
# Corpus
# ---------------------------------------------------------------------------

def fetch(days: int = DEFAULT_DAYS) -> list:
    """Sent mail with real bodies.

    Deliberately not `graph.get_sent`, which selects bodyPreview and
    caps every message at 255 characters: the endings would all be
    missing, and endings are half of what this measures.
    """
    import accounts
    graph = accounts.mail()
    cutoff = (datetime.now(timezone.utc)
              - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return graph.graph_get_all("/me/mailfolders/sentitems/messages", {
        "$select": graph.MAIL_FIELDS_FULL,
        "$filter": f"sentDateTime ge {cutoff}",
        "$orderby": "sentDateTime desc",
        "$top": 100,
    })


def _addresses(msg: dict, field: str) -> list:
    out = []
    for r in msg.get(field) or []:
        a = ((r.get("emailAddress") or {}).get("address") or "").lower()
        if a:
            out.append(a)
    return out


def build_rows(msgs: list, keep=None) -> list:
    """One feature row per usable message.

    Shares `style_profiles`' text extraction, so quoted history, Outlook
    disclaimers and Zoom invite boilerplate come out the same way here
    as they do in the per-contact profiles. With `keep` (keep_decision())
    a kept message's closing line is cut to its closing word.
    """
    rows = []
    for m in msgs or []:
        if m.get("isDraft"):
            continue
        to = _addresses(m, "toRecipients")
        if not to or len(to) > sp.MAX_CONVERSATION_RECIPIENTS:
            continue
        body = m.get("body")
        content = body.get("content") if isinstance(body, dict) else ""
        text = sp._own_text(sp._html_to_text(content or ""))
        if len(text.split()) < 5:
            continue
        f = sp._extract_features(text)
        if (keep is not None and f["closing"] != sp.closing_word(f["closing"])
                and not hosted_may_read(keep.message(m))):
            f["closing"] = sp.closing_word(f["closing"])
        rows.append({
            "to": to,
            "sent_at": (m.get("sentDateTime") or "")[:10],
            **f,
        })
    return rows


# ---------------------------------------------------------------------------
# Mail kept from hosted models (the module's doc)
# ---------------------------------------------------------------------------

def keep_decision():
    """The keep decision for this run (style_profiles._Keep, the one the
    style profiles use), or None outside an owner process: the resident
    cannot read the keep list or the owner's rules, so there every message
    reads full, as in the style profiles. A decision that fails reads
    `local`, so a pair is held back rather than shown."""
    return sp._Keep() if sp._owner() else None


def hosted_may_read(level: str) -> bool:
    """True when a hosted reader gets the whole of mail at `level`
    (item_context.view, for a lane that runs on its own: no owner turn)."""
    import item_context
    level = level if level in _pr.LEVELS else "local"
    part = item_context.make_part("outcomes", "drafts", None, keep=level, provenance="mail")
    return item_context.view(part, level, "hosted", VIEW_PURPOSE) == "full"


def pair_level(pair: dict, keep, msg: dict) -> str:
    """The keep level of one draft-vs-sent pair: the sent message's
    (mail_privacy.row_decision: the keep list on any participant, the
    owner's rules, the thread's level), and each of the draft's recipients'
    as the keep list and the rules give that address."""
    level = keep.message(msg)
    for addr in pair.get("to") or []:
        level = _pr.stricter(level, keep.contact(addr))
    return level


def _as_sent(pair: dict, keep) -> dict:
    """A saved pair as the sent message it came from, in the Graph shape
    the keep decision reads: the owner's address, the draft's recipients,
    the subject and the sent text."""
    user = sorted((getattr(keep, "ctx", None) or {}).get("user") or [""])[0]
    return {"id": "", "conversationId": "", "sentDateTime": pair.get("sent_at") or "",
            "subject": pair.get("subject") or "",
            "from": {"emailAddress": {"address": user}},
            "toRecipients": [{"emailAddress": {"address": a}} for a in pair.get("to") or []],
            "body": {"contentType": "text", "content": pair.get("sent") or ""}}


KEPT_PROMPT = """\
Each pair below is an email draft that an assistant wrote for the user, and
the email the user sent in its place. Say what the user changes in the
assistant's drafts, as short lessons the assistant can follow next time:
what the user cuts, adds, softens or rewords, and how the length moves.
Write each lesson in general terms. Do not name a person, a place, a
project or an organization, and do not quote the emails. Answer with JSON
only."""

KEPT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["lessons"],
               "properties": {"lessons": {"type": "array", "items": {"type": "string"}}}}


def read_kept(pairs: list) -> int:
    """Hand the kept pairs, most edited first, to the owner's own model
    here, when one is set up (an endpoint and a model, as the writer's
    switch reads them, and the key), and keep its notes in the
    owner-private KEPT_NOTES. Returns how many pairs it read: 0 with no
    local model or when the call fails, and the pairs are then only
    counted."""
    try:
        import model_routing
        cfg = _rl.config()
        if not (model_routing.local_ready(cfg) and _rl.api_key()):
            return 0
        chosen = pairs[:KEPT_PAIRS_READ]
        text = "\n\n".join(
            f"PAIR {i}\nDRAFT:\n{p['drafted'][:KEPT_TEXT_CHARS]}\n\nSENT:\n{p['sent'][:KEPT_TEXT_CHARS]}"
            for i, p in enumerate(chosen, 1))
        obj, meta = _rl.chat_json([{"role": "system", "content": KEPT_PROMPT},
                                   {"role": "user", "content": text}],
                                  purpose="style-kept-edits", schema=KEPT_SCHEMA, max_tokens=1200, cfg=cfg)
        lessons = [str(x).strip() for x in obj.get("lessons") or [] if str(x).strip()]
        _owner_trust.write_owner_file(_owner_trust.private_dir() / KEPT_NOTES, json.dumps({
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "pairs": len(pairs), "read": len(chosen), "model": meta.get("model") or "",
            "lessons": lessons[:KEPT_LESSONS_MAX]}, indent=2), mode=0o600)
        return len(chosen)
    except Exception as exc:
        print(f"  the kept pairs were not read: {str(exc)[:160]}", file=sys.stderr)
        return 0


def kept_notes() -> dict:
    """The local model's notes on the last run's kept pairs; {} outside an
    owner process or when there are none."""
    if not sp._owner():
        return {}
    try:
        data = json.loads(_owner_trust.read_owner_file(_owner_trust.private_dir() / KEPT_NOTES))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _work_record():
    """item_work when the work record is on in this process, else None."""
    try:
        import item_work
        return item_work if item_work.enabled() else None
    except Exception:
        return None


def _pair_key(pair: dict) -> tuple:
    return (str(pair.get("sent_at") or ""), str(pair.get("subject") or ""))


def card_edited(iw=None) -> set:
    """The draft ids the owner edited in a Send card's Edit window
    (draft_capture.note_owner_edit), from the work record; empty when it is
    off."""
    iw = iw or _work_record()
    if iw is None:
        return set()
    since = iw._now() - timedelta(days=CARD_EDIT_DAYS)
    return {str(r.get("draft_id")) for r in iw.edits(iw.CARD_EDIT, since=since) if r.get("draft_id")}


def kept_pair_keys(iw) -> set:
    """(sent time, subject) of every pair the work record keeps already."""
    return {(str(r.get("sent_at") or ""), str(r.get("subject") or "")) for r in iw.edits(iw.SENT_EDIT)}


def keep_pairs(pairs: list, keep, *, sent: dict | None = None, report: str = "",
               have: set | None = None) -> int:
    """Keep each pair that still has its texts for good in the owner's work
    record (the module's doc), unless a record of it is there already
    (`have`, kept_pair_keys(), which this extends). `sent` maps a sent time
    to the message this run fetched; `report` names the saved report a pair
    comes from. Returns how many were written: 0 in a process that is not
    the owner's or with the work record off."""
    iw = _work_record() if keep is not None else None
    if iw is None:
        return 0
    have = kept_pair_keys(iw) if have is None else have
    rows_of: dict = {}
    if any(p.get("draft_id") for p in pairs):
        try:
            rows_of = iw._drafts_rows()
        except Exception:
            rows_of = {}
    n = 0
    for p in pairs:
        if not isinstance(p, dict) or not any(p.get(k) for k in PAIR_TEXTS) or _pair_key(p) in have:
            continue
        msg = p.get("sent_message") or (sent or {}).get(p.get("sent_at")) or _as_sent(p, keep)
        did = str(p.get("draft_id") or "")
        conv = p.get("conversation_id") or msg.get("conversationId") or ""
        d = iw.item(rows=rows_of.get(did) or [], conv=conv, keep=pair_level(p, keep, msg))
        fields = {k: p.get(k) for k in PAIR_FIGURES}
        if iw.edit(iw.SENT_EDIT, d, p.get("drafted") or "", p.get("sent") or "", draft_id=did,
                   edited_in_card=bool(p.get("edited_in_card")), from_report=report, **fields):
            have.add(_pair_key(p))
            n += 1
    return n


# ---------------------------------------------------------------------------
# Audience
# ---------------------------------------------------------------------------

def load_audiences() -> dict:
    try:
        return {k.lower(): v
                for k, v in json.loads(
                    AUDIENCE_CONFIG.read_text(encoding="utf-8")).items()}
    except Exception:
        return {}


def segment(to: list, overrides: dict, own_domain: str) -> str:
    """Audience label for one message.

    An explicit override wins, so the interesting split inside the
    user's own institution (students vs leadership, who otherwise share
    a domain) survives.
    """
    for addr in to:
        if addr in overrides:
            return overrides[addr]
    for addr in to:
        if addr.endswith((".mil", ".gov")):
            return "government"
        if own_domain and addr.endswith(own_domain):
            return "internal"
        if addr.endswith((".edu", ".ac.uk")):
            return "external academic"
        if addr.endswith(("gmail.com", "outlook.com", "yahoo.com",
                          "icloud.com", "hotmail.com")):
            return "personal"
        if addr.endswith(".com"):
            return "industry"
    return "other"


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------

def _rates(rows: list) -> dict:
    words = sorted(r["words"] for r in rows)
    total = sum(words) or 1
    n = len(rows)
    bare = sum(1 for r in rows if not r["closing"])

    def per_1k(field):
        return round(1000 * sum(r[field] for r in rows) / total, 2)

    return {
        "messages": n,
        "words": total,
        "median_words": words[n // 2],
        "p90_words": words[min(n - 1, int(0.9 * n))],
        "max_words": words[-1],
        "bare_sign_off_pct": round(100 * bare / n),
        "hedges_per_1k": per_1k("hedges"),
        "questions_per_1k": per_1k("questions"),
        "exclamations_per_1k": per_1k("exclamations"),
    }


def analyze(rows: list, own_domain: str) -> dict:
    if not rows:
        return {"messages": 0}
    overrides = load_audiences()
    by = defaultdict(list)
    for r in rows:
        by[segment(r["to"], overrides, own_domain)].append(r)

    dates = sorted(r["sent_at"] for r in rows if r["sent_at"])
    # Em-dashes are a standing rule in CLAUDE.md, so the rule should be
    # re-checked against the corpus rather than asserted from memory.
    # Split out pasted content: markdown in an email means the text came
    # from a document or a model, and its punctuation is not the user's hand.
    true_rows = [r for r in rows if r.get("true_em_dashes")]
    hyphen_rows = [r for r in rows if r.get("double_hyphens")]
    report = {
        "generated_at": datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"),
        "window": {"from": dates[0] if dates else "",
                   "to": dates[-1] if dates else ""},
        "overall": _rates(rows),
        "greetings": dict(Counter(
            r["greeting"] for r in rows if r["greeting"]).most_common(5)),
        "closings": dict(Counter(
            r["closing"] for r in rows if r["closing"]).most_common(5)),
        "em_dashes": {
            "corpus_messages": len(rows),
            "true_em_dash": {
                "occurrences": sum(r["true_em_dashes"] for r in true_rows),
                "messages": len(true_rows),
                "in_pasted_markdown": sum(1 for r in true_rows
                                          if r.get("pasted_markdown")),
                "typed_by_hand": sum(1 for r in true_rows
                                     if not r.get("pasted_markdown")),
            },
            "double_hyphen": {
                "occurrences": sum(r["double_hyphens"] for r in hyphen_rows),
                "messages": len(hyphen_rows),
                "in_pasted_markdown": sum(1 for r in hyphen_rows
                                          if r.get("pasted_markdown")),
                "typed_by_hand": sum(1 for r in hyphen_rows
                                     if not r.get("pasted_markdown")),
            },
        },
        "length_bands": {},
        "segments": {},
    }
    for lo, hi, name in ((0, 25, "one_liner"), (25, 75, "short"),
                         (75, 175, "medium"), (175, 10 ** 9, "long")):
        k = [r for r in rows if lo <= r["words"] < hi]
        report["length_bands"][name] = {
            "n": len(k), "pct": round(100 * len(k) / len(rows))}
    for name, seg_rows in sorted(by.items(), key=lambda x: -len(x[1])):
        report["segments"][name] = _rates(seg_rows)
    return report


# ---------------------------------------------------------------------------
# Drift
# ---------------------------------------------------------------------------

_TRACKED = ("median_words", "p90_words", "bare_sign_off_pct",
            "hedges_per_1k", "questions_per_1k", "exclamations_per_1k")


def drift(current: dict, previous: dict) -> list:
    """Changes worth a human's attention, and nothing else.

    A monthly report that lists every number invites being skimmed, so
    only movement past DRIFT_FRACTION on a segment with enough messages
    to mean anything is returned.
    """
    if not previous or not previous.get("overall"):
        return []
    out = []
    scopes = [("overall", current.get("overall", {}),
               previous.get("overall", {}))]
    for name, cur in (current.get("segments") or {}).items():
        prev = (previous.get("segments") or {}).get(name)
        if prev:
            scopes.append((name, cur, prev))
    for scope, cur, prev in scopes:
        if min(cur.get("messages", 0),
               prev.get("messages", 0)) < MIN_SEGMENT_MESSAGES:
            continue
        for field in _TRACKED:
            a, b = prev.get(field), cur.get(field)
            if not isinstance(a, (int, float)) or not a:
                continue
            if not isinstance(b, (int, float)):
                continue
            change = (b - a) / a
            if abs(change) >= DRIFT_FRACTION:
                out.append({
                    "scope": scope, "field": field,
                    "was": a, "now": b,
                    "change_pct": round(100 * change),
                })
    return sorted(out, key=lambda d: -abs(d["change_pct"]))


# ---------------------------------------------------------------------------
# Persistence + rendering
# ---------------------------------------------------------------------------

def _resident_space(path: Path) -> bool:
    """True when this is an owner process (the monthly cron) and `path`
    lies in resident space (the EA tree as resolved, or the resident's
    home). A path of the owner's own, or any path in another process, is
    reached directly."""
    if not _rio.is_owner():
        return False
    parent = os.path.realpath(Path(path).parent)
    roots = [os.path.realpath(_owner_trust.ea_dir())]
    home = os.path.expanduser(f"~{_rio.RESIDENT_USER}")
    if not home.startswith("~"):
        roots.append(os.path.realpath(home))
    return any(parent == r or parent.startswith(r.rstrip(os.sep) + os.sep) for r in roots)


def _write_report(target: Path, text: str) -> None:
    """One report file. The report directory is resident space (the
    resident pane reads the report), so an owner process writes it with
    the resident's access and never creates the directory itself;
    elsewhere the write is an atomic replace."""
    if _resident_space(target):
        if not _rio.replace_text(target, text, mode=0o664):
            raise OSError(f"could not write {target}")
    else:
        _atomic.write_text(target, text, mode=0o664)


def _read_report(path: Path) -> str | None:
    """One report file's text, read by an owner process with the
    resident's access (resident_io, which refuses a link at the name)."""
    if _resident_space(path):
        return _rio.read_text(path)
    return path.read_text(encoding="utf-8")


def save(report: dict) -> Path:
    """Write the month's snapshot and latest.json (_write_report)."""
    stamp = (report.get("window", {}).get("to") or "")[:7] or "unknown"
    path = REPORT_DIR / f"{stamp}.json"
    text = json.dumps(report, indent=2)
    for target in (path, LATEST):
        _write_report(target, text)
    return path


def load_previous() -> dict:
    """The last report. It feeds the drift digest the resident reads, so an
    owner process reads it with the resident's access; anything but a JSON
    object is no report."""
    try:
        text = _read_report(LATEST)
        data = json.loads(text) if text else {}
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _report_files() -> list:
    """The saved reports: the regular *.json files of the report folder,
    listed with the resident's access in an owner process."""
    if _resident_space(LATEST):
        names = [n for kind, n in (_rio.list_dir(REPORT_DIR) or []) if kind == "f"]
    else:
        try:
            names = [p.name for p in REPORT_DIR.iterdir() if p.is_file() and not p.is_symlink()]
        except OSError:
            names = []
    return [REPORT_DIR / n for n in sorted(names) if n.endswith(".json")]


def sweep(keep, msgs: list = ()) -> dict:
    """Take out of the saved reports what mail kept from hosted models put
    there, and the texts of the pairs whose cycle is over (the module's
    doc), in an owner process with `keep` (keep_decision()). With the work
    record on, each pair that still has its texts is kept there first. A
    pair the decision keeps now comes out, judged with its sent message
    when this run fetched it, else with what the pair holds, and
    `draft_edits.kept` counts it; the pairs that stay lose `drafted` and
    `sent`. A report not checked before (no CHECKED_KEY) has its closing
    lines cut to their closing words once. Returns the counts: reports
    rewritten, pairs, closing lines and pairs' texts taken out, pairs
    written to the work record, reports that could not be rewritten."""
    sent = {m.get("sentDateTime"): m for m in msgs or [] if m.get("sentDateTime")}
    counts = {"reports": 0, "pairs": 0, "closings": 0, "texts": 0, "work_record": 0, "failed": 0}
    iw = _work_record()
    have = kept_pair_keys(iw) if iw is not None else set()
    for path in _report_files():
        try:
            data = json.loads(_read_report(path) or "")
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        changed = False
        edits = data.get("draft_edits")
        if isinstance(edits, dict) and isinstance(edits.get("most_edited"), list):
            # kept for good owner-side first, kept mail's too, then judged
            counts["work_record"] += keep_pairs(edits["most_edited"], keep, sent=sent, report=path.name,
                                                have=have)
            stay = [p for p in edits["most_edited"] if isinstance(p, dict) and hosted_may_read(
                pair_level(p, keep, sent.get(p.get("sent_at")) or _as_sent(p, keep)))]
            gone = len(edits["most_edited"]) - len(stay)
            if gone:
                edits["most_edited"] = stay
                edits["kept"] = int(edits.get("kept") or 0) + gone
                counts["pairs"] += gone
                changed = True
            # one cycle is over: the texts leave, the figures stay
            for p in stay:
                if any(k in p for k in PAIR_TEXTS):
                    for k in PAIR_TEXTS:
                        p.pop(k, None)
                    counts["texts"] += 1
                    changed = True
        if not data.get(CHECKED_KEY):
            closings = data.get("closings")
            if isinstance(closings, dict):
                words = Counter()
                for line, n in closings.items():
                    word = sp.closing_word(str(line))
                    if word:
                        words[word] += n if isinstance(n, int) else 0
                    counts["closings"] += word != line
                data["closings"] = dict(words.most_common())
            data[CHECKED_KEY] = True
            changed = True
        if changed:
            try:
                _write_report(path, json.dumps(data, indent=2))
                counts["reports"] += 1
            except OSError as exc:
                print(f"  {path.name}: not rewritten: {exc}", file=sys.stderr)
                counts["failed"] += 1
    return counts


def render(report: dict, changes: list) -> str:
    o = report.get("overall", {})
    w = report.get("window", {})
    d = report.get("em_dashes") or {}
    lines = [
        f"*Voice measurement* {w.get('from','?')} to {w.get('to','?')} "
        f"({o.get('messages',0)} emails, {o.get('words',0)} words)",
        f"median {o.get('median_words')}w | p90 {o.get('p90_words')}w | "
        f"bare sign-off {o.get('bare_sign_off_pct')}% | "
        f"hedges {o.get('hedges_per_1k')}/1k",
        f"em-dash: {(d.get('true_em_dash') or {}).get('occurrences', 0)}"
        f" in {(d.get('true_em_dash') or {}).get('messages', 0)}"
        f"/{d.get('corpus_messages', 0)} msgs "
        f"({(d.get('true_em_dash') or {}).get('in_pasted_markdown', 0)} pasted)"
        f" | double hyphen: "
        f"{(d.get('double_hyphen') or {}).get('occurrences', 0)} in "
        f"{(d.get('double_hyphen') or {}).get('messages', 0)} msgs",
        "",
        "Segment            n   med  p90  hedge/1k  excl/1k  bare%",
    ]
    for name, s in (report.get("segments") or {}).items():
        lines.append(f"{name[:18]:18s} {s['messages']:3d} {s['median_words']:5d} "
                     f"{s['p90_words']:4d} {s['hedges_per_1k']:9.2f} "
                     f"{s['exclamations_per_1k']:8.2f} "
                     f"{s['bare_sign_off_pct']:5d}%")
    if changes:
        lines += ["", f"*Drift since last run* ({len(changes)}):"]
        for c in changes[:10]:
            lines.append(f"  {c['scope']} {c['field']}: "
                         f"{c['was']} -> {c['now']} ({c['change_pct']:+d}%)")
    else:
        lines += ["", "No drift past threshold since the last run."]

    edits = report.get("draft_edits") or {}
    if edits.get("pairs"):
        lines += ["", f"*Draft vs sent*: {edits['pairs']} pairs, "
                      f"{edits.get('untouched', 0)} sent unedited, "
                      f"median length change "
                      f"{edits.get('median_length_change_pct', 0):+d}%"]
        for p in (edits.get("most_edited") or [])[:3]:
            lines.append(f"  {p['subject'][:48]:48s} "
                         f"{p['draft_words']}w -> {p['sent_words']}w "
                         f"({p['overlap_pct']}% kept)")
        if edits.get("kept"):
            lines.append(kept_line(edits["kept"], edits.get("kept_local") or 0))
    return "\n".join(lines)


def kept_line(kept: int, read: int) -> str:
    """The digest's line on the pairs left out of the report."""
    one = kept == 1
    line = (f"  {kept} {'pair is' if one else 'pairs are'} left out: "
            f"{'its' if one else 'their'} mail is kept away from hosted models.")
    if read:
        return line + f" Your own model read {read}; its notes stay on this computer."
    return line + " No model of your own read them."


RESIDENT_PROMPT = """\
[style-analysis] Monthly voice measurement finished. It is a background
task, so finish whatever is in front of you first.

Report: {path}
Digest:
{digest}

Read the report, then compare it against the "Measured from sent mail"
section of ~/ea-system/docs/ea/drafting-voice.md. Those figures were
written from an earlier window and go stale.

`draft_edits.most_edited` in the report holds the full before/after text
of the drafts the user changed most before sending. Read those first. Corpus
rates say how the user writes; these say what the user takes OUT of what we write,
which is the thing the guide keeps getting wrong. They are kept for one
month only: this run purged the rest, and the next run takes these texts
out of the report, so anything you do not draw out of them now is gone.
`edited_in_card` marks a draft the user changed in its Send card before
sending. `draft_edits.kept` counts pairs left out of the report
because their mail is kept away from hosted models; do not look for them.

Post a short note to the EA Slack channel: which figures still hold,
which have moved, and for anything that moved, whether it looks durable
or like a one-month artifact. Quote the specific line of the guide that
is now wrong and the number it should read.

Do NOT try to edit the guide. The source tree is read-only to you by
design, so the note IS the deliverable: the owner applies it from the
owner's own session.
"""


def _readable_path(path: Path) -> str:
    """Path as the resident can reach it.

    It runs as ea-bot, which cannot traverse the owner's home, and this
    module usually runs from cron as the owner, where EA_DIR resolves
    through the owner's symlink. `~/.ea/...` is correct for both.
    """
    text = str(path)
    for prefix in (str(EA_DIR), str(Path.home() / ".ea"), "/home/ea-bot/.ea"):
        if text.startswith(prefix):
            return "~/.ea" + text[len(prefix):]
    return text


REPORT_FILE = EA_DIR / "state" / "reports" / "style-analysis-latest.md"


def _has_chat() -> bool:
    """False for a mode with no chat (the reviewer): its reports are files.
    An unreadable config counts as a chat, today's order."""
    try:
        import ea_config
        return bool(ea_config.PROFILE_FEATURES[ea_config.get_profile()]["chat"])
    except Exception:
        return True


def _deliver_as_report(digest: str) -> str:
    """A mode with no chat gets the digest as a report file, written as
    `save` writes its report, and a phone push when push.json exists (a
    failed push never fails the run). The digest holds no text of mail
    kept from hosted models."""
    try:
        _write_report(REPORT_FILE, digest.rstrip() + "\n")
    except Exception as exc:
        print(f"  report file failed: {exc}", file=sys.stderr)
        return "undelivered"
    try:
        import push_notify
        push_notify.push("style-analysis", digest)
    except Exception as exc:
        print(f"  push failed: {exc}", file=sys.stderr)
    return "report-file"


def dispatch(report_path: Path, digest: str) -> str:
    """Hand the interpretation to the resident pane; a mode with no chat
    gets a report file instead (_deliver_as_report).

    Falls back to posting the digest directly: the measurement already
    cost a Graph fetch, and a report nobody sees is worse than one
    without commentary.
    """
    if not _has_chat():
        return _deliver_as_report(digest)
    text = RESIDENT_PROMPT.format(path=_readable_path(report_path),
                                  digest=digest)
    try:
        import resident_bridge
        if resident_bridge.enabled():
            if not resident_bridge.pane_alive():
                os.system(f"{resident_bridge.PANE_SCRIPT} ensure "
                          ">/dev/null 2>&1")
            if resident_bridge.send(text):
                return "dispatched"
    except Exception as exc:
        print(f"  resident dispatch failed: {exc}", file=sys.stderr)
    try:
        import chat_alerts
        chat_alerts.post_to_chat("ea-assistant", digest)
        return "posted-direct"
    except Exception as exc:
        print(f"  slack post failed: {exc}", file=sys.stderr)
    return "undelivered"


def harvest_edits(msgs: list, keep=None) -> dict:
    """Pair EA drafts against what the user actually sent, then purge.

    This is the only signal that shows what the user *changed* rather than
    what the user writes, so the pairs are the most valuable thing in the
    report. They are also a shadow copy of outgoing mail, so in the
    resident's space they live exactly one harvest cycle and no longer:
    the next run's sweep takes their texts out of this report. With the
    work record on, the owner's run keeps every pair there for good
    (keep_pairs): `in_work_record` counts what this run wrote, and
    `edited_in_card` counts the pairs whose draft the owner edited in its
    Send card (each such pair in `most_edited` is marked too).

    With `keep` (keep_decision()) a pair whose mail is kept below full
    stays out of `most_edited` (the module's doc): `kept` counts those
    pairs and `kept_local` says how many the local model read. The
    numbers (pairs, untouched, the median change) cover every pair.
    """
    try:
        import draft_capture
    except Exception:
        return {}
    try:
        pairs = draft_capture.pair_with_sent(msgs)
    except Exception as exc:
        print(f"  draft pairing failed: {exc}", file=sys.stderr)
        pairs = []
    card = card_edited() if keep is not None else set()
    for p in pairs:
        if p.get("draft_id") and p["draft_id"] in card:
            p["edited_in_card"] = True
    shown, held = pairs, []
    if keep is not None:
        shown = []
        for p in pairs:
            (shown if hosted_may_read(pair_level(p, keep, p["sent_message"])) else held).append(p)
    summary = {"pairs": len(pairs)}
    if pairs:
        summary["median_length_change_pct"] = int(statistics.median(
            [p["length_change_pct"] for p in pairs]))
        summary["untouched"] = sum(1 for p in pairs
                                   if p["overlap_pct"] >= 98)
        # Most-edited first: those are the ones worth reading.
        summary["most_edited"] = [
            {**{k: p[k] for k in ("subject", "to", "sent_at", "revisions",
                                  "draft_words", "sent_words",
                                  "length_change_pct", "overlap_pct",
                                  "drafted", "sent")},
             **({"edited_in_card": True} if p.get("edited_in_card") else {})}
            for p in shown[:5]]
        edited = sum(1 for p in pairs if p.get("edited_in_card"))
        if edited:
            summary["edited_in_card"] = edited
    if held:
        summary["kept"] = len(held)
        summary["kept_local"] = read_kept(held)
    written = keep_pairs(pairs, keep)
    if written:
        summary["in_work_record"] = written
    try:
        summary["purged"] = draft_capture.purge()
    except Exception:
        pass
    return summary


def _held_run() -> Path:
    return _owner_trust.private_dir() / HELD_RUN


def _paused_run(args) -> None:
    """The part of a run that a pause does not hold (the module's doc)."""
    if args.dispatch:
        try:
            _owner_trust.write_owner_file(_held_run(), json.dumps({
                "due": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}), mode=0o600)
        except Exception as exc:
            print(f"  the held run was not noted: {str(exc)[:160]}", file=sys.stderr)
    keep = keep_decision()
    if keep is not None:
        try:
            msgs = json.loads(Path(args.corpus).read_text(encoding="utf-8")) if args.corpus else fetch(args.days)
        except Exception as exc:    # the pairs are then judged with what they hold
            print(f"  Sent Items was not read: {str(exc)[:160]}", file=sys.stderr)
            msgs = []
        print(json.dumps({"swept": sweep(keep, msgs)}))
    import draft_capture
    draft_capture.purge()


def run_held() -> int:
    """Make the run a pause held, once nothing is paused; the exit code.
    Called by the weekly `style_profiles.py sync`. The note goes when the
    report is saved, so a run that fails before that is tried again a week
    later. A report that is saved and not delivered is not measured again, as
    in a month with no pause: a second run would compare it with itself and
    has its draft pairs no more. `show` prints it."""
    if not _held_run().exists():
        return 0
    import ea_config
    stop = ea_config.pause_exit("style_analysis")
    if stop is not None:
        return stop
    return cmd_run(argparse.Namespace(days=DEFAULT_DAYS, dispatch=True, corpus=None, own_domain=None))


def cmd_run(args) -> int:
    import ea_config
    stop = ea_config.pause_exit("style_analysis")
    if stop is not None:
        _paused_run(args)
        return stop
    if args.corpus:
        msgs = json.loads(Path(args.corpus).read_text(encoding="utf-8"))
    else:
        msgs = fetch(args.days)
    keep = keep_decision()
    swept = sweep(keep, msgs) if keep is not None else None
    rows = build_rows(msgs, keep)
    if not rows:
        print(json.dumps({"error": "no usable messages",
                          "fetched": len(msgs)}))
        return 1
    previous = load_previous()
    if not args.own_domain:
        import institution
        args.own_domain = institution.own_domain()
    report = analyze(rows, args.own_domain)
    if keep is not None:
        report[CHECKED_KEY] = True
    changes = drift(report, previous)
    report["drift"] = changes
    report["draft_edits"] = harvest_edits(msgs, keep)
    path = save(report)
    digest = render(report, changes)
    result = {"messages": report["overall"]["messages"],
              "report": str(path), "drift": len(changes),
              "draft_pairs": report["draft_edits"].get("pairs", 0)}
    if keep is not None:
        result["kept_pairs"] = report["draft_edits"].get("kept", 0)
        result["kept_read_locally"] = report["draft_edits"].get("kept_local", 0)
        result["swept"] = swept
    if args.dispatch:
        result["delivery"] = dispatch(path, digest)
        _held_run().unlink(missing_ok=True)
    else:
        print(digest, file=sys.stderr)
    print(json.dumps(result))
    return 0


def cmd_show(args) -> int:
    report = load_previous()
    if not report:
        print(json.dumps({"error": "no report yet"}))
        return 1
    print(render(report, report.get("drift") or []))
    notes = kept_notes()
    if notes.get("lessons"):
        print(f"\nYour own model on {notes.get('read', 0)} of the {notes.get('pairs', 0)} pairs "
              f"kept away from hosted models ({str(notes.get('generated_at') or '')[:10]}):")
        for lesson in notes["lessons"]:
            print(f"  - {lesson}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="measure, snapshot, optionally dispatch")
    p.add_argument("--days", type=int, default=DEFAULT_DAYS)
    p.add_argument("--dispatch", action="store_true",
                   help="hand the report to the resident pane")
    p.add_argument("--corpus", help="read messages from a JSON dump")
    p.add_argument("--own-domain", default=None,
                   help="the user's own mail domain (default: from the profile)")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("show", help="print the last report")
    p.set_defaults(fn=cmd_show)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
