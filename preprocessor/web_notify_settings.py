"""The web chat's Notifications settings: which of the bot's posts notify
the owner's devices (docs/webchat.md, Notifications (Web Push)), and the
debug-mode switch (docs/webchat.md, Debug mode).

The switches are the web block's `notify_push` in the owner-private
chat.json (botcore's web_push_policy.Settings reads it):

  briefings  the morning briefing and the afternoon update
  replies    the bot's answer in a conversation the owner wrote in, in
             the EA and scheduling channels
  rooms      the same in the project rooms
  quiet      "queue" (those three wait for the end of the owner's quiet
             hours) or "send" (they go at once)

Cards, the DM and alerts push whatever the block says.

`NotifySettings` is the page botcore's WebFrontend serves at
/api/settings/notify (ea-chat-bot.py registers it beside the routing
table): GET is the settings in force, POST takes the keys to change. A
save merges them over the block in chat.json, writes the file through
owner_trust.write_owner_file (owner processes only, mode 0600, every
other key kept) and puts the new settings in force in the running front
end at once; a command-line sender reads the file on its next run. The
front end refuses a relayed save: settings change only in the owner's
own web chat. What the page says is in plain words (tests/plain_words.py).

`DebugSettings` is the page at /api/settings/debug, one switch in the
Settings menu: the chat block's `diagnostics` in the same file
(ea_config.diagnostics_on). GET is {"on": bool}; POST {"on": bool} saves
it the same way and has the front end show or hide the health channel
on every open app (WebFrontend.debug_changed). Every notifier reads the
file on each post (chat_notify.diagnostics_on), so a change counts from
the next one. `chat_notify.py debug on|off` saves it from a shell.

`DetailsSettings` is the page at /api/settings/details, the "Show agent
and model details" switch in the Settings menu: the web block's `show_details` in
the same file, off unless it is a literal true. GET is {"on": bool}; POST
{"on": bool} saves it the same way. While it is off the app leaves out
the end of a bot reply that names the model, the time and the plan's use
("EA · opus: 11s"), and the scheduler's tool trace (botcore's
web_frontend.details_at marks where they begin).

`QuickSettings` is the page at /api/settings/quick, the "Answer done,
cancel and try again at once" switch in the Settings menu: the web block's
`quick_answers` in the same file (quick_answers.py, on unless turned off).
GET is {"on": bool}; POST {"on": bool} saves it the same way, and the bot
reads it on each message (ea_config.quick_answers_on).
"""
from __future__ import annotations

import json
import logging
from typing import Any, Callable

try:
    import ea_config as _ea_config
    import owner_trust as _ot
    from chat import web_frontend as _wf
except ImportError:  # imported as preprocessor.web_notify_settings
    from preprocessor import ea_config as _ea_config
    from preprocessor import owner_trust as _ot
    from preprocessor.chat import web_frontend as _wf

log = logging.getLogger("chat.web")

_policy = _wf.web_push_policy
# The switches, by the name the app shows for each.
SWITCHES = {"briefings": "Briefings", "replies": "Replies", "rooms": "Rooms"}
QUIET = _policy.QUIET_MODES


class NotifyRefused(ValueError):
    """A change the page refuses; the message says why in plain words."""


def payload(settings: Any) -> dict:
    """The page's data: each switch and the quiet-hours choice."""
    return {"briefings": bool(settings.briefings), "replies": bool(settings.replies),
            "rooms": bool(settings.rooms), "quiet": str(settings.quiet)}


def checked(body: Any) -> dict:
    """The changes a POST body names, each checked: a switch takes true or
    false, `quiet` takes "queue" or "send". Raises NotifyRefused."""
    if not isinstance(body, dict) or not body:
        raise NotifyRefused("Choose at least one notification setting to change.")
    out: dict = {}
    for key, value in body.items():
        if key in SWITCHES:
            if not isinstance(value, bool):
                raise NotifyRefused(f'"{SWITCHES[key]}" takes on or off.')
            out[key] = value
        elif key == "quiet":
            if value not in QUIET:
                raise NotifyRefused('Quiet hours take "Hold until morning" or "Send anyway".')
            out[key] = value
        else:
            raise NotifyRefused(f"Tacitus has no notification setting named {str(key)[:40]!r}.")
    return out


def _rewrite(change: Callable[[dict], None], what: str) -> None:
    """Read the owner-private chat.json, let `change` edit the block in
    place, and write it back (owner processes only, mode 0600, every other
    key kept). `what` names the settings in the log. Raises NotifyRefused."""
    if not _ot.is_owner_process():
        raise NotifyRefused("Tacitus could not save: only the part of Tacitus that runs as you "
                            "may change these settings.")
    path = _ot.private_dir() / _ot.CHAT_FILE
    try:
        block = json.loads(_ot.read_owner_file(path))
    except (OSError, ValueError, _ot.OwnerTrustError) as e:
        log.warning("web chat: %s not saved: %s is unreadable: %s", what, path, e)
        raise NotifyRefused("Tacitus could not read its settings file.") from None
    if not isinstance(block, dict):
        raise NotifyRefused("Tacitus could not read its settings file.")
    change(block)
    try:
        _ot.write_owner_file(path, json.dumps(block, indent=2) + "\n", mode=0o600)
    except (OSError, _ot.OwnerTrustError) as e:
        log.warning("web chat: %s not saved: %s was not written: %s", what, path, e)
        raise NotifyRefused("Tacitus could not write the settings file.") from None


def save(body: Any, who: dict | None = None) -> Any:
    """Merge the changes in `body` over the web block's `notify_push` in the
    owner-private chat.json and write it; the settings now in force
    (web_push_policy.Settings). The log names the credential in `who` that
    signed the save in. Raises NotifyRefused."""
    changes = checked(body)
    merged: dict = {}

    def change(block: dict) -> None:
        web = block.get("web") if isinstance(block.get("web"), dict) else {}
        current = web.get("notify_push") if isinstance(web.get("notify_push"), dict) else {}
        merged.update({**current, **changes})
        block["web"] = {**web, "notify_push": dict(merged)}
    _rewrite(change, "notification settings")
    log.info("web chat: notification settings saved (%s): %s",
             str((who or {}).get("credential") or "unknown")[:20], json.dumps(changes, sort_keys=True))
    return _policy.Settings.from_config(merged)


class NotifySettings:
    """The Notifications section of the web chat's Settings screen: botcore's
    WebFrontend serves it at /api/settings/notify for the front end `fe`,
    whose push settings a save replaces."""

    def __init__(self, fe: Any) -> None:
        self.fe = fe

    def get(self) -> dict:
        return payload(self.fe.push_settings)

    def save(self, body: dict, who: dict | None = None) -> dict:
        settings = save(body, who)
        self.fe.push_settings = settings
        return {**payload(settings), "saved": True}


# ── debug mode ────────────────────────────────────────────────────────

def debug_on() -> bool:
    """Debug mode as this process reads the chat block now (the owner's
    chat.json in an owner process): the front end's `debug_on`."""
    return _ea_config.diagnostics_on(_ea_config.get_chat())


def save_debug(on: Any, who: dict | None = None) -> bool:
    """Write debug mode (the chat block's `diagnostics`) into the
    owner-private chat.json; the value saved. Raises NotifyRefused."""
    if not isinstance(on, bool):
        raise NotifyRefused("Debug mode takes on or off.")

    def change(block: dict) -> None:
        block["diagnostics"] = on
    _rewrite(change, "debug mode")
    log.info("web chat: debug mode saved (%s): %s",
             str((who or {}).get("credential") or "unknown")[:20], "on" if on else "off")
    return on


class DebugSettings:
    """Debug mode in the web chat's Settings menu: botcore's WebFrontend
    serves it at /api/settings/debug for the front end `fe`, which a save
    tells, so every open app shows or hides the health channel at once."""

    def __init__(self, fe: Any) -> None:
        self.fe = fe

    def get(self) -> dict:
        return {"on": debug_on()}

    def save(self, body: dict, who: dict | None = None) -> dict:
        if not isinstance(body, dict) or set(body) != {"on"}:
            raise NotifyRefused("Debug mode takes on or off.")
        on = save_debug(body["on"], who)
        changed = getattr(self.fe, "debug_changed", None)
        if callable(changed):
            changed()
        return {"on": on, "saved": True}


def details_on() -> bool:
    """Whether the web chat shows a reply's model details (the web block's
    `show_details`, off unless a literal true)."""
    web = (_ea_config.get_chat() or {}).get("web")
    return isinstance(web, dict) and web.get("show_details") is True


def save_details(on: Any, who: dict | None = None) -> bool:
    """Write the web block's `show_details` into the owner-private
    chat.json; the value saved. Raises NotifyRefused."""
    if not isinstance(on, bool):
        raise NotifyRefused("Show agent and model details takes on or off.")

    def change(block: dict) -> None:
        web = block.get("web")
        if not isinstance(web, dict):
            web = block["web"] = {}
        web["show_details"] = on
    _rewrite(change, "model details")
    log.info("web chat: model details saved (%s): %s",
             str((who or {}).get("credential") or "unknown")[:20], "on" if on else "off")
    return on


class DetailsSettings:
    """Show agent and model details in the web chat's Settings menu, served by
    botcore's WebFrontend at /api/settings/details."""

    def get(self) -> dict:
        return {"on": details_on()}

    def save(self, body: dict, who: dict | None = None) -> dict:
        if not isinstance(body, dict) or set(body) != {"on"}:
            raise NotifyRefused("Show agent and model details takes on or off.")
        return {"on": save_details(body["on"], who), "saved": True}


def quick_on() -> bool:
    """Whether the bot answers done, cancel, send it and try again in code
    (the web block's `quick_answers`, ea_config.quick_answers_switch)."""
    return _ea_config.quick_answers_switch(_ea_config.get_chat())


def save_quick(on: Any, who: dict | None = None) -> bool:
    """Write the web block's `quick_answers` into the owner-private
    chat.json; the value saved. Raises NotifyRefused."""
    if not isinstance(on, bool):
        raise NotifyRefused(f"{QUICK_NAME} takes on or off.")

    def change(block: dict) -> None:
        web = block.get("web")
        if not isinstance(web, dict):
            web = block["web"] = {}
        web["quick_answers"] = on
    _rewrite(change, "quick answers")
    log.info("web chat: quick answers saved (%s): %s",
             str((who or {}).get("credential") or "unknown")[:20], "on" if on else "off")
    return on


# The switch's name in the Settings menu.
QUICK_NAME = "Answer done, cancel and try again at once"


class QuickSettings:
    """The quick answers switch in the web chat's Settings menu, served by
    botcore's WebFrontend at /api/settings/quick."""

    def get(self) -> dict:
        return {"on": quick_on()}

    def save(self, body: dict, who: dict | None = None) -> dict:
        if not isinstance(body, dict) or set(body) != {"on"}:
            raise NotifyRefused(f"{QUICK_NAME} takes on or off.")
        return {"on": save_quick(body["on"], who), "saved": True}
