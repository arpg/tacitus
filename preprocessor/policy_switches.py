#!/usr/bin/env python3
"""The policy switches: the install's on and off settings that open or close
a gate an owner process applies.

  drafting             the EA writes reply drafts (off: every launcher denies
                       the drafting verbs, scripts/disallowed-tools.no-drafting.txt)
  guestless_events     a staged Outlook event with no guests is created with
                       no Create card (ea-chat-bot.py _create_guestless_event)
  closure_hill_climb   a signal the owner keeps confirming closes at once
                       (closure_policy.py)
  admissions_filter    applicant mail leaves the inbox for its folder and its
                       detector rows close (admissions_filter.py)

(inbox_as_completion, an archive closing a detector row, is an autonomy
tiers setting, autonomy_tiers.py, and not one of these.)

Each switch has two copies. The resident's copy is where it always was,
ea-config.json, and the resident can write it. The owner's copy is `<private_dir>/policy.json`
(0600), which only the owner can write. An owner process takes a switch as
on only when both copies say on: the resident's copy can turn a switch off,
never on past the owner's. Any other process (the resident) reads its own
copy as before; there it shapes what the resident shows and what it denies
itself.

The owner's copy starts as the resident's. `adopt` copies every switch the
owner's copy does not name from the resident's copy (the value every
process used until then) and writes policy.json, under its lock. Every
scheduled run does that as it starts (run-agent.sh), in an owner process
that may write the file, so an install gets its copy, and a switch a newer
release adds, with no step of the owner's. From then on an edit of the
resident's copy can only turn a switch off. The run adopts before it
looks at either pause or a lane's hour gate, so nothing the resident
writes keeps a run from adopting a file that can be read. While
ea-config.json cannot be used, no write of policy.json copies a switch
from it: the default of a switch is not what the file says. The first
write that can read the file copies them. A file that is not there gives
the defaults, and so does the new file `resume` starts in place of a
damaged one: a run that adopts from it before the owner puts his settings
back keeps those values, and `set` changes them.

A read never writes. policy.json is read-only to the mail mediator and to
the tools it runs (deploy/mediator-sandbox.sh), which are owner processes
too, so a read that wrote would fail there. With no owner's copy at all
(an install before its first scheduled run) every switch reads as the
resident's copy says it, which is the value `adopt` would write. Once the
copy exists, a switch it does not name (one a newer release adds) reads
as off until `adopt` names it: the resident's file never decides a switch
beside a copy of the owner's. A policy.json that fails the
owner checks or is not a JSON object of switches reads as off for every
switch, and says so once on stderr; a switch whose value is not true or
false reads as off.

ea_config.py's accessors (guestless_events_enabled,
closure_hill_climb_enabled, admissions_filter_enabled, profile_features'
drafting) apply the owner's copy when they read the install's own file in
an owner process.

The pause. `ea_enabled` in ea-config.json pauses every model run, and the
resident can write it, so the resident can also lift a pause set there.
`pause` writes the owner's own pause into policy.json (`"paused": true`):
an owner process (the bot, the scheduled runs) then reads the assistant as
paused whatever ea-config.json says (ea_config.is_ea_enabled), and only
`resume`, run as the owner, lifts it. An install that never ran `pause`
has no owner pause and reads as before. A policy.json that cannot be used
is no pause to owner_paused (the switches above read as off, and the line
on stderr says so), which only words a line. What decides a run reads the
pause with owner_paused_strict (ea_config.pause_state): a copy that cannot
be used starts no turn in chat and no scheduled run.

An ea-config.json that cannot be used starts neither too. One that a
permission keeps from being read stays where it is, and the chmod that
opens it is named. When the content cannot be used, `resume` renames the
file to ea-config.json.damaged-<time> in the same folder and starts a new
one, both as the resident (resident_io), so no link in that folder is
followed. It exits 1 and names the file while chat and the scheduled runs
stay blocked.

Turning a switch off, or on, writes both copies, so what the assistant's
own notes say (the install overlay reads its copy) is what applies.

    policy_switches.py show [--json]
    policy_switches.py adopt [--quiet]
    policy_switches.py set <switch> on|off
    policy_switches.py pause | resume
"""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path

try:
    import owner_trust as _owner_trust
except ModuleNotFoundError:  # imported as preprocessor.<mod>
    from preprocessor import owner_trust as _owner_trust

POLICY_FILE = "policy.json"
VERSION = 1
SWITCHES = ("drafting", "guestless_events", "closure_hill_climb", "admissions_filter")
# The owner's pause in policy.json, and the resident's switch it stands over.
PAUSE_KEY = "paused"
PAUSE_RESIDENT_KEY = "ea_enabled"
# What each switch does, in plain words (show).
SAYS = {
    "drafting": "Tacitus writes reply drafts",
    "guestless_events": "a meeting with no guests goes on your calendar without a card",
    "closure_hill_climb": "a kind of evidence you keep confirming closes items at once",
    "admissions_filter": "mail from prospective students moves to its own folder",
}
# Where the resident's copy of each switch is, for the words a person reads.
WHERE = {s: "ea-config.json" for s in SWITCHES}

_WARNED: set[str] = set()


class Refused(RuntimeError):
    """The owner's copy cannot be used: every switch reads as off."""


def _default_is_owner() -> bool:
    return _owner_trust.is_owner_process()


# A seam for tests: whether this process is the install's owner.
_is_owner = _default_is_owner


def _owner() -> bool:
    try:
        return bool(_is_owner())
    except Exception:
        return False


def _warn(msg: str) -> None:
    if msg not in _WARNED:
        _WARNED.add(msg)
        print(f"policy_switches: {msg}", file=sys.stderr)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def path() -> Path:
    return _owner_trust.private_dir() / POLICY_FILE


def _ea_config():
    try:
        import ea_config
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import ea_config
    return ea_config


def _resident_read() -> tuple[dict[str, bool], Exception | None]:
    """Each switch as the resident's copy says it now, and why
    ea-config.json cannot be used (None when it can be, and when it is not
    there). Both come from one read, so a copy never holds the defaults of
    a file that is damaged between two reads. The values of a file that
    cannot be used are the defaults."""
    ec = _ea_config()
    try:
        return ec.switch_values(ec.read_or_refuse(Path(ec.CONFIG_FILE))), None
    except ec.PauseUnreadable as e:
        return ec.switch_values({}), e


def resident_values() -> dict[str, bool]:
    """Each switch as the resident's copy says it now, with no owner copy
    applied."""
    return _resident_read()[0]


def _parse(text: str) -> dict:
    """policy.json's text as {"version", "switches", "adopted"}; raises
    Refused when it is not a JSON object with a switches object."""
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise Refused(f"{path()} is not valid JSON: {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("switches"), dict):
        raise Refused(f"{path()} must be a JSON object with a \"switches\" object")
    return doc


def _render(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def _filled(old: str, extra: dict[str, bool] | None = None, *,
            held: list[str] | None = None) -> str | None:
    """The new text of policy.json: every switch it does not name copied
    from the resident's copy, then `extra` laid over it. While the
    resident's copy cannot be used, `extra` alone, and `held` gets the
    reason. None when nothing changes."""
    doc = _parse(old) if old.strip() else {"version": VERSION, "switches": {}}
    sw = doc["switches"]
    missing = [s for s in SWITCHES if s not in sw]
    if missing:
        res, unusable = _resident_read()
        if unusable:
            missing = []
            if held is not None:
                held.append(str(unusable))
    if missing:
        adopted = doc.get("adopted") if isinstance(doc.get("adopted"), dict) else {}
        stamp = _now()
        for s in missing:
            sw[s] = bool(res[s])
            adopted[s] = stamp
        doc["adopted"] = adopted
    changed = bool(missing)
    for s, on in (extra or {}).items():
        if sw.get(s) is not bool(on):
            sw[s] = bool(on)
            changed = True
    if not changed:
        return None
    doc["version"] = VERSION
    return _render(doc)


def _read() -> dict:
    """The owner's copy as written; {} when there is none yet. Raises
    Refused when it fails the owner checks or does not parse."""
    try:
        raw = _owner_trust.read_owner_file(path())
    except FileNotFoundError:
        return {}
    except (_owner_trust.OwnerTrustError, OSError) as e:
        raise Refused(f"{path()} refused: {e}") from None
    return _parse(raw.decode("utf-8", errors="replace"))


def unadopted() -> list[str]:
    """The switches the owner's copy does not name yet (adopt copies
    them). Raises Refused when the copy cannot be used."""
    sw = _read().get("switches") or {}
    return [s for s in SWITCHES if s not in sw]


def owner_copy() -> dict[str, bool]:
    """Every switch as the owner's copy says it. A read: it writes
    nothing, in any process. With no copy at all, every switch reads as
    the resident's copy says it, the value adopt would write. A copy
    that does not name a switch (a newer release added it) reads that
    one as off until adopt names it, so the resident's file decides
    nothing once the owner has a copy. Owner processes only. Raises
    Refused when the copy cannot be used."""
    doc = _read()
    if not doc:
        return {s: bool(v) for s, v in resident_values().items()}
    sw = doc.get("switches") or {}
    return {s: sw.get(s) is True for s in SWITCHES}


def adopt() -> dict:
    """Copy every switch the owner's copy does not name from the
    resident's copy and write policy.json (once for each switch): every
    scheduled run does this as it starts (run-agent.sh), in an owner
    process outside the mail mediator's sandbox, where the file can be
    written. While ea-config.json cannot be used it writes nothing and says
    why. Owner processes only. Returns {"written": bool, "why": str};
    never raises."""
    if not _owner():
        return {"written": False, "why": "not the owner's process"}
    try:
        missing = unadopted()
        if not missing:
            return {"written": False, "why": "the copy names every switch"}
        held: list[str] = []
        wrote = bool(_owner_trust.update_owner_file(path(), lambda old: _filled(old, held=held)))
    except (Refused, _owner_trust.OwnerTrustError, OSError) as e:
        return {"written": False, "why": str(e)[:200]}
    if not wrote:
        return {"written": False, "why": f"no switch is copied while {held[-1]}" if held
                else "the copy names every switch"}
    return {"written": True, "why": f"copied from the assistant's copy: {', '.join(missing)}"}


def allows(name: str) -> bool:
    """Whether the owner's copy lets `name` be on. True in any process that
    is not the owner's, where the resident's copy alone decides. In an
    owner process a copy that cannot be used allows nothing; the read
    writes nothing (adopt makes the copy)."""
    if name not in SWITCHES:
        raise ValueError(f"{name} is not a policy switch ({', '.join(SWITCHES)})")
    if not _owner():
        return True
    try:
        return owner_copy()[name]
    except Refused as e:
        _warn(f"{e}; every policy switch reads as off until it is fixed "
              f"(policy_switches.py show)")
        return False


# ── the owner's changes ───────────────────────────────────────────────

def _open_resident(name: str) -> bool:
    """Turn the resident's copy of `name` on (resident_io: as the resident
    when the owner runs this). False when the write failed."""
    return _set_resident(name, True)


def _set_resident(name: str, on: bool) -> bool:
    """Write the resident's copy of `name` (a switch, or `ea_enabled`) as
    on or off (resident_io: as the resident when the owner runs this).
    False when the write failed."""
    try:
        import resident_io as _rio
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import resident_io as _rio
    target = Path(_ea_config().CONFIG_FILE)

    def fn(old: str) -> str | None:
        try:
            doc = json.loads(old) if old.strip() else {}
        except ValueError:
            raise ValueError(f"{target} is not valid JSON; fix it by hand") from None
        if not isinstance(doc, dict):
            raise ValueError(f"{target} is not a JSON object; fix it by hand")
        before = json.dumps(doc, sort_keys=True)
        if name in ("drafting", PAUSE_RESIDENT_KEY):
            doc[name] = bool(on)
        else:
            block, key = {"guestless_events": ("guestless_events", "enabled"),
                          "closure_hill_climb": ("closure", "hill_climb"),
                          "admissions_filter": ("admissions_filter", "enabled")}[name]
            cur = doc.get(block) if isinstance(doc.get(block), dict) else {}
            doc[block] = {**cur, key: bool(on)}
        if json.dumps(doc, sort_keys=True) == before:
            return None
        return json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    try:
        return _rio.update_text(target, fn, mode=0o664)
    except ValueError as e:
        _warn(str(e))
        return False


def set_switch(name: str, on: bool) -> dict:
    """The owner turns a switch on or off: the owner's copy, then the
    resident's copy the same way, so on opens the switch and off is what
    the assistant's own notes say too (the install overlay reads the
    resident's copy). Owner processes only: raises Refused in any other."""
    if name not in SWITCHES:
        raise ValueError(f"{name} is not a policy switch ({', '.join(SWITCHES)})")
    if not _owner():
        raise Refused("only the part of Tacitus that runs as you may change this")
    try:
        _owner_trust.update_owner_file(path(), lambda old: _filled(old, {name: on}))
    except (_owner_trust.OwnerTrustError, OSError) as e:
        raise Refused(f"{path()} could not be written: {e}") from None
    out = {"switch": name, "owner": bool(on)}
    if on:
        out["resident_opened"] = _open_resident(name)
    else:
        out["resident_closed"] = _set_resident(name, False)
    return out


# ── the owner's pause ─────────────────────────────────────────────────

def owner_paused() -> bool:
    """Whether the owner paused the assistant in his own copy. False in
    any process that is not the owner's (the resident's copy alone decides
    there), when no pause was ever set, and when the copy cannot be used."""
    if not _owner():
        return False
    try:
        return _read().get(PAUSE_KEY) is True
    except Refused as e:
        _warn(f"{e}; every policy switch reads as off until it is fixed "
              f"(policy_switches.py show)")
        return False


def owner_paused_strict() -> bool:
    """owner_paused for a check that must not take "cannot tell" for "not
    paused". No copy yet is no pause. Raises Refused when the copy cannot
    be used or its pause is not true or false. Only a process known to be
    on the resident's side skips the owner's copy: any other reads it, also
    one that cannot prove it is the owner's."""
    if not _owner() and _owner_trust.known_resident_side():
        return False
    value = _read().get(PAUSE_KEY, False)
    if not isinstance(value, bool):
        raise Refused(f"{path()}: \"{PAUSE_KEY}\" is not true or false")
    return value


def pause_fix(write_failed: bool = False) -> str:
    """What the owner runs to repair a policy.json that owner_paused_strict
    refuses, for the state the file is in. `write_failed`: a pause or a
    resume could not write it, so neither of them is the repair."""
    p, cli = path(), "python3 preprocessor/policy_switches.py"
    try:
        _read()
        sound = True
    except Refused:
        sound = False
    if sound and not write_failed:
        return f"{cli} resume (or `pause`, to keep the assistant paused)"
    me = os.geteuid()
    try:
        st = os.lstat(p.parent)
        if stat.S_ISDIR(st.st_mode) and st.st_uid == me and (
                st.st_mode & 0o022 or st.st_mode & 0o700 != 0o700):
            return f"chmod 700 {p.parent}"
        lock = p.with_name(f".{p.name}.lock")  # owner_trust.update_owner_file
        for f, need in ((p, 0o400), (lock, 0o600)) if write_failed else ((p, 0o400),):
            if not os.path.lexists(f):
                continue
            st = os.lstat(f)
            if stat.S_ISREG(st.st_mode) and st.st_uid == me and st.st_nlink == 1 and (
                    st.st_mode & 0o022 or st.st_mode & need != need):
                return f"chmod 600 {f}"
    except OSError:
        pass
    if sound:
        return (f"see that you can write in {p.parent} (its disk may be full or read-only), "
                f"then run the command again")
    return (f"mv {p} {p}.damaged && {cli} adopt (your switches start again from the assistant's copy: "
            f"look with `show`, turn off what you want off with `set`, and run `pause` if it was paused)")


def _with_pause(old: str, on: bool) -> str | None:
    """policy.json's new text with the pause set or lifted (its switches
    filled first, as any write does). None when nothing changes."""
    text = _filled(old) or old
    doc = _parse(text) if text.strip() else {"version": VERSION, "switches": {}}
    if text == old and (doc.get(PAUSE_KEY) is True if on else PAUSE_KEY not in doc):
        return None
    if on:
        doc[PAUSE_KEY] = True
        doc["paused_at"] = _now()
    else:
        doc.pop(PAUSE_KEY, None)
        doc.pop("paused_at", None)
    return _render(doc)


def _set_aside() -> str:
    """Rename ea-config.json to a name that says it is damaged, in its own
    folder and as the resident when the owner runs this. A rename takes the
    entry itself, so a link there is moved and not followed. The new path,
    or "" when the rename failed."""
    try:
        import resident_io as _rio
    except ModuleNotFoundError:  # imported as preprocessor.<mod>
        from preprocessor import resident_io as _rio
    target = Path(_ea_config().CONFIG_FILE)
    aside = target.with_name(f"{target.name}.damaged-{datetime.now(timezone.utc):%Y%m%dT%H%M%S%fZ}")
    return str(aside) if _rio.move(target, aside) else ""


def set_paused(on: bool) -> dict:
    """The owner pauses or resumes the assistant. A pause is written to
    the owner's copy only; a resume lifts it there and turns `ea_enabled`
    on in ea-config.json too, so one command resumes whichever way the
    pause was set. An ea-config.json whose content cannot be used is
    renamed ("set_aside") and a new one started; one that a permission
    keeps from being read is left as it is. "off_until_copied" names the
    switches the owner's copy lacks then, which count as off until adopt.
    "blocked" says why chat still starts no turn after that. Owner processes
    only: raises Refused in any other."""
    if not _owner():
        raise Refused("only the part of Tacitus that runs as you may change this")
    try:
        _owner_trust.update_owner_file(path(), lambda old: _with_pause(old, on))
    except (_owner_trust.OwnerTrustError, OSError) as e:
        raise Refused(f"{path()} could not be written: {e}") from None
    out = {"paused": bool(on)}
    if not on:
        ec = _ea_config()
        config = Path(ec.CONFIG_FILE)
        bad = next((p for p in ec.pause_state()[1] if p.file == config.name), None)
        if bad is not None and bad.denied:
            return {**out, "resident_opened": False,
                    "blocked": f"{bad}. To repair it: {bad.fix}. Then run resume again"}
        if bad is not None:
            aside = _set_aside()
            if aside:
                out["set_aside"] = aside
                doc = _read()
                off = [s for s in SWITCHES if s not in doc["switches"]] if doc else []
                if off:
                    out["off_until_copied"] = off
        out["resident_opened"] = _set_resident(PAUSE_RESIDENT_KEY, True)
        paused, problems = ec.pause_state()
        if problems:
            out["blocked"] = f"{problems[0]}. Correct that file by hand, or move it away, then run resume again"
        elif paused:
            out["blocked"] = f"{config} still says `ea_enabled: false`. Set it to true there"
    return out


def record_setup(values: dict[str, bool]) -> bool:
    """Setup's answers for the owner's copy: a switch setup turns on is
    allowed there too, so the answer holds once the owner's copy exists.
    Only in the install's owner process (on a scratch tree, in a test or as
    the resident it does nothing: adopt copies the answer).
    True when the owner's copy was written."""
    on = {s: True for s, v in values.items() if s in SWITCHES and v is True}
    if not on or not _owner():
        return False
    try:
        return _owner_trust.update_owner_file(path(), lambda old: _filled(old, on))
    except (Refused, _owner_trust.OwnerTrustError, OSError) as e:
        _warn(f"setup's answer was not recorded in {path()}: {e}")
        return False


# ── the CLI ───────────────────────────────────────────────────────────

def report() -> dict:
    """Each switch: the owner's copy (None when this is not an owner
    process or the copy cannot be used), the resident's copy (the defaults,
    with "resident_refused" saying why, while ea-config.json cannot be used)
    and what an owner process applies."""
    res, unusable = _resident_read()
    owner, why, waiting, held = None, "", [], False
    if _owner():
        try:
            held = bool(_read())
            owner = owner_copy()
            waiting = unadopted()
        except Refused as e:
            why = str(e)
    rows = {}
    for s in SWITCHES:
        mine = owner.get(s) if owner is not None else None
        rows[s] = {"owner": mine, "resident": res[s],
                   "applied": bool(res[s] and (mine if owner is not None else not why))}
    try:
        resident_on = bool(_ea_config().is_ea_enabled(_ea_config().CONFIG_FILE))
    except Exception:
        resident_on = True
    return {"owner_process": _owner(), "refused": why, "switches": rows, "unadopted": waiting,
            "has_copy": held,
            "file": str(path()) if _owner() else "",
            "resident_refused": str(unusable) if unusable else "",
            "resident_fix": getattr(unusable, "fix", ""),
            "paused": {"owner": owner_paused() if _owner() else None,
                       "resident": not resident_on}}


def render(rep: dict) -> str:
    on = lambda v: "on" if v else "off"  # noqa: E731
    lines = []
    if not rep["owner_process"]:
        lines.append("This is not your own part of Tacitus: it shows the assistant's copy only. "
                     "Run it as yourself to see your copy.")
    elif rep["refused"]:
        lines.append(f"Your copy cannot be read, so every switch is off: {rep['refused']}")
    broken = rep["resident_refused"]
    if broken:
        lines.append(f"The assistant's copy cannot be used, so its switches read as the defaults: {broken}. "
                     f"To repair it: {rep['resident_fix']}.")
    for s, r in rep["switches"].items():
        mine = "" if r["owner"] is None else f"yours {on(r['owner'])}, "
        theirs = (f"the default is {on(r['resident'])}" if broken else
                  f"assistant's {on(r['resident'])} in {WHERE[s]}")
        lines.append(f"{s}: {on(r['applied']) if rep['owner_process'] else on(r['resident'])} "
                     f"({mine}{theirs}). "
                     f"On means {SAYS[s]}.")
    if rep.get("unadopted"):
        if not rep["has_copy"] and broken:
            lines.append("You have no copy yet, and no switch is copied while the assistant's copy cannot be "
                         "used. Until it is repaired, the defaults decide.")
        elif not rep["has_copy"]:
            lines.append("You have no copy yet. Until the next scheduled run makes it (or "
                         "`policy_switches.py adopt`, run as yourself), the assistant's copy decides.")
        else:
            lines.append(f"Not in your copy yet: {', '.join(rep['unadopted'])}. They count as off until "
                         + ("the assistant's copy is repaired and " if broken else "")
                         + "the next scheduled run copies them from the assistant's copy (or "
                         "`policy_switches.py adopt`, run as yourself).")
    p = rep.get("paused") or {}
    if p.get("owner"):
        lines.append("Paused by you (policy_switches.py pause). Only `policy_switches.py resume`, "
                     "run as yourself, lifts it.")
    elif p.get("resident"):
        lines.append("Paused in the assistant's copy (`ea_enabled: false` in ea-config.json), "
                     "which the assistant's own account can also lift. `policy_switches.py pause` "
                     "sets a pause only you can lift; `policy_switches.py resume` lifts both.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show", help="each switch: yours, the assistant's, and what applies",
                       allow_abbrev=False)
    s.add_argument("--json", action="store_true")
    d = sub.add_parser("adopt", allow_abbrev=False,
                       help="copy the switches your copy does not name yet from the assistant's (as yourself)")
    d.add_argument("--quiet", action="store_true", help="print only when the copy was written")
    t = sub.add_parser("set", help="turn a switch on or off (as yourself)", allow_abbrev=False)
    t.add_argument("switch", choices=SWITCHES)
    t.add_argument("value", choices=("on", "off"))
    sub.add_parser("pause", allow_abbrev=False,
                   help="pause every model run until you resume (as yourself)")
    sub.add_parser("resume", allow_abbrev=False,
                   help="lift the pause, yours and the one in ea-config.json (as yourself)")
    a = ap.parse_args(argv)
    if a.cmd == "show":
        rep = report()
        print(json.dumps(rep, indent=1, sort_keys=True) if a.json else render(rep))
        return 0
    if a.cmd == "adopt":
        out = adopt()
        if out["written"] or not a.quiet:
            print(f"policy switches: {'your copy was written' if out['written'] else 'nothing written'} "
                  f"({out['why']})")
        return 0
    if a.cmd in ("pause", "resume"):
        try:
            out = set_paused(a.cmd == "pause")
        except Refused as e:
            print(f"Nothing changed: {e}.")
            if _owner():
                print(f"To repair it: {pause_fix(write_failed=True)}")
            return 1
        print(json.dumps(out, sort_keys=True))
        if out.get("set_aside"):
            off = out.get("off_until_copied")
            print(f"ea-config.json could not be used. It is kept as {out['set_aside']}. The settings in it "
                  f"read as the defaults until you copy them into the new ea-config.json."
                  + (f" These switches count as off until the next scheduled run copies them from the new "
                     f"file: {', '.join(off)}." if off else "")
                  + f" A switch that is off in your own copy stays off whatever the file says: "
                  f"`policy_switches.py show` lists what applies, and `set <switch> on` turns one on.",
                  file=sys.stderr)
        if out.get("blocked"):
            print(f"Your pause is lifted, but the chat still answers nothing and no scheduled run "
                  f"starts: {out['blocked']}.",
                  file=sys.stderr)
            return 1
        return 0
    try:
        out = set_switch(a.switch, a.value == "on")
    except Refused as e:
        print(f"Nothing changed: {e}.")
        return 1
    print(json.dumps(out, sort_keys=True))
    if out.get("resident_opened") is False:
        print(f"Your copy is on, but the assistant's copy in {WHERE[a.switch]} could not be "
              f"changed; turn it on there too.", file=sys.stderr)
    if out.get("resident_closed") is False:
        print(f"Your copy is off, which is what applies. The assistant's copy in "
              f"{WHERE[a.switch]} could not be changed, so its own notes may still say on.",
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
