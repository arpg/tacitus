#!/usr/bin/env python3
"""Mail gate: what the hosted model's bulk lanes (Claude, Codex or any
other) may see of the mail when the mail switch is `enforce`
(docs/remote-llm.md, "Enforce").

The remote model reads every message first (mail_privacy.py). The
preprocessor's detectors still run on the raw inbox, because a reply the
remote model files as FYI still proves a thread is not dropped; this
module filters and rewrites what the detectors return before the ledger,
the scheduling queue or the briefing file sees it:

  * actionable mail (needs a reply, a task, a decision or a meeting time)
    passes as the remote model's record: summary, ask, due date, offered
    times. The subject, sender and ids stay, so a lane can name the item
    and pull the thread when it acts on it. The message text does not.
  * FYI and awaiting-reply mail is left out. The remote digest posts it.
  * mail kept on the machine (keep level local: the keep_from_frontier
    list, applicant mail the user has not engaged with) is left out. Mail
    kept at `summary` passes as above with no verbatim quote; at `facts`
    it passes as mail_privacy.FACT_FIELDS alone (sender, subject, dates,
    times, the kind of ask, file names), with no text and no summary.
    Each kept item says its level in plain words (`kept_level`).
  * mail the remote model has not read yet is held: it is left out of
    this run and out of the run's seen sets, so a later run surfaces it.
    Mail still unread HOLD_LIMIT after it arrived passes as sender,
    subject and ids only, so an endpoint outage never loses it.

Bot runs (a room, a thread, the DM) pull single threads through the
mediator; the mediator keeps local threads from the cron lanes and hands
every lane a kept message at its level (mail_privacy.release_filter).
Outside `enforce` every call passes its input through unchanged, except
an item about mail that a rule the user stated keeps private: it passes as
its facts, with its level and one line in place of the text (Gate._stated).
"""
from __future__ import annotations

import json
import queue
import sys
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import remote_llm  # noqa: E402

HOLD_LIMIT = timedelta(hours=4)
READ_BUDGET_S = 60.0
PREVIEW_KEYS = ("body_preview", "bodyPreview", "preview", "snippet", "latest_preview")


def active(cfg: dict | None = None) -> bool:
    return remote_llm.enforcing("mail", cfg)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(s: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def remote_text(rec: dict) -> str:
    """The remote model's record as one short paragraph, in place of the
    message text."""
    res = rec.get("result") or {}
    parts = []
    if res.get("sensitivity") == "confidential":
        parts.append(f"[confidential: {res.get('confidential_kind') or 'other'}]")
    if res.get("summary"):
        parts.append(str(res["summary"]).strip())
    if res.get("ask"):
        parts.append(f"Ask: {str(res['ask']).strip()}")
    if res.get("deadline"):
        parts.append(f"Due: {res['deadline']}")
    times = [t for t in res.get("offered_times") or [] if t]
    if times:
        parts.append("Offered times: " + ", ".join(times[:8]))
    if res.get("links"):
        parts.append("Links: " + ", ".join(str(u) for u in res["links"][:4]))
    names = [a.get("name") for a in res.get("attachments") or [] if isinstance(a, dict) and a.get("name")]
    if names:
        parts.append("Files: " + ", ".join(names[:4]))
    return " ".join(parts)[:1200]


def _record_fields(rec: dict, level: str = "full") -> dict:
    """The record's fields an item carries: no verbatim quote below full."""
    import mail_privacy
    res = mail_privacy._completion_record(rec.get("result") or {})
    out = {k: res.get(k) for k in ("state", "needs_reply", "response_mode", "ask", "deadline", "scheduling",
                                    "offered_times", "people", "tone", "domain")}
    if mail_privacy.letter_of(res):
        out["letter"] = mail_privacy.letter_of(res)
    if mail_privacy.work_of(res):
        out["work"] = mail_privacy.work_of(res)
    for k in ("links", "quotes", "attachments"):
        if res.get(k) and (k != "quotes" or level == "full"):
            out[k] = res[k]
    return out


def _swap_previews(item: dict, text: str) -> dict:
    out = {k: v for k, v in item.items() if k not in PREVIEW_KEYS}
    had = [k for k in PREVIEW_KEYS if k in item]
    for k in had or ["body_preview"]:
        out[k] = text
    return out


def level_view(item: dict, rec: dict, dec: dict) -> dict:
    """A detector's item as the lanes get it at its keep level: the record
    in place of the text (full, summary), or FACT_FIELDS alone (facts).
    A kept item names its level in plain words."""
    import mail_privacy
    import privacy_rules
    level = dec.get("level", "full")
    o = _swap_previews(item, remote_text(rec) if level != "facts" else "")
    o["remote_record"] = _record_fields(rec, level)
    if level == "full":
        return o
    o["kept_level"] = privacy_rules.plain(level)
    if dec.get("reason"):
        o[mail_privacy.KEPT_FIELD] = dec["reason"]
    return mail_privacy.facts_view(o) if level == "facts" else o


def actionable(rec: dict) -> bool:
    import mail_privacy
    res = rec.get("result") or {}
    return bool(res.get("needs_reply")) or res.get("state") in mail_privacy.ACTION_STATES


class Gate:
    """One preprocessor run's view of the mail. Build it over the messages
    the run fetched; then pass each detector's output through `items`, and
    the fetched list through `ready` before it marks anything seen."""

    def __init__(self, msgs: list[dict], *, label: str, graph=None, chat=None,
                 budget_s: float = READ_BUDGET_S, cfg: dict | None = None,
                 now: datetime | None = None):
        self.cfg = cfg if cfg is not None else remote_llm.config()
        self.on = active(self.cfg)
        self.label = label
        self.now = now or _now()
        self.counts: Counter = Counter()
        self.held: set[str] = set()
        self.error = ""
        self.msgs = {m.get("id"): m for m in msgs if m.get("id")}
        self.index = {"by_id": {}, "by_conv": {}, "by_key": {}}
        self.user: set[str] = set()
        self.graph = graph
        # {message or conversation id: keep level} where the rules the user
        # stated hold alone (_stated), else None.
        self.levels: dict[str, str] | None = None
        if not self.on:
            self._stated(msgs)
            return
        try:
            import mail_privacy
            self.user = mail_privacy._user_addresses()
            self.index = mail_privacy.load_index()
            unread = [m for m in msgs if self._needs_read(m)]
            if unread:
                self._read(unread, graph, chat, budget_s)
                self.index = mail_privacy.load_index()
        except Exception as e:
            # Unread mail stays held; nothing raw goes through on an error.
            self.error = str(e)[:200]
            print(f"mail_gate: {self.error}", file=sys.stderr)

    # ── the stated rules alone ───────────────────────────────────────

    def _stated(self, msgs: list[dict]) -> None:
        """With the mail switch off, the level the rules the user stated give
        each fetched message and its thread, where he stated any
        (mail_privacy.by_stated_rules); no model reads. What is found is
        stored as a read's is (mail_privacy._store_closer), so a list, a row
        and a later run that hold less of the mail decide the same. A message
        whose check fails is kept."""
        import mail_privacy
        import privacy_rules
        if not mail_privacy.by_stated_rules(self.cfg):
            return
        self.levels = {}
        ctx: dict = {}
        self.line = mail_privacy.private_line(ctx)
        try:
            self.index = mail_privacy.load_index()
            ctx = mail_privacy.gate_context(self.cfg)
            self.line = mail_privacy.private_line(ctx)
            rows = ctx["read_rows"] = {}
            ctx["closer"] = {}
            for m in self.msgs.values():
                rows.setdefault(m.get("conversationId") or "", []).append(m)
        except Exception as e:
            print(f"mail_gate: the privacy rules could not be asked, mail stays private: {str(e)[:120]}",
                  file=sys.stderr)
            self.levels = {m: "local" for m in self.msgs}
            return
        for mid, m in self.msgs.items():
            conv = m.get("conversationId") or ""
            try:
                level = mail_privacy.row_decision(m, self.index, ctx["cfg"], ctx, conv=conv)[1]["level"]
            except Exception:
                level = "local"
            for key in {mid, conv} - {""}:
                self.levels[key] = privacy_rules.stricter(self.levels.get(key, "full"), level)
        if not ctx.get("unread"):
            try:
                mail_privacy._store_closer(ctx["closer"], ctx["cfg"])
            except Exception as e:
                print(f"mail_gate: a keep level was not stored: {str(e)[:120]}", file=sys.stderr)

    def held_level(self, item: dict) -> str:
        """The level the stated rules give an item's message and thread; an
        item about mail this run did not fetch is kept."""
        import privacy_rules
        ids = {item.get(k) for k in ("message_id", "id", "conversation_id", "conversationId")} - {None, ""}
        found = [self.levels[i] for i in ids if i in self.levels]
        return min(found, key=privacy_rules.rank, default="local")

    def _stated_view(self, item: dict) -> dict:
        """A detector's item where the stated rules hold alone: as it is, or
        its facts with one line in place of its text. No summary of it
        exists. Its level goes with it, so each list and lane cuts it to
        what the level lets it show (item_context.entry_view)."""
        import mail_privacy
        import privacy_rules
        level = self.held_level(item)
        if level == "full":
            return item
        self.counts[f"kept_{level}"] += 1
        view = mail_privacy.facts_view(_swap_previews(item, ""))
        view.update({k: self.line for k in PREVIEW_KEYS if k in item} or {"body_preview": self.line},
                    keep_level=level, kept_level=privacy_rules.plain(level))
        return view

    # ── reading ──────────────────────────────────────────────────────

    def _names_user(self, msg: dict) -> bool:
        """The sender line names the user: no request to him, and no proof
        that he sent it (_own)."""
        import own_mail
        return own_mail.from_line_names(msg, self.user)

    def _own(self, msg: dict) -> bool:
        """The mailbox shows the message as sent by the user (own_mail.py)."""
        import mail_privacy
        import own_mail
        if not self._names_user(msg):
            return False
        try:
            self.graph = getattr(self, "graph", None) or mail_privacy._default_graph()
            return own_mail.sent_by_user(msg, self.user, self.graph)
        except Exception:
            return False

    def _needs_read(self, msg: dict) -> bool:
        import mail_privacy
        rec = self.index["by_id"].get(msg.get("id"))
        return (not msg.get("isDraft") and not self._own(msg)
                and (mail_privacy.never_asked(rec) or mail_privacy.waits_for_server(rec)))

    def _read(self, msgs: list[dict], graph, chat, budget_s: float) -> None:
        """Extract the unread messages now, four at a time, for at most
        budget_s. Workers are daemon threads: a late call never holds the
        preprocessor open, and a record that lands late serves the next run.
        Mail an earlier try met the server down for comes last, and no
        more of it is asked for once the server gives no answer again."""
        import mail_privacy
        graph = graph or mail_privacy._default_graph()
        todo: queue.Queue = queue.Queue()
        waited = {m.get("id") for m in msgs} & set(self.index["by_id"])
        for m in sorted(msgs, key=lambda m: m.get("id") in waited):
            todo.put(m)
        down = threading.Event()
        left = [len(msgs)]
        lock = threading.Lock()
        done = threading.Event()

        def work():
            while True:
                try:
                    m = todo.get_nowait()
                except queue.Empty:
                    return
                try:
                    # Under the message's claim: a tick reading the same
                    # message at once leaves one model call and one record.
                    if not (down.is_set() and m.get("id") in waited):
                        rec, _asked = mail_privacy.read_once(m, graph=graph, cfg=self.cfg, chat=chat)
                        if mail_privacy.waits_for_server(rec):
                            down.set()
                except Exception as e:
                    print(f"mail_gate: read failed: {str(e)[:120]}", file=sys.stderr)
                with lock:
                    left[0] -= 1
                    if left[0] == 0:
                        done.set()

        for _ in range(min(remote_llm.max_parallel(self.cfg), len(msgs))):
            threading.Thread(target=work, daemon=True).start()
        done.wait(timeout=budget_s)

    # ── classes ──────────────────────────────────────────────────────

    def keep_ctx(self) -> dict:
        """The keep rules' context with this run's config, once per run."""
        import mail_privacy
        if getattr(self, "_ctx", None) is None:
            self._ctx = mail_privacy.keep_context(getattr(self, "cfg", None))
        return self._ctx

    def decision(self, rec: dict | None) -> dict:
        """The keep decision for one record (full for none)."""
        import mail_privacy
        if not rec:
            return dict(mail_privacy._FULL)
        return mail_privacy.decision_of(rec, index=getattr(self, "index", None), ctx=self.keep_ctx())

    def _record(self, item: dict) -> dict | None:
        mid = item.get("message_id") or item.get("id") or ""
        rec = self.index["by_id"].get(mid)
        if rec or mid in self.msgs:
            return rec
        # An item about mail this run did not fetch: the thread's strictest
        # kept record speaks for it, else its latest record.
        conv = item.get("conversation_id") or item.get("conversationId") or ""
        allr = self.index["by_conv"].get(conv) or []
        import privacy_rules
        kept = sorted(((privacy_rules.rank(self.decision(r)["level"]), r) for r in allr),
                      key=lambda kr: kr[0])
        if kept and kept[0][0] < privacy_rules.rank("full"):
            return kept[0][1]
        recs = [r for r in allr if r.get("status") == "ok"]
        return max(recs, key=lambda r: r.get("received") or "") if recs else None

    def _listed(self, item: dict) -> bool:
        """The keep list by address, for mail with no usable record."""
        import mail_privacy
        msg = self.msgs.get(item.get("message_id") or item.get("id") or "") or {}
        people = ([mail_privacy._addr(msg.get("from"))] + mail_privacy._addrs(msg.get("toRecipients"))
                  + mail_privacy._addrs(msg.get("ccRecipients")) + mail_privacy._addrs(msg.get("bccRecipients")))
        frm = item.get("from")
        people.append(frm if isinstance(frm, str) else mail_privacy._addr(frm))
        return any(remote_llm.keep_reason(a, self.cfg) for a in people if a)

    def record_fields(self, item: dict) -> dict | None:
        """The remote record's fields (state, scheduling, offered_times, ask,
        ...) for one message, or None when the gate is off, the message
        names the user as its sender, or no good record exists yet."""
        if not self.on:
            return None
        msg = self.msgs.get(item.get("message_id") or item.get("id") or "")
        if msg is not None and self._names_user(msg):
            return None
        rec = self._record(item)
        if not rec or rec.get("status") != "ok":
            return None
        dec = self.decision(rec)
        if dec["level"] == "local":
            return None
        out = _record_fields(rec, dec["level"])
        if dec["level"] == "facts":
            import mail_privacy
            out = {k: out.get(k) for k in mail_privacy.RECORD_FACT_FIELDS if k in out}
        return out

    def classify(self, item: dict) -> tuple[str, dict | None]:
        """(class, record): action | fyi | kept | own | pending | unread.
        `kept` is mail kept on the machine (level local); mail kept at
        facts or summary is action or fyi, and items() gives its view. A
        received message that names the user as its sender is `own`, whose
        view has no text, once it is read and its level is full."""
        mid = item.get("message_id") or item.get("id") or ""
        msg = self.msgs.get(mid)
        if msg is not None and self._own(msg):
            return "own", None
        rec = self._record(item)
        if rec is not None:
            level = self.decision(rec)["level"]
            if level == "local":
                return "kept", rec
            if level == "full" and msg is not None and self._names_user(msg):
                return "own", None
            if rec.get("status") == "ok":
                return ("action" if actionable(rec) else "fyi"), rec
        if self._listed(item):
            return "kept", None
        received = _parse((msg or {}).get("receivedDateTime") or item.get("received") or "")
        if received and self.now - received > HOLD_LIMIT:
            return "unread", None
        return "pending", None

    # ── the run's view ───────────────────────────────────────────────

    def items(self, items: list[dict]) -> list[dict]:
        """A detector's output as the lanes may see it."""
        if not self.on:
            return items if self.levels is None else [self._stated_view(i) for i in items or []]
        out = []
        for it in items or []:
            cls, rec = self.classify(it)
            self.counts[cls] += 1
            if cls == "action":
                dec = self.decision(rec)
                if dec["level"] != "full":
                    self.counts[f"kept_{dec['level']}"] += 1
                out.append(level_view(it, rec, dec))
            elif cls in ("own", "unread"):
                o = _swap_previews(it, "")
                if cls == "unread":
                    o["remote_unread"] = True
                out.append(o)
            elif cls == "pending":
                self.held.add(it.get("message_id") or it.get("id") or "")
        return out

    def acceptances(self, items: list[dict], passed: list[dict]) -> list[dict]:
        """The grounded acceptances (an `acceptance` key, preprocess) that
        `items` left out of `passed`: one whose record asks nothing ("see
        you then" reads as FYI to the model), as its keep level's view
        (level_view: the record's text, or the facts alone); and one kept
        on the machine whose invite code can stage, or whose answer leaves
        a doubt its row must state (`answer`), with no text at all and
        `kept` set, so no model turn ever reads it."""
        if not self.on:
            return []
        have = {i.get("message_id") for i in passed or []}
        out = []
        for it in items or []:
            acc = it.get("acceptance")
            if not isinstance(acc, dict) or it.get("message_id") in have:
                continue
            cls, rec = self.classify(it)
            if cls == "fyi":
                o = level_view(it, rec, self.decision(rec))
            elif cls == "kept" and (acc.get("event") or acc.get("answer")):
                o = _swap_previews(it, "")
                o.update(ask="", kept=True)
            else:
                continue
            out.append(o)
        return out

    def strip(self, items: list[dict]) -> list[dict]:
        """Items that stay whatever the class (counts, thread lists): kept
        threads go, the rest lose their message text."""
        if not self.on:
            return items if self.levels is None else [self._stated_view(i) for i in items or []]
        out = []
        for it in items or []:
            cls, rec = self.classify(it)
            if cls == "kept":
                continue
            o = _swap_previews(it, remote_text(rec) if rec and rec.get("status") == "ok" else "")
            dec = self.decision(rec)
            if dec["level"] == "facts":
                import mail_privacy
                o = mail_privacy.facts_view(_swap_previews(it, ""))
            if dec["level"] != "full":
                import privacy_rules
                o["kept_level"] = privacy_rules.plain(dec["level"])
            out.append(o)
        return out

    def ready(self, msgs: list[dict]) -> list[dict]:
        """The fetched messages a run may mark seen: all but the held."""
        if not self.on:
            return msgs
        return [m for m in msgs if self.classify(m)[0] != "pending"]

    def summary(self) -> dict:
        if not self.on:
            return {"mode": "off"}
        held_msgs = sum(1 for m in self.msgs.values() if self.classify(m)[0] == "pending")
        out = {"mode": remote_llm.mode("mail", self.cfg),
               "note": ("Email text is not in this file. Actionable mail carries the remote "
                        "model's summary; FYI mail and mail kept on the user's machine are left "
                        "out and go to the mail digest. An item marked kept_level is kept from "
                        "hosted models at that level: 'Summary' carries the summary only, "
                        "'Facts only' carries sender, subject, dates and times only. Pull a "
                        "thread with get-conversation when you act on it."),
               "messages_fetched": len(self.msgs), "held_for_remote_read": held_msgs,
               "items": dict(self.counts)}
        if self.error:
            out["error"] = self.error
        return out


def gate(msgs: list[dict], label: str, **kw) -> Gate:
    return Gate(msgs, label=label, **kw)


# ── the remote digest ────────────────────────────────────────────────
# The mail the gate leaves out, posted from the remote model's records by
# code alone, to a place the briefing's chat reader does not read
# (chat_notify.post_digest).

# One line per run: `until` ends its window, `listed` holds the keys of the
# messages it posted. A run that posts nowhere (`muted`) has no `listed`.
DIGEST_STATE = "digest-state.json"
DIGEST_LOCK = "mail-digest.lock"
DIGEST_KEY = "mail-digest"
DIGEST_CAP = 60
DIGEST_FIRST = timedelta(hours=24)
# Mail read after the digest of its time is in the next one, for this long
# after it arrived: a backfill's old mail stays out.
DIGEST_LATE = timedelta(days=3)
# A record is dated when its read starts, so the last digest can have
# missed one dated this long before it.
READ_TIME = timedelta(hours=1)
DOMAIN_ORDER = ("research", "teaching", "service", "professional", "personal")
COMING_DAYS = 7
COMING_CAP = 10


def _list_senders() -> set[str]:
    """Senders the list digest covers; their mail stays out of this one."""
    try:
        import list_digest
        return {str(a).lower() for x in list_digest.load_config().get("lists") or []
                for a in (x.get("senders") or []) + [x.get("list_address") or ""] if a}
    except Exception:
        return set()


def _digests_so_far(since: datetime) -> tuple[datetime, set[str]]:
    """(the time no late mail is listed from before, the keys of the mail
    the digests listed). Nothing tells what a run without `listed` posted,
    so its window stays closed."""
    lines = remote_llm.read(DIGEST_STATE)
    ends = [_parse(st.get("until") or "") or since for st in lines]
    closed = [end for st, end in zip(lines, ends) if not isinstance(st.get("listed"), list)]
    floor = max(closed) if closed else ends[0] - DIGEST_FIRST if ends else since
    return floor, {str(k) for st in lines for k in st.get("listed") or []}


def digest_rows(since: datetime, until: datetime) -> list[tuple[str, dict]]:
    """(kind, record) for the mail left out of the lanes that no digest
    listed yet: `kept` (kept on the machine, any state) and `fyi`, oldest
    first. It arrived in (since, until], or up to DIGEST_LATE before
    `until` and was read after the digest at `since`. The digest goes to
    the user alone, never to a model."""
    import mail_privacy
    floor, listed = _digests_so_far(since)
    floor = max(floor, until - DIGEST_LATE)
    user = mail_privacy._user_addresses()
    lists = _list_senders()
    rows = []
    for rec in mail_privacy.load_index()["by_key"].values():
        got = _parse(rec.get("received") or "")
        if not got or got > until or rec.get("key") in listed:
            continue
        if got <= since:
            read = _parse(rec.get("ts") or "")
            if got <= floor or not read or read <= since - READ_TIME:
                continue
        frm = (rec.get("from") or "").lower()
        if frm in user or frm in lists:
            continue
        if mail_privacy._kept(rec):
            rows.append(("kept", rec))
        elif rec.get("status") == "ok" and not actionable(rec):
            rows.append(("fyi", rec))
    rows.sort(key=lambda kr: kr[1].get("received") or "")
    return rows


def coming_up(since: datetime, until: datetime) -> list[dict]:
    """FYI mail that arrived before `since` with a date in the next
    COMING_DAYS: a dated FYI item stays in the digest until its day."""
    import mail_privacy
    user = mail_privacy._user_addresses()
    lists = _list_senders()
    today = until.astimezone().date()
    out = []
    for rec in mail_privacy.load_index()["by_key"].values():
        got = _parse(rec.get("received") or "")
        res = rec.get("result") or {}
        if not got or got > since or rec.get("status") != "ok" or mail_privacy._kept(rec):
            continue
        if actionable(rec) or (rec.get("from") or "").lower() in user | lists:
            continue
        try:
            due = datetime.strptime(str(res.get("deadline") or "")[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if 0 <= (due - today).days <= COMING_DAYS:
            out.append(rec)
    out.sort(key=lambda r: (r.get("result") or {}).get("deadline") or "")
    return out[:COMING_CAP]


def _line(rec: dict, late: str = "") -> str:
    res = rec.get("result") or {}
    who = rec.get("from") or "unknown sender"
    subj = (rec.get("subject") or "(no subject)").strip()
    text = str(res.get("summary") or "").strip() or "(not read)"
    due = f" Due {res['deadline']}." if res.get("deadline") else ""
    tag = ""
    try:
        import mail_privacy
        import privacy_rules
        level = mail_privacy.level_of(rec)
        if level in ("facts", "summary"):
            # A hosted model saw this one at its level only.
            tag = f" ({privacy_rules.plain(level)})"
    except Exception:
        pass
    return f"• *{who}*, {subj}{tag}{late}: {text}{due}"


def render_digest(rows: list[tuple[str, dict]], since: datetime,
                  coming: list[dict] | None = None) -> str:
    if not rows:
        return ""
    kept = [r for k, r in rows if k == "kept"]
    fyi = [r for k, r in rows if k == "fyi"]
    local = since.astimezone()
    out = [f"*Mail your own model held back from the hosted models since {local:%a %H:%M}* "
           f"({len(fyi)} FYI, {len(kept)} kept). Written by your own model; no hosted model "
           "read their text. Ask in #ea to act on one."]

    def line(rec: dict) -> str:
        got = _parse(rec.get("received") or "")
        late = f" (arrived {got.astimezone():%a %H:%M}, read late)" if got and got <= since else ""
        return _line(rec, late)
    shown = 0
    if kept:
        out.append("\n*Kept on your machine*")
        for r in kept[:DIGEST_CAP]:
            res = r.get("result") or {}
            flag = " *Needs your reply.*" if res.get("needs_reply") else ""
            out.append(line(r) + flag)
            shown += 1
    by_domain: dict[str, list] = {}
    for r in fyi:
        by_domain.setdefault((r.get("result") or {}).get("domain") or "other", []).append(r)
    for dom in list(DOMAIN_ORDER) + sorted(set(by_domain) - set(DOMAIN_ORDER)):
        recs = by_domain.get(dom) or []
        if not recs or shown >= DIGEST_CAP:
            continue
        out.append(f"\n*{dom.capitalize()}*")
        for r in recs:
            if shown >= DIGEST_CAP:
                break
            out.append(line(r))
            shown += 1
    if len(rows) > shown:
        out.append(f"\n…and {len(rows) - shown} more.")
    if coming:
        out.append("\n*Coming up* (FYI mail from earlier with a date this week)")
        out += [_line(r) for r in coming]
    return "\n".join(out)


def _post_digest(text: str, now: datetime) -> bool:
    """On the web chat a new thread in the digest channel; on Slack the
    `mail-digest` webhook. With neither (Slack without that webhook, or no
    chat) it posts nothing and says so: the EA channel is never the
    fallback. A diagnostic: it posts only in debug mode, and with debug
    mode off the digest's window still moves on (chat_notify, Debug mode).
    Kept mail with an ask still reaches the briefing as its own ledger row
    (mail_privacy, KEPT_PREFIX)."""
    import chat_notify
    got = chat_notify.post_digest(DIGEST_KEY, text, diagnostic=True)
    if got is None:
        print(f"mail_gate digest: no digest channel on the {chat_notify.frontend_name()} "
              "chat (on Slack, map a `mail-digest` webhook); nothing posted", file=sys.stderr)
        return False
    return bool(got)


def digest(*, dry_run: bool = False, now: datetime | None = None, post=None) -> dict:
    """Post the left-out mail since the last digest. Runs only in enforce.
    With debug mode off the digest goes nowhere, so it is not built (a
    caller with its own `post` builds it either way). One run at a time: a
    second one would post the same mail."""
    if not active():
        return {"skipped": "mail switch is not enforce"}
    import mail_privacy
    try:
        with mail_privacy._tick_lock(DIGEST_LOCK):
            return _digest(dry_run=dry_run, now=now or _now(), post=post)
    except mail_privacy._Busy:
        return {"skipped": "another digest is running"}


def _digest(*, dry_run: bool, now: datetime, post) -> dict:
    if not dry_run and post is None:
        import chat_notify
        if chat_notify.diagnostic_muted(DIGEST_KEY, "the mail digest"):
            # Debug mode is off, so nobody reads the digest: it is not
            # built, and its window moves on as after a post.
            remote_llm.append(DIGEST_STATE, {"ts": now.isoformat(timespec="seconds"),
                                             "until": now.isoformat(timespec="seconds"),
                                             "rows": 0, "muted": True})
            return {"skipped": "debug mode is off", "posted": False}
    st = (remote_llm.read(DIGEST_STATE) or [{}])[-1]
    since = _parse(st.get("until") or "") or (now - DIGEST_FIRST)
    rows = digest_rows(since, now)
    keys = {rec.get("key") for _, rec in rows}
    text = render_digest(rows, since, [r for r in coming_up(since, now) if r.get("key") not in keys])
    if dry_run:
        return {"rows": len(rows), "kept": sum(1 for k, _ in rows if k == "kept"),
                "chars": len(text)}
    if text and not (post or _post_digest)(text, now):
        return {"error": "post failed", "rows": len(rows)}
    remote_llm.append(DIGEST_STATE, {"ts": now.isoformat(timespec="seconds"),
                                     "until": now.isoformat(timespec="seconds"),
                                     "rows": len(rows), "listed": sorted(map(str, keys))})
    return {"posted": bool(text), "rows": len(rows)}


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("digest", help="post the mail left out of the lanes since the last digest")
    d.add_argument("--dry-run", action="store_true", help="counts only; posts nothing")
    sub.add_parser("status", help="the switch and the last digest")
    a = ap.parse_args(argv)
    if a.cmd == "digest":
        print(json.dumps(digest(dry_run=a.dry_run)))
    else:
        last = (remote_llm.read(DIGEST_STATE) or [{}])[-1]
        print(json.dumps({"enforce": active(), "last_digest": last}))
    return 0


if __name__ == "__main__":
    # A tick: its Graph calls run in the background lane unless its caller
    # set one (retry_policy.graph_lane).
    import retry_policy
    retry_policy.set_graph_lane(retry_policy.BACKGROUND, only_if_unset=True)
    raise SystemExit(main())
