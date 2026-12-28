#!/usr/bin/env python3
"""Nightly ledger reconcile: every open row that changed against the
mail's records, one project at a time, with no message text leaving the
machine.

A room session that holds a whole project's rows and threads at once
rewrites the rows well: it reads the threads, cross-links the rows,
and says which look done. The crons judge one row at a time by signal
and never touch a note. This lane does the room's work every night,
under the mail gate's rule: the remote model reads the mail, code
composes each thread into a brief, and Claude judges the briefs.

    1. Code refreshes the thread brief on every open row with a
       conversation id (mail_privacy.sync_briefs: the remote model reads
       any message that has no record yet). Rows with no conversation id
       get candidate threads from the record index, matched by the row's
       own distinctive words, its correspondent and the project's people.
       No mailbox search: the index is a local file.
    2. Code groups the rows by project (project_store), linking an
       unlinked row to its project: the mail tagger's call on the row's
       mail when the row's words show a trace of it, or, with no call,
       the one project the words name. A row whose link is the intake
       rule's guess (project_intake.py) is placed the same way; where
       nothing places it, it keeps its guess and joins that group. The
       rest form a loose bucket, chunked.
    3. A group none of whose rows changed since it was last judged is
       skipped (row_changed: no ledger event but this lane's own, no new
       mail or sent mail on its thread, no date passed); a row judged
       FULL_EVERY ago is read again all the same. The last reconcile of
       each row and project is the state file STATE.
    4. One tool-less Claude call per group judges the briefs: open, done,
       duplicate, lapsed (a chance that ended, such as a vote or an
       RSVP) or no_ask (a new message reopened the row and asks him
       nothing new; put to him only after two quiet days, no_ask_holds),
       a thread for a row that has none, and one line on what changed. Refs it invents are dropped. A kept thread (a
       keep_from_frontier sender) reaches it as counts and dates only,
       and a row kept below Summary (keep_gate) as its title and dates,
       with no note or last action.
    5. Code writes: a `done`, `duplicate`, `lapsed` or `no_ask` verdict is a close PROPOSAL
       (closure.propose_or_promote; the morning briefing's "Looks done?"
       line and the DM card carry it, one click closes; a signal the hill
       climb promoted closes at once, with the bot's note and its Not done
       button); a note is appended to
       last_action with the date; a thread goes onto the row's
       `conversation_id` when the row's own reply cannot close it
       (ledger.closes_on_reply), else into metadata only; a row the
       words place in a project is linked there and the thread filed.
    6. Last, the project link at intake (project_intake.run) places the
       rows made in its window that still have no project, closed ones
       too.

With the remote model down the night is skipped and the health line
says so. Nothing here is urgent, and a hosted reader would move the
night's mail to Anthropic, which the gate exists to prevent.

Switch: `"reconcile": "nightly"` in remote-llm.json, with `mail` at
enforce (the records exist only then). Off, or outside an owner
process, `run` exits 3.

    ledger_reconcile.py run [--dry-run] [--project <id>] [--post]
    ledger_reconcile.py status

Store: <private_dir>/remote-llm/reconcile.jsonl, one record per run,
counts and timings only; reconcile-state.json beside it, the last
reconcile of each row and project. Log: a `[reconcile]` line per written row in
the owner-private `logs/ledger-reconcile.log`.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import closure  # noqa: E402
import item_change  # noqa: E402
import ledger as _ledger  # noqa: E402
import packs as _packs  # noqa: E402
import remote_llm  # noqa: E402

LOG_NAME = "ledger-reconcile.log"
RUNS = "reconcile.jsonl"
EXIT_OFF = 3
SIGNAL = "llm:reconcile"
DUP_SIGNAL = "llm:reconcile-duplicate"
LAPSE_SIGNAL = "llm:reconcile-lapsed"
ACTOR = "reconcile"
MODEL = "opus"
NO_ASK_SIGNAL = "llm:reconcile-no-ask"
# A "done" on a row read together with the threads the owner wrote to its
# people in after its ask (other_threads). It proposes until the owner's
# record with it earns it the quiet tier (closure_policy): no structural
# rule on one mailbox's six weeks got past six right in ten.
ELSEWHERE_SIGNAL = "llm:reconcile-elsewhere"
VERDICTS = ("open", "done", "duplicate", "lapsed", "no_ask")
# A verdict that proposes a close, and the signal it proposes under.
PROPOSING = {"done": SIGNAL, "duplicate": DUP_SIGNAL, "lapsed": LAPSE_SIGNAL,
             "no_ask": NO_ASK_SIGNAL}
# A row a new message reopened is put to the user as asking nothing new
# only after the thread has been quiet this long: when such a message did
# want an answer, he wrote it well inside two days.
NO_ASK_QUIET_H = 48

GROUP_CAP = 14          # rows per Claude call
LOOSE_LABEL = "loose"
BRIEF_CAP = 120         # threads sync_briefs may fetch in one night
CAND_PER_ROW = 3        # candidate threads per id-less row
CAND_DAYS = 90          # a candidate thread had mail inside this window
MIN_HITS = 2            # distinctive words a thread must share with a row
MSG_CAP = 8             # messages of a thread shown, the latest
GIST_CHARS = 220
NOTE_CHARS = 160
NOTES_CHARS = 400
LINK_SCORE = 3          # project_store.match score that places a row with no tagger call
LINK_GAP = 2            # ... when the runner-up is this far behind
RARE_DF = 2

_STOP = {
    "about", "after", "again", "before", "being", "between", "could", "every",
    "first", "needs", "other", "reply", "response", "request", "should", "their",
    "there", "these", "those", "under", "until", "where", "which", "while", "would",
    "chris", "email", "mail", "sent", "send", "follow", "check", "update", "please",
    "thanks", "week", "next", "last", "still", "open", "done", "task", "waiting",
}

def _card_place() -> str:
    """Where the cards wait, as the chat front end names it
    (chat_notify.card_place): "your DM" on Slack, "your list on Home" on the
    web chat."""
    import chat_notify
    return chat_notify.card_place()



def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def active(cfg: dict | None = None) -> bool:
    cfg = cfg if cfg is not None else remote_llm.config()
    return cfg.get("reconcile") == "nightly" and remote_llm.enforcing("mail", cfg)


def _log(line: str) -> None:
    """One line per written row, in the owner-private log directory."""
    try:
        import log_paths
        with open(log_paths.owner_log(LOG_NAME), "a") as f:
            f.write(f"{_iso(_now())} {line}\n")
    except OSError:
        pass


# ── words ─────────────────────────────────────────────────────────────

def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9][a-z0-9\-]{3,}", (text or "").lower())
            if t not in _STOP and not t.isdigit()}


def _row_text(row: dict) -> str:
    return " ".join(str(row.get(k) or "") for k in
                    ("description", "notes", "from_name", "from_email", "last_action"))


def _people_tokens(text: str) -> set[str]:
    """Last names and address local parts, four letters or more."""
    out = set()
    for chunk in re.split(r"[\s,;<>()]+", (text or "").lower()):
        chunk = chunk.split("@", 1)[0]
        for part in re.split(r"[.\-_]", chunk):
            if len(part) >= 4 and part.isalpha():
                out.add(part)
    return out


def distinctive(row: dict, df: dict[str, int]) -> set[str]:
    """The row's words that few other open rows use."""
    return {t for t in _tokens(row.get("description") or "") | _tokens(row.get("notes") or "")
            if (len(t) >= 5 and df.get(t, 0) <= RARE_DF) or (len(t) == 4 and df.get(t, 0) <= 1)
            or re.match(r"^[a-z]{2,8}-\d{2,4}-\d{3,6}$", t)}


def doc_freq(rows: list[dict]) -> dict[str, int]:
    df: dict[str, int] = {}
    for r in rows:
        for t in _tokens(r.get("description") or ""):
            df[t] = df.get(t, 0) + 1
    return df


# ── the threads ───────────────────────────────────────────────────────

def _thread_text(recs: list[dict]) -> str:
    parts = []
    for r in recs:
        parts.append(r.get("subject") or "")
        parts.append(r.get("from") or "")
        res = r.get("result") or {}
        for p in res.get("people") or []:
            if isinstance(p, dict):
                parts.append(p.get("name") or "")
    return " ".join(parts)


def thread_table(index: dict, *, now: datetime, user: set[str]) -> list[dict]:
    """One entry per thread with mail inside CAND_DAYS: its words, its
    people and its senders, computed once for every row's search."""
    since = _iso(now - timedelta(days=CAND_DAYS))
    table = []
    for conv, recs in index["by_conv"].items():
        latest = max((r.get("received") or "" for r in recs), default="")
        if latest < since:
            continue
        text = _thread_text(recs)
        table.append({"conversation_id": conv, "latest": latest, "toks": _tokens(text),
                      "ptoks": _people_tokens(text),
                      "senders": {(r.get("from") or "").lower() for r in recs} - user})
    return table


def candidate_threads(row: dict, table: list[dict], df: dict[str, int], *,
                      people: set[str]) -> list[dict]:
    """Threads that look like this id-less row's: the row's distinctive
    words on the thread's subjects and people, its correspondent as a
    sender, the project's people as senders. Each {conversation_id,
    score, hits, latest}, best first."""
    distinct = distinctive(row, df)
    row_people = _people_tokens(row.get("from_name") or "") | _people_tokens(row.get("from_email") or "")
    frm = (row.get("from_email") or "").lower()
    out = []
    for t in table:
        hits = distinct & t["toks"]
        score = 2 * len(hits)
        by_sender = bool(frm) and frm in t["senders"]
        by_person = bool(row_people & t["ptoks"])
        if by_sender:
            score += 3
        if by_person:
            score += 2
        if people & t["senders"]:
            score += 1
        # The row's own words must be on the thread: a shared person alone
        # (an advisor on every thread) is not a match.
        if len(hits) >= MIN_HITS or (hits and by_sender):
            out.append({"conversation_id": t["conversation_id"], "score": score,
                        "hits": sorted(hits)[:6], "latest": t["latest"]})
    out.sort(key=lambda c: (-c["score"], c["latest"]))
    return out[:CAND_PER_ROW]


def _kept_stub(brief: dict) -> dict:
    return {"kept": True, "message_count": brief.get("message_count"),
            "latest": brief.get("latest"), "last_from_user": brief.get("last_from_user"),
            "user_replied_after_latest": brief.get("user_replied_after_latest")}


def local_minute(value, zone=None) -> str:
    """An ISO stamp (UTC when it names no offset) on the user's clock to
    the minute, "YYYY-MM-DD HH:MM": two messages of one day, on one thread
    or on two, read in their order. `zone` is the user's (_user_zone when
    None). A date alone, or a value that is no time, keeps its first ten
    characters."""
    text = str(value or "").strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00")) if len(text) > 10 else None
    except ValueError:
        dt = None
    if dt is None:
        return text[:10]
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    zone = zone if zone is not None else _user_zone()
    return (dt.astimezone(zone) if zone is not None else dt.astimezone()).strftime("%Y-%m-%d %H:%M")


def thread_view(brief: dict | None, zone=None) -> dict | None:
    """What Claude sees of one thread: when each message came (the minute
    on the user's clock, local_minute; `zone` as there), who (own or not),
    gists, asks. A kept thread shows counts and dates only."""
    if not brief:
        return None
    if brief.get("kept_from_frontier") or brief.get("kept_from_claude"):
        return _kept_stub(brief)
    zone = zone if zone is not None else _user_zone()
    msgs = sorted(brief.get("messages") or [], key=lambda m: m.get("received") or "")[-MSG_CAP:]
    view = {"subject": brief.get("subject") or "", "message_count": brief.get("message_count"),
            "response_mode": brief.get("response_mode") or "unknown",
            "latest": brief.get("latest") or "", "last_from_user": brief.get("last_from_user") or "",
            "user_replied_after_latest": bool(brief.get("user_replied_after_latest")),
            "messages": []}
    for m in msgs:
        v = {"when": local_minute(m.get("received"), zone), "from": "the user" if m.get("own") else
             (m.get("from") or "").split("@")[0]}
        if m.get("gist"):
            v["gist"] = str(m["gist"])[:GIST_CHARS]
        if m.get("ask"):
            v["ask"] = str(m["ask"])[:GIST_CHARS]
        if m.get("state"):
            v["state"] = m["state"]
        if m.get("awaits_reply"):
            v["awaits_reply"] = True
        if m.get("unread"):
            v["unread"] = True
        view["messages"].append(v)
    if brief.get("waiting_on_reply"):
        view["waiting_on_reply"] = brief["waiting_on_reply"]
    if brief.get("ask"):
        view["latest_ask"] = str(brief["ask"])[:GIST_CHARS]
    if brief.get("deadline"):
        view["deadline"] = brief["deadline"]
    return view


# ── the groups ────────────────────────────────────────────────────────

def _store_conn():
    import project_store
    return project_store._get_db()


def project_map(conn) -> tuple[dict[str, dict], dict[str, str]]:
    """({project id: {name, status, people: set of addresses}}, {ledger id:
    project id}) over the projects that are not closed."""
    projects: dict[str, dict] = {}
    for r in conn.execute("SELECT id, name, status FROM projects WHERE status != 'closed'"):
        projects[r["id"]] = {"name": r["name"], "status": r["status"], "people": set()}
    for r in conn.execute("SELECT project_id, email FROM project_people"):
        if r["project_id"] in projects and r["email"]:
            projects[r["project_id"]]["people"].add(r["email"].lower())
    links: dict[str, str] = {}
    for r in conn.execute("SELECT project_id, ledger_id FROM project_ledger"):
        if r["project_id"] in projects:
            links.setdefault(r["ledger_id"], r["project_id"])
    return projects, links


def tagger_votes(projects: dict[str, dict]) -> dict:
    """The mail tagger's project calls (mail_tagger.project_votes) over
    these projects; empty when the tagger's log cannot be read."""
    import mail_tagger
    return mail_tagger.project_votes(set(projects))


def place_row(row: dict, conn, projects: dict[str, dict] | None = None,
              votes: dict | None = None) -> str:
    """The one ACTIVE project the row belongs to, else ''. The mail
    tagger's call on the row's mail decides when the row's words show a
    trace of it (project_store.checked_call); a call they do not echo, or
    a call of no project, places nothing. With no call, the project the
    words name clearly. The matcher scores a closed project's people
    too, so the hits are filtered here."""
    import mail_tagger
    import project_store
    try:
        if conn.execute("SELECT 1 FROM loose_ledger WHERE ledger_id=?",
                        (row.get("id") or "",)).fetchone():
            return ""   # the owner said it belongs to no project (move-ledger --project none)
    except sqlite3.OperationalError:
        pass
    projects = projects if projects is not None else project_map(conn)[0]
    hits = [h for h in project_store.match_projects(_row_text(row), conn)
            if (projects.get(h["id"]) or {}).get("status") == "active"]
    call = mail_tagger.call_for(votes or {}, row.get("source_message_id") or "",
                                row.get("conversation_id") or "")
    checked = project_store.checked_call(call, hits)
    if checked is not None:
        return checked[0] if checked else ""
    if not hits or hits[0]["score"] < LINK_SCORE:
        return ""
    if len(hits) > 1 and hits[0]["score"] - hits[1]["score"] < LINK_GAP:
        return ""
    return hits[0]["id"]


def link_row(conn, project_id: str, ledger_id: str) -> None:
    """The nightly placement's link, with its `linked` event
    (project_store.link_ledger, source `reconcile`)."""
    import project_store
    project_store.link_ledger(conn, project_id, ledger_id, actor=ACTOR, source="reconcile")
    conn.commit()


def file_thread(conn, project_id: str, brief: dict, gist: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO project_messages (project_id, message_id, conversation_id, "
        "subject, from_email, received, direction, gist, filed_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (project_id, "", brief.get("conversation_id") or "", brief.get("subject") or "",
         "", brief.get("latest") or "", "in", (gist or "")[:300], _iso(_now())))
    conn.commit()


def groups(rows: list[dict], conn, *, only: str = "", link=None,
           votes: dict | None = None) -> tuple[list[dict], list[dict]]:
    """[{label, project, name, people, rows}], and the rows this pass
    linked to a project ([{id, project}]). An unlinked row the words
    place is linked here (do-and-tell); the rest go to the loose
    bucket in chunks.

    A row whose link is the intake rule's guess (project_intake.py) is
    placed as an unlinked row is: where today's placement names a
    project, that link is made (the guess's own project makes the guess
    firm; another replaces it), so the firm links stay the ones this pass
    always made. Where it names none, the row keeps its guess and joins
    that project's group, a guess still (the group's `guessed` ids: no
    thread is filed to a project on a guess)."""
    import project_store
    projects, links = project_map(conn)
    votes = votes if votes is not None else tagger_votes(projects)
    guessed = project_store.guessed_links(conn)
    linked = []
    by_project: dict[str, list[dict]] = {}
    loose: list[dict] = []
    still: set[str] = set()
    for row in rows:
        pid = links.get(row["id"]) or ""
        if not pid or (row["id"], pid) in guessed:
            placed = place_row(row, conn, projects, votes)
            if placed:
                (link or link_row)(conn, placed, row["id"])
                linked.append({"id": row["id"], "project": placed})
                pid = placed
            elif pid:
                still.add(row["id"])
        if pid:
            by_project.setdefault(pid, []).append(row)
        else:
            loose.append(row)
    out = []
    for pid, prow in sorted(by_project.items()):
        if only and pid != only:
            continue
        for i in range(0, len(prow), GROUP_CAP):
            part = prow[i:i + GROUP_CAP]
            out.append({"label": pid if i == 0 else f"{pid}#{i // GROUP_CAP + 1}", "project": pid,
                        "name": projects[pid]["name"], "people": projects[pid]["people"],
                        "rows": part, "guessed": {r["id"] for r in part} & still})
    if not only:
        loose.sort(key=lambda r: (r.get("from_email") or "", r.get("id") or ""))
        for i in range(0, len(loose), GROUP_CAP):
            out.append({"label": f"{LOOSE_LABEL}#{i // GROUP_CAP + 1}", "project": "",
                        "name": "", "people": set(), "rows": loose[i:i + GROUP_CAP]})
    return out, linked


# ── the items ─────────────────────────────────────────────────────────

def _prev_thread(row: dict) -> str:
    rec = row.get("reconcile") if isinstance(row.get("reconcile"), dict) else {}
    return str(rec.get("thread") or "")


def kept_rows(rows: list[dict], index: dict) -> set[str]:
    """Ids of the rows kept from hosted models below Summary (keep_gate,
    over this night's index): the judge gets their title, people and
    dates, never their notes, last action or thread text. Fails closed:
    every row from mail when the check cannot run."""
    import keep_gate
    try:
        import mail_privacy
        cfg = remote_llm.config()
        recs = (cfg, index, mail_privacy.keep_context(cfg))
    except Exception as e:
        print(f"ledger_reconcile: keep check unavailable, mail rows go as counts: {str(e)[:120]}",
              file=sys.stderr)
        recs = lambda _row: None  # noqa: E731  (each row from mail reads local)
    found = keep_gate.levels(rows, records=recs)
    return {rid for rid, lv in found.items() if not keep_gate.may_hand_off(lv)}


def items_for(group: dict, *, index: dict, df: dict[str, int], user: set[str],
              now: datetime, brief_of=None, table: list[dict] | None = None
              ) -> tuple[list[dict], dict[str, dict]]:
    """(the items Claude sees, {thread ref: brief}). Each item carries its
    thread's view when the row has one, else up to CAND_PER_ROW
    candidate views by ref (T1, T2, ...). A row kept below Summary
    (kept_rows) goes as its title, people and dates, its thread as
    counts."""
    import mail_privacy
    brief_of = brief_of or (lambda conv: mail_privacy.thread_brief(conv, index, user=user, now=now))
    table = table if table is not None else thread_table(index, now=now, user=user)
    kept = kept_rows(group["rows"], index)
    zone = _user_zone()
    items, threads = [], {}
    tn = 0
    for n, row in enumerate(group["rows"], 1):
        ref = f"R{n}"
        item = {"ref": ref, "title": row.get("description") or row.get("id") or "",
                "closes_on": row.get("closes_on") or "",
                "type": row.get("type") or "", "status": row.get("status") or "open",
                "who": row.get("from_name") or row.get("from_email") or "",
                "opened": (row.get("date_identified") or "")[:10],
                "due": row.get("deadline") or "", "last_action": (row.get("last_action") or "")[:300],
                "notes": _ledger._item_context().own_notes(row.get("notes"))[:NOTES_CHARS]}
        if row.get("id") in kept:
            item.update(kept=True, last_action="", notes="")
            conv = (row.get("conversation_id") or "").strip()
            brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else None
            if conv and (not brief or brief.get("conversation_id") != conv):
                brief = brief_of(conv)
            if brief:
                item["thread"] = _kept_stub(brief)
            items.append(item)
            continue
        wait = _ledger.waiting_on_reply(row, now.astimezone().date())
        if wait:
            item["waiting_on_user_question"] = wait
        if closure.renewed_at(row):
            # The row was closed, and a new message on its thread opened
            # it again (intake's renew): the judge may find it asks nothing.
            item["reopened_by_new_message"] = closure.renewed_at(row)[:10]
        if row.get("owner_said"):
            # His word when he closed a row of this thread: a follow-up
            # that asks the same again is not new work on its own.
            item["owner_said"] = _ledger._item_context().word_line(row["owner_said"])
        conv = (row.get("conversation_id") or "").strip() or _prev_thread(row)
        if conv:
            brief = row.get("thread_brief") if isinstance(row.get("thread_brief"), dict) else None
            if not brief or brief.get("conversation_id") != conv:
                brief = brief_of(conv)
            view = thread_view(brief, zone)
            if view:
                item["thread"] = view
            elif brief is None:
                item["thread"] = {"no_records": True}
            others = other_threads(row, brief_of, zone)
            if others:
                item["other_threads"] = others
        else:
            cands = candidate_threads(row, table, df, people=group["people"])
            views = []
            for c in cands:
                brief = brief_of(c["conversation_id"])
                view = thread_view(brief, zone)
                if not view:
                    continue
                tn += 1
                tref = f"T{tn}"
                threads[tref] = brief
                views.append({"ref": tref, "matched_on": c["hits"], **view})
            if views:
                item["candidate_threads"] = views
        items.append(item)
    return items, threads


def other_threads(row: dict, brief_of, zone=None) -> list[dict]:
    """The threads the owner wrote to this row's people in after its ask
    (ledger.elsewhere), as the judge sees threads (thread_view: records,
    a kept one as counts), each with `since`, the ask's time on the same
    clock as each message's `when` (local_minute, `zone` as there). []
    when the row has none. The judge reads them with the row's own thread
    as one exchange, in time order."""
    rec = _ledger.elsewhere(row)
    out = []
    if rec and zone is None:
        zone = _user_zone()
    for conv in (rec or {}).get("conversation_ids") or []:
        view = thread_view(brief_of(conv), zone)
        if view:
            out.append({"since": local_minute(rec.get("asof"), zone), **view})
    return out


# ── the judge ─────────────────────────────────────────────────────────

# The role sentence and who "the user" is come from the install's pack
# (packs.fill).
SYSTEM = _packs.fill("""<<reconcile.role>> Answer with JSON only.

{profile}
It is {now}.

You get one group of open ledger rows ({group}) and, for each, what the mail shows: the row's own thread as a list of messages (date, who, a one-line gist, the ask), or candidate threads (T refs) that may be the row's thread. <<reconcile.user>> A thread or a row marked kept shows its title, counts and dates only. Nothing here is the mail's text.

For every row, by its ref, answer:
- verdict: "done" when the thread shows the row's work happened (he replied to the person who asked, the thing was sent, the meeting was placed, the question was answered); "duplicate" when another row in this group (give `of`) carries the same work; "lapsed" when the row's only work was a chance that ended at a time now past (a vote, an RSVP, a registration, a sign-up, a call for nominations or volunteers, going to an event) and the thread shows it ended (the event was held, the results came out, the window closed); else "open". Never say done because time passed, and never because the row's note sounds finished: the thread must show it. Work he still owes after its date (a letter, a review, a report, a form) is never lapsed.
- "no_ask" is only for a row with `reopened_by_new_message`: his matter on that thread was settled, then a message came on that day and opened the row again. Two days have passed and he has not written. Decide whose move it is, in this order. First find the user's own last message in the thread and what it did: asked a question, requested something (a file, details, input), promised an action (to send, schedule, invite, check, update or follow up), offered times or a meeting, or answered or informed with nothing left hanging. Then read the messages after it. Say "no_ask" only when his last message left nothing hanging and the later messages put nothing to him: they thank him, acknowledge, confirm in a way that closes the matter with no detail left open, report status, or carry on among other people. Keep the row "open" when the later messages answer a question he asked, hand over what he requested or send something for his review (he asked because he means to act on it), accept, decline or counter a time when he is the one who places the meeting, or when a promise of his shows no sign that he kept it. A question put to him, a request, a decision, or work or a date he owes keeps the row "open", and so does any doubt. An `ask` that only says to acknowledge, to thank or to confirm receipt is no ask.
- thread: for a row with candidate threads, the T ref that is the row's own thread, or "" when none is. A thread that merely mentions the topic is not the row's thread.
- other_threads, when a row has them: after the row's ask (`since`) the user wrote to the same people in another thread. Read the row's thread and those as one exchange, in time order. Say "done" only when his later message there answers the row's whole ask; when a point of the ask is left that his message did not cover, keep the row "open" and the note names that point. The why of such a "done" names his message there (date and thread).
- A submission, document, or form is completed by delivering the work, never by an acknowledgement or promise in email. A row with closes_on=submission needs submission evidence or the owner's explicit completion statement. Keep it open while it is only drafted or promised.
- owner_said, when a row has it, is what the user already decided on its thread: his words in quotes, else what he did. Never write a note that goes against it.
- note: one sentence, at most {note_chars} characters, on what the mail shows that the row's last_action does not: a reply arrived, the date moved, the thing was sent, who now owns it. Empty when nothing new happened, when the last_action already says it, or when the thread is kept (counts only); never write "nothing new" or that content is not visible. Plain words, no em-dash, no advice.
- why: one short sentence for a done, duplicate, lapsed or no_ask verdict, naming the message (date and who) that shows it.

Answer with a JSON array of objects {{"ref", "verdict", "of", "thread", "note", "why"}}, one per row, no other text.

{rules}""")


def _profile() -> str:
    try:
        import mail_privacy
        return mail_privacy._profile_line()
    except Exception:
        return _packs.fragment("profile.none", who="The user")


def _rules() -> str:
    try:
        import preferences
        return preferences.render(["briefing", "mail-triage"])
    except Exception:
        return ""


def prompt_for(group: dict, items: list[dict], *, now: datetime) -> str:
    local = now.astimezone()
    label = f"project {group['name']}" if group.get("project") else "rows in no project"
    system = SYSTEM.format(profile=_profile(), now=f"{local:%A %Y-%m-%d}", group=label,
                           note_chars=NOTE_CHARS, rules=_rules() or "")
    return system + "\n\n" + json.dumps({"rows": items}, ensure_ascii=False)


def _hosted_judge(prompt: str) -> tuple[str, float | None]:
    """One tool-less hosted call (hosted_text, the `review` task): Claude,
    or Codex when the routing table names it."""
    import ea_config
    import hosted_text
    model = ea_config.get_models().get("reconcile") or MODEL
    r = hosted_text.run("review", prompt, model)
    if r.get("rc") or not r.get("text"):
        raise RuntimeError(f"{r.get('model_used')} rc={r.get('rc')}: {(r.get('stderr') or '')[-160:]}")
    return str(r["text"]), r.get("cost_usd")


def parse_verdicts(text: str, items: list[dict], threads: dict[str, dict]) -> list[dict]:
    """The model's array, checked: a known ref once, a verdict from the
    list, `of` another ref of this group, `thread` one of the row's own
    candidates, note and why cut to size. Anything else is dropped."""
    text = text or ""
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        arr = json.loads(text[start:end + 1])
    except ValueError:
        return []
    if not isinstance(arr, list):
        return []
    by_ref = {it["ref"]: it for it in items}
    seen: set[str] = set()
    out = []
    for v in arr:
        if not isinstance(v, dict):
            continue
        ref = str(v.get("ref") or "")
        if ref not in by_ref or ref in seen:
            continue
        seen.add(ref)
        verdict = str(v.get("verdict") or "open").lower()
        if verdict not in VERDICTS:
            verdict = "open"
        of = str(v.get("of") or "")
        if verdict == "duplicate" and (of not in by_ref or of == ref):
            verdict = "open"
            of = ""
        if verdict != "duplicate":
            of = ""
        thread = str(v.get("thread") or "")
        own = {c["ref"] for c in by_ref[ref].get("candidate_threads") or []}
        if thread not in own or thread not in threads:
            thread = ""
        note = re.sub(r"\s+", " ", str(v.get("note") or "")).strip()[:NOTE_CHARS]
        why = re.sub(r"\s+", " ", str(v.get("why") or "")).strip()[:300]
        if verdict in PROPOSING and not why:
            verdict = "open"
        out.append({"ref": ref, "verdict": verdict, "of": of, "thread": thread,
                    "note": note.replace("—", ","), "why": why.replace("—", ",")})
    return out


# ── the writes ────────────────────────────────────────────────────────

# The patch step the night's note leaves out (ledger.patch).
NOTE_SKIPS = {"closed_note": "the night's note is appended to the last action, which keeps "
                             "the closing line"}


def _append_last_action(entry_id: str, line: str) -> None:
    def appended(prev):
        prev = (prev or "").strip()
        return f"{prev} {line}".strip() if prev else line

    _ledger.patch(entry_id, {"last_action": appended}, actor="lane:reconcile", verb="reconcile",
                  skip=NOTE_SKIPS)


def _set_reconcile(entry_id: str, **fields) -> bool:
    """The row's reconcile metadata, written as this lane's own act, so
    the next night's change test (row_changed) does not count it."""
    return _ledger.patch(entry_id, meta=fields, actor="lane:reconcile", verb="reconcile-meta",
                         touch=False)["found"]


def _set_conversation(entry_id: str, conv: str) -> None:
    """The thread for a row that has none; a row with one keeps it."""
    _ledger.patch(entry_id, {"conversation_id": lambda cur: cur if cur else conv},
                  actor="lane:reconcile", verb="reconcile-thread", touch=False)


def apply(group: dict, items: list[dict], threads: dict[str, dict], verdicts: list[dict], *,
          now: datetime, dry_run: bool, store_conn=None, propose=None, set_meta=None,
          append_action=None, set_conv=None) -> dict:
    """Write what the verdicts allow. Returns counts and the rows touched."""
    propose = propose or _propose
    set_meta = set_meta or _set_reconcile
    append_action = append_action or _append_last_action
    set_conv = set_conv or _set_conversation
    by_ref = {it["ref"]: it for it in items}
    rows = {f"R{n}": r for n, r in enumerate(group["rows"], 1)}
    day = f"{now.astimezone():%Y-%m-%d}"
    out = {"proposed": [], "closed": [], "noted": [], "threaded": [], "filed": 0, "skipped": []}
    for v in verdicts:
        row = rows.get(v["ref"])
        if row is None:
            continue
        prev = row.get("reconcile") if isinstance(row.get("reconcile"), dict) else {}
        rec = {"at": _iso(now), "verdict": v["verdict"], "note": v["note"], "why": v["why"],
               "group": group["label"], "thread": prev.get("thread") or ""}
        if v["verdict"] == "duplicate":
            rec["of"] = rows[v["of"]]["id"]
        touched = False
        # A thread for a row that had none. A reply row's own reply closes
        # it (decisive), so a wrong link would close it silently: the
        # link stays in metadata there, and the next night reads it.
        if v["thread"] and not (row.get("conversation_id") or "").strip():
            conv = threads[v["thread"]].get("conversation_id") or ""
            if conv:
                rec["thread"] = conv
                if not dry_run:
                    if not _ledger.closes_on_reply(row):
                        set_conv(row["id"], conv)
                    if group.get("project") and store_conn is not None \
                            and row["id"] not in (group.get("guessed") or ()):
                        file_thread(store_conn, group["project"], threads[v["thread"]],
                                    by_ref[v["ref"]].get("title") or "")
                        out["filed"] += 1
                out["threaded"].append({"id": row["id"], "conversation_id": conv,
                                        "on_row": not _ledger.closes_on_reply(row)})
                touched = True
        if v["verdict"] == "no_ask" and not no_ask_holds(row, by_ref[v["ref"]].get("thread"), now):
            # Too soon, or not a row a message alone can settle: it stays
            # open, and a later night may say it again.
            v = {**v, "verdict": "open", "why": ""}
            rec.update(verdict="open", why="")
        if v["verdict"] == "lapsed" and date_rule_ends(row, now):
            # Code closes this row on its date before the briefing
            # (ledger.close_lapsed): a proposal now would put a card up
            # for a row that is closed by morning.
            rec["proposal"] = "left to the date rule"
            out["skipped"].append({"id": row["id"], "why": "the date rule closes it"})
        elif v["verdict"] in PROPOSING:
            why = f"duplicate of {rec['of']}: {v['why']}" if v["verdict"] == "duplicate" else v["why"]
            # A "done" read across the row's other threads (other_threads)
            # is its own signal: the owner's record with it, not the one
            # with a reading of the row's own thread, decides whether it
            # may ever close without asking (closure_policy).
            there = v["verdict"] == "done" and bool(by_ref[v["ref"]].get("other_threads"))
            latest = (by_ref[v["ref"]].get("thread") or {}).get("latest") or ""
            if there:
                latest = max(latest, str((_ledger.elsewhere(row) or {}).get("at") or ""))
            res = {"action": "dry-run"} if dry_run else propose(
                row["id"], signal=ELSEWHERE_SIGNAL if there else PROPOSING[v["verdict"]],
                note=why, evidence={"thread": rec.get("thread") or row.get("conversation_id") or "",
                                    "group": group["label"],
                                    **({"of": rec["of"]} if rec.get("of") else {}),
                                    **({"elsewhere": (_ledger.elsewhere(row) or {}).get("conversation_ids")}
                                       if there else {})},
                evidence_ts=latest)
            rec["proposal"] = res.get("action")
            if res.get("action") in ("proposed", "dry-run"):
                out["proposed"].append({"id": row["id"], "verdict": v["verdict"], "why": why})
            elif res.get("action") == "closed":
                out["closed"].append({"id": row["id"], "verdict": v["verdict"], "why": why})
            else:
                out["skipped"].append({"id": row["id"], "why": res.get("why") or res.get("action")})
            touched = True
        if v["note"] and v["note"] != (prev.get("note") or ""):
            if not dry_run:
                append_action(row["id"], f"{day}: {v['note']} (reconcile)")
            out["noted"].append({"id": row["id"], "note": v["note"]})
            touched = True
        if not dry_run and (touched or prev.get("verdict") != v["verdict"]):
            set_meta(row["id"], reconcile=rec)
        if touched:
            _log(f"[reconcile] {row['id']} {v['verdict']}"
                 f"{' thread' if v['thread'] else ''}{' note' if v['note'] else ''}")
    return out


def no_ask_holds(row: dict, view: dict | None, now: datetime) -> bool:
    """A "no_ask" verdict may be put to the user: a new message reopened
    the row, the row is one a reply settles (never work, a wait or a work
    case), he has not written since the thread's latest message, and that
    message is at least NO_ASK_QUIET_H old. The local model's reading of
    the thread's full text outranks this one of its gists: when it says
    something falls to him (closure.move_says), the row stays a reply he
    owes, in the reply queue, and no card asks whether it is done."""
    if not closure.renewed_at(row) or not _ledger.closes_on_reply(row):
        return False
    if closure.move_says(row) == "asks":
        return False
    if not isinstance(view, dict) or view.get("user_replied_after_latest"):
        return False
    try:
        latest = datetime.fromisoformat(str(view.get("latest") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if latest.tzinfo is None:
        latest = latest.replace(tzinfo=timezone.utc)
    return now - latest >= timedelta(hours=NO_ASK_QUIET_H)


def date_rule_ends(row: dict, now: datetime) -> bool:
    """The row lapses (ledger.lapses) and its date is past on the user's
    clock: the preprocessor's ledger.close_lapsed settles it before the
    next briefing, on code's own evidence."""
    due = str(row.get("deadline") or "")[:10]
    return bool(due) and _ledger.lapses(row) \
        and due < now.astimezone(_user_zone()).date().isoformat()


def _user_zone():
    try:
        import user_tz
        return user_tz.zone()
    except Exception:
        return None


def _propose(entry_id: str, **kw) -> dict:
    """The proposal, or the close at once for a signal the hill climb
    promoted (closure.propose_or_promote)."""
    conn = _ledger.guarded_connect(_ledger.DB_PATH)
    try:
        res = closure.propose_or_promote(conn, entry_id, actor=ACTOR, **kw)
        conn.commit()
        return res
    finally:
        conn.close()


# ── what changed since the last reconcile ─────────────────────────────
# A group is judged only when one of its rows shows something new since
# that row was last judged; the state file holds the last reconcile of
# each row and of each project (the loose bucket under LOOSE_LABEL).

STATE = "reconcile-state.json"
# A group with no change is judged again after this long all the same,
# for what the change test cannot see.
FULL_EVERY = timedelta(days=7)
# State older than this belongs to rows long closed and is dropped.
STATE_KEEP = timedelta(days=30)
# The actors of this lane's own writes (its notes, its metadata, its
# proposals), which are no change to judge.
OWN_ACTORS = ("lane:reconcile", ACTOR)


def _ts(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def load_state() -> dict:
    """{"projects": {project: last reconcile}, "rows": {row id: last
    reconcile}}; empty when the file is missing or unreadable, so every
    group is judged."""
    import owner_trust
    try:
        data = json.loads(owner_trust.read_owner_file(remote_llm.store_dir() / STATE))
    except FileNotFoundError:
        data = {}
    except Exception as e:
        print(f"ledger_reconcile: state unreadable, every group is judged: {str(e)[:120]}",
              file=sys.stderr)
        data = {}
    if not isinstance(data, dict):
        data = {}
    for k in ("projects", "rows"):
        if not isinstance(data.get(k), dict):
            data[k] = {}
    return data


def save_state(st: dict, now: datetime) -> None:
    import owner_trust
    cutoff = now - STATE_KEEP
    out = {k: {i: t for i, t in (st.get(k) or {}).items() if (_ts(t) or now) >= cutoff}
           for k in ("projects", "rows")}
    owner_trust.write_owner_file(remote_llm.store_dir() / STATE,
                                 (json.dumps(out, sort_keys=True) + "\n").encode(), mode=0o600)


def ledger_events_since(ids: list[str]) -> dict[str, str] | None:
    """{row id: the time of its latest event this lane did not write};
    None when the ledger cannot be read, and then every row counts as
    changed (item_change.event_times, every event but this lane's own)."""
    got = item_change.event_times(ids, own_actors=OWN_ACTORS, work_only=False)
    if got is None:
        return None
    return {rid: times[-1] for rid, times in got.items() if times}


def _thread_latest(conv: str, index: dict, own_sent: dict) -> datetime | None:
    """The newest message on a thread, the user's own sends included, and
    the newest record of it (a message read late changes the brief too)."""
    stamps = [own_sent.get(conv)]
    for r in index["by_conv"].get(conv) or []:
        stamps += [r.get("received"), r.get("ts")]
    got = [t for t in (_ts(s) for s in stamps if s) if t]
    return max(got) if got else None


def row_changed(row: dict, since: datetime | None, *, now: datetime, events: dict | None,
                index: dict, own_sent: dict, table: list[dict], df: dict[str, int],
                people: set[str]) -> str:
    """Why the judge must read this row again, or "" when nothing it would
    see has changed since `since`, its last reconcile: the one test of a
    change (item_change.changed) with this lane's own readings: any ledger
    event but this lane's own, the thread's messages and the user's sends
    from the record index (a new candidate thread for a row with none), and
    the due date passed (no lead day). Beyond it, a quiet spell of a
    reopened row ended (the dates `lapsed` and `no_ask` turn on). A row
    never judged, or judged FULL_EVERY ago, is read again."""
    if since is None:
        return "first"
    conv = (row.get("conversation_id") or "").strip() or _prev_thread(row)
    latest = _thread_latest(conv, index, own_sent) if conv else None
    due = _ts(str(row.get("deadline") or "")[:10])
    why = item_change.changed(row, since, now=now, events=events, zone=_user_zone(),
                              thread=latest, dates=[due.date()] if due else [], lead_days=0,
                              every=FULL_EVERY)
    if why in ("week", "ledger", "mail"):
        return why
    if not conv and any((_ts(c["latest"]) or since) > since
                        for c in candidate_threads(row, table, df, people=people)):
        return "mail"
    if why:
        return why
    reopened = _ts(closure.renewed_at(row))
    if reopened:
        quiet = max(reopened, latest or reopened) + timedelta(hours=NO_ASK_QUIET_H)
        if since < quiet <= now:
            return "quiet"
    return ""


def _own_sent() -> dict:
    try:
        import mail_privacy
        return mail_privacy.load_state().get("sent_threads") or {}
    except Exception:
        return {}


# ── the run ───────────────────────────────────────────────────────────

PING_TRIES = 3
PING_WAIT_S = 30.0


def reader_up(cfg: dict | None = None, chat=None, sleep=None) -> bool:
    """A tiny request, up to PING_TRIES times PING_WAIT_S apart: the remote
    model answers, or the night is skipped. The server answers 503 for a
    moment now and then (a reload, a busy batch); one such answer must not
    cost the whole pass."""
    wait = sleep or time.sleep
    for attempt in range(PING_TRIES):
        try:
            (chat or remote_llm.chat)([{"role": "user", "content": "Reply with the word ok."}],
                                      purpose="reconcile-ping", max_tokens=5, cfg=cfg)
            return True
        except remote_llm.RemoteLLMError:
            if attempt + 1 < PING_TRIES:
                wait(PING_WAIT_S)
    return False


def _intake_pass(**kw) -> dict | None:
    import project_intake
    import same_matter
    got = project_intake.after_run(**kw)
    # Then the offers of a row that may belong with an open row
    # (same_matter.py), which read the links just made.
    same_matter.after_run(conn=kw.get("conn"), now=kw.get("now"))
    return got


def run(*, dry_run: bool = False, only: str = "", now: datetime | None = None,
        rows: list[dict] | None = None, judge=None, sync=None, ping=None,
        store_conn=None, index=None, user: set[str] | None = None, brief_of=None,
        events=None, own_sent: dict | None = None, intake=None) -> dict:
    """The night's pass. Returns the run record (counts, never text). A
    group none of whose rows changed since its last reconcile (row_changed)
    makes no model call and is counted as unchanged; `events` and
    `own_sent` stand in for the ledger's events and the mail tick's record
    of the user's sends. Last, the project link at intake places the rows
    made in its window that have no project (`intake` stands in for it);
    its links join the record's `linked` with `"by": "intake"`."""
    import mail_privacy
    now = now or _now()
    t0 = time.monotonic()
    rec: dict = {"ts": now.isoformat(timespec="seconds"), "dry_run": dry_run, "only": only}
    if not (ping or reader_up)():
        rec.update(skipped="the remote model did not answer", seconds=round(time.monotonic() - t0, 1))
        remote_llm.append(RUNS, rec)
        return rec
    synced = (sync or (lambda: mail_privacy.sync_briefs(cap=BRIEF_CAP, now=now)))()
    rec["briefs"] = synced if isinstance(synced, dict) else {}
    rows = rows if rows is not None else _ledger.with_owner_decisions(_ledger.get_open_entries())
    rows = [r for r in rows if (r.get("status") or "open") in _ledger.OPEN_STATUSES]
    index = index if index is not None else mail_privacy.load_index()
    user = user if user is not None else mail_privacy._user_addresses()
    conn = store_conn if store_conn is not None else _store_conn()
    votes = tagger_votes(project_map(conn)[0])
    grp, linked = groups(rows, conn, only=only, link=(lambda *a: None) if dry_run else None,
                         votes=votes)
    df = doc_freq(rows)
    table = thread_table(index, now=now, user=user)
    judge = judge or _hosted_judge
    st = load_state()
    found = events if events is not None else ledger_events_since([r["id"] for r in rows])
    own_sent = own_sent if own_sent is not None else _own_sent()
    rec.update(rows=len(rows), groups=len(grp), linked=linked, proposed=[], closed=[], noted=[],
               threaded=[], filed=0, skipped=[], failed=[], unchanged=[], cost_usd=0.0)
    for g in grp:
        changed = [r["id"] for r in g["rows"]
                   if row_changed(r, _ts(st["rows"].get(r["id"])), now=now, events=found, index=index,
                                  own_sent=own_sent, table=table, df=df, people=g["people"])]
        if not changed:
            rec["unchanged"].append(g["label"])
            continue        # nothing new since the judge last read these rows
        items, threads = items_for(g, index=index, df=df, user=user, now=now, brief_of=brief_of,
                                   table=table)
        if not any(it.get("thread") or it.get("candidate_threads") for it in items):
            continue        # nothing the mail can say about these rows
        try:
            text, cost = judge(prompt_for(g, items, now=now))
        except Exception as e:
            rec["failed"].append({"group": g["label"], "error": str(e)[:160]})
            print(f"ledger_reconcile: {g['label']}: {str(e)[:200]}", file=sys.stderr)
            continue
        rec["cost_usd"] = round((rec["cost_usd"] or 0) + float(cost or 0), 4)
        verdicts = parse_verdicts(text, items, threads)
        if not verdicts:
            rec["failed"].append({"group": g["label"], "error": "no verdicts parsed"})
            continue
        out = apply(g, items, threads, verdicts, now=now, dry_run=dry_run, store_conn=conn)
        for k in ("proposed", "closed", "noted", "threaded", "skipped"):
            rec[k].extend(out.get(k) or [])
        rec["filed"] += out["filed"]
        if not dry_run:
            for r in g["rows"]:
                st["rows"][r["id"]] = _iso(now)
            st["projects"][g["project"] or LOOSE_LABEL] = _iso(now)
            try:
                save_state(st, now)
            except Exception as e:
                print(f"ledger_reconcile: state not saved: {str(e)[:160]}", file=sys.stderr)
    if not dry_run and not only:
        # The project link at intake over the rows made in the last days,
        # closed ones too: a row made and closed between two nights is
        # placed as well (a guess, annotation only).
        got = (intake or _intake_pass)(conn=conn, now=now, votes=votes, index=index) or {}
        rec["linked"].extend({**x, "by": "intake"} for x in got.get("linked") or [])
    rec["seconds"] = round(time.monotonic() - t0, 1)
    remote_llm.append(RUNS, rec)
    return rec


def summary_line(rec: dict) -> str:
    if rec.get("skipped") and isinstance(rec["skipped"], str):
        return f":broom: Reconcile skipped: {rec['skipped']}. Nothing was read or written."
    parts = [f"{rec.get('rows', 0)} rows in {rec.get('groups', 0)} groups"]
    n = len(rec.get("proposed") or [])
    parts.append(f"{n} look{'s' if n == 1 else ''} done (on the morning card)")
    if rec.get("closed"):
        parts.append(f"{len(rec['closed'])} closed at once (a note with Not done in {_card_place()})")
    parts.append(f"{len(rec.get('noted') or [])} notes")
    if rec.get("threaded"):
        parts.append(f"{len(rec['threaded'])} rows given their thread")
    if rec.get("linked"):
        parts.append(f"{len(rec['linked'])} rows placed in projects")
    if rec.get("unchanged"):
        parts.append(f"{len(rec['unchanged'])} groups unchanged, not read")
    if rec.get("failed"):
        parts.append(f"{len(rec['failed'])} groups failed")
    cost = rec.get("cost_usd")
    tail = f"; ${cost:.2f}" if cost else ""
    head = ":broom: Reconcile (dry run): " if rec.get("dry_run") else ":broom: Reconcile: "
    return head + "; ".join(parts) + tail + "."


def _post(text: str) -> None:
    """The night's summary line: a diagnostic, posted only in debug mode
    (chat_notify, Debug mode). The rows it found reach the morning card."""
    try:
        import chat_alerts
        chat_alerts.post_to_chat(chat_alerts.health_channel_key(), text, diagnostic=True, light="reconcile")
    except Exception as e:
        print(f"ledger_reconcile: post failed: {str(e)[:160]}", file=sys.stderr)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="the night's pass")
    r.add_argument("--dry-run", action="store_true", help="judge, write nothing, print counts")
    r.add_argument("--project", default="", help="one project's rows only")
    r.add_argument("--post", action="store_true", help="post the summary line to the health channel")
    sub.add_parser("status", help="the switch and the last run")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        runs = remote_llm.read(RUNS)
        print(json.dumps({"active": active(), "last": runs[-1] if runs else None}, indent=2,
                         default=str))
        return 0
    if not a.dry_run:
        # The pause holds the whole night, the housekeeping too. A row that
        # changes meanwhile is read on the first night after it (row_changed).
        import ea_config
        stop = ea_config.pause_exit("ledger_reconcile")
        if stop is not None:
            return stop
    on = active()
    if not on:
        print("ledger_reconcile: off (reconcile switch, or mail not enforced)", file=sys.stderr)
    else:
        rec = run(dry_run=a.dry_run, only=a.project)
        line = summary_line(rec)
        print(json.dumps(rec, default=str))
        print(line)
        if a.post:
            _post(line)
    return 0 if _housekeeping(a) or on else EXIT_OFF


def _housekeeping(a) -> bool:
    """The night's housekeeping after the reconcile, on the same cron line
    (row_housekeeping.night, behind its own switch): old rows whose notes
    went out of date. Not on a dry run or a one-project run. True when it
    ran."""
    if a.dry_run or a.project:
        return False
    try:
        import row_housekeeping
        return row_housekeeping.night() is not None
    except Exception as e:
        print(f"ledger_reconcile: housekeeping failed: {str(e)[:200]}", file=sys.stderr)
        return False


if __name__ == "__main__":
    sys.exit(main())
