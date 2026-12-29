"""Persistent per-contact writing-style profiles.

The authoritative per-recipient style source. It accumulates rather
than sampling a window, so a contact outside the last two weeks of sent
mail still has a profile:
  - SQLite at ~/.ea/state/style-profiles.db (WAL, same conventions as
    the ledger). Coverage grows monotonically: every contact ever
    emailed keeps a durable profile.
  - Incremental: `update_from_messages(sent)` is called by the
    preprocessor with the sent mail it ALREADY fetched (zero extra API
    calls); a sentDateTime watermark makes re-runs idempotent.
  - Few-shot samples: the latest 3 real message snippets per contact
    (quoted history stripped). At draft time the model mimics actual
    examples, not feature descriptions.

CLI (allowlisted for the drafting lanes):
    python3 style_profiles.py get --contact alice@host.edu   # profile+samples
    python3 style_profiles.py sync [--days 180]              # backfill/cron
    python3 style_profiles.py stats

`sync` reads Sent Items, which needs the mail token. The resident holds
no token under mail mediation, so its `sync` goes to the mediator, which
runs it as the owner (mail_mediation.SAFE). `get` and `stats` read the
local database only and run in place everywhere.

Mail kept from hosted models. The database is resident space, and every
hosted lane reads it through `get` (the chat lane, the email-author
subagent, the scheduling agent's tool, a Codex turn). So no text of a
message kept below full goes into it: the owner's process that writes
the profiles (the preprocessor, the sync) asks the one keep decision for
each sent message (mail_privacy.row_decision: the keep list, the owner's
privacy rules, the thread's level). A kept message gives the profile its
numbers and the closing word alone (`Best`, never `Best, Kit`); its
sample and its closing line go to the owner-private store KEPT_DB. Each
write pass also moves out what the database still holds of a contact the
keep list or a rule now keeps (the rule as it stands for that address),
with SQLite's secure delete on, so the text leaves the file. A kept
contact's profile from `get` is then numbers and closing words only.
The first sync after this reads back FIRST_PURGE_DAYS once, so older
samples get the per-message decision too.

profile_for() is the owner-side read that puts the kept samples back for
a reader item_context.view lets have them: the local writer
(email_writer, reader `local`), and a hosted reader in a chat turn the
owner started (item_context.owner_turn's proof) when his `chat_reads`
setting is `full`. No other reader gets them, and a resident process
never does (it cannot open the owner store).
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import owner_trust as _owner_trust  # noqa: E402

EA_DIR = _owner_trust.ea_dir()
DB_PATH = EA_DIR / "state" / "style-profiles.db"

MAX_SAMPLES_PER_CONTACT = 3
SNIPPET_CHARS = 700
# The samples and closing lines of mail kept from hosted models: in the
# owner-private directory, read and written by owner processes only.
KEPT_DB = "style-kept.db"
# Above this many To: addresses the message is a broadcast, and its
# voice is no model for a draft to any single recipient. Five keeps
# genuine working threads, which run four or five deep.
MAX_CONVERSATION_RECIPIENTS = 5

_GREETING_RE = re.compile(
    r"^(hey|hi|hello|dear|good (?:morning|afternoon|evening))\b[ ,]*(\w*)",
    re.IGNORECASE)
_CLOSING_WORDS = ("best", "cheers", "thanks", "thank you", "regards",
                  "sincerely", "all the best", "take care", "warmly")
# A closing is a few words ("Thanks,", "All the best,", "Best, Kit"). A
# longer line that starts with "Thanks," is the last sentence of the body.
CLOSING_MAX_WORDS = 4
_CONTRACTION_RE = re.compile(
    r"\b(?:don't|can't|won't|isn't|aren't|it's|i'm|i'll|i've|we're|"
    r"we'll|that's|there's|doesn't|didn't|haven't|you're|let's)\b",
    re.IGNORECASE)
# Marking a judgment AS a judgment is the single strongest signal in
# the user's longer mail, and it is audience-dependent: densest to faculty
# peers, absent to students. A draft that asserts where he would hedge
# reads as someone else's writing.
_HEDGE_RE = re.compile(
    r"(?i)\b(?:i think|i believe|as i see it|imo|in my (?:view|opinion)|"
    r"it seems|seems like|my sense|i suspect|i'd say|i would say|my read|"
    r"i don't follow|not sure|perhaps|maybe|probably|i'm inclined)\b")
# Outlook quoted-history dividers: everything after is not the user's text
_QUOTE_SPLIT_RE = re.compile(
    r"_{10,}|(?:^|\n)From: .+?(?:\n|$)|(?:^|\n)On .{10,80} wrote:",
    re.IGNORECASE)


def _connect() -> sqlite3.Connection:
    """The profiles database, through ledger.guarded_connect: an owner
    process opens it only after the shared-database checks, and never
    creates the directory or the file itself."""
    try:
        import ledger
    except ImportError:
        from preprocessor import ledger
    if not ledger._is_owner():
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = ledger.guarded_connect(DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    # A sample moved out for a kept contact leaves no text in the file.
    con.execute("PRAGMA secure_delete=ON")
    con.executescript("""
        CREATE TABLE IF NOT EXISTS profiles (
            contact TEXT PRIMARY KEY,
            display_name TEXT DEFAULT '',
            greeting TEXT DEFAULT '',
            closing TEXT DEFAULT '',
            sum_words INTEGER DEFAULT 0,
            samples INTEGER DEFAULT 0,
            contraction_hits INTEGER DEFAULT 0,
            last_sent_at TEXT DEFAULT '',
            updated_at TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS snippets (
            contact TEXT,
            sent_at TEXT,
            snippet TEXT,
            PRIMARY KEY (contact, sent_at)
        );
        CREATE TABLE IF NOT EXISTS sync_state (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        -- Per-message stats. The aggregate columns on `profiles` cannot
        -- answer what calibrates a draft: a mean word count follows one
        -- long outlier, and a last-write-wins `closing` reports a word
        -- for a contact who mostly signs off bare. Keep the rows and
        -- reduce on read.
        CREATE TABLE IF NOT EXISTS msgs (
            contact TEXT,
            sent_at TEXT,
            words INTEGER DEFAULT 0,
            greeting TEXT DEFAULT '',
            closing TEXT DEFAULT '',
            contractions INTEGER DEFAULT 0,
            questions INTEGER DEFAULT 0,
            exclamations INTEGER DEFAULT 0,
            hedges INTEGER DEFAULT 0,
            PRIMARY KEY (contact, sent_at)
        );
    """)
    return con


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_HTML_DROP_RE = re.compile(r"(?is)<(script|style|head)\b.*?</\1>")
_HTML_BREAK_RE = re.compile(r"(?i)</?(?:br|p|div|tr|li|h[1-6])\b[^>]*>")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
# Quoted history that survives the divider cut: Outlook buries these
# inside markup, so they only surface once the tags are gone.
_QUOTE_TAIL_RE = re.compile(
    r"(?im)^\s*(?:-{3,}\s*original message|sent from my |get outlook for )")
# Signature delimiters ("--" or "-- <first name>" on its own line) are
# Outlook's, not punctuation, and would otherwise read as dashes he typed.
_SIG_DELIM_RE = re.compile(r"(?m)^\s*-{2,}\s*$|^\s*-{2,}\s*(?:[A-Z][\w.\'-]*\s*){1,3}$")
# The two forms the no-em-dash rule covers. Counted apart because they
# behave differently: the true character is almost always pasted in,
# while the double hyphen is something he actually types in casual mail.
_TRUE_EM_DASH_RE = re.compile("\u2014")
_DOUBLE_HYPHEN_RE = re.compile(r"(?<=\s)--(?=\s)|(?<=\w)--(?=\w)")
_MARKDOWN_RE = re.compile(r"\*\*\w|^#{2,}\s|^\s*```", re.MULTILINE)
# Meeting-invite boilerplate. Outlook sends it over the user's signature on
# every Zoom hold, so it reads as his prose and drags the profile of
# anyone he meets with regularly toward text he never wrote.
_INVITE_BOILERPLATE_RE = re.compile(
    r"(?im)^\s*(?:.{0,60}is inviting you to a scheduled zoom meeting"
    r"|join zoom meeting|microsoft teams meeting"
    r"|meeting id:\s*\d|one tap mobile|dial by your location"
    r"|_+ *$)")


def _html_to_text(body: str) -> str:
    """Markup to text, preserving line structure.

    Collapsing block tags to spaces would leave the whole email on one
    line, and the closing lives on the last line: every contact would
    then look like they get a bare sign-off.
    """
    if "<" not in (body or ""):
        return body or ""
    t = _HTML_DROP_RE.sub(" ", body)
    t = _HTML_BREAK_RE.sub("\n", t)
    t = _HTML_TAG_RE.sub("", t)
    t = html.unescape(t).replace(" ", " ").replace("\r", "")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n{3,}", "\n\n", t)


def _own_text(body: str) -> str:
    """The user's text only, cut at the first quoted-history divider."""
    text = _QUOTE_SPLIT_RE.split(body or "", maxsplit=1)[0].strip()
    for pattern in (_QUOTE_TAIL_RE, _INVITE_BOILERPLATE_RE):
        m = pattern.search(text)
        if m:
            text = text[:m.start()].strip()
    return text


def closing_ok(line: str) -> bool:
    """True for a line short enough to be a closing."""
    return len((line or "").split()) <= CLOSING_MAX_WORDS


def contraction_guidance(rate: float) -> str:
    """The instruction a writer follows for a contraction rate (the share
    of emails with at least one). A yes/no flag turned a rate of 0.33 into
    "no contractions", and the writer then used none: further from the
    user than either habit."""
    pct = round(100 * rate)
    if rate < 0.15:
        return f"rarely ({pct}% of emails): write the words out (do not, I will)"
    if rate < 0.6:
        return (f"sometimes ({pct}% of emails): use one or two where they read "
                "naturally (I'll, it's, don't); do not write them all out")
    return f"usually ({pct}% of emails): use natural contractions (don't, I'll, it's)"


def _extract_features(text: str) -> dict:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    greeting = ""
    if lines:
        m = _GREETING_RE.match(lines[0])
        if m:
            word = m.group(1).capitalize()
            greeting = f"{word} {{name}}," if m.group(2) else f"{word},"
    closing = ""
    for ln in reversed(lines[-4:]):
        if not closing_ok(ln):
            continue
        low = ln.lower().rstrip(",.!")
        for c in _CLOSING_WORDS:
            if low == c or low.startswith(c + ","):
                closing = ln.rstrip(",.")
                break
        if closing:
            break
    body = _SIG_DELIM_RE.sub("", text)
    return {
        "greeting": greeting,
        "closing": closing,
        "words": len(text.split()),
        "contractions": bool(_CONTRACTION_RE.search(text)),
        "questions": text.count("?"),
        "exclamations": text.count("!"),
        "hedges": len(_HEDGE_RE.findall(text)),
        "true_em_dashes": len(_TRUE_EM_DASH_RE.findall(body)),
        "double_hyphens": len(_DOUBLE_HYPHEN_RE.findall(body)),
        # Markdown in an email means the text was pasted from a document
        # or a model, so its punctuation is not evidence of his hand.
        "pasted_markdown": bool(_MARKDOWN_RE.search(body)),
    }


def _keep_snippet(con: sqlite3.Connection, addr: str, sent_at: str, text: str) -> None:
    """Store this message's snippet and keep only the latest
    MAX_SAMPLES_PER_CONTACT for the contact. A message seen again (a sync
    revisiting the briefing's previews) goes through here too, so a long
    revisit cannot leave a contact with every snippet in its window."""
    con.execute("INSERT OR REPLACE INTO snippets (contact, sent_at, snippet) VALUES (?, ?, ?)",
                (addr, sent_at, text[:SNIPPET_CHARS]))
    con.execute("""
        DELETE FROM snippets WHERE contact = ? AND sent_at NOT IN (
            SELECT sent_at FROM snippets WHERE contact = ?
            ORDER BY sent_at DESC LIMIT ?)
    """, (addr, addr, MAX_SAMPLES_PER_CONTACT))


# ── mail kept from hosted models (the module's doc) ───────────────────

def _owner() -> bool:
    """An owner process: the only kind that decides a keep level and opens
    the kept store."""
    try:
        import remote_llm
        return bool(remote_llm._owner())
    except Exception:
        return False


def _levels():
    import privacy_rules
    return privacy_rules


def _kept_level(level: str) -> bool:
    """Below full on the keep ladder (privacy_rules.LEVELS)."""
    pr = _levels()
    return pr.rank(level) < pr.rank("full")


def closing_word(closing: str) -> str:
    """The closing word a closing line starts with (`Best` of `Best,
    Kit`): one of the fixed words, never the rest of the line."""
    low = (closing or "").strip().lower().rstrip(",.!")
    for c in _CLOSING_WORDS:
        if low == c or low.startswith(c + ","):
            return closing.strip()[:len(c)]
    return ""


def _kept_connect(create: bool = False) -> sqlite3.Connection | None:
    """The owner-private store of kept samples and closing lines; None
    outside an owner process, or when there is none and `create` is
    false. Never through a link."""
    if not _owner():
        return None
    import owner_trust
    d = owner_trust.private_dir()
    owner_trust.check_owner_dir(d)
    path = d / KEPT_DB
    if os.path.lexists(path):
        owner_trust.check_owner_file(path)
    elif not create:
        return None
    else:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600))
    con = sqlite3.connect(str(path), timeout=15)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA secure_delete=ON")
    con.execute("""
        CREATE TABLE IF NOT EXISTS kept (
            contact TEXT,
            sent_at TEXT,
            snippet TEXT DEFAULT '',
            closing TEXT DEFAULT '',
            level TEXT DEFAULT 'local',
            PRIMARY KEY (contact, sent_at)
        )""")
    return con


def _put_kept(kcon: sqlite3.Connection, addr: str, sent_at: str, snippet: str, closing: str,
              level: str, *, fresh: bool) -> None:
    """One kept message of a contact into the owner store. `fresh` (the
    message read now) replaces what the row holds; a move keeps what a
    fresh read stored before. Only the latest MAX_SAMPLES_PER_CONTACT
    keep their sample."""
    if fresh:
        kcon.execute("INSERT OR REPLACE INTO kept (contact, sent_at, snippet, closing, level) VALUES (?, ?, ?, ?, ?)",
                     (addr, sent_at, snippet[:SNIPPET_CHARS], closing, level))
    else:
        kcon.execute("""
            INSERT INTO kept (contact, sent_at, snippet, closing, level) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(contact, sent_at) DO UPDATE SET
                snippet = CASE WHEN kept.snippet = '' THEN excluded.snippet ELSE kept.snippet END,
                closing = CASE WHEN kept.closing = '' THEN excluded.closing ELSE kept.closing END,
                level = excluded.level
        """, (addr, sent_at, snippet[:SNIPPET_CHARS], closing, level))
    kcon.execute("""
        UPDATE kept SET snippet = '' WHERE contact = ? AND snippet != '' AND sent_at NOT IN (
            SELECT sent_at FROM kept WHERE contact = ? AND snippet != ''
            ORDER BY sent_at DESC LIMIT ?)
    """, (addr, addr, MAX_SAMPLES_PER_CONTACT))
    kcon.execute("DELETE FROM kept WHERE contact = ? AND snippet = '' AND closing = ''", (addr,))


class _Keep:
    """The keep decision for one write pass, in an owner process: the
    level of a sent message (mail_privacy.row_decision, the release
    filter's own) and of a contact as the keep list and the owner's rules
    give it for that address alone. A decision that fails reads `local`.
    With `gate` it decides as a check of a read does (mail_privacy.
    gate_context): with the mail gate off, by the rules the user stated
    alone."""

    def __init__(self, gate: bool = False):
        # The rules cannot be read: every contact reads kept, for now.
        self.unread = False
        try:
            import mail_privacy
            import remote_llm
            self.mp, self.rl = mail_privacy, remote_llm
            self.cfg = remote_llm.config()
            self.ctx = (mail_privacy.gate_context if gate else mail_privacy.keep_context)(self.cfg)
            self.cfg = self.ctx["cfg"] if gate else self.cfg
            self.unread = bool(self.ctx.get("unread"))
            self.index = None
            self.ok = True
        except Exception as e:
            print(f"style_profiles: the keep rules are unreadable, every message is kept: {str(e)[:160]}",
                  file=sys.stderr)
            self.ok = False

    def message(self, m: dict) -> str:
        if not self.ok:
            return "local"
        try:
            if self.index is None:
                self.index = self.mp.load_index()
            return self.mp.row_decision(m, self.index, self.cfg, self.ctx)[1]["level"]
        except Exception:
            return "local"

    def contact(self, addr: str) -> str:
        if not self.ok:
            return "local"
        try:
            facts = {"participants": [addr], "listed": self.rl.keep_reason(addr, self.cfg)}
            return _levels().decide(facts, own=True, ctx=self.ctx)["level"]
        except Exception:
            return "local"


def _sweep(con: sqlite3.Connection, keep: _Keep, kept_con) -> bool:
    """Move out of the database what it holds of each contact the keep
    list or a rule keeps now: the samples and the closing lines, into the
    owner store; the closing word stays. True when anything moved."""
    moved = False
    contacts = [r[0] for r in con.execute("SELECT contact FROM msgs UNION SELECT contact FROM snippets "
                                          "UNION SELECT contact FROM profiles")]
    for addr in contacts:
        level = keep.contact(addr)
        if not _kept_level(level):
            continue
        closings = {r["sent_at"]: r["closing"] for r in con.execute(
            "SELECT sent_at, closing FROM msgs WHERE contact = ?", (addr,))}
        snippets = con.execute("SELECT sent_at, snippet FROM snippets WHERE contact = ?", (addr,)).fetchall()
        lines = [(s, c) for s, c in closings.items() if c and closing_word(c) != c]
        prof = con.execute("SELECT closing FROM profiles WHERE contact = ?", (addr,)).fetchone()
        prof_line = prof is not None and prof["closing"] and closing_word(prof["closing"]) != prof["closing"]
        if not (snippets or lines or prof_line):
            continue
        kcon = kept_con()
        for r in snippets:
            _put_kept(kcon, addr, r["sent_at"], r["snippet"] or "", closings.get(r["sent_at"]) or "", level,
                      fresh=False)
        for sent_at, line in lines:
            _put_kept(kcon, addr, sent_at, "", line, level, fresh=False)
            con.execute("UPDATE msgs SET closing = ? WHERE contact = ? AND sent_at = ?",
                        (closing_word(line), addr, sent_at))
        con.execute("DELETE FROM snippets WHERE contact = ?", (addr,))
        if prof_line:
            con.execute("UPDATE profiles SET closing = ? WHERE contact = ?",
                        (closing_word(prof["closing"]), addr))
        moved = True
    return moved


def _kept_rows(contact: str) -> list[dict]:
    """The owner store's rows of one contact; [] outside an owner process,
    with no store, or when it cannot be read (the profile is then what
    `get` gives every lane)."""
    try:
        kcon = _kept_connect()
    except Exception as e:
        print(f"style_profiles: the kept samples are unreadable: {str(e)[:160]}", file=sys.stderr)
        return []
    if kcon is None:
        return []
    try:
        return [dict(r) for r in kcon.execute(
            "SELECT sent_at, snippet, closing, level FROM kept WHERE contact = ?", ((contact or "").lower(),))]
    finally:
        kcon.close()


def _message_text(m: dict) -> str:
    """The user's own text of a sent message: the body when the read has
    it, the preview otherwise, quoted history cut, and the owner's
    signature at its end cut too (house_style.py): the code adds it, so it
    is not his writing."""
    body = (m.get("body") or {}).get("content") if isinstance(
        m.get("body"), dict) else (m.get("bodyPreview") or "")
    if not body:
        body = m.get("bodyPreview") or ""
    try:
        import house_style
    except ModuleNotFoundError:  # imported as preprocessor.style_profiles
        from preprocessor import house_style
    return house_style.without_signature(_own_text(_html_to_text(body)))


def _ea_matcher(ea):
    """The EA-written matcher a caller passed, or the one on record."""
    if ea is not None:
        return ea
    try:
        import ea_written
    except ImportError:
        from preprocessor import ea_written
    return ea_written.load()


def _sweep_draft_captures(keep: _Keep) -> int:
    """The same pass over the assistant's draft bodies in the resident's
    space: a draft a keep decision keeps now moves owner-side
    (draft_capture.sweep_kept). How many moved; 0 on any failure."""
    try:
        import draft_capture
        return draft_capture.sweep_kept(keep)
    except Exception as e:
        print(f"style_profiles: the draft capture sweep was skipped: {str(e)[:160]}", file=sys.stderr)
        return 0


def update_from_messages(sent: list, db_path: Path | None = None,
                         reprocess: bool = False, matcher=None) -> dict:
    """Incrementally fold a batch of sent messages into the profiles.

    Idempotent via the sentDateTime watermark, so it is safe to call with the
    same briefing batch repeatedly. Returns {"processed": n, "skipped": n}.

    `reprocess` ignores the watermark so a full-body sync can revisit
    messages the briefing already recorded from a 255-char preview.
    Per-message rows are keyed and updated in place, so the totals stay
    correct across the overlap. `contacts` lists the addresses whose
    profile the batch touched.

    Mail the EA wrote is skipped (`ea_written` counts it): a profile
    built from the writer's own output teaches the writer its own voice
    (ea_written.py). `matcher` is the ea_written.Matcher to use; None
    reads the one on record.

    In an owner process each message gets its keep level first: a kept
    one leaves its sample and closing line in the owner store and gives
    the database the closing word alone; a message that reads full again
    on a later pass comes back. The pass ends with the sweep of contacts
    the keep list or a rule keeps now (the module's doc). `kept` counts
    the kept messages of the batch.
    """
    global DB_PATH
    if db_path:
        DB_PATH = Path(db_path)
    con = _connect()
    keep = _Keep() if _owner() else None
    box: dict = {"kcon": None, "exists": None}

    def kept_con(create: bool = True):
        if box["kcon"] is None and (create or box["exists"] is not False):
            box["kcon"] = _kept_connect(create=create)
            box["exists"] = box["kcon"] is not None
        return box["kcon"]

    def place(addr: str, sent_at: str, text: str, closing: str, level: str) -> bool:
        """The sample where its level puts it; True when text left the
        database."""
        if _kept_level(level):
            _put_kept(kept_con(), addr, sent_at, text, closing, level, fresh=True)
            word = closing_word(closing)
            # the profile's last-write closing, when an earlier pass took it from here
            gone = bool(closing) and word != closing and con.execute(
                "UPDATE profiles SET closing = ? WHERE contact = ? AND closing = ?",
                (word, addr, closing)).rowcount > 0
            return con.execute("DELETE FROM snippets WHERE contact = ? AND sent_at = ?",
                               (addr, sent_at)).rowcount > 0 or gone
        _keep_snippet(con, addr, sent_at, text)
        kcon = kept_con(create=False) if keep is not None else None
        if kcon is not None:
            kcon.execute("DELETE FROM kept WHERE contact = ? AND sent_at = ?", (addr, sent_at))
        return False

    try:
        row = con.execute(
            "SELECT value FROM sync_state WHERE key='watermark'").fetchone()
        watermark = row["value"] if row else ""
        processed = skipped = ea_skipped = kept_n = drafts_moved = 0
        new_watermark = watermark
        touched: set[str] = set()
        ea = None
        moved = False

        for m in sorted(sent or [], key=lambda x: x.get("sentDateTime") or ""):
            sent_at = m.get("sentDateTime") or ""
            if not sent_at or (sent_at <= watermark and not reprocess):
                skipped += 1
                continue
            to_list = m.get("toRecipients") or []
            if not to_list:
                skipped += 1
                continue
            # Credit every addressee of a small thread, not just the
            # first: crediting to_list[0] alone loses most of the record
            # for anyone written to in pairs. Above the threshold the
            # message is an announcement, whose voice is no model for a
            # draft to any one recipient.
            people = [(((r.get("emailAddress") or {}).get("address") or "")
                       .lower(),
                       ((r.get("emailAddress") or {}).get("name") or ""))
                      for r in to_list]
            people = [(a, n) for a, n in people if a]
            if not people or len(people) > MAX_CONVERSATION_RECIPIENTS:
                skipped += 1
                continue
            text = _message_text(m)
            if len(text) < 20:
                skipped += 1
                continue
            if ea is None:
                ea = _ea_matcher(matcher)
            if ea.is_ea_written(text, m.get("conversationId") or "", sent_at):
                skipped += 1
                ea_skipped += 1
                continue

            f = _extract_features(text)
            level = keep.message(m) if keep is not None else "full"
            closing = closing_word(f["closing"]) if _kept_level(level) else f["closing"]
            kept_n += _kept_level(level)
            touched.update(addr for addr, _ in people)
            for addr, name in people:
                # The briefing folds in previews (255 chars) while the
                # cron sync fetches real bodies; whichever runs first
                # would otherwise own the watermark and lock the other
                # out. Keyed per message, a later pass with a fuller
                # body upgrades `msgs` and `snippets` in place, and only
                # a message not already counted moves the running
                # totals on `profiles`.
                seen = con.execute(
                    "SELECT 1 FROM msgs WHERE contact = ? AND sent_at = ?",
                    (addr, sent_at)).fetchone()
                if seen:
                    con.execute("""
                        UPDATE msgs SET words = ?, greeting = ?, closing = ?,
                            contractions = ?, questions = ?, exclamations = ?,
                            hedges = ? WHERE contact = ? AND sent_at = ?
                    """, (f["words"], f["greeting"], closing,
                          1 if f["contractions"] else 0, f["questions"],
                          f["exclamations"], f["hedges"], addr, sent_at))
                    moved |= place(addr, sent_at, text, f["closing"], level)
                    continue
                con.execute("""
                    INSERT INTO profiles (contact, display_name, greeting,
                        closing, sum_words, samples, contraction_hits,
                        last_sent_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
                    ON CONFLICT(contact) DO UPDATE SET
                        display_name = CASE WHEN excluded.display_name != ''
                            THEN excluded.display_name ELSE display_name END,
                        greeting = CASE WHEN excluded.greeting != ''
                            THEN excluded.greeting ELSE greeting END,
                        closing = CASE WHEN excluded.closing != ''
                            THEN excluded.closing ELSE closing END,
                        sum_words = sum_words + excluded.sum_words,
                        samples = samples + 1,
                        contraction_hits = contraction_hits
                            + excluded.contraction_hits,
                        last_sent_at = excluded.last_sent_at,
                        updated_at = excluded.updated_at
                """, (addr, name, f["greeting"], closing, f["words"],
                      1 if f["contractions"] else 0, sent_at, _now_iso()))

                con.execute("""
                    INSERT OR REPLACE INTO msgs (contact, sent_at, words,
                        greeting, closing, contractions, questions,
                        exclamations, hedges)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (addr, sent_at, f["words"], f["greeting"], closing,
                      1 if f["contractions"] else 0, f["questions"],
                      f["exclamations"], f["hedges"]))

                moved |= place(addr, sent_at, text, f["closing"], level)

            processed += 1
            if sent_at > new_watermark:
                new_watermark = sent_at

        if keep is not None and not keep.unread:
            # A sweep moves a contact's older samples for good, so it waits
            # until the rules say whose they are.
            moved |= _sweep(con, keep, kept_con)
            drafts_moved = _sweep_draft_captures(keep)
        if new_watermark != watermark:
            con.execute(
                "INSERT OR REPLACE INTO sync_state (key, value) "
                "VALUES ('watermark', ?)", (new_watermark,))
        # The owner store first: a failure after it leaves the text in
        # the database and the watermark where it was, so the next pass
        # moves it again.
        if box["kcon"] is not None:
            box["kcon"].commit()
        con.commit()
        if moved:
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except sqlite3.Error:
                pass
        return {"processed": processed, "skipped": skipped,
                "ea_written": ea_skipped,
                "ea_check": bool(ea is None or ea.available),
                "kept": kept_n, "kept_drafts_moved": drafts_moved,
                "watermark": new_watermark, "contacts": sorted(touched)}
    finally:
        if box["kcon"] is not None:
            box["kcon"].close()
        con.close()


def purge_ea_written(sent: list, matcher=None, db_path: Path | None = None) -> dict:
    """Remove from the profiles each message in `sent` the EA wrote: its
    per-message row, its snippet and its share of the running totals. A
    profile left with no message is removed, so a writer gets `found:
    false` rather than a profile of its own voice. `ea_check` is False
    when the writer's logs could not be read, so older mail went
    unchecked (ea_written.load)."""
    global DB_PATH
    if db_path:
        DB_PATH = Path(db_path)
    ea = _ea_matcher(matcher)
    if not len(ea):
        return {"purged": 0, "purged_contacts": 0, "ea_check": ea.available}
    con = _connect()
    kcon = None
    removed = 0
    touched: set[str] = set()
    try:
        kcon = _kept_connect()    # the kept samples too (owner process)
        for m in sent or []:
            sent_at = m.get("sentDateTime") or ""
            text = _message_text(m) if sent_at else ""
            if len(text) < 20 or not ea.is_ea_written(
                    text, m.get("conversationId") or "", sent_at):
                continue
            for r in m.get("toRecipients") or []:
                addr = ((r.get("emailAddress") or {}).get("address") or "").lower()
                if not addr:
                    continue
                con.execute("DELETE FROM snippets WHERE contact = ? AND sent_at = ?",
                            (addr, sent_at))
                if kcon is not None:
                    kcon.execute("DELETE FROM kept WHERE contact = ? AND sent_at = ?", (addr, sent_at))
                row = con.execute(
                    "SELECT words, contractions FROM msgs WHERE contact = ? AND sent_at = ?",
                    (addr, sent_at)).fetchone()
                if not row:
                    continue
                con.execute("DELETE FROM msgs WHERE contact = ? AND sent_at = ?",
                            (addr, sent_at))
                con.execute("""
                    UPDATE profiles SET sum_words = MAX(0, sum_words - ?),
                        samples = MAX(0, samples - 1),
                        contraction_hits = MAX(0, contraction_hits - ?),
                        updated_at = ? WHERE contact = ?
                """, (row["words"], row["contractions"], _now_iso(), addr))
                removed += 1
                touched.add(addr)
        for addr in touched:
            if _refresh_marks(con, addr) and kcon is not None:
                kcon.execute("DELETE FROM kept WHERE contact = ?", (addr,))
        if kcon is not None:
            kcon.commit()
        con.commit()
    finally:
        if kcon is not None:
            kcon.close()
        con.close()
    return {"purged": removed, "purged_contacts": len(touched),
            "ea_check": ea.available}


def _refresh_marks(con: sqlite3.Connection, contact: str) -> bool:
    """After a purge: drop a profile with no message left (True), and take
    its greeting and closing from the latest message that still counts
    (the columns are last-write-wins, so a purged message may have set
    them)."""
    row = con.execute("SELECT samples FROM profiles WHERE contact = ?",
                      (contact,)).fetchone()
    if row is None:
        return False
    if (row["samples"] or 0) <= 0:
        con.execute("DELETE FROM profiles WHERE contact = ?", (contact,))
        con.execute("DELETE FROM snippets WHERE contact = ?", (contact,))
        return True
    msgs = con.execute("SELECT greeting, closing FROM msgs WHERE contact = ? "
                       "ORDER BY sent_at DESC", (contact,)).fetchall()
    if not msgs:
        return False
    greeting = next((r["greeting"] for r in msgs if r["greeting"]), "")
    closing = next((r["closing"] for r in msgs
                    if r["closing"] and closing_ok(r["closing"])), "")
    con.execute("UPDATE profiles SET greeting = ?, closing = ? WHERE contact = ?",
                (greeting, closing, contact))
    return False


def get_profile(contact: str, db_path: Path | None = None) -> dict | None:
    global DB_PATH
    if db_path:
        DB_PATH = Path(db_path)
    con = _connect()
    try:
        row = con.execute("SELECT * FROM profiles WHERE contact = ?",
                          (contact.lower(),)).fetchone()
        if not row:
            return None
        snippets = [dict(r) for r in con.execute(
            "SELECT sent_at, snippet FROM snippets WHERE contact = ? "
            "ORDER BY sent_at DESC LIMIT ?", (contact.lower(), MAX_SAMPLES_PER_CONTACT))]
        samples = row["samples"] or 1
        out = {
            "contact": row["contact"],
            "display_name": row["display_name"],
            "greeting": row["greeting"],
            # A row written before closings had a length cap can hold the
            # body's last sentence; that is no closing.
            "closing": row["closing"] if closing_ok(row["closing"]) else "",
            "avg_words": round(row["sum_words"] / samples),
            "samples": samples,
            "last_sent_at": row["last_sent_at"],
            "recent_examples": snippets,
        }
        out.update(_reduce_msgs(con, contact.lower()))
        rate = out.get("contraction_rate", row["contraction_hits"] / samples)
        out["contractions"] = contraction_guidance(rate)
        return out
    finally:
        con.close()


def profile_for(contact: str, *, reader: str, purpose: str, turn=None,
                db_path: Path | None = None) -> dict | None:
    """The profile as this reader may have it: what `get` gives every
    lane, with the samples and closing lines of the contact's kept mail
    put back only where item_context.view gives the reader the whole of
    it (reader `local`; a hosted reader with owner_turn's proof, a purpose
    a chat turn can be, and `chat_reads` at `full`). Owner process for
    the kept part; elsewhere it is the database's profile."""
    p = get_profile(contact, db_path=db_path)
    kept = _kept_rows(contact) if p is not None else []
    if not kept:
        return p
    import item_context
    pr = _levels()
    levels = [r["level"] if r["level"] in pr.LEVELS else "local" for r in kept]
    level = min(levels, key=pr.rank)
    part = item_context.make_part("people", "style", None, keep=level, provenance="mail")
    if item_context.view(part, level, reader, purpose, turn=turn) != "full":
        return p
    return _with_kept(p, kept, contact)


def _with_kept(p: dict, kept: list[dict], contact: str) -> dict:
    """The profile with the kept samples among its latest examples and
    the kept closing lines in its closing figures."""
    examples = list(p.get("recent_examples") or []) + [
        {"sent_at": r["sent_at"], "snippet": r["snippet"]} for r in kept if r["snippet"]]
    examples.sort(key=lambda x: x["sent_at"], reverse=True)
    lines = {r["sent_at"]: r["closing"] for r in kept if r["closing"]}
    out = dict(p, recent_examples=examples[:MAX_SAMPLES_PER_CONTACT])
    con = _connect()
    try:
        out.update(_reduce_msgs(con, contact.lower(), lines))
        latest = con.execute("SELECT sent_at, closing FROM msgs WHERE contact = ? ORDER BY sent_at DESC",
                             (contact.lower(),)).fetchall()
    finally:
        con.close()
    out["closing"] = next((c for c in (lines.get(r["sent_at"], r["closing"]) for r in latest)
                           if c and closing_ok(c)), out.get("closing", ""))
    return out


NOT_FOUND_NOTE = "No history with this contact: use writing_style.default_* from the briefing."


def profile_text(contact: str, profile: dict | None) -> str:
    """A profile as `get` prints it."""
    if profile is None:
        return json.dumps({"contact": contact, "found": False, "note": NOT_FOUND_NOTE})
    return json.dumps({"found": True, **profile}, indent=2)


def local_text(contact: str) -> str | None:
    """The profile the local writer reads, as `get` prints it, with the
    contact's kept samples back in it; None when the contact has none
    (what `get` prints is then the whole profile) or outside an owner
    process."""
    if not _kept_rows(contact):
        return None
    return profile_text(contact, profile_for(contact, reader="local", purpose="draft_brief"))


def _reduce_msgs(con: sqlite3.Connection, contact: str, lines: dict | None = None) -> dict:
    """Per-contact targets reduced from the retained per-message rows.
    `lines` puts back the closing lines of kept messages ({sent_at:
    closing}, an owner-side read for a reader that may have them).

    Empty for a contact with no `msgs` rows; the aggregate fields on
    `profiles` still answer in that case.
    """
    rows = con.execute(
        "SELECT sent_at, words, closing, questions, exclamations, hedges, "
        "contractions FROM msgs WHERE contact = ? ORDER BY words",
        (contact,)).fetchall()
    if not rows:
        return {}
    words = [r["words"] for r in rows]
    total = sum(words) or 1
    n = len(rows)
    lines = lines or {}
    real = [c if closing_ok(c) else "" for c in (lines.get(r["sent_at"], r["closing"]) for r in rows)]
    bare = sum(1 for c in real if not c)
    closings = Counter(c for c in real if c)

    def per_1k(field):
        return round(1000 * sum(r[field] for r in rows) / total, 1)

    return {
        "messages": n,
        "median_words": words[n // 2],
        "p90_words": words[min(n - 1, int(0.9 * n))],
        "max_words": words[-1],
        # The instruction, not the raw field: most contacts get no
        # closing word at all, just the name on its own line.
        "sign_off": ("bare: just the name, no closing word"
                     if bare > n / 2 else
                     f"{closings.most_common(1)[0][0]}, then the name"),
        "bare_close_rate": round(bare / n, 2),
        "closings_seen": dict(closings.most_common(3)),
        "questions_per_1k": per_1k("questions"),
        "exclamations_per_1k": per_1k("exclamations"),
        "hedges_per_1k": per_1k("hedges"),
        "contraction_rate": round(
            sum(r["contractions"] for r in rows) / n, 2),
    }


# How many touched addresses a sync result names; the count is always whole.
MAX_LISTED_CONTACTS = 50


def _sync_error(message: str) -> int:
    """Print a sync failure as one JSON object and return the exit code.
    Nothing was written: the fetch comes before the one transaction."""
    print(json.dumps({"status": "error", "message": message,
                      "profiles": "unchanged"}))
    return 1


def _fetch_sent(days: int) -> list:
    """Sent mail of the last `days` days, with real bodies.

    `get_sent` selects bodyPreview, which Outlook caps at 255 chars, so
    a profile built from it stores openings and never an ending. Ask for
    `body` explicitly (get_sent_full, on Outlook or Gmail alike) and fall
    back to previews if that read is unavailable. Raises when neither read
    works.
    """
    import accounts
    graph = accounts.mail()
    from datetime import timedelta
    cutoff = (datetime.now(timezone.utc)
              - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        return graph.get_sent_full(cutoff)
    except Exception as exc:
        print(json.dumps({"warning": f"full-body fetch failed ({exc}); "
                                     "falling back to previews"}),
              file=sys.stderr)
        return graph.get_sent(days_back=days)


# The first sync that can check for EA-written mail reads this far back,
# once, and purges what the profiles already hold of it (ea_written.py).
# The first one an owner process runs with the keep decision does the
# same, so the samples kept before it get the per-message decision too.
FIRST_PURGE_DAYS = 200
PURGE_KEY = "ea_written_purged"
KEEP_KEY = "keep_checked"


def _purged_before(key: str = PURGE_KEY) -> bool:
    con = _connect()
    try:
        return con.execute("SELECT 1 FROM sync_state WHERE key = ?",
                           (key,)).fetchone() is not None
    finally:
        con.close()


def _mark_purged(key: str = PURGE_KEY) -> None:
    con = _connect()
    try:
        con.execute("INSERT OR REPLACE INTO sync_state (key, value) VALUES (?, ?)",
                    (key, _now_iso()))
        con.commit()
    finally:
        con.close()


def _feed_index(sent: list) -> dict | None:
    """Hand the fetched mail to the writer's sent-mail index, when the
    owner has built one (sent_index.py); None when there is none."""
    try:
        import sent_index
    except ImportError:
        from preprocessor import sent_index
    try:
        if not sent_index.db_path().exists():
            return None
    except Exception:
        return None
    return sent_index.add_fetched(sent)


def cmd_sync(args) -> int:
    """Backfill from sent mail, with real bodies, leaving out and purging
    mail the EA wrote. A failed read prints a JSON error and leaves every
    profile as it was."""
    try:
        ea = _ea_matcher(None)
        first = ea.available and not _purged_before()
        keep_first = _owner() and not _purged_before(KEEP_KEY)
        days = max(args.days, FIRST_PURGE_DAYS) if first or keep_first else args.days
        sent = _fetch_sent(days)
    except Exception as exc:
        return _sync_error(f"could not read Sent Items: {exc}")
    try:
        result = update_from_messages(sent, reprocess=True, matcher=ea)
        result.update(purge_ea_written(sent, matcher=ea))
        if first:
            _mark_purged()
        if keep_first:
            _mark_purged(KEEP_KEY)
    except Exception as exc:
        return _sync_error(f"could not update the profiles: {exc}")
    result["sent_index"] = _feed_index(sent)
    contacts = result.pop("contacts", [])
    print(json.dumps({"status": "ok", "days": days, "fetched": len(sent), **result,
                      "contacts_updated": len(contacts),
                      "contacts": contacts[:MAX_LISTED_CONTACTS]}))
    return 0


def _held_report() -> int:
    """The monthly report a pause held is made after the weekly sync
    (style_analysis.run_held); the exit code."""
    try:
        import style_analysis
        return style_analysis.run_held()
    except Exception as exc:
        print(f"style_profiles: the held style report was not made: {str(exc)[:160]}", file=sys.stderr)
        return 1


def cmd_get(args):
    """What every lane reads: the database's profile, which holds no text
    of mail kept from hosted models (the module's doc)."""
    print(profile_text(args.contact, get_profile(args.contact)))


def cmd_stats(args):
    con = _connect()
    try:
        n = con.execute("SELECT COUNT(*) c FROM profiles").fetchone()["c"]
        s = con.execute("SELECT COUNT(*) c FROM snippets").fetchone()["c"]
        w = con.execute("SELECT value FROM sync_state "
                        "WHERE key='watermark'").fetchone()
        print(json.dumps({"contacts": n, "snippets": s,
                          "watermark": w["value"] if w else ""}))
    finally:
        con.close()


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Per-contact style profiles", allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sync", allow_abbrev=False)
    p.add_argument("--days", type=int, default=14)
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("get", allow_abbrev=False)
    p.add_argument("--contact", required=True)
    p.set_defaults(fn=cmd_get)
    p = sub.add_parser("stats", allow_abbrev=False)
    p.set_defaults(fn=cmd_stats)
    return ap


# The verbs that read the local database only, and run in place everywhere.
LOCAL_VERBS = ("get", "stats")


def main(argv: list[str] | None = None) -> int:
    import mail_mediation
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv or argv[0] not in LOCAL_VERBS:
        # The resident has no mail token: under mail mediation the owner's
        # mediator runs `sync` and this process prints its answer and exits;
        # any other verb is refused there. Elsewhere (the owner, a host with
        # no mediator) it returns.
        mail_mediation.forward_or_none("style_profiles", argv)
    ap = build_parser()
    args = ap.parse_args(argv)
    asked = mail_mediation.check_child_parse(ap, args)  # the verb the mediator checked
    rc = args.fn(args) or 0
    if args.fn is cmd_sync and not asked and _owner():
        rc = _held_report() or rc
    return rc


if __name__ == "__main__":
    sys.exit(main())
