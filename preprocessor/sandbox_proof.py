"""Whether the Antigravity CLI's sandbox was shown to have no network.

A hosted harness whose shell runs commands with no allow list is held to
one rule: its commands reach no network, so a turn cannot send what it
reads anywhere (mail_mediation, "resident-net"). Codex states that
itself: it sets CODEX_SANDBOX_NETWORK_DISABLED in each command of a
sandbox with no network, under the policy deploy/enable-codex.sh writes
(`network_access = false`). The `agy` CLI states nothing, so the
Antigravity harness tests it (antigravity_turn.net_probe) and keeps the
result here, in the owner-private directory, where the resident cannot
write a pass.

    {"ok": bool, "at": epoch seconds, "detail": str, "binary": str}

A pass holds for PASS_TTL_S and for the `agy` binary it was made with
(path, size and modification time, when the owner can see it); then the
next turn probes again. A failure stands for RETRY_S before the next
turn tries again. A turn never starts on anything but a pass in force.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

FILE = "antigravity-net.json"
PASS_TTL_S = 24 * 3600
RETRY_S = 600
DETAIL_CHARS = 300


def path() -> Path:
    import owner_trust
    return owner_trust.private_dir() / FILE


def read() -> dict | None:
    """The last probe's record; None when there is none, or it cannot be
    read or trusted."""
    import owner_trust
    try:
        data = json.loads(owner_trust.read_owner_file(path()))
    except (OSError, ValueError, owner_trust.OwnerTrustError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("ok"), bool):
        return None
    if not isinstance(data.get("at"), (int, float)):
        return None
    return data


def readable() -> bool | None:
    """True when this process can tell (the record is there, or plainly
    absent), None when it may not look (another user's private dir)."""
    try:
        os.stat(path())
        return True
    except FileNotFoundError:
        return True
    except OSError:
        return None


def write(ok: bool, detail: str, binary: str = "", *, now: float | None = None) -> bool:
    """Keep one probe's result. False when this process cannot write the
    owner-private file (the resident running the probe)."""
    import owner_trust
    rec = {"ok": bool(ok), "at": float(time.time() if now is None else now),
           "detail": str(detail or "")[:DETAIL_CHARS], "binary": str(binary or "")}
    try:
        owner_trust.write_owner_file(path(), json.dumps(rec), mode=0o600)
        return True
    except (OSError, owner_trust.OwnerTrustError):
        return False


# What binary() says when no directory on the PATH holds `agy`.
MISSING = "missing"


def binary(path_dirs: list[str]) -> str:
    """The `agy` the resident runs (the first on its PATH, as
    codex_harness._bot_env sets it): its resolved path, size and
    modification time; MISSING when no directory on the PATH holds it; ''
    when the owner cannot look."""
    for d in path_dirs:
        p = Path(d) / "agy"
        try:
            st = os.stat(p)
            return f"{os.path.realpath(p)}:{st.st_size}:{st.st_mtime_ns}"
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return ""
    return MISSING


def state(rec: dict | None, *, now: float | None = None, current_binary: str = "") -> str:
    """"pass" (a turn may start), "fail" (a failure in force: no turn and
    no probe yet), or "probe" (none, out of date, or made with another
    binary: probe again)."""
    if rec is None:
        return "probe"
    age = (time.time() if now is None else now) - float(rec.get("at") or 0)
    if age < 0:
        return "probe"
    if rec.get("ok"):
        made_with = str(rec.get("binary") or "")
        # "" is a binary the owner cannot look at: the pass stands.
        if made_with and current_binary and made_with != current_binary:
            return "probe"
        return "pass" if age < PASS_TTL_S else "probe"
    return "fail" if age < RETRY_S else "probe"


def ready() -> bool | None:
    """For the Settings view: True when the last probe passed, False when
    it failed or there is none, None when this process may not look."""
    if readable() is None:
        return None
    rec = read()
    return bool(rec and rec.get("ok"))
