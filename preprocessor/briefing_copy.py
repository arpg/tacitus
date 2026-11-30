#!/usr/bin/env python3
"""The preprocessor's output file (briefing-latest.json and the other
`--output` files run-agent.sh names) in two copies.

The file sits in the resident's state directory, and the lanes that run on
their own read it there: the hosted morning, afternoon and weekly lanes,
the open-claims audit, a ghost run's scratch copy, a trace. So that copy is
the view a lane on its own may read (item_context.briefing_view, the
chat-reads rule): an entry about a row or a message kept below Summary is
its fixed line, dates and ids (`local`), or its facts (`facts`); every
other entry is as the preprocessor wrote it.

The whole data goes to the owner-private directory (OWNER_DIR, 0600), and
the owner's own readers take it there (read_text): the local briefing lane
(remote_briefing), Home (home_screen, home_deeper) and the bot's briefing
extract, which applies the rule for its turn itself. A reader takes the
whole copy only when it is the same run's (written within SAME_RUN_S of
the resident file); otherwise it reads the resident file, as before.

    write(path, data)   as the preprocessor (owner): both copies
    read_text(path)     the copy this process may read
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_trust as _ot  # noqa: E402

OWNER_DIR = "briefings"
# The whole copy is written just before the resident one; a resident file
# newer than this past it is another run's.
SAME_RUN_S = 120.0


def owner_path(path) -> Path:
    """Where the whole copy of the file at `path` lives (owner-private)."""
    return _ot.private_dir() / OWNER_DIR / Path(path).name


def write(path, data, *, records=None) -> bool:
    """Write the preprocessor's output: in an owner process the whole data
    to owner_path(path) and the view a lane on its own may read to `path`;
    in any other process (no private directory) the data to `path` as
    before. True when the whole copy was kept. When the whole copy cannot
    be written, `path` still gets only the view."""
    import atomic_io as _atomic
    whole = json.dumps(data, indent=2, default=str)
    if not (isinstance(data, dict) and _ot.is_owner_process()):
        _atomic.write_text(path, whole, mode=0o664)
        return False
    import item_context
    view = json.dumps(item_context.briefing_view(data, records=records), indent=2, default=str)
    kept = False
    try:
        d = owner_path(path).parent
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        _ot.write_owner_file(owner_path(path), whole.encode(), mode=0o600)
        kept = True
    except Exception as e:
        print(f"briefing_copy: the whole copy was not kept ({str(e)[:160]}); the owner's readers "
              f"read the lanes' view", file=sys.stderr)
    # The output sits in the resident's state dir: a random temp name and a
    # replace, so a link at the name is replaced, never followed.
    _atomic.write_text(path, view, mode=0o664)
    return kept


def read_text(path) -> str | None:
    """The text of the file at `path` as this process may read it: in an
    owner process the whole copy when it is the same run's; otherwise the
    file itself, read with the resident's access (resident_io)."""
    import resident_io
    try:
        if _ot.is_owner_process():
            own = owner_path(path)
            if own.exists():
                there = Path(path).stat().st_mtime if Path(path).exists() else 0.0
                if own.stat().st_mtime + SAME_RUN_S >= there:
                    return _ot.read_owner_file(own).decode()
    except Exception as e:
        print(f"briefing_copy: the whole copy is unreadable ({str(e)[:120]}); the file is read",
              file=sys.stderr)
    return resident_io.read_text(path)
