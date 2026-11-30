#!/usr/bin/env python3
"""How far this run reads the owner's kept mail: the chat-reads rule's
answer (item_context.reads) for the run named by EA_RUN_ID.

    turn_reads.py check
        {"owner_turn": true|false, "chat_reads": "full"|"off",
         "levels": {"local": .., "facts": .., "summary": .., "full": ..}}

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
    return ap


def main(argv: list[str] | None = None) -> int:
    import mail_mediation
    argv = sys.argv[1:] if argv is None else list(argv)
    # The resident cannot prove a run: under mail mediation the owner's
    # mediator answers and this process prints its answer and exits.
    mail_mediation.forward_or_none("turn_reads", argv)
    ap = build_parser()
    args = ap.parse_args(argv)
    mail_mediation.check_child_parse(ap, args)  # the verb the mediator checked
    import item_context
    print(json.dumps(item_context.reader_levels(), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
