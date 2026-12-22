"""The chat frontend layer: one interface in front of Slack, the bot's
own web chat or an in-memory fake. The platform code lives in the shared
botcore package (botcore/botcore/chat); this package is the EA's side of
it: config loading, secrets, and the writer for downloaded files. Its
submodules (chat.base, chat.slack_frontend, ...) are the botcore modules
themselves.

`load_frontend()` builds the frontend named by `chat.frontend` in
ea-config.json ("slack" by default; "web" is the bot's own web chat,
docs/webchat.md). The platform modules are imported only when chosen, so
a web chat deployment never imports the Slack client and the reverse.
`prompt_strings_for_config()` gives the platform's prompt wording without
constructing a client, for code that assembles prompts outside the bot.
"""
from __future__ import annotations

import importlib
import logging
import os
from collections.abc import Mapping
from pathlib import Path

try:
    # This release's pinned packages first (docs/updates.md): the platform
    # modules below and botcore's import the Slack client, requests and
    # cryptography.
    from .. import release_packages  # noqa: F401
    from .. import brand as _brand
    from .. import card_text  # noqa: F401  (chat.card_text: the card builders' inert())
    from .. import ea_config
    from .. import owner_trust
    from .. import resident_io as _rio
    from .. import signin_addresses as _signin_addresses
except ImportError:
    import release_packages  # noqa: F401
    import brand as _brand
    import card_text  # noqa: F401
    import ea_config
    import owner_trust
    import resident_io as _rio
    import signin_addresses as _signin_addresses

from . import _botcore_path  # noqa: F401
from botcore.chat import names as _names

# The names the chat shows (the app, a push title, a thread's state) are
# the install's brand (brand.py, docs/brand.md), set before any platform
# module loads: a module that builds its text at import reads them then.
_names.use(lambda: _brand.load().as_dict())

from botcore.chat import owner_text as _owner_text

# The web chat's store keeps the owner's words with each sign-in address's
# code left out, from its first write on (signin_addresses.py): the bot is
# handed the message as typed and finishes the sign-in with it, and no
# reader of the store sees the code, even before the bot answers.
_owner_text.use(_signin_addresses.redact)

from . import files as _files

# Downloads land in the resident's uploads dir: write them with the
# resident's access, as the frontends did before they moved to botcore.
# This package loads as `chat` and as `preprocessor.chat`, each with its own
# resident_io module object, and botcore keeps one hook: look the writer up
# at call time so every caller gets the same, patchable resident_io.
import sys as _sys


def _rio_now():
    return (_sys.modules.get("resident_io")
            or _sys.modules.get("preprocessor.resident_io") or _rio)


_files.use(lambda *a, **k: _rio_now().make_dir(*a, **k),
           lambda *a, **k: _rio_now().replace_bytes(*a, **k))

from .base import (
    AlreadyArchived,
    ChatError,
    ChannelNotPrivate,
    ChatFrontend,
    HandlerRegistry,
    Limits,
    NotArchived,
    NotPermitted,
    NotSupported,
    RoomNameTaken,
)
from .cards import (
    ACTION_TEXT_CHARS,
    CODE_RE,
    REACTION_ROLES,
    CardAction,
    CardField,
    CardRegistry,
    CardSelect,
    ConfirmationCard,
    action_text,
    cancel_action,
    parse_code,
    parse_code_text,
    primary_action,
    resolve_code,
    resolve_reaction,
)
# chat.text is reached as an attribute of the package (chat_notify,
# chat_read), so the package loads it.
from . import text  # noqa: F401
from .types import (
    CODE_ALPHABET,
    THREAD_KEY_RE,
    ActionEvent,
    ChannelInfo,
    FileRef,
    InboundMessage,
    MessageRef,
    RoomRef,
    Status,
    ViewEvent,
)

__all__ = [
    "AlreadyArchived", "ChannelNotPrivate", "ChatError", "ChatFrontend", "HandlerRegistry", "Limits",
    "NotArchived", "NotPermitted", "NotSupported", "RoomNameTaken",
    "ACTION_TEXT_CHARS", "CODE_RE", "REACTION_ROLES", "CardAction", "CardField", "CardRegistry",
    "CardSelect", "ConfirmationCard", "action_text", "cancel_action", "parse_code",
    "parse_code_text", "primary_action", "resolve_code", "resolve_reaction",
    "CODE_ALPHABET", "THREAD_KEY_RE", "ActionEvent", "ChannelInfo", "FileRef",
    "InboundMessage", "MessageRef", "RoomRef", "Status", "ViewEvent",
    "load_frontend", "load_web_frontend", "prompt_strings_for_config", "private_dir",
]

FRONTENDS = ("slack", "memory", "web")


def private_dir() -> Path:
    """The owner-only directory for state the LLM user must not reach
    (EA_PRIVATE_DIR, default `.ea-private` in the owner's home). Not created here."""
    return owner_trust.private_dir()


def _config_path(ea_dir: str | Path | None) -> Path | None:
    return Path(ea_dir) / "config" / "ea-config.json" if ea_dir else None


def _platform_module(name: str):
    """Import chat.<name>_frontend, or raise ChatError when it is absent."""
    modname = f"{__name__}.{name}_frontend"
    try:
        return importlib.import_module(modname)
    except ModuleNotFoundError as e:
        if e.name == modname:
            raise ChatError(f"frontend '{name}' is not installed yet") from e
        raise


# Front ends that can shadow the configured one (chat.shadow): the bot
# runs the configured one wrapped in a ShadowFrontend that mirrors it.
SHADOWS = ("web",)


def load_frontend(*, for_cli: bool = False, ea_dir: str | Path | None = None,
                  env: Mapping[str, str] | None = None) -> ChatFrontend:
    """Build the configured frontend. for_cli builds a sender-only client
    for command-line tools (no event loop). Raises ChatError for an
    unknown or uninstalled frontend.

    Secrets come by the owner_trust rule: `env` (default os.environ), then
    the owner-private secrets.env, then the checked legacy .env.secrets of
    `ea_dir` (default ~/.ea). A missing one raises KeyError, as a hard
    lookup in `env` did.

    A `shadow` in the chat block wraps the frontend in a ShadowFrontend
    that mirrors it into that one. A command-line sender in an owner
    process gets the composite too, its web side writer-only and its store
    open: a post mirrors its row and event into the store the bot serves,
    and the bot's tail thread pushes them to the open streams
    (docs/webchat.md, CLI senders). A sender that is not an owner process
    gets the frontend alone, logged once: the store is the owner's. A
    shadow that fails to build or open is logged and the frontend runs
    alone.

    The web front end serves only a chat block from the owner-private
    chat.json (`trusted`), from a store and pairing token outside the
    resident's tree; its start() refuses otherwise (docs/webchat.md,
    Identity and auth)."""
    cfg, trusted = ea_config.get_chat_source(_config_path(ea_dir))
    shadow = str(cfg.get("shadow") or "")
    if shadow and shadow not in SHADOWS:
        raise ChatError(f"unknown chat shadow {shadow!r}; expected one of {', '.join(SHADOWS)}")
    primary = _load_primary(cfg, for_cli=for_cli, ea_dir=ea_dir, env=env, trusted=trusted)
    if not shadow or shadow == cfg.get("frontend"):
        return primary
    if for_cli and not _cli_may_write_web(cfg):
        return primary
    from .shadow_frontend import ShadowFrontend
    try:
        web = _build_web(_with_web_store(cfg, ea_dir), writer_only=for_cli, trusted=trusted)
        if for_cli:
            web.start()
    except Exception:
        logging.getLogger("chat").exception(
            "the %s shadow did not build; %s runs alone", shadow, cfg.get("frontend"))
        return primary
    return ShadowFrontend(primary, web, backfill_days=_backfill_days(cfg))


def _backfill_days(cfg: dict) -> float:
    """`web.backfill_days` of the chat block: the days of history the
    shadow copies in when the bot starts (0 copies none). A value that is
    not a number takes the default."""
    web = cfg.get("web") if isinstance(cfg.get("web"), dict) else {}
    default = ea_config.DEFAULTS["chat"]["web"]["backfill_days"]
    try:
        return max(0.0, float(web.get("backfill_days", default)))
    except (TypeError, ValueError):
        return float(default)


# Set once this process has said that its posts skip the web chat.
_CLI_ALONE_LOGGED: list[bool] = []


def _cli_may_write_web(cfg: Mapping) -> bool:
    """True when this command-line process may write the web chat's store:
    an owner process, as the bot is. Any other process would open a store
    the bot never reads, or one it may not open; it says so once."""
    if owner_trust.is_owner_process():
        return True
    if not _CLI_ALONE_LOGGED:
        _CLI_ALONE_LOGGED.append(True)
        logging.getLogger("chat").warning(
            "this process is not the owner's, so its posts reach %s only: the web chat's "
            "store is the owner's (docs/webchat.md, CLI senders)", cfg.get("frontend"))
    return False


def load_web_frontend(*, ea_dir: str | Path | None = None) -> ChatFrontend | None:
    """The web chat front end the chat block runs (as `frontend` or as
    `shadow`), built and not started, for a process outside the bot that
    only notifies through it (alert.py); None when the block runs no web
    front end."""
    cfg, trusted = ea_config.get_chat_source(_config_path(ea_dir))
    if "web" not in (cfg.get("frontend"), cfg.get("shadow")):
        return None
    return _build_web(_with_web_store(cfg, ea_dir), trusted=trusted)


def _web_class():
    """botcore's WebFrontend, imported on first use, so an install that
    runs without the web chat never loads it."""
    from . import _botcore_path  # noqa: F401
    try:
        from botcore.chat import web_frontend
    except ModuleNotFoundError as e:
        if e.name == "botcore.chat.web_frontend":
            raise ChatError("frontend 'web' is not installed yet") from e
        raise
    try:
        from preprocessor import brand
        web_frontend.set_footer_names(brand.assistant())
    except Exception:  # noqa: BLE001  # the old "EA" footers still fold
        pass
    return web_frontend.WebFrontend


def owner_web(ea_dir: str | Path | None = None) -> ChatFrontend:
    """The web chat's writer-only side for one of the owner's own commands
    (scripts/webchat-pair.py): the web section of the owner-private chat
    block, its store open, nothing served. ChatError when this process is
    not the owner's (the assistant's account included), when the block is
    not the owner-private one, or when it runs no web chat."""
    if not owner_trust.is_owner_process():
        raise ChatError("run this as the owner of the install, on the bot's computer")
    cfg, trusted = ea_config.get_chat_source(_config_path(ea_dir))
    if not trusted:
        raise ChatError("the chat settings are not the owner-private chat.json")
    if "web" not in (cfg.get("frontend"), cfg.get("shadow")):
        raise ChatError("this install runs no web chat")
    web = _build_web(_with_web_store(cfg, ea_dir), writer_only=True, trusted=True)
    web.start()
    if getattr(web, "refused", None):
        raise ChatError(f"the web chat's store did not open: {web.refused}")
    return web


def _with_web_store(cfg: dict, ea_dir: str | Path | None) -> dict:
    """The chat block with `web.store_path` filled by `_web_store_path`."""
    web = dict(cfg["web"]) if isinstance(cfg.get("web"), dict) else {}
    web["store_path"] = str(_web_store_path(web, ea_dir))
    return {**cfg, "web": web}


def _build_web(cfg: dict, *, writer_only: bool = False, trusted: bool = False) -> ChatFrontend:
    """The web chat front end for the chat block `cfg`, built from its
    `web` section; `writer_only` for a command-line sender, `trusted` when
    the block came from the owner-private chat.json."""
    return _with_quiet(_web_class().from_config(
        cfg.get("web") or {}, writer_only=writer_only, trusted_config=trusted,
        untrusted_roots=untrusted_roots(), resident_user=owner_trust.resident_user()))


def quiet_until() -> float | None:
    """When the owner's quiet hours end (a Unix time), None outside them
    (quiet_hours.quiet_end). The web chat queues a briefing's or a reply's
    push until then (docs/webchat.md, Notifications). None when the hours
    cannot be read: the push then goes at once, as a chat post does when
    the quiet-hours gate fails."""
    try:
        try:
            import quiet_hours
        except ImportError:
            from preprocessor import quiet_hours
        end = quiet_hours.quiet_end()
    except Exception as e:
        logging.getLogger("chat").warning("web chat: quiet hours unread (%s); a push goes now", e)
        return None
    return end.timestamp() if end is not None else None


def _with_quiet(fe: ChatFrontend) -> ChatFrontend:
    """The web front end with the owner's quiet hours as its `quiet_until`."""
    fe.quiet_until = quiet_until
    return fe


def untrusted_roots() -> tuple[Path, ...]:
    """The trees the web chat's store and pairing token must lie outside:
    the EA tree in use, the one the install names, and the home of the
    tree's owner (the resident) when that is another user
    (owner_trust.resident_roots, which the chat seed checks too)."""
    return owner_trust.resident_roots()


# Slack's two packages are not in requirements.txt: an install whose chat
# runs on Slack installs this file too (scripts/install/install_plan.py).
SLACK_REQUIREMENTS = Path(__file__).resolve().parents[2] / "requirements-slack.txt"


def slack_packages_line(module: str) -> str:
    """The one line a process prints when the chat runs on Slack and
    Slack's packages are not installed: what is missing and the command
    that installs them into this interpreter."""
    return (f"the chat runs on Slack, and Slack's Python packages are not installed "
            f"({module} is missing). Install them: {_sys.executable} -m pip install -r "
            f"{SLACK_REQUIREMENTS} (scripts/install/setup.sh does it on its next run; "
            f"docs/SETUP.md, Slack), then start the bot again")


def _load_primary(cfg: dict, *, for_cli: bool, ea_dir: str | Path | None,
                  env: Mapping[str, str] | None, trusted: bool = False) -> ChatFrontend:
    """The frontend `cfg["frontend"]` names (see load_frontend)."""
    env = os.environ if env is None else env
    legacy = Path(ea_dir) / owner_trust.LEGACY_SECRETS_FILE if ea_dir else None
    name = cfg.get("frontend")
    if name == "slack":
        mod = _platform_module("slack")
        env = _with_secrets(env, ("SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"), legacy)
        if ea_dir is None and owner_trust.is_owner_process():
            env = _trusted_slack_owner(env, cfg, for_cli)
        not_installed = getattr(mod, "SlackNotInstalled", ())
        try:
            return mod.SlackFrontend.from_env(env, for_cli=for_cli)
        except not_installed as e:
            raise ChatError(slack_packages_line(e.module)) from None
    if name == "memory":
        from .memory_frontend import MemoryFrontend
        return MemoryFrontend.from_config(cfg.get("memory", {}))
    if name == "web":
        mod = _platform_module("web")
        web = cfg.get("web") or {}
        return _with_quiet(mod.WebFrontend.from_config(
            web, store_path=_web_store_path(web, ea_dir), writer_only=for_cli,
            trusted_config=trusted, untrusted_roots=untrusted_roots(),
            resident_user=owner_trust.resident_user()))
    raise ChatError(f"unknown chat frontend {name!r}; expected one of {', '.join(FRONTENDS)}")


WEB_STORE_FILE = "webchat.sqlite"


def _web_store_path(web: Mapping, ea_dir: str | Path | None) -> Path:
    """The web chat's store: the block's `store_path`, else
    `<private_dir>/webchat.sqlite` for an owner process, else
    `<ea_dir>/state/webchat.sqlite`."""
    if web.get("store_path"):
        return Path(str(web["store_path"]))
    if ea_dir is None and owner_trust.is_owner_process():
        return private_dir() / WEB_STORE_FILE
    return Path(ea_dir or owner_trust.ea_dir()) / "state" / WEB_STORE_FILE


def _trusted_slack_owner(env: Mapping[str, str], cfg: dict, for_cli: bool) -> Mapping[str, str]:
    """`env` with EA_SLACK_OWNER_ID taken from the owner's chat.json
    (`slack.owner_user_id`), never from ~/.ea/.env, which ea-bot can
    rewrite: the owner id decides whose click approves a card. The bot
    refuses to start without it; a CLI sender, which approves nothing, only
    drops the untrusted copy."""
    slack = cfg.get("slack") if isinstance(cfg.get("slack"), dict) else {}
    owner = str(slack.get("owner_user_id") or "").strip()
    if not owner and not for_cli:
        raise owner_trust.OwnerTrustError(
            f"{private_dir() / owner_trust.CHAT_FILE} has no slack.owner_user_id. The bot "
            f"takes the Slack owner id only from it, never from ~/.ea/.env in ea-bot "
            f"space. Add it as the owner: python3 preprocessor/owner_trust.py seed --chat "
            f"--chat-owner-id <your Slack member id>")
    return {**env, "EA_SLACK_OWNER_ID": owner}


def _with_secrets(env: Mapping[str, str], names, legacy) -> Mapping[str, str]:
    """`env` with each secret in `names` it lacks filled in by the
    owner_trust rule; `env` itself when it has them all."""
    missing = [n for n in names if not env.get(n)]
    if not missing:
        return env
    out = dict(env)
    for n in missing:
        val = owner_trust.owner_secret(n, env=env, legacy=legacy)
        if val:
            out[n] = val
    return out


def prompt_strings_for_config(ea_dir: str | Path | None = None) -> dict[str, str]:
    """The configured platform's prompt wording, with no client built.
    The memory frontend uses the Slack wording."""
    cfg = ea_config.get_chat(_config_path(ea_dir))
    name = cfg.get("frontend")
    if name == "slack":
        return dict(_platform_module("slack").SlackFrontend.PROMPT_STRINGS)
    if name == "memory":
        try:
            return dict(_platform_module("slack").SlackFrontend.PROMPT_STRINGS)
        except ChatError:
            from .memory_frontend import SLACK_LIKE_PROMPT_STRINGS
            return dict(SLACK_LIKE_PROMPT_STRINGS)
    if name == "web":
        return dict(_platform_module("web").WebFrontend.PROMPT_STRINGS)
    raise ChatError(f"unknown chat frontend {name!r}; expected one of {', '.join(FRONTENDS)}")
