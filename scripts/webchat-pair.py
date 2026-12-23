#!/usr/bin/env python3
"""A one-time pairing code for a phone or a browser (docs/webchat.md,
Pairing), for the owner.

    python3 scripts/webchat-pair.py           # a QR code for the phone's camera, and the link
    python3 scripts/webchat-pair.py --link    # the link alone

Run it as yourself on the bot's computer. It prints a link to the web
chat that carries a new one-time code, and the same link as a QR code.
Open it once, within ten minutes, on the phone or browser to pair it: the
code signs that browser in and is then spent. The code lives in the
chat's owner-private store as a hash only; the assistant's account can
neither make nor read one, and nothing logs it. It prints only to a
terminal: a run whose output goes to a file or a pipe (a model's tool
call among them) stops before it makes a code. Never send the link
through chat or mail. The long-lived pairing token file stays as it is.

One code is live at a time: a new one ends the one before, and a few may
be made in ten minutes. The pairing log beside the chat's store gets one
line for each code made here (never the code), and the chat tells you
when a browser pairs, with the step to remove it (Settings, then Paired
browsers). No code is made when the chat's store or token is somewhere
another user could reach: the command says which.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "botcore"))
sys.path.insert(0, str(ROOT / "preprocessor"))

import release_packages  # noqa: E402,F401  (this release's pinned packages first, docs/updates.md)
import chat  # noqa: E402
from botcore.chat import relay_qr  # noqa: E402
from botcore.chat.web_frontend import PairLimit  # noqa: E402
from chat import ChatError  # noqa: E402


def main(argv: list[str] | None = None, out=None) -> int:
    out = out or sys.stdout
    ap = argparse.ArgumentParser(description="A one-time pairing code for a phone or a browser.")
    ap.add_argument("--link", action="store_true", help="print the link alone, no QR code")
    args = ap.parse_args(argv)
    if not out.isatty():
        print("webchat-pair: run this in your own terminal; it prints the code to a terminal only",
              file=sys.stderr)
        return 2
    try:
        fe = chat.owner_web()
    except ChatError as e:
        print(f"webchat-pair: {e}", file=sys.stderr)
        return 2
    try:
        _code, link, expires = fe.new_pair_code("the command")
    except (ChatError, PairLimit) as e:
        print(f"webchat-pair: {e}", file=sys.stderr)
        return 2
    finally:
        fe.stop()
    if not args.link:
        out.write(relay_qr.terminal(link) + "\n")
    out.write(link + "\n")
    out.write(f"Open it once on the phone or browser to pair it, before "
              f"{time.strftime('%H:%M', time.localtime(expires))}. "
              f"Never send it through chat or mail.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
