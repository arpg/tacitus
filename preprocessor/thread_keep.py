#!/usr/bin/env python3
"""The owner opens one kept mail thread to the hosted models, and that
thread alone (docs/remote-llm.md, "Open one kept thread").

A thread can be kept because one message in it quotes an applicant. The
opened item in the web chat (home_items) shows a button for it, and the
bot, an owner process, carries out the owner's click through these two
calls (Hooks.keep, Hooks.show):

    state(conv, row)      what the item offers for the thread: {} or
                          {"can", "open", "why", "names", "files"}
    show(conv, on, row)   open the thread, or keep it private again:
                          {"ok", "said"}

The act is a line in the owner's privacy store (privacy_rules.open_thread),
which the assistant's account can neither read nor write. No mail text, no
model and no lane calls it. It lifts applicant mail alone: the keep list, a
rule that keeps a person or a domain, and a message the owner's own model
held back stay private, and then `why` names which one it is, with no text
of the mail. Levels are decided on each read, so the old messages and the
new ones follow at once; the briefs of the open rows are written again here,
from the records at hand (no mail read, no model), else by the next mail
tick. Keep it private again writes the briefs of the thread's closed rows
too, and with no record of the thread left a brief that says nothing, on the
owner's machine alone.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import privacy_rules  # noqa: E402

WHY = {"list": "Your keep list keeps this thread private.",
       "rule": "One of your privacy rules keeps this thread private.",
       "many": "This thread quotes too many people to check each one, so it stays private.",
       "model": "Your own model held back part of this thread, so it stays private.",
       "row": "This item was written from private mail, so it stays private."}
# What the hosted models may read of the thread once it is kept again, by its level then.
AGAIN = {"local": "Done. This thread is private again.",
         "facts": "Done. {names} can see only who wrote, when and the subject again.",
         "summary": "Done. {names} can read only a summary of this thread again.",
         "full": "Done. {names} can still read this thread: none of your rules keeps it private now."}
RULES_AGAIN = "Done. Your privacy rules apply to this thread again."  # its level is not known
UNKNOWN = "This thread cannot be opened from here."
FAILED = "Nothing was changed. Try again in a minute."
LATER = " This item changes in a few minutes."


def _hosted() -> list[str]:
    """The names of the hosted models in use here; [] with none, or when
    mail is not kept from them at all."""
    import model_routing
    import remote_llm
    if not remote_llm.enforcing("mail"):
        return []
    return [model_routing.MODEL_NAMES.get(m, m) for m in model_routing.set_up()]


def _kind(dec: dict) -> str:
    """The kind of rule (WHY) that keeps a message, "" for any other reason."""
    if dec.get("rule") == "privacy-keep-list":
        return "list"
    return {"your rule": "rule", "withheld": "model", privacy_rules.MANY_QUOTED: "many"}.get(str(dec.get("reason") or ""), "")


def _names(names: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]])) if names else "A hosted model"


def state(conv: str, row: dict | None = None) -> dict:
    """What the item of the thread `conv` offers: {} for nothing, else
    `open` (the owner opened it), `can` (a click opens the whole thread),
    `why` (which kind of rule keeps it private all the same), `names` (the
    hosted models in use, for the words) and `files` (its files stay
    private at every level). `row` is the ledger row it is asked for: its
    people count too. Owner process; {} anywhere else and on any error."""
    conv = str(conv or "").strip()
    try:
        if not conv or not privacy_rules.owner():
            return {}
        names = _hosted()
        if not names:
            return {}
        import keep_gate
        import mail_privacy
        import remote_llm
        cfg, index, ctx = keep_gate._records()
        recs = index["by_conv"].get(conv) or []
        if not recs or ctx.get("unread"):
            return {}
        out = {"open": conv in ctx.get("opened", ()), "can": False, "why": "", "names": _names(names), "files": False}
        shut = {**ctx, "opened": set(ctx.get("opened", ())) - {conv}}
        if mail_privacy.conversation_level(conv, index, shut) == "full":
            return out if out["open"] else {}
        then = {**ctx, "opened": {*ctx.get("opened", ()), conv}}
        after = [mail_privacy.decision_of(r, index=index, ctx=then) for r in recs]
        kept = [_kind(d) for d in after if d["level"] != "full"]
        if any(remote_llm.keep_reason(a, cfg) for a in keep_gate._addresses(row or {})):
            kept.append("list")
        elif keep_gate.rules_level(row or {}, cfg, ctx) != "full":
            kept.append("rule")
        if mail_privacy.kept_label(row) or mail_privacy.kept_label(keep_gate._meta(row or {})):
            kept.append("row")  # it would stay kept
        out["files"] = any(d["files_kept"] for d in after)
        out["why"] = next((WHY[k] for k in WHY if k in kept), "")
        out["can"] = not out["open"] and not kept
        return out
    except Exception as e:
        print(f"thread_keep: the thread's level could not be read: {str(e)[:120]}", file=sys.stderr)
        return {}


def show(conv: str, on: bool, row: dict | None = None) -> dict:
    """The owner's click: open the thread `conv` to the hosted models, or
    (`on` False) keep it private again. {"ok", "said"}; a second click
    changes nothing. Whether the thread may open is decided again here."""
    conv = str(conv or "").strip()
    now = state(conv, row)
    names = now.get("names") or "A hosted model"
    if on and not now.get("open") and not now.get("can"):
        return {"ok": False, "said": now.get("why") or UNKNOWN}
    try:
        privacy_rules.open_thread(conv, on)
    except Exception as e:
        print(f"thread_keep: the owner's choice was not written: {str(e)[:120]}", file=sys.stderr)
        return {"ok": False, "said": FAILED}
    said = f"Done. {names} can read this thread now." if on else _again(conv, names)
    return {"ok": True, "said": said + ("" if _briefs(conv, on) else LATER)}


def _again(conv: str, names: str) -> str:
    """The line after Keep it private again, from the level the thread has now."""
    try:
        import keep_gate
        import mail_privacy
        _cfg, index, ctx = keep_gate._records()
        if not index["by_conv"].get(conv):  # no record is left, so nobody knows its level
            return RULES_AGAIN
        level = mail_privacy.conversation_level(conv, index, ctx)
    except Exception as e:
        print(f"thread_keep: the thread's level could not be read: {str(e)[:120]}", file=sys.stderr)
        return RULES_AGAIN
    return AGAIN[level].format(names=names) + (
        "" if level == "full" else " Answers already given from it stay in your chats.")


def _briefs(conv: str, on: bool) -> bool:
    """Write the briefs of the thread's open rows again from the records at
    hand, so the item and the lanes read the new level now; once it is kept
    again, those of its closed rows too. False when that did not work, or a
    row still reads closer than its thread: a later mail tick does it."""
    try:
        import keep_gate
        import ledger
        import mail_privacy

        def here():
            return [r for r in ledger.get_open_entries() if (r.get("conversation_id") or "").strip() == conv]
        rows, shut = here(), []
        if not on:
            ids = {r.get("id") for r in rows}
            every = ledger.records((), (conv,), naming=False)["by_conv"].get(conv) or []
            shut = [e for e in (ledger.get_entry(r["id"]) for r in every if r["id"] not in ids)
                    if e and e.get("thread_brief")]
        if not rows and not shut:
            return True
        got = mail_privacy.sync_briefs(rows=rows + shut, cap=0, shut=not on)
        if got.get("errors"):
            return False
        recs = keep_gate._records()
        level = mail_privacy.conversation_level(conv, recs[1], recs[2])
        if not on and not got.get("skipped") and not recs[1]["by_conv"].get(conv):
            level = "local"     # the brief of a thread with no record left (sync_briefs)
        return all(v == level for v in keep_gate.levels(here(), records=recs).values())
    except Exception as e:
        print(f"thread_keep: the briefs wait for the next mail tick: {str(e)[:120]}", file=sys.stderr)
        return False
