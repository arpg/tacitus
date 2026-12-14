#!/usr/bin/env python3
"""The project link at intake: a new ledger row gets its project soon
after it is made, as an annotation only.

The rule, first match wins (measured on one mailbox's six weeks; the
numbers are in docs/llm-lanes.md, section 2.19):

  1. today's placement (ledger_reconcile.place_row): the mail tagger's
     project call on the row's mail when the row's words show a trace of
     it, else the one active project the words name clearly;
  2. else the tagger's call, when that active project is also the top
     project by word similarity (Words: the row's mail record against
     each project's own words, cosine WORDS_CUT or more);
  3. else no project, the default.

What a link changes: where a project tag already shows (the row, Today's
tag, the room slices, a drafting turn's item block, the nightly
reconcile's groups). What it never changes: what closes, merges, ranks,
drafts or is hidden. A link this rule makes is a guess
(project_store.guessed_links): the closure signal on a project's people,
the merge scan and This week read only the firm links; the words below
never learn from a guess; and the nightly reconcile makes a guess firm
only where today's placement makes the same link, as it always did
(ledger_reconcile.groups). The rule links only a row with no link and no
loose mark, so the owner's or the assistant's link always wins and is
never overwritten; a link either of them makes later replaces the guess
(project_store.link_ledger).

Every link the rule makes writes one `linked` ledger event (actor
ACTOR, evidence {"project", "source": "intake", "by", "score"}), so a
later measurement knows when and why each link was made.

Where it runs: in an owner process, after each preprocessor run (every
run-agent.sh job: the intake check, the briefings, the checks) and at
the end of the nightly reconcile, over the core rows made in the last
WINDOW, whatever their status. A row made and closed between two nightly
runs is placed too.

Privacy: code only, no model call. The tagger's call is the one the
tagger already made (the local model tags kept mail); the words are
counted here from the project store and the record index the local
model wrote. Nothing goes to a hosted model, and a link carries only a
project id.

Switch: `"project_link": "off"` in the owner-private remote-llm.json
turns it off; it is on otherwise (remote_llm.config).

    project_intake.py run [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ACTOR = "code:intake"    # code:, so the link is no work on the row (item_change.is_work)
SOURCE = "intake"
WINDOW = timedelta(days=4)
WORDS_CUT = 0.1
LOG_NAME = "project-intake.log"

# The words: three letters or more, starting with a letter, less the
# stop list of the Glasgow Information Retrieval Group as scikit-learn
# ships it (the measurement's own).
WORD = re.compile(r"[a-z][a-z0-9\-]{2,}")
STOP = frozenset("""
a about above across after afterwards again against all almost alone along already also
although always am among amongst amoungst amount an and another any anyhow anyone anything
anyway anywhere are around as at back be became because become becomes becoming been before
beforehand behind being below beside besides between beyond bill both bottom but by call can
cannot cant co con could couldnt cry de describe detail do done down due during each eg eight
either eleven else elsewhere empty enough etc even ever every everyone everything everywhere
except few fifteen fifty fill find fire first five for former formerly forty found four from
front full further get give go had has hasnt have he hence her here hereafter hereby herein
hereupon hers herself him himself his how however hundred i ie if in inc indeed interest into
is it its itself keep last latter latterly least less ltd made many may me meanwhile might
mill mine more moreover most mostly move much must my myself name namely neither never
nevertheless next nine no nobody none noone nor not nothing now nowhere of off often on once
one only onto or other others otherwise our ours ourselves out over own part per perhaps
please put rather re same see seem seemed seeming seems serious several she should show side
since sincere six sixty so some somehow someone something sometime sometimes somewhere still
such system take ten than that the their them themselves then thence there thereafter thereby
therefore therein thereupon these they thick thin third this those though three through
throughout thru thus to together too top toward towards twelve twenty two un under until up
upon us very via was we well were what whatever when whence whenever where whereafter whereas
whereby wherein whereupon wherever whether which while whither who whoever whole whom whose
why will with within without would yet you your yours yourself yourselves
""".split())

FAR = datetime(2000, 1, 1, tzinfo=timezone.utc).timestamp()


def tokens(text: str) -> list[str]:
    return [w for w in WORD.findall((text or "").lower()) if w not in STOP]


def epoch(value) -> float | None:
    """Epoch seconds from an ISO time (a naive one is UTC); None when it is
    not one."""
    s = str(value or "").strip().replace(" ", "T")
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.fromisoformat(s[:19])
        except ValueError:
            return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


# ── the words ─────────────────────────────────────────────────────────

class Words:
    """Each project's words as one TF-IDF vector: the sum of its documents'
    sublinear term counts, log-damped, times the idf over every document
    given. `scores` is the cosine of a text against each project.

    `docs` are (epoch seconds, project, text). With `upto` None every
    document counts at once; otherwise only those before `upto`, and
    `advance(t)` takes in the ones before t (a backtest walks forward in
    time; the idf stays the one over all documents)."""

    def __init__(self, docs, *, upto: float | None = None):
        rows = []
        df: Counter = Counter()
        for t, pid, text in docs:
            counts = Counter(tokens(text))
            df.update(counts.keys())
            rows.append((float(t), str(pid), counts))
        n = len(rows)
        self.idf = {w: math.log((n + 1) / (k + 1)) + 1 for w, k in df.items()}
        rows.sort(key=lambda r: r[0])
        self._docs = rows
        self._next = 0
        self.sums: dict[str, dict[str, float]] = {}
        self.norm2: dict[str, float] = {}
        self.advance(math.inf if upto is None else upto)

    def advance(self, t: float) -> None:
        while self._next < len(self._docs) and self._docs[self._next][0] < t:
            _, pid, counts = self._docs[self._next]
            self._next += 1
            s = self.sums.setdefault(pid, {})
            n2 = self.norm2.get(pid, 0.0)
            for w, k in counts.items():
                old = s.get(w, 0.0)
                new = old + 1 + math.log(k)
                idf = self.idf[w]
                n2 += (math.log1p(new) * idf) ** 2 - (math.log1p(old) * idf) ** 2
                s[w] = new
            self.norm2[pid] = n2

    def scores(self, text: str) -> list[tuple[float, str]]:
        """[(cosine, project)], best first, the ones above 0 only."""
        counts = Counter(w for w in tokens(text) if w in self.idf)
        q = {w: (1 + math.log(k)) * self.idf[w] for w, k in counts.items()}
        qn = math.sqrt(sum(v * v for v in q.values()))
        if not qn:
            return []
        out = []
        for pid, s in self.sums.items():
            dot = sum(math.log1p(s[w]) * self.idf[w] * v for w, v in q.items() if w in s)
            if dot > 0:
                norm = math.sqrt(max(self.norm2.get(pid, 0.0), 0.0)) or 1.0
                out.append((dot / qn / norm, pid))
        out.sort(reverse=True)
        return out

    def top(self, text: str) -> tuple[str, float] | None:
        got = self.scores(text)
        return (got[0][1], got[0][0]) if got else None


def build_docs(*, projects=(), journal=(), filed=(), links=(), records=None) -> list:
    """The documents each project's words are made of, with the time each
    became known:

      projects  (created, id, name, aliases, summary): its id's words, name,
                aliases and summary, from its creation;
      journal   (time, project, text): each journal entry;
      filed     (time, project, conversation, subject, gist): each filed
                message, and its conversation's records (below);
      links     (time linked, project, row id, conversation, row made,
                description): a linked row's title from the later of the
                two times, and its conversation's records;
      records   {conversation: [(received, subject, summary)]}: the local
                model's record of each message of a linked or filed
                conversation, from the later of its arrival and the first
                link there.

    A linked row with no conversation adds nothing."""
    records = records or {}
    docs = []
    for created, pid, name, aliases, summary in projects:
        docs.append((created or FAR, pid,
                     " ".join([pid.replace("-", " "), name or "", aliases or "", summary or ""])))
    for t, pid, text in journal:
        if t:
            docs.append((t, pid, text or ""))
    by_conv: dict[str, list] = {}
    for t, pid, conv, subject, gist in filed:
        if t:
            docs.append((t, pid, f"{subject or ''} {gist or ''}"))
            if conv:
                by_conv.setdefault(conv, []).append((t, pid, None, None, ""))
    for t, pid, rid, conv, made, desc in links:
        if conv and t:
            by_conv.setdefault(conv, []).append((t, pid, rid, made, desc))
    for conv, lst in by_conv.items():
        first: dict[str, float] = {}
        for t, pid, rid, made, desc in lst:
            if rid is not None and made is not None:
                docs.append((max(t, made), pid, desc or ""))
            first[pid] = min(first.get(pid, t), t)
        for pid, t in first.items():
            for received, subject, summary in records.get(conv) or ():
                if received:
                    docs.append((max(t, received), pid, f"{subject or ''} {summary or ''}"))
    return docs


def _record_text(rec: dict | None) -> tuple[str, str, str] | None:
    res = (rec or {}).get("result")
    if not isinstance(res, dict):
        return None
    return str(rec.get("subject") or ""), str(res.get("summary") or ""), str(res.get("ask") or "")


def store_docs(conn, index: dict | None, *, guessed: set | None = None) -> list:
    """build_docs over the project store and the record index: every
    project (a closed one too, so its words can still beat another's), its
    journal, its filed messages and its firm links. A guess of this rule
    never feeds the words it is judged by (guessed: project_store's
    guessed_links)."""
    import project_store
    guessed = project_store.guessed_links(conn) if guessed is None else guessed
    projects = [(epoch(r[4]), r[0], r[1], r[2], r[3]) for r in conn.execute(
        "SELECT id, name, aliases, summary, created_at FROM projects")]
    journal = [(epoch(r[1]), r[0], r[2]) for r in conn.execute(
        "SELECT project_id, ts, text FROM project_events")]
    filed = [(epoch(r[4]), r[0], r[1] or "", r[2], r[3]) for r in conn.execute(
        "SELECT project_id, conversation_id, subject, gist, filed_at FROM project_messages")]
    linked_at: dict = {}
    try:
        for entry_id, ts, ev in conn.execute(
                "SELECT entry_id, ts, evidence FROM ledger_events WHERE kind='linked' ORDER BY seq"):
            p = _evidence(ev).get("project")
            if p:
                linked_at.setdefault((entry_id, p), epoch(ts))
    except sqlite3.Error:
        pass
    links = []
    for pid, lid, desc, conv, made, meta in conn.execute(
            "SELECT pl.project_id, pl.ledger_id, l.description, l.conversation_id, l.created_at, "
            "l.metadata FROM project_ledger pl JOIN ledger l ON l.id = pl.ledger_id"):
        if (lid, pid) in guessed:
            continue
        conv = conv or _brief_conv(meta)
        t_made = epoch(made) or FAR
        links.append((linked_at.get((lid, pid)) or t_made, pid, lid, conv, t_made, desc or ""))
    convs = {x[3] for x in links if x[3]} | {x[2] for x in filed if x[2]}
    records = {}
    for conv in convs:
        got = []
        for rec in ((index or {}).get("by_conv") or {}).get(conv) or ():
            res = rec.get("result") if isinstance(rec.get("result"), dict) else {}
            got.append((epoch(rec.get("received")), str(rec.get("subject") or ""),
                        str(res.get("summary") or "")))
        records[conv] = got
    return build_docs(projects=projects, journal=journal, filed=filed, links=links, records=records)


def _evidence(raw) -> dict:
    try:
        ev = raw if isinstance(raw, dict) else json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return ev if isinstance(ev, dict) else {}


def _brief_conv(meta) -> str:
    m = _evidence(meta)
    tb = m.get("thread_brief") if isinstance(m.get("thread_brief"), dict) else {}
    return str(tb.get("conversation_id") or "")


def row_text(row: dict, index: dict | None) -> str:
    """The words a row is compared by: its mail's record (subject, summary
    and ask, the local model's), else its thread brief's subject and its
    title."""
    rec = ((index or {}).get("by_id") or {}).get(row.get("source_message_id") or "")
    txt = _record_text(rec)
    if txt:
        return " ".join(txt)
    meta = row.get("metadata")
    m = meta if isinstance(meta, dict) else _evidence(meta)
    tb = m.get("thread_brief") if isinstance(m.get("thread_brief"), dict) else {}
    return " ".join([str(tb.get("subject") or ""), str(row.get("description") or "")])


# ── the rule ──────────────────────────────────────────────────────────

def decide(*, placed: str, call: str | None, top: tuple[str, float] | None,
           eligible) -> dict:
    """The rule on one row's evidence: {"project", "by", "score"}, or {}
    for no project. `placed` is today's placement ('' when it places
    nothing), `call` the tagger's call (None when it made none, '' when it
    named no project), `top` the words' best project and its cosine,
    `eligible` the projects a guess may name (the active ones)."""
    if placed:
        return {"project": placed, "by": "placement"}
    if call and call in eligible and top and top[0] == call and top[1] >= WORDS_CUT:
        return {"project": call, "by": "agreement", "score": round(top[1], 3)}
    return {}


class Evidence:
    """What the rule reads, loaded once per pass: the projects, the
    tagger's calls, the record index and the words (built on first use:
    a pass with no row to place reads none of it)."""

    def __init__(self, conn, *, votes: dict | None = None, index: dict | None = None,
                 words: Words | None = None):
        import ledger_reconcile
        self.conn = conn
        self.projects = ledger_reconcile.project_map(conn)[0]
        self.votes = votes if votes is not None else ledger_reconcile.tagger_votes(self.projects)
        self._index = index
        self._words = words

    @property
    def index(self) -> dict:
        if self._index is None:
            import mail_privacy
            self._index = mail_privacy.load_index()
        return self._index

    @property
    def words(self) -> Words:
        if self._words is None:
            self._words = Words(store_docs(self.conn, self.index))
        return self._words

    @property
    def active(self) -> set:
        return {p for p, v in self.projects.items() if v.get("status") == "active"}


def place(row: dict, ev: Evidence) -> dict:
    """The rule on one row (decide), reading today's placement, the
    tagger's call and the words."""
    import ledger_reconcile
    import mail_tagger
    placed = ledger_reconcile.place_row(row, ev.conn, ev.projects, ev.votes)
    call = mail_tagger.call_for(ev.votes, row.get("source_message_id") or "",
                                row.get("conversation_id") or "")
    top = None
    if not placed and call and call in ev.active:
        top = ev.words.top(row_text(row, ev.index))
    return decide(placed=placed, call=call, top=top, eligible=ev.active)


def candidates(conn, *, now: datetime, window: timedelta = WINDOW) -> list[dict]:
    """The core rows made since `now - window`, open or closed, that have
    no project link and no loose mark (the owner said no project)."""
    import ledger as _ledger
    since = (now - window).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    sql = (f"SELECT * FROM ledger WHERE {_ledger.CORE_ROW_SQL} AND NOT {_ledger.MADE_ITEM_SQL} "
           "AND replace(created_at, ' ', 'T') >= ? "
           "AND id NOT IN (SELECT ledger_id FROM project_ledger) "
           "AND id NOT IN (SELECT ledger_id FROM loose_ledger) ORDER BY created_at")
    factory, conn.row_factory = conn.row_factory, sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, (since,))]
    finally:
        conn.row_factory = factory


def active(cfg: dict | None = None) -> bool:
    """On in an owner process unless remote-llm.json says
    `"project_link": "off"`."""
    import remote_llm
    cfg = cfg if cfg is not None else remote_llm.config()
    return remote_llm._owner() and cfg.get("project_link", SOURCE) != "off"


def run(conn=None, *, now: datetime | None = None, window: timedelta = WINDOW,
        votes: dict | None = None, index: dict | None = None, words: Words | None = None,
        dry_run: bool = False) -> dict:
    """One pass: every candidate row the rule places is linked (a guess,
    project_store.link_ledger with source `intake`). Returns {"rows",
    "linked": [{"id", "project", "by"}]}; counts and ids, never text."""
    import project_store
    now = now or datetime.now(timezone.utc)
    own = conn is None
    conn = conn if conn is not None else project_store._get_db()
    try:
        rows = candidates(conn, now=now, window=window)
        out = {"rows": len(rows), "linked": []}
        if not rows:
            return out
        ev = Evidence(conn, votes=votes, index=index, words=words)
        for row in rows:
            got = place(row, ev)
            if not got:
                continue
            if not dry_run:
                project_store.link_ledger(conn, got["project"], row["id"], actor=ACTOR,
                                          source=SOURCE, evidence={k: v for k, v in got.items()
                                                                   if k != "project"})
                conn.commit()
            out["linked"].append({"id": row["id"], "project": got["project"], "by": got["by"]})
        return out
    finally:
        if own:
            conn.close()


def _log(rec: dict) -> None:
    try:
        import log_paths
        with open(log_paths.owner_log(LOG_NAME), "a") as f:
            f.write(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                **rec}, sort_keys=True) + "\n")
    except OSError:
        pass


def after_run(**kw) -> dict | None:
    """The pass an owner process runs after its own work (preprocess.py,
    ledger_reconcile.run): nothing when the switch is off or this is not
    an owner process; a pass that fails is noted and never fails its
    caller."""
    try:
        if not active():
            return None
        rec = run(**kw)
    except Exception as e:
        print(f"project_intake: the pass failed: {type(e).__name__}: {str(e)[:160]}",
              file=sys.stderr)
        return None
    if rec.get("linked"):
        _log(rec)
        print(f"project_intake: {len(rec['linked'])} of {rec['rows']} new rows placed in projects",
              file=sys.stderr)
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="place the rows made in the last days")
    r.add_argument("--dry-run", action="store_true", help="decide, write nothing")
    a = ap.parse_args(argv)
    if not active():
        print("project_intake: off (project_link, or not an owner process)", file=sys.stderr)
        return 3
    rec = run(dry_run=a.dry_run)
    if rec["linked"] and not a.dry_run:
        _log(rec)
    print(json.dumps(rec))
    return 0


if __name__ == "__main__":
    sys.exit(main())
