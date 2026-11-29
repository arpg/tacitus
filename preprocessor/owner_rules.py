#!/usr/bin/env python3
"""Which preference rules and settings are the owner's own, by his own record.

The preference store (`~/.ea/config/preferences.json`) is resident space: a
resident process can write it, so no stamp in it proves who set a rule.
preferences.py stamps what a resident process writes `assistant`, whatever
words it quotes. The proof that a rule or a setting is the owner's is this
record, `<private_dir>/owner-rules.json` (0600), which only an owner process
writes or reads:

    {"version": 1, "seeded_at": "<when the record began>",
     "rules":    {"<rule id>": {"hash", "by", "at", "msg_id"?, "run_id"?}},
     "settings": {"<key>":     {"hash", "by", "at", "msg_id"?, "run_id"?}}}

`hash` is rule_hash (the rule's kind and words) or setting_hash (the key and
the value), so an edit after the fact, by any process, drops the stamp, and
prune() then drops the entry for good. `by` says how it came: `chat` (raised
on the owner's typed words), `owner` (his own process wrote it: his shell,
the bot), `legacy` (from before this record, below).

Who trusts it. In an owner process ledger.active_rule (the rule a close may
cite) and preferences.setting (who set a value) count a rule or a setting as
the owner's only when this record holds it with the words or the value it
has now; a stored `owner` the record does not hold counts as `assistant`. A
resident process cannot read the record, so its citation of a rule is a
claim the owner's process settles after the run (ledger.py close
--user-rule, closure.claim), and the provenance it shows is the store's
stamp, for display only.

Raising on his words. A chat turn that adds a rule or sets a value on the
owner's quoted words (`preferences.py add ... --quote`, `set-setting ...
--quote`) saves it at once as the assistant's, so it works as a preference
from that moment, and stages its id here (STAGED_FILE, with the turn's run
id). After the turn the bot, an owner process, calls after_turn() with the
message the owner typed (owner_staged.recall): the rule or the value is
raised when its quote is his own words in that message (owner_staged.
owner_said: his whole message, or three words or more standing in it as
whole words) and the quote names what it changes (names_change,
names_value). Raised, it is recorded with the message id and the time, and
the store's stamp follows, for display; otherwise it stays the assistant's.
The lines under the reply say which. A lane with no message the owner typed
(a scheduled run, a plugin's run, a shell) stages nothing, and a staged
record that no turn of its own takes within STALE_S is dropped.

A Codex turn. Its sandbox cannot write the store, so its write waits in
preferences.STAGED_FILE and the bot replays it after the turn as the
resident (preferences.apply_staged, which codex_turn runs before the
turn's result comes back, so before this step). The replay stages the
same record here, with the run id of the turn that wrote it, and only
when that turn is the replay's own (EA_RUN_ID, which the bot passes);
this step then raises it on the owner's typed words exactly as above. A
replay with no chat turn (one run by hand) stages nothing, and a record
staged under a run id with no message he typed is never raised.

Names what it changes. His words alone are not enough: the model reads his
message and writes the rule, so "yes, do that", or a whole message about
something else, could carry any rule. An owner rule can close items by
citation, and a close moves mail out of the inbox, so a rule's quote must
also share a word that says what the rule is about with the rule's own words
(names_change: a word of four letters or more outside COMMON, matched on its
first five letters), and a setting's quote must hold the value (its text as
given, or each of its numbers in digits or words). A preference is lower
stakes than a privacy rule, so the test is lighter than owner_staged's
names_subject: the topic, not a person or a domain. A rule that fails it
still works as a preference; only the stamp waits for his words.

From before this record. Until it existed, a rule with no provenance (one
written before rules said who wrote them) or a stamp of `owner` counted as
the owner's. The first owner process that finds no record seeds it (seed):
every active rule that has no provenance or `owner` at that moment, and
every setting stamped `owner`, as `legacy`. From then on the store's stamp
counts for nothing.

CLI (the owner's shell):
    owner_rules.py show
    owner_rules.py confirm --rule ID | --setting KEY
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:
    import owner_trust as _owner_trust
    import resident_io as _resident_io
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust
    from preprocessor import resident_io as _resident_io

EA_DIR = Path(os.environ.get("EA_DIR", Path.home() / ".ea"))
STAGED_FILE = EA_DIR / "state" / "owner-rules-staged.jsonl"
RECORD_NAME = "owner-rules.json"
VERSION = 1
STALE_S = 3600
KINDS = ("rule", "setting")
BYS = ("chat", "owner", "legacy")
# Words that say what a rule does or how, not what it is about: a quote
# that shares only these with the rule names nothing it changes.
COMMON = frozenset("""
    about above after again also always another anymore anything archive because been before being
    below between both cannot close could does doing done down drop each email emails even ever every
    from going have here ignore into item items just keep know like made make many maybe message
    messages more most much must need needs never next only other over please really remind rule
    rules same send should show skip some still stop such sure tell than thanks that their them then
    there these they thing things this those through until very want wants week well were what when
    where which while will with would your yours
""".split())
_NUMBER_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen twenty".split())}
_NUMBER_WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60})
_WARNED: set[str] = set()


def _default_owner() -> bool:
    return bool(_owner_trust.is_owner_process())


# A seam for tests: whether this process is the install's owner.
_owner = _default_owner


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"owner_rules: {msg}", file=sys.stderr)


def _prefs():
    try:
        import preferences
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import preferences
    return preferences


def _staged():
    try:
        import owner_staged
    except ModuleNotFoundError:
        from preprocessor import owner_staged
    return owner_staged


def record_path() -> Path:
    return _owner_trust.private_dir() / RECORD_NAME


# ── what a stamp is bound to ──────────────────────────────────────────

def _words(text) -> str:
    return " ".join(str(text or "").split())


def rule_hash(rule: dict) -> str:
    """The hash of what a rule says: its kind and its words (spacing set
    aside)."""
    body = json.dumps([str(rule.get("kind") or ""), _words(rule.get("text"))], ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def setting_hash(key: str, value) -> str:
    """The hash of a setting's value, in the shape the store keeps it."""
    body = json.dumps([str(key), value], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def privacy_only(rule: dict) -> bool:
    """A keep rule: applied by code, never one a close cites."""
    scopes = [str(s) for s in (rule.get("scopes") or [])]
    return bool(scopes) and all(s == "privacy" or s.startswith("privacy:") for s in scopes)


def _active(rule) -> bool:
    return isinstance(rule, dict) and bool(rule.get("id")) and rule.get("status", "active") == "active" \
        and not privacy_only(rule)


# ── the record (the owner's process) ──────────────────────────────────

_CACHE: dict = {}


def _shape(raw) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"{RECORD_NAME} is not a JSON object")
    out = dict(raw)
    for k in ("rules", "settings"):
        out[k] = {str(i): e for i, e in (raw.get(k) or {}).items() if isinstance(e, dict)} \
            if isinstance(raw.get(k), dict) else {}
    return out


def _render(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def _read() -> dict | None:
    """The record as it is, or None when there is none yet. Raises
    OwnerTrustError, OSError or ValueError for one that fails the checks."""
    path = record_path()
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    sig = (st.st_mtime_ns, st.st_size, st.st_ino)
    hit = _CACHE.get(str(path))
    if hit and hit[0] == sig:
        return hit[1]
    data = _shape(json.loads(_owner_trust.read_owner_file(path)))
    _CACHE[str(path)] = (sig, data)
    return data


def read_store() -> dict | None:
    """The preference store, read for a step that seeds, drops or raises:
    None when it cannot be read whole as a JSON object. The store is
    rewritten in place, so a read can catch it empty mid-write, which
    preferences.load would take for an empty store. A missing store is an
    empty one."""
    P = _prefs()
    path = P.PREFS_FILE
    try:
        os.lstat(path)
    except FileNotFoundError:
        return P._empty()
    except OSError:
        return None
    text = _resident_io.read_text(path)
    try:
        if not text or not isinstance(json.loads(text), dict):
            return None
    except ValueError:
        return None
    return P._parse(text, str(path))


def seed() -> dict:
    """The record a first owner read starts from: the rules and settings
    that counted as the owner's until then (the module's doc). OSError
    when the store cannot be read whole, so no record starts empty by
    mistake."""
    now = _now_iso()
    data = {"version": VERSION, "seeded_at": now, "rules": {}, "settings": {}}
    P = _prefs()
    store = read_store()
    if store is None:
        raise OSError("the preference store could not be read whole; the record waits")
    for r in store.get("rules") or []:
        if _active(r) and r.get("provenance", "owner") == "owner":
            data["rules"][str(r["id"])] = {"hash": rule_hash(r), "by": "legacy", "at": now}
    for key, rec in (store.get("settings") or {}).items():
        if not isinstance(rec, dict) or rec.get("provenance") != "owner" or key not in P.SETTINGS:
            continue
        try:
            value = P.check_value(key, rec.get("value"))
        except (ValueError, KeyError):
            continue
        data["settings"][key] = {"hash": setting_hash(key, value), "by": "legacy", "at": now}
    return data


def _update(fn) -> dict:
    """Change the record under its lock (fn(data) in place), seeding it
    first when there is none. Owner process only; raises when the record
    cannot be read or written, and a record that is not JSON is never
    replaced."""
    if not _owner():
        raise PermissionError("only the owner's process writes his record of rules")
    _owner_trust.check_owner_dir(_owner_trust.private_dir())
    box: dict = {}

    def step(old: str):
        data = _shape(json.loads(old)) if old.strip() else seed()
        before = _render(data)
        fn(data)
        box["data"] = data
        after = _render(data)
        return after if (after != before or not old.strip()) else None

    _owner_trust.update_owner_file(record_path(), step)
    _CACHE.clear()
    return box["data"]


def load() -> dict:
    """The owner's record, seeded on the first read. Empty (nothing is his)
    in any other process, or when the record fails the owner checks."""
    empty = {"version": VERSION, "rules": {}, "settings": {}}
    if not _owner():
        return empty
    try:
        data = _read()
        return data if data is not None else _update(lambda d: None)
    except Exception as e:
        _warn(f"the record of the owner's rules could not be read, so none counts as his: {str(e)[:160]}")
        return empty


def rule_evidence(rule: dict) -> dict | None:
    """The record's entry when it holds this rule with the words it has
    now; None otherwise, and in any process but the owner's."""
    if not isinstance(rule, dict) or not _owner():
        return None
    ent = load()["rules"].get(str(rule.get("id") or ""))
    return dict(ent) if isinstance(ent, dict) and ent.get("hash") == rule_hash(rule) else None


def setting_evidence(key: str, value) -> dict | None:
    """The record's entry when it holds this setting with this value; None
    otherwise, and in any process but the owner's."""
    if not _owner():
        return None
    ent = load()["settings"].get(str(key))
    return dict(ent) if isinstance(ent, dict) and ent.get("hash") == setting_hash(key, value) else None


def _entry(hash_: str, by: str, msg_id: str, run_id: str) -> dict:
    if by not in BYS:
        raise ValueError(f"by must be one of {BYS}")
    ent = {"hash": hash_, "by": by, "at": _now_iso()}
    if msg_id:
        ent["msg_id"] = str(msg_id)[:80]
    if run_id:
        ent["run_id"] = str(run_id)[:80]
    return ent


def confirm_rule(rule: dict, *, by: str, msg_id: str = "", run_id: str = "") -> dict:
    """Record `rule`, as the store has it now, as the owner's."""
    ent = _entry(rule_hash(rule), by, msg_id, run_id)
    _update(lambda d: d["rules"].__setitem__(str(rule["id"]), ent))
    return ent


def confirm_setting(key: str, value, *, by: str, msg_id: str = "", run_id: str = "") -> dict:
    """Record the setting `key` at `value` (the store's shape) as the
    owner's."""
    ent = _entry(setting_hash(key, value), by, msg_id, run_id)
    _update(lambda d: d["settings"].__setitem__(str(key), ent))
    return ent


def prune(store: dict | None = None) -> list[str]:
    """Drop each entry whose rule is withdrawn or edited, and each whose
    setting holds another value: an edit after the fact drops the stamp
    for good. A rule or a setting the store no longer holds keeps its
    entry, which nothing cites (a read that missed it must not wipe the
    record). Owner process only; `store` is read_store()'s. The ids and
    keys dropped."""
    if not _owner():
        return []
    P = _prefs()
    store = read_store() if store is None else store
    if store is None:
        return []
    rules = {str(r.get("id")): r for r in store.get("rules") or [] if isinstance(r, dict)}
    values: dict = {}
    for key, rec in (store.get("settings") or {}).items():
        try:
            values[key] = P.check_value(key, rec.get("value")) if isinstance(rec, dict) else None
        except (ValueError, KeyError):
            values[key] = None
    stored = (store.get("settings") or {})
    record = load()
    drop_rules = [rid for rid, ent in record["rules"].items()
                  if rid in rules and (not _active(rules[rid]) or ent.get("hash") != rule_hash(rules[rid]))]
    drop_settings = [k for k, ent in record["settings"].items()
                     if k in stored and ent.get("hash") != setting_hash(k, values.get(k))]
    if not drop_rules and not drop_settings:
        return []

    def fn(d):
        for rid in drop_rules:
            d["rules"].pop(rid, None)
        for k in drop_settings:
            d["settings"].pop(k, None)
    _update(fn)
    return drop_rules + drop_settings


# ── staging (a resident process in a chat turn) ───────────────────────

def chat_turn_run() -> str:
    """The chat turn a rule or a value written now may be raised after: the
    run id the bot gave the turn, or '' in a lane with no message the owner
    typed (a scheduled run, a plugin's run, a shell)."""
    run = (os.environ.get("EA_RUN_ID") or "").strip()
    if not run or run.startswith("cron-") or (os.environ.get("EA_PLUGIN_NAME") or "").strip():
        return ""
    return run


def stage(kind: str, ident: str, run_id: str, *, value_text: str = "") -> dict:
    """Ask the owner's process to check, after the turn `run_id`, whether
    the rule or the setting `ident` is the owner's. OSError when the record
    could not be written."""
    if kind not in KINDS or not ident or not run_id:
        raise ValueError("a staged check names a rule or a setting and its turn")
    rec = {"ts": _now_iso(), "kind": kind, "id": str(ident), "run_id": str(run_id)}
    if value_text:
        rec["value"] = _words(value_text)[:200]
    if not _resident_io.append_text(STAGED_FILE, json.dumps(rec, ensure_ascii=False) + "\n"):
        raise OSError(f"owner_rules: could not stage the check in {STAGED_FILE}")
    return rec


def _age_s(rec: dict, now: float) -> float:
    try:
        return now - datetime.fromisoformat(str(rec.get("ts") or "")).timestamp()
    except (TypeError, ValueError):
        return float("inf")


def _take(run_id: str, now: float) -> tuple[list[dict], list[dict]]:
    """The records the turn `run_id` staged and the stale ones, both taken
    out of STAGED_FILE; the rest stay."""
    box: dict = {"mine": [], "stale": []}
    try:
        if os.stat(STAGED_FILE).st_size == 0:
            return [], []
    except OSError:
        return [], []

    def take(text: str) -> str:
        keep = []
        for ln in (text or "").splitlines():
            if not ln.strip():
                continue
            try:
                rec = json.loads(ln)
                ok = isinstance(rec, dict) and rec.get("kind") in KINDS
            except ValueError:
                rec, ok = {"line": ln[:200]}, False
            if ok and run_id and rec.get("run_id") == run_id:
                box["mine"].append(rec)
            elif not ok or _age_s(rec, now) > STALE_S:
                box["stale"].append(rec)
            else:
                keep.append(ln)
        return "".join(ln + "\n" for ln in keep)
    if not _resident_io.update_text(STAGED_FILE, take):
        _warn(f"could not read {STAGED_FILE}")
        return [], []
    return box["mine"], box["stale"]


# ── names what it changes ─────────────────────────────────────────────

def _content(text) -> set[str]:
    norm = _staged()._norm(text)
    return {w[:5] for w in re.findall(r"[a-z0-9]+", norm) if len(w) >= 4 and w not in COMMON}


def names_change(rule_text: str, quote: str) -> bool:
    """Whether the quote shares with the rule's words a word that says
    what the rule is about (the module's doc)."""
    return bool(_content(rule_text) & _content(quote))


def _numbers(value) -> list[int]:
    if isinstance(value, bool):
        return []
    if isinstance(value, int):
        return [value]
    if isinstance(value, dict) and "days" in value:
        return [value["days"]] if isinstance(value.get("days"), int) else []
    if isinstance(value, dict):
        return [v for v in value.values() if isinstance(v, int) and not isinstance(v, bool)]
    return []


def _numbers_in(text: str) -> set[int]:
    words = re.findall(r"[a-z]+|\d+", text)
    return {int(w) if w.isdigit() else _NUMBER_WORDS[w] for w in words if w.isdigit() or w in _NUMBER_WORDS}


def names_value(value, value_text: str, quote: str) -> bool:
    """Whether the quote holds the value: its text as given, or each of
    its numbers in digits or words."""
    S = _staged()
    q, vt = S._norm(quote), S._norm(value_text).strip(S._EDGE)
    if vt and re.search(r"(?<!\w)" + re.escape(vt) + r"(?!\w)", q):
        return True
    nums = _numbers(value)
    return bool(nums) and all(n in _numbers_in(q) for n in nums)


# ── raising after the turn (the bot) ──────────────────────────────────

def _why_not_rule(rule, words: str | None) -> str:
    if not _active(rule):
        return "gone"
    quote = _words(rule.get("quote"))
    if not quote or not words:
        return "no words"
    if not _staged().owner_said(quote, words):
        return "not said"
    if not names_change(rule.get("text") or "", quote):
        return "not named"
    return ""


def _why_not_setting(key: str, rec, value, value_text: str, words: str | None) -> str:
    if not isinstance(rec, dict):
        return "gone"
    quote = _words(rec.get("quote"))
    if not quote or not words:
        return "no words"
    if not _staged().owner_said(quote, words):
        return "not said"
    if not names_value(value, value_text, quote):
        return "not named"
    return ""


def shown_value(value) -> str:
    """A setting's value as the owner reads it."""
    if isinstance(value, dict) and set(value) == {"days", "count"}:
        n = value["days"]
        unit = {"clock": "days of clock time", "days": "calendar days", "workdays": "working days"}
        if n == 1:
            unit = {"clock": "day of clock time", "days": "calendar day", "workdays": "working day"}
        return f"{n} {unit.get(value['count'], value['count'])}"
    if isinstance(value, dict) and set(value) == {"draft", "name", "ask"}:
        return f"{value['draft']}, {value['name']} and {value['ask']} days"
    return "none" if value is None else str(value)


_NOT_RULE = {
    "no words": "it did not come with your own words",
    "not said": "your message did not say it in those words",
    "not named": "your words did not say what it is about",
}
_NOT_SETTING = {
    "no words": "it did not come with your own words",
    "not said": "your message did not say it in those words",
    "not named": "your words did not give the value",
}


def _sentence(text: str) -> str:
    return text if text.endswith((".", "!", "?")) else text + "."


def _stamp_view(kind: str, ident: str, ent: dict) -> None:
    """The store's stamp follows the record, for what a resident process
    shows; best effort, since nothing trusts it."""
    P = _prefs()
    raised = {"at": ent.get("at"), "msg_id": ent.get("msg_id", "")}

    def mutate(data):
        if kind == "rule":
            for r in data.get("rules") or []:
                if isinstance(r, dict) and str(r.get("id")) == ident:
                    r["provenance"], r["raised"] = "owner", raised
        else:
            rec = (data.get("settings") or {}).get(ident)
            if isinstance(rec, dict):
                rec["provenance"], rec["raised"] = "owner", raised
    try:
        P.update(mutate)
    except Exception as e:
        _warn(f"the store's stamp was not updated: {str(e)[:120]}")


def _log(rec: dict) -> None:
    try:
        _staged()._log(rec)
    except Exception:
        pass


def after_turn(words: str | None, run_id: str, msg_id: str, *, now: float | None = None) -> str:
    """The bot's step after a chat turn (owner_staged.after_turn): raise
    each rule and setting the turn staged whose quote is the owner's own
    words in `words` (the message he typed; None when no typed message
    started the turn), drop what no turn took, prune the record, and return
    the lines for the reply ('' when there is nothing to say). Owner
    process only."""
    if not _owner():
        return ""
    now = time.time() if now is None else now
    load()                                   # the first owner read seeds the record
    store = read_store()
    if store is None:
        _warn("the preference store could not be read whole; the turn's rules wait for the next turn")
        return ""
    mine, stale = _take(run_id, now)
    for rec in stale:
        _log({"outcome": "dropped", "why": "no turn of its own came", "owner_rule": rec})
    P = _prefs()
    lines: list[str] = []
    rules = {str(r.get("id")): r for r in store.get("rules") or [] if isinstance(r, dict)}
    settings = store.get("settings") or {}
    for rec in mine:
        kind, ident = rec.get("kind"), str(rec.get("id") or "")
        try:
            if kind == "rule":
                rule = rules.get(ident)
                why = _why_not_rule(rule, words)
                text = _words((rule or {}).get("text"))
                if not why:
                    ent = confirm_rule(rule, by="chat", msg_id=msg_id, run_id=run_id)
                    _stamp_view("rule", ident, ent)
                    lines.append(f":memo: Saved as your own rule: {text}")
                elif why != "gone":
                    lines.append(f":memo: Saved: {_sentence(text)} I will ask you before I close "
                                 f"anything by it: {_NOT_RULE[why]}.")
            else:
                srec = settings.get(ident)
                try:
                    value = P.check_value(ident, srec.get("value")) if isinstance(srec, dict) else None
                except (ValueError, KeyError):
                    srec, value = None, None
                why = _why_not_setting(ident, srec, value, str(rec.get("value") or ""), words)
                says = P.SETTINGS[ident].says if ident in P.SETTINGS else ident
                if not why:
                    ent = confirm_setting(ident, value, by="chat", msg_id=msg_id, run_id=run_id)
                    _stamp_view("setting", ident, ent)
                    lines.append(f":gear: Saved as your setting: {says}: {shown_value(value)}.")
                elif why != "gone":
                    lines.append(f":gear: Saved: {says}: {shown_value(value)}. It counts as set by "
                                 f"Tacitus, not you: {_NOT_SETTING[why]}.")
            _log({"outcome": "raised" if not why else "not raised", "why": why, "owner_rule": rec,
                  "msg_id": msg_id})
        except Exception as e:
            _warn(f"a staged {kind} was not checked: {str(e)[:160]}")
    try:
        prune(store)
    except Exception as e:
        _warn(f"the record was not pruned: {str(e)[:120]}")
    return "\n".join(lines)


# ── CLI (the owner's shell) ───────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The owner's record of the rules and settings he set.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show", help="the record")
    c = sub.add_parser("confirm", help="record a rule or a setting as yours, as it is now")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--rule")
    g.add_argument("--setting")
    args = ap.parse_args(argv)
    if not _owner():
        print(json.dumps({"error": "the owner's record is read and written only in his own process"}))
        return 1
    if args.cmd == "show":
        print(_render(load()), end="")
        return 0
    P = _prefs()
    store = P.load()
    if args.rule:
        rule = next((r for r in store.get("rules") or [] if isinstance(r, dict)
                     and str(r.get("id")) == args.rule), None)
        if not _active(rule):
            print(json.dumps({"error": f"no active rule {args.rule!r} (a privacy rule is never one)"}))
            return 2
        ent = confirm_rule(rule, by="owner")
        _stamp_view("rule", args.rule, ent)
        print(json.dumps({"confirmed": {"rule": args.rule, **ent}}))
        return 0
    rec = (store.get("settings") or {}).get(args.setting)
    try:
        value = P.check_value(args.setting, rec.get("value")) if isinstance(rec, dict) else None
    except (ValueError, KeyError):
        rec = None
    if not isinstance(rec, dict):
        print(json.dumps({"error": f"no stored setting {args.setting!r}"}))
        return 2
    ent = confirm_setting(args.setting, value, by="owner")
    _stamp_view("setting", args.setting, ent)
    print(json.dumps({"confirmed": {"setting": args.setting, **ent}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
