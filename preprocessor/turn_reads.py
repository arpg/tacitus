#!/usr/bin/env python3
"""How far this run reads the owner's kept mail: the chat-reads rule's
answer (item_context.reads) for the run named by EA_RUN_ID.

    turn_reads.py check
        {"owner_turn": true|false, "chat_reads": "full"|"off",
         "levels": {"local": .., "facts": .., "summary": .., "full": ..}}
    turn_reads.py said --quote "<words>"
        {"run": true|false, "said": true|false, "work_order": true|false}

`said` answers whether `words` are among the words the owner typed in the
message that started this run (the bot keeps them in its registry: none
for a tap, those around a pasted return block), by the ledger claims'
test (closure.said_in), and whether that message carried a pasted return
block. letters_work.py asks it before a decision on the owner's words.

`levels` maps each keep level to the level the run reads it at. A run is
a chat turn the owner started only when the bot's owner-private registry
of live turns names it with his typed message (item_context.run_turn);
any other run (a cron or plugin id, a button's turn, a re-run, a forged
id, no id) gets the answer of a lane on its own.

The resident cannot read that registry, so under mail mediation its call
goes to the owner's mediator (mail_mediation.SAFE), whose child answers
it; the resident's ledger reads ask before they show a row kept below
Summary (ledger.py get, list, search). Elsewhere this process answers for
itself. It reads, and changes nothing.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="How far this run reads the owner's kept mail.",
                                 allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", allow_abbrev=False,
                   help="the chat-reads rule's answer for this run (EA_RUN_ID)")
    sp = sub.add_parser("said", allow_abbrev=False,
                        help="whether words are the owner's typed words in this run's message")
    sp.add_argument("--quote", required=True)
    return ap


STRICT_SAID = {"run": False, "said": False, "work_order": False}
# How long a resident process waits for the mediator's answer.
SAID_WAIT_S = 10.0


def said(run_id: str, quote: str) -> dict:
    """The answer for `run_id` in an owner process (the registry's words)."""
    import item_context
    got = item_context.run_words(run_id)
    if got is None:
        return dict(STRICT_SAID)
    import closure
    words = got["words"]
    return {"run": True, "said": bool(words.strip()) and closure.said_in(quote, [words]),
            "work_order": bool(got["work_order"])}


def said_here(quote: str) -> dict:
    """`said` for this run (EA_RUN_ID), in any process: an owner process
    reads the registry itself; a resident under mail mediation asks the
    mediator; anything else, a cron or plugin run, no run, or no answer,
    gets the strict answer (no words, no run)."""
    import os
    run = os.environ.get("EA_RUN_ID", "").strip()
    if not run or run.startswith("cron-"):
        return dict(STRICT_SAID)
    try:
        import owner_trust
        if owner_trust.is_owner_process():
            return said(run, quote)
        import mail_mediation
        if not mail_mediation.should_mediate():
            return dict(STRICT_SAID)
        r = mail_mediation._request("turn_reads", "said", ["said", "--quote", str(quote)], wait_s=SAID_WAIT_S)
        if not r or int(r.get("rc", 1)) != 0:
            return dict(STRICT_SAID)
        got = json.loads(r.get("stdout") or "{}")
        return {k: got.get(k) is True for k in STRICT_SAID} if isinstance(got, dict) else dict(STRICT_SAID)
    except Exception:
        return dict(STRICT_SAID)


def main(argv: list[str] | None = None) -> int:
    import mail_mediation
    argv = sys.argv[1:] if argv is None else list(argv)
    # The resident cannot prove a run: under mail mediation the owner's
    # mediator answers and this process prints its answer and exits.
    mail_mediation.forward_or_none("turn_reads", argv)
    ap = build_parser()
    args = ap.parse_args(argv)
    mail_mediation.check_child_parse(ap, args)  # the verb the mediator checked
    if args.cmd == "said":
        import os
        print(json.dumps(said(os.environ.get("EA_RUN_ID", "").strip(), args.quote), sort_keys=True))
        return 0
    import item_context
    print(json.dumps(item_context.reader_levels(), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
