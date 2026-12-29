#!/usr/bin/env python3
"""Remote LLM: the owner-side client and switchboard for the lanes that run
work on an outside OpenAI-compatible endpoint instead of Claude
(docs/llm-lanes.md; design history in docs/remote-llm.md).

Six switches (SWITCHES), each in the private config:
  * `mail`        off | shadow | enforce | sealed. shadow: per-message
                  extraction beside the live lanes (mail_privacy.py).
                  enforce: the same extraction, and the mail gate
                  (mail_gate.py) hands the Claude lanes only what it lets
                  through; a room or thread still reads a thread's text on
                  request. ghost: enforce, and for a dated week every
                  lane's read is also sealed on the side and recorded,
                  so the loss can be graded before the cutover
                  (ghost_week.py); past its window it reads enforce.
                  sealed: enforce, and every mail read verb, in every
                  lane, returns the remote model's record of the message
                  in place of its text (mail_privacy.seal_output).
  * `scheduling`  off | shadow | enforce: the scheduling agent
                  (sched_agent.py). shadow records beside Claude; enforce
                  answers the scheduling channel and the proactive
                  scheduler itself, with Claude as the fallback
  * `drafting`    off | ab | remote: who writes email bodies (draft_ab.py,
                  email_writer.py)
  * `digests`     off | remote: the list-digest and admissions-digest
                  lanes on the remote model (remote_digests.py)
  * `briefings`   off | remote: the morning briefing and the afternoon
                  update on the remote model (remote_briefing.py)
  * `audits`      off | remote: the weekly audit on the remote model
                  (remote_audit.py), with flagged items handed to Claude
  * `reconcile`   off | nightly: every open ledger row judged against the
                  remote model's thread records, one Claude call per
                  project, proposals and notes only (ledger_reconcile.py)

`shadow` runs beside the live lanes and records what the remote model
would have done; it changes nothing the Claude lanes see or do. A shadow
switch reads `off` after `shadow_until`, and one with no end date reads
`off`, so a shadow run always stops by itself. `enforce`, `sealed`, `ab`,
`remote` take work from Claude and have no end date.

Only an owner process uses the endpoint. The key is an owner secret
(REMOTE_LLM_API_KEY in the private secrets.env) and the config sits in the private
dir, which ea-bot cannot write, so the resident can neither read the key
nor point the stream at another server. In any other process `config()`
returns every switch off.

Config, <private_dir>/remote-llm.json, written by `remote_llm.py init`:
    {"endpoint": "https://llm.example.edu/v1",
     "model": "your-model-name",
     "mail": "shadow", "scheduling": "shadow",
     "drafting": "remote", "digests": "remote",
     "shadow_until": "2026-10-26",
     "keep_from_frontier": {"domains": ["mil", "contractor.example.com"], "addresses": [],
                            "admissions": true}}

The endpoint is any OpenAI-compatible chat-completions server reachable
over https (vLLM, llama.cpp, Ollama behind TLS, a hosted provider). The
smallest useful setup is the writer alone: `init` with the endpoint and
model, the key in secrets.env, then `set drafting remote`.

Images in mail (`mail_actions.py describe-attachment`, mail_images.py) go
to `image_model` on the same endpoint: a model name, or false to send no
image. Without the key, the main model reads them when its name marks it
multimodal (`-mm`, `-vl`, `vision`, `omni`), and no model reads them
otherwise (image_model()).

The remote endpoint receives every message; nothing gates it.
`keep_from_frontier` (read under its old name `keep_from_anthropic` too)
names the mail that stays on the owner's machine, away from every hosted
model (Claude, Codex or any other): a participant whose address or domain
is listed (a domain also covers its subdomains, so "mil" covers army.mil)
and, with `admissions` on, mail the admissions filter scores as applicant
mail. How much of such mail a hosted model may see is its keep level
(privacy_rules.py: local, facts, summary or full), from rules the user
owns. In shadow mode the levels only label records, so the reduced
briefing and the reports can show what an enforce mode would keep.

Store: <private_dir>/remote-llm/ (0700), JSONL files (0600). calls.jsonl
holds one line per request with purpose, sizes, timings and errors; it
never holds prompt or completion text. With `"work_record": "on"` each
request, its prompt and its answer also go to the work record
(item_work.py), owner-private, kept for good.

CLI (as the owner):
    remote_llm.py init --endpoint <https URL> --model <name>
                                  write the endpoint and model. The first run, with no
                                  file yet, also sets `chat_reads` to full; a run over a
                                  file keeps every switch as the file has it
    remote_llm.py switches        each switch: the value set and the one in effect
    remote_llm.py set <switch> <value>
                                  write one switch (validated, 0600, other keys kept)
    remote_llm.py status          switches, model, store sizes, last calls
    remote_llm.py ping            one tiny request; prints latency and model
    remote_llm.py reloads [--days N]
                                  reloads of the model apart from failures, from
                                  the call log (counts), and the load in force

A reload (the section "A reload" in the code): the server keeps one model
loaded, and another user's request for a different one evicts ours. The
next call makes the server load it again, about 3.5 minutes. The answers
it gives meanwhile are classified `loading` and never count toward a
breaker; one background caller waits for the load while the others skip or
wait without asking, and an interactive caller gets ModelLoadingError at
once, so its fallback runs. calls.jsonl records each failure's `class`
(loading, down, error) and `form`, and the answer that ends a load its
`reload_s`.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import owner_trust as _owner_trust  # noqa: E402

CONFIG_FILE = "remote-llm.json"
# The keep list's key in CONFIG_FILE, and the name it had before: the mail
# it names stays away from every hosted model, Claude and Codex alike.
KEEP_KEY = "keep_from_frontier"
LEGACY_KEEP_KEY = "keep_from_anthropic"
STORE_DIRNAME = "remote-llm"
SECRET_NAME = "REMOTE_LLM_API_KEY"
PARTS = ("mail", "scheduling")


def api_key() -> str:
    """The endpoint key (SECRET_NAME); "" when it is not set. Owner
    secrets only, so "" in any non-owner process."""
    return _owner_trust.owner_secret(SECRET_NAME)
MODES = ("off", "shadow", "enforce", "ghost", "sealed")
GHOST_DAYS = 7

# A model the server has swapped out takes four to five minutes to answer
# its first request; a warm one answers in seconds. One limit covers both.
TIMEOUT_S = 330
# A reload (the section "A reload" below). A load takes about LOAD_S
# (218 s measured); the slowest first answer after a load took 287 s, so
# LOAD_MAX_S. Loading answers for longer than DOWN_AFTER_S, two slow loads
# back to back (a switch to another model in progress, then ours), mean
# the server is down. The loader asks with a read timeout of
# LOADER_TIMEOUT_S, so the first answer after a load is not cut off, and
# waits at most that long in all.
LOAD_S = 220
LOAD_MAX_S = 300
DOWN_AFTER_S = 2 * LOAD_MAX_S
LOADER_TIMEOUT_S = LOAD_MAX_S + 30
# How long the status light lets a load run before it says the model is
# not answering (load_grace_s): the GRACE_PCT percentile of the loads this
# install measured over the last GRACE_DAYS (each episode that ended in an
# answer, its length from its start), plus GRACE_PAD_S, never under
# DOWN_AFTER_S and never over GRACE_MAX_S. On a server that other users
# switch to other models, a load is often two or three in a row (another
# model's, then ours, sometimes again), so the loads measured here, not one
# load's length, say what is normal. With fewer than GRACE_MIN_N loads
# measured, DOWN_AFTER_S. The state keeps at most LOADS_KEPT of them.
GRACE_DAYS = 14
GRACE_PCT = 95
GRACE_PAD_S = 60
GRACE_MAX_S = 20 * 60
GRACE_MIN_N = 10
LOADS_KEPT = 500
# A timeout or an unreachable switcher reads as a load when the last call
# succeeded within this long (the model is evicted while the owner's lanes
# sleep, so a quiet night's first call finds it gone).
RECENT_OK_S = 24 * 3600
# The loader's next ask after a loading answer with no hint of its own:
# RETRY_FIRST_S, doubled on each answer of the same load, at most
# RETRY_MAX_S.
RETRY_FIRST_S = 20
RETRY_MAX_S = 120
# A job that finds another caller loading checks the state this often,
# without a request, until the load ends or its wait does.
POLL_S = 5.0
# An episode with no answer for this long is forgotten: the next loading
# answer starts a new one.
STALE_S = 3600
# A success writes the state only when the last one it wrote is older.
OK_WRITE_S = 60
MAX_LOAD_TRIES = 12
RELOAD_FILE = "reload-state.json"
RELOAD_LOCK = "reload-state.lock"
LOADER_LOCK = "loader.lock"
INTERACTIVE = "interactive"
BACKGROUND = "background"
# Purposes someone waits on whatever the process: the chat lane on the
# local tier (the tool gateway), the writer (its budget, 105 s, is shorter
# than a load, so a fallback at once beats a wait cut short), the spoken
# commute, a question or an image read inside a turn. The chat bot's small
# jobs (`chat-*`) are interactive in the bot's process and ticks in a cron
# lane's.
INTERACTIVE_PURPOSES = ("tool-gateway", "draft-writer", "draft-ab", "commute", "mail-ask", "mail-image")
# Frequent ticks: one that finds another caller loading skips; it runs
# again in minutes.
TICK_PURPOSES = ("mail-tag", "mail-extract", "mail-tune", "chat-")
# Requests in flight at once, across every process (the live tick, the
# scheduling agent, tuning runs). vLLM batches concurrent requests on the
# GPU, so a few at a time cost the server little; a caller beyond the
# limit waits for a slot.
MAX_PARALLEL = 4
SLOT_POLL_S = 0.15
# The chat bot's small jobs (`chat-*`) sit in front of a person: a thread
# title, a dash rewrite. Each has a fallback, so it waits this long for a
# slot and then gives up instead of queueing behind long mail calls.
CHAT_SLOT_WAIT_S = 2.0
BREAKER_THRESHOLD = 3
BREAKER_COOLDOWN_S = 900

_owner = _owner_trust.is_owner_process


class RemoteLLMError(RuntimeError):
    """The endpoint failed, refused, or answered with something unusable."""

    # False on the errors that say no request was sent.
    sent = True


class ModelOutputError(RemoteLLMError):
    """The server answered, but the model's output was empty or not the
    JSON the caller asked for. A fault of the prompt or the token budget,
    not of the server, so it never counts toward the circuit breaker."""


class NoSlotError(RemoteLLMError):
    """Every request slot stayed taken for the caller's whole wait. Says
    nothing about the server, so it never counts toward the breaker."""

    sent = False


class BreakerOpenError(RemoteLLMError):
    """The breaker is open after repeated failures: no request was sent."""

    sent = False


class ModelLoadingError(RemoteLLMError):
    """The server is loading the model (the section "A reload" below):
    the caller gets this at once, or after its share of the wait, and its
    own fallback runs. Never counts toward the breaker. `until` is about
    when the model answers again (epoch seconds), `sent` whether this call
    sent a request at all."""

    def __init__(self, until: float, *, now: float, form: str = "", sent: bool = False):
        self.until, self.form, self.sent = float(until or 0), form, sent
        self.minutes = loading_minutes(self.until, now)
        super().__init__(loading_line(self.minutes))


def loading_minutes(until: float, now: float) -> int:
    """Whole minutes until `until`, at least one."""
    return max(1, int(-(-max(0.0, float(until or 0) - now) // 60)))


def loading_line(minutes: int) -> str:
    """The plain words of a load: what an interactive caller passes on."""
    return f"your own model is loading, about {minutes} minute{'' if minutes == 1 else 's'}"


# ── config ────────────────────────────────────────────────────────────

def _off() -> dict:
    return {"endpoint": "", "model": "", "image_model": "", "shadow_until": "", "ghost": {},
            "mail": "off", "scheduling": "off", "drafting": "off", "digests": "off",
            "briefings": "off", "audits": "off", "reconcile": "off", "housekeeping": "off",
            "voice_examples": "off", "writer_sampling": "off", "work_record": "off",
            "item_context": "off", "chat_reads": "off", "handoff_reads": "off", "people": "off",
            "embed_endpoint": "", "embed_model": "",
            "ea_drafting_since": "",
            "qwen_share": 0.5,
            "ab": {"share": 0.0, "lanes": [], "from": "", "until": "", "arm": "remote"},
            "sched_backstop": True,
            KEEP_KEY: {"domains": [], "addresses": [], "admissions": True}}


def _clean_list(values) -> list[str]:
    out = []
    for v in values if isinstance(values, list) else []:
        if isinstance(v, str) and v.strip():
            out.append(v.strip().lower().lstrip("@.").rstrip("."))
    return out


# What one entry of the keep list must be to match any mail, as
# _clean_list leaves it: a domain (or its last label alone, such as mil),
# and an address.
_KEEP_ENTRY = {"domains": re.compile(r"[\w-]+(?:\.[\w-]+)*"),
               "addresses": re.compile(r"[^\s@,;:<>()\"]+@[\w-]+(?:\.[\w-]+)*")}


def _keep_entries(ks: dict, part: str) -> tuple[list[str], list[str]]:
    """(the entries of one part of the keep list, what of it cannot be
    read). One string that is one domain (or one address) reads as a list
    of one; a blank entry names nobody. An entry that is no text, or that
    can match no mail, is named by its number."""
    raw = ks.get(part, [])
    if isinstance(raw, str):
        only = _clean_list([raw])
        good = all(_KEEP_ENTRY[part].fullmatch(v) for v in only)
        return (only, []) if good else ([], [f"{part} is not a list"])
    if not isinstance(raw, list):
        return [], [f"{part} is not a list"]
    bad = [n for n, v in enumerate(raw, 1)
           if not isinstance(v, str) or not all(_KEEP_ENTRY[part].fullmatch(c) for c in _clean_list([v]))]
    return _clean_list(raw), [f"entry {n} of {part} cannot be read" for n in bad]


def _damaged(cfg: dict) -> dict:
    """The config of a file that is there and cannot be read: every switch
    off, and the mail gate on, as nothing says any more whose mail stays
    off the hosted models (privacy_rules.decide, `unread`)."""
    return {**cfg, "mail": "enforce", "keep_unread": ["the file cannot be read"]}


def _absent(path) -> bool:
    """No such file. A folder that fails the owner checks says nothing
    about a file in it, and one with no settings file is a new install."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        pass
    return False


# What cannot be read of an endpoint and a model (privacy_rules.repairs).
UNUSABLE = "the endpoint and the model cannot be used"


def _mail_switch(raw: dict):
    """The mail switch as the file has it: not written, or false, is off,
    and a word counts in any case and with spaces around it."""
    switch = raw.get("mail", "off")
    return "off" if switch is False else switch.strip().lower() if isinstance(switch, str) else switch


def _table_asks_local() -> bool:
    """The owner's routing table puts his mail on his own model."""
    try:
        import model_routing
    except ModuleNotFoundError:
        from preprocessor import model_routing
    return model_routing.value("mail") == "local"


KEEP_PARTS = ("domains", "addresses", "admissions")


def _gate_unread(raw: dict, endpoint: str, model: str) -> list[str]:
    """What of the mail gate's own settings cannot be read, in words that
    quote nothing. An endpoint and a model that cannot be used count when
    the gate is asked for: by the switch, by a switch that cannot be read,
    or by the owner's table once an endpoint is written. With the gate off
    they are a setting nothing uses (`endpoint_unused`), or the keep list's
    (`keep_held`, config)."""
    switch = _mail_switch(raw)
    out = [] if switch in MODES else ["the mail switch is not one of its values"]
    if not (endpoint.startswith("https://") and model) and \
            (switch not in ("off", "shadow") or endpoint and _table_asks_local()):
        out.append(UNUSABLE)
    return out


def _misspelt(ks) -> bool:
    """Whether a keep list holds something under a name it has no part for:
    it may name people."""
    return isinstance(ks, dict) and any(
        v for k, v in ks.items() if k not in KEEP_PARTS and not k.startswith("_"))


def _read_keep_list(cfg: dict, raw: dict) -> None:
    """The keep list of the file, into `cfg`, with what of it cannot be
    read (`keep_unread`)."""
    ns = raw.get(KEEP_KEY)
    named_as = next((k for k in (KEEP_KEY, LEGACY_KEEP_KEY) if k in raw), "")
    unread = [f"{named_as} is not an object"] if named_as and not isinstance(raw[named_as], dict) else []
    if not isinstance(ns, dict) and isinstance(raw.get(LEGACY_KEEP_KEY), dict):
        # The key's old name reads as the new one; the doctor asks the
        # owner to rename it.
        ns = raw[LEGACY_KEEP_KEY]
        cfg["keep_legacy_key"] = True
        _note_legacy_key()
    ns = ns if isinstance(ns, dict) else {}
    domains, bad_domains = _keep_entries(ns, "domains")
    addresses, bad_addresses = _keep_entries(ns, "addresses")
    unread += bad_domains + bad_addresses
    cfg[KEEP_KEY] = {"domains": domains, "addresses": addresses,
                     "admissions": ns.get("admissions") is not False}
    if any(k not in KEEP_PARTS and not k.startswith("_") for k in ns):
        unread.append("it has a part that is not domains, addresses or admissions")
    if unread:
        cfg["keep_unread"] = (cfg.get("keep_unread") or []) + unread
    if any(k.startswith("keep_") and k not in (KEEP_KEY, LEGACY_KEEP_KEY) for k in raw):
        cfg["keep_unknown_key"] = True
    # Enabled plugins add domains (docs/plugins.md, mail rules); they never
    # remove one the owner listed.
    try:
        try:
            import plugin_registry as _plugins
        except ModuleNotFoundError:
            from preprocessor import plugin_registry as _plugins
        extra = _plugins.mail_rules().get("keep_from_frontier_domains") or []
    except Exception:
        extra = []
    if extra:
        doms = cfg[KEEP_KEY]["domains"]
        cfg[KEEP_KEY]["domains"] = doms + [d for d in extra if d not in doms]


def config() -> dict:
    """The validated config. All switches off outside an owner process,
    when the file is absent, or when it names no https endpoint and model.
    `keep_unread` is there only when the keep list, the mail gate's own
    settings (`gate_unread` too), or the whole file (_damaged) cannot be
    read as it is written: what is wrong, in words that quote nothing of
    it. Mail is then kept (privacy_rules.decide). `keep_held` is there when
    an endpoint is written that cannot be used and the keep list names
    someone: the owner meant a model of his own, so the list holds as it
    does with one (model_routing.keeps_mail)."""
    cfg = _off()
    if not _owner():
        return cfg
    path = _owner_trust.private_dir() / CONFIG_FILE
    try:
        raw = json.loads(_owner_trust.read_owner_file(path))
    except FileNotFoundError:
        return cfg
    except Exception as e:
        if _absent(path):
            return cfg
        print(f"remote_llm: config unreadable, every switch off and mail kept: {e}", file=sys.stderr)
        return _damaged(cfg)
    if not isinstance(raw, dict):
        return _damaged(cfg)
    # Housekeeping (row_housekeeping.py): `nightly` reads a few old rows a
    # night and rewrites notes that went out of date. It runs on the
    # hosted model, so it needs no endpoint here.
    cfg["housekeeping"] = "nightly" if raw.get("housekeeping") == "nightly" else "off"
    # The project link at intake (project_intake.py): on unless the file
    # says "off" (an absent key, or no file, reads as on). It is code over
    # the tagger's calls and the store's words, so it needs no endpoint.
    cfg["project_link"] = "off" if raw.get("project_link") == "off" else "intake"
    # A new mail row that may belong with an open row is shown with it
    # (same_matter.py): on unless the file says "off"; code alone, no model.
    cfg["merge_offer"] = "off" if raw.get("merge_offer") == "off" else "on"
    endpoint = str(raw.get("endpoint") or "").strip().rstrip("/")
    model = str(raw.get("model") or "").strip()
    gate_unread = _gate_unread(raw, endpoint, model)
    if gate_unread:
        cfg["gate_unread"], cfg["keep_unread"] = gate_unread, list(gate_unread)
    if not endpoint.startswith("https://") or not model:
        if gate_unread:
            # The gate stays as the owner set it, and on when his word for
            # it cannot be read; the keep list still names its people.
            cfg["mail"] = "off" if _mail_switch(raw) in ("off", "shadow") else "enforce"
            _read_keep_list(cfg, raw)
        ks = raw.get(KEEP_KEY) or raw.get(LEGACY_KEEP_KEY)
        names = bool(ks) and (not isinstance(ks, dict) or bool(ks.get("domains") or ks.get("addresses")))
        if endpoint and (names or _misspelt(ks)):
            cfg["keep_held"] = True
            if not gate_unread:
                _read_keep_list(cfg, raw)
        elif names and not gate_unread:
            cfg["keep_unused"] = True
        elif endpoint and not gate_unread:
            cfg["endpoint_unused"] = True
        return cfg
    cfg["endpoint"], cfg["model"] = endpoint, model
    # The model that reads images: a name, "" when the file says false or
    # "off", None when it says nothing (image_model() then looks at the
    # main model's name).
    named = raw.get("image_model")
    if named is False or (isinstance(named, str) and named.strip().lower() in ("off", "false")):
        cfg["image_model"] = ""
    elif isinstance(named, str) and named.strip():
        cfg["image_model"] = named.strip()
    else:
        cfg["image_model"] = None
    cfg["shadow_until"] = str(raw.get("shadow_until") or "").strip()
    if raw.get("max_parallel") is not None:
        cfg["max_parallel"] = raw.get("max_parallel")
    # Drafting (draft_ab.py): the `ab` experiment and its remote share, or
    # `remote`, the remote model as the writer; else off.
    cfg["drafting"] = raw.get("drafting") if raw.get("drafting") in ("ab", "remote") else "off"
    # The digest lanes (remote_digests.py): `remote` runs them on the
    # remote model; anything else leaves them on Claude.
    cfg["digests"] = "remote" if raw.get("digests") == "remote" else "off"
    # The briefing lanes (remote_briefing.py): `remote` writes the morning
    # briefing and the afternoon update on the remote model.
    cfg["briefings"] = "remote" if raw.get("briefings") == "remote" else "off"
    # The weekly audit (remote_audit.py): `remote` writes it on the remote
    # model and hands the flagged items to Claude.
    cfg["audits"] = "remote" if raw.get("audits") == "remote" else "off"
    # The nightly reconcile (ledger_reconcile.py): `nightly` judges every
    # open row against the thread records, by project.
    cfg["reconcile"] = "nightly" if raw.get("reconcile") == "nightly" else "off"
    # The writer's examples of the user's own mail (sent_index.py): `on`
    # shows them; the embeddings come from an endpoint on the owner's
    # machine (sent_index.EMBED_ENDPOINT when the file names none).
    cfg["voice_examples"] = "on" if raw.get("voice_examples") == "on" else "off"
    ws = raw.get("writer_sampling")
    cfg["writer_sampling"] = ws if ws in ("warm", "hot") else "off"
    # The work record (item_work.py): `on` keeps every model call, code's
    # choices and the owner's outcomes in the owner-private store.
    cfg["work_record"] = "on" if raw.get("work_record") == "on" else "off"
    # The item context shadow (item_context.py): `shadow` compares, in the
    # local briefing run, the owner's word each item's pack carries with
    # the live read, and logs codes and hashed keys only.
    cfg["item_context"] = "shadow" if raw.get("item_context") == "shadow" else "off"
    # How much of kept mail a chat turn the owner started may read
    # (item_context.view): `full` any mail at full, the keep list's too
    # (this owner's choice); `off` each keep level as the mail gate gives a
    # chat read today.
    cfg["chat_reads"] = "full" if raw.get("chat_reads") == "full" else "off"
    # How much of kept mail a hand-off for the Claude app reads to build its
    # file (item_context.run_turn, handoff_file.py): `full` any mail at
    # full, whether the owner tapped the Claude button or typed the ask;
    # `off` each keep level as a lane on its own reads it, with what was
    # left out named in the file.
    cfg["handoff_reads"] = "full" if raw.get("handoff_reads") == "full" else "off"
    # The people shadow (people.py): `shadow` reads every place a person's
    # address lives, in the local briefing run once a day, and logs what the
    # people store would link and propose, salted hashes and counts only.
    cfg["people"] = "shadow" if raw.get("people") == "shadow" else "off"
    emb = str(raw.get("embed_endpoint") or "").strip().rstrip("/")
    cfg["embed_endpoint"] = emb if emb.startswith(("http://", "https://")) else ""
    cfg["embed_model"] = str(raw.get("embed_model") or "").strip()
    # When the EA began drafting (YYYY-MM-DD); sent_index reads the
    # ledger's first row when the file names none.
    since = str(raw.get("ea_drafting_since") or "").strip()
    cfg["ea_drafting_since"] = since if re.fullmatch(r"\d{4}-\d{2}-\d{2}", since) else ""
    # The Claude backstop on the scheduling agent's live writes
    # (sched_agent.backstop_review) is on unless the file says false.
    cfg["sched_backstop"] = raw.get("sched_backstop") is not False
    # The briefing lane's own switches (docs/llm-lanes.md, section 1): a
    # true or false, and the audit's judge as the file names it; each
    # reader keeps its default for a value it does not know.
    for key in ("briefing_rooms", "briefing_review"):
        if isinstance(raw.get(key), bool):
            cfg[key] = raw[key]
    if isinstance(raw.get("briefing_audit"), str) and raw["briefing_audit"].strip():
        cfg["briefing_audit"] = raw["briefing_audit"].strip()
    # The model A/B (model_arms.py): {"share", "lanes", "from", "until",
    # "arm"}. `arm` is which arm a drawn topic gets, `remote` (the on-prem
    # model in the Claude Code harness) or `pipeline` (sched_pipeline);
    # anything else reads as remote.
    ab = raw.get("ab") if isinstance(raw.get("ab"), dict) else {}
    try:
        share = min(1.0, max(0.0, float(ab.get("share") or 0.0)))
    except (TypeError, ValueError):
        share = 0.0
    cfg["ab"] = {"share": share, "lanes": _clean_list(ab.get("lanes")),
                 "from": str(ab.get("from") or "").strip(), "until": str(ab.get("until") or "").strip(),
                 "arm": "pipeline" if ab.get("arm") == "pipeline" else "remote"}
    try:
        cfg["qwen_share"] = min(1.0, max(0.0, float(raw.get("qwen_share", 0.5))))
    except (TypeError, ValueError):
        cfg["qwen_share"] = 0.5
    for part in PARTS:
        val = raw.get(part)
        cfg[part] = val if val in MODES else "off"
    cfg["mail"] = "enforce" if gate_unread else _mail_switch(raw)
    # The ghost windows (ghost_week.py): {"mail": {"from", "until"},
    # "scheduling": {"from", "until"}}, dates as YYYY-MM-DD.
    ghost = raw.get("ghost") if isinstance(raw.get("ghost"), dict) else {}
    cfg["ghost"] = {}
    for part in PARTS:
        w = ghost.get(part) if isinstance(ghost.get(part), dict) else {}
        cfg["ghost"][part] = {"from": str(w.get("from") or "").strip(),
                              "until": str(w.get("until") or "").strip()}
    _read_keep_list(cfg, raw)
    return cfg


_LEGACY_NOTED: list = []


def _note_legacy_key() -> None:
    """One stderr line per process for the key's old name."""
    if not _LEGACY_NOTED:
        _LEGACY_NOTED.append(True)
        print(f"remote_llm: {CONFIG_FILE} names the keep list {LEGACY_KEEP_KEY}; it is read as "
              f"{KEEP_KEY}. Rename the key in the file.", file=sys.stderr)


def keep_list(cfg: dict | None = None) -> dict:
    """The keep list of a config: {"domains", "addresses", "admissions"}.
    A config dict built under the old name (a caller's own dict) is read
    too."""
    cfg = cfg if cfg is not None else config()
    ks = cfg.get(KEEP_KEY)
    if not isinstance(ks, dict):
        ks = cfg.get(LEGACY_KEEP_KEY)
    return ks if isinstance(ks, dict) else {}


# A model name that marks a multimodal model: qwen3.8-mm, qwen2.5-vl-72b,
# llama-3.2-11b-vision.
_IMAGE_NAME = re.compile(r"(?:^|[-_.:/])(?:mm|vl|vision|omni)(?=$|[-_.:/0-9])", re.IGNORECASE)


def image_model(cfg: dict | None = None) -> str:
    """The model on the endpoint that reads images, '' when none does:
    `image_model` in the config when it names one ("" when it is false or
    "off"), else the main model when its name marks it multimodal. '' in
    any non-owner process, where config() is all off."""
    cfg = cfg if cfg is not None else config()
    if not (cfg.get("endpoint") and cfg.get("model")):
        return ""
    named = cfg.get("image_model")
    if isinstance(named, str):
        return named
    return cfg["model"] if _IMAGE_NAME.search(cfg["model"]) else ""


def max_parallel(cfg: dict | None = None) -> int:
    """Request slots: `max_parallel` in the config, 1 to 8, default 4."""
    cfg = cfg if cfg is not None else config()
    try:
        n = int(cfg.get("max_parallel") or MAX_PARALLEL)
    except (TypeError, ValueError):
        n = MAX_PARALLEL
    return min(8, max(1, n))


def _until(cfg: dict) -> date | None:
    try:
        return date.fromisoformat(cfg.get("shadow_until") or "")
    except ValueError:
        return None


def ghost_window(part: str, cfg: dict | None = None) -> tuple[date | None, date | None]:
    """(from, until) of the part's ghost week, or (None, None)."""
    cfg = cfg if cfg is not None else config()
    w = (cfg.get("ghost") or {}).get(part) or {}
    try:
        frm = date.fromisoformat(w.get("from") or "")
    except ValueError:
        frm = None
    try:
        until = date.fromisoformat(w.get("until") or "")
    except ValueError:
        until = None
    return frm, until


def mode(part: str, cfg: dict | None = None, today: date | None = None) -> str:
    """The part's mode in force: switch_mode() after the owner's routing
    table (model_routing.py), which can lift mail to `enforce` (`local`)
    or turn a part off (`hosted`). Every lane that reads a part reads it
    here."""
    cfg = cfg if cfg is not None else config()
    raw = switch_mode(part, cfg, today)
    if part not in PARTS:
        return raw
    try:
        try:
            import model_routing
        except ModuleNotFoundError:
            from preprocessor import model_routing
        if part == "mail":
            return model_routing.mail_mode(raw, cfg)
        return model_routing.scheduling_mode(raw, cfg)
    except Exception as e:
        # The switch alone is the behaviour from before the table.
        print(f"remote_llm: routing table unread, the {part} switch stands: {e}", file=sys.stderr)
        return raw


def switch_mode(part: str, cfg: dict | None = None, today: date | None = None) -> str:
    """`sealed`, `ghost`, `enforce`, `shadow` or `off` for one part, as its
    switch alone says. The end date applies to shadow only; `sealed` and
    `ghost` are mail only, `enforce` is mail or scheduling. `ghost` reads
    `enforce` once its window has passed (the lanes behave as under
    enforce either way); `sealed` and `enforce` have no end date."""
    cfg = cfg if cfg is not None else config()
    val = cfg.get(part, "off")
    if val == "sealed":
        return "sealed" if part == "mail" else "off"
    if val == "ghost":
        if part != "mail":
            return "off"
        _frm, until = ghost_window("mail", cfg)
        return "ghost" if until is None or (today or date.today()) <= until else "enforce"
    if val == "enforce":
        return "enforce" if part in ("mail", "scheduling") else "off"
    if val != "shadow":
        return "off"
    until = _until(cfg)
    if until is None or (today or date.today()) > until:
        return "off"
    return "shadow"


def enforcing(part: str = "mail", cfg: dict | None = None) -> bool:
    """True when the part takes work from Claude now: `enforce`, or
    `ghost` or `sealed` for mail. The one check a lane makes before it
    gates."""
    return mode(part, cfg) in ("enforce", "ghost", "sealed")


def reading(part: str = "mail", cfg: dict | None = None) -> bool:
    """True when the remote model reads for this part at all: shadow,
    enforce or sealed."""
    return mode(part, cfg) != "off"


def keep_reason(addr: str, cfg: dict | None = None) -> str:
    """Why mail with `addr` on it stays on the owner's machine (an enforce
    mode keeps it from every hosted model), or ''. Covers the address and
    domain lists; the admissions rule needs the text, see
    mail_privacy.keep_reason()."""
    cfg = cfg if cfg is not None else config()
    a = (addr or "").strip().lower()
    if not a:
        return ""
    ks = keep_list(cfg)
    if a in ks.get("addresses", []):
        return "listed address"
    domain = a.rsplit("@", 1)[-1]
    for d in ks.get("domains", []):
        if domain == d or domain.endswith("." + d):
            return f"listed domain {d}"
    return ""


# ── store ─────────────────────────────────────────────────────────────

def store_dir() -> Path:
    """<private_dir>/remote-llm, created 0700 on first use."""
    d = _owner_trust.private_dir() / STORE_DIRNAME
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    return d


def append(name: str, rec: dict) -> None:
    """One JSON line onto <store>/<name>, created 0600, never through a link."""
    path = store_dir() / name
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW
                 | getattr(os, "O_CLOEXEC", 0), 0o600)
    with os.fdopen(fd, "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")


def read(name: str) -> list[dict]:
    """Every parseable line of <store>/<name>; [] when absent."""
    path = store_dir() / name
    out = []
    try:
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except FileNotFoundError:
        pass
    return out


def purge(names: list[str] | None = None) -> list[str]:
    """Delete the named store files (default: all of them). Returns what
    was removed."""
    d = store_dir()
    removed = []
    for p in sorted(d.rglob("*"), reverse=True):
        rel = str(p.relative_to(d))
        if names is not None and rel not in names and p.name not in names:
            continue
        try:
            if p.is_dir() and not p.is_symlink():
                p.rmdir()
            else:
                p.unlink()
            removed.append(rel)
        except OSError:
            pass
    return removed


# ── a reload: the server loading the model ────────────────────────────
#
# The server keeps one model loaded. When another user asks it for a
# different one, ours is evicted, and our next call makes the server load
# it again (about LOAD_S). While it loads, the server answers in a few ways
# (classify): a 503 that the backend was reloaded N seconds ago and will
# not be reloaded again for M seconds, a 503 that a switch is already in
# progress, a 503 that the model switcher cannot be reached, a read
# timeout, now and then a 500. Those are `loading` and never count toward a
# breaker. The same answers for longer than DOWN_AFTER_S, a refused
# connection, an endpoint whose name does not resolve and a refused key
# are `down`; anything else is an ordinary `error`. Both count, as before.
#
# The episode lives in <store>/RELOAD_FILE: since when, until about when
# (the server's hint), the form of the last answer. A background caller
# (call_lane) lets one process do the waiting: the loader, who holds
# <store>/LOADER_LOCK, sleeps until the estimate and asks again with a read
# timeout long enough for the first answer after a load; a tick that finds
# a loader at work skips without a request, and a job waits for the
# loader's outcome without one. An interactive caller never waits: it gets
# ModelLoadingError at once, and its own fallback runs.

_clock = time.time
_sleep = time.sleep

_RELOADED_RE = re.compile(r"was reloaded (\d+)\s*s ago; not reloading again for (\d+)\s*s", re.I)
_SWITCHING_RE = re.compile(r"switch is already in progress|retry shortly", re.I)
_SWITCHER_RE = re.compile(r"model-switcher (?:unreachable|could not make)", re.I)
_TIMEOUT_RE = re.compile(r"timed out|timeout", re.I)
_REFUSED_RE = re.compile(r"connection refused|errno 111\b|errno 61\b", re.I)
_DNS_RE = re.compile(r"name or service not known|temporary failure in name resolution|"
                     r"nodename nor servname|errno -[235]\b|getaddrinfo failed", re.I)
# A 5xx from the gateway whose backend dropped the connection: the model
# behind it being swapped.
_CONNECTION_RE = re.compile(r"connection error|connecterror|connection reset|server disconnected", re.I)

# The forms, in words for the light's detail line.
FORM_WORDS = {
    "reloaded": "the server answered that it is loading the model",
    "switching": "the server answered that a model switch is in progress",
    "switcher": "the server could not reach its model switcher",
    "timeout": "no answer in time",
    "connection": "the server lost its connection to the model (HTTP 5xx)",
    "server-error": "a server error (HTTP 5xx)",
    "refused": "the server refused the connection",
    "dns": "the server's name does not resolve",
    "auth": "the server refused the key (HTTP 401 or 403)",
    "other": "another error",
}
LOADING_FORMS = ("reloaded", "switching")
# Loading when the state says a load is likely: a live episode, a load
# just seen, or (all but the last) a recent success.
MAYBE_LOADING = ("switcher", "timeout", "connection", "server-error")


def error_form(error: str) -> tuple[str, tuple[int, int] | None]:
    """(form, hint) of one failed call's error text: the hint is (N, M) of
    "reloaded N s ago; not reloading again for M s", else None."""
    text = str(error or "")
    m = _RELOADED_RE.search(text)
    if m:
        return "reloaded", (int(m.group(1)), int(m.group(2)))
    if _SWITCHING_RE.search(text):
        return "switching", None
    if _SWITCHER_RE.search(text):
        return "switcher", None
    code = re.match(r"HTTP (\d{3})", text)
    if code and code.group(1) in ("401", "403"):
        return "auth", None
    if (code and code.group(1).startswith("5")) or text.startswith("server error"):
        return ("connection" if _CONNECTION_RE.search(text) else "server-error"), None
    if _REFUSED_RE.search(text):
        return "refused", None
    if _DNS_RE.search(text):
        return "dns", None
    if _TIMEOUT_RE.search(text):
        return "timeout", None
    return "other", None


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _clean_state(raw) -> dict:
    """The fields of a reload state with the types this module writes."""
    out: dict = {}
    if not isinstance(raw, dict):
        return out
    for k in ("last_ok", "last_bad", "last_load"):
        if _num(raw.get(k)) is not None:
            out[k] = _num(raw[k])
    ep = raw.get("episode")
    if isinstance(ep, dict) and _num(ep.get("since")) is not None:
        clean = {k: _num(ep.get(k)) for k in ("since", "until", "seen") if _num(ep.get(k)) is not None}
        clean.update({k: int(ep.get(k)) for k in ("answers", "skips") if _num(ep.get(k)) is not None})
        if isinstance(ep.get("form"), str) and ep["form"] in FORM_WORDS:
            clean["form"] = ep["form"]
        out["episode"] = clean
    loads = raw.get("loads")
    if isinstance(loads, list):
        out["loads"] = [[_num(x[0]), _num(x[1])] for x in loads[-LOADS_KEPT:]
                        if isinstance(x, list) and len(x) == 2 and _num(x[0]) is not None
                        and _num(x[1]) is not None and _num(x[1]) >= 0]
    return out


def keep_load(st: dict, now: float, seconds: float) -> None:
    """Add one measured load (an episode that ended in an answer, `seconds`
    from its start) to the state's `loads`, dropping those older than
    GRACE_DAYS. A long outage counts as GRACE_MAX_S: past the ceiling its
    length changes no percentile the grace can take."""
    loads = [x for x in st.get("loads") or [] if now - x[0] <= GRACE_DAYS * 86400]
    loads.append([round(now), int(round(min(float(seconds), GRACE_MAX_S)))])
    st["loads"] = loads[-LOADS_KEPT:]


def load_grace_s(st: dict | None = None, now: float | None = None) -> float:
    """How long a load may run before the status light shows the model as
    not answering: the GRACE_PCT percentile (nearest rank) of the loads
    measured over the last GRACE_DAYS plus GRACE_PAD_S, within DOWN_AFTER_S
    and GRACE_MAX_S; DOWN_AFTER_S with fewer than GRACE_MIN_N loads."""
    st = reload_state() if st is None else st
    now = _clock() if now is None else now
    xs = sorted(x[1] for x in st.get("loads") or [] if now - x[0] <= GRACE_DAYS * 86400)
    if len(xs) < GRACE_MIN_N:
        return float(DOWN_AFTER_S)
    rank = max(0, -(-GRACE_PCT * len(xs) // 100) - 1)
    return float(min(GRACE_MAX_S, max(DOWN_AFTER_S, xs[rank] + GRACE_PAD_S)))


def loads_from_log(records: list[dict], now: float) -> list[list[float]]:
    """The loads of the last GRACE_DAYS in a call log (replay): the state's
    `loads` for an install whose state predates them."""
    st: dict = {}
    for row in replay(records):
        if now - row["end"] > GRACE_DAYS * 86400 or row["end"] > now + 60:
            continue
        for k in ("reload_s", "outage_s"):
            if row.get(k) is not None:
                keep_load(st, row["end"], row[k])
    return st.get("loads") or []


def reload_state() -> dict:
    """The reload state ({} when there is none or it cannot be read)."""
    try:
        return _clean_state(json.loads(_owner_trust.read_owner_file(store_dir() / RELOAD_FILE)))
    except Exception:
        return {}


def _edit_reload(fn) -> dict:
    """Read, change (fn(state)) and write the reload state under its lock.
    Never raises: the state is a help, never a reason for a call to fail."""
    fd = None
    try:
        fd = os.open(store_dir() / RELOAD_LOCK,
                     os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        st = reload_state()
        fn(st)
        _owner_trust.write_owner_file(store_dir() / RELOAD_FILE,
                                      (json.dumps(st) + "\n").encode(), mode=0o600)
        return st
    except Exception as e:
        print(f"remote_llm: the reload state was not written: {str(e)[:120]}", file=sys.stderr)
        return {}
    finally:
        if fd is not None:
            os.close(fd)


def live_episode(st: dict, now: float) -> dict | None:
    """The load in progress, or None. A load no one followed up (no answer
    for DOWN_AFTER_S past its estimate, its answers all within
    DOWN_AFTER_S) is over: the next loading answer starts a new one. One
    whose answers went on past DOWN_AFTER_S (the server down) lasts until a
    success, or STALE_S without any answer."""
    ep = st.get("episode")
    if not ep:
        return None
    since = ep["since"]
    seen = ep.get("seen") or since
    if seen - since > DOWN_AFTER_S:
        return None if now - seen > STALE_S else ep
    return None if now - max(seen, ep.get("until") or since) > DOWN_AFTER_S else ep


def _down(ep: dict, now: float) -> bool:
    return now - ep["since"] > DOWN_AFTER_S


def classify(error: str, st: dict | None = None, now: float | None = None) -> tuple[str, str, tuple | None]:
    """(class, form, hint) of a failed call: class `loading`, `down` or
    `error` (the section "A reload"), from the error text and the reload
    state as it stood before this answer."""
    st = st if st is not None else reload_state()
    now = _clock() if now is None else now
    form, hint = error_form(error)
    ep = live_episode(st, now)
    young = ep is not None and not _down(ep, now)
    if form in ("refused", "dns", "auth"):
        return "down", form, hint
    if form not in LOADING_FORMS + MAYBE_LOADING:
        return "error", form, hint
    if ep is not None and not young:
        return "down", form, hint
    if form in LOADING_FORMS or young:
        return "loading", form, hint
    load_seen = (st.get("last_load") or 0) > now - LOAD_MAX_S
    if load_seen:
        return "loading", form, hint
    if form == "server-error":
        return "error", form, hint
    last_ok = st.get("last_ok") or 0
    if last_ok > now - RECENT_OK_S and last_ok >= (st.get("last_bad") or 0):
        return "loading", form, hint
    return "down", form, hint


def _estimate(form: str, hint, ep: dict, now: float) -> float:
    """About when the model answers again, from the server's hint and the
    episode so far."""
    step = min(RETRY_MAX_S, RETRY_FIRST_S * 2 ** max(0, int(ep.get("answers") or 1) - 1))
    if form == "reloaded" and hint:
        return now + min(LOAD_MAX_S, max(step, LOAD_S - hint[0]))
    return max(now + step, ep["since"] + LOAD_S)


def apply_failure(st: dict, error: str, now: float, started: float | None = None) -> tuple[str, str]:
    """Classify a failed call against the state `st` and change it in
    place: a loading answer opens or moves the episode, another failure
    marks last_bad (and moves a live episode's last answer). Returns
    (class, form)."""
    cls, form, hint = classify(error, st, now)
    ep = live_episode(st, now)
    if cls == "loading":
        if ep is None:
            since = now - hint[0] if form == "reloaded" and hint else \
                (started or now) if form == "timeout" else now
            ep = {"since": since, "answers": 0, "skips": 0}
        ep["answers"] = int(ep.get("answers") or 0) + 1
        ep["seen"], ep["form"] = now, form
        ep["until"] = _estimate(form, hint, ep, now)
        st["episode"] = ep
        return cls, form
    st["last_bad"] = now
    if ep is not None:
        ep["seen"], ep["form"] = now, form
        st["episode"] = ep
    else:
        st.pop("episode", None)
    return cls, form


def apply_ok(st: dict, now: float, started: float | None = None) -> dict:
    """An answer from the server (its request sent at `started`), on the
    state `st` in place: the episode, if any, is over. Returns, when this
    answer ended one, {"reload_s" or "outage_s", "reload_answers",
    "reload_skips"}, else {}. An episode whose answers went on past
    DOWN_AFTER_S was an outage, its length up to this answer. A load is
    its time lost: up to this answer when the answer was asked for near the
    estimate, else up to the estimate (no one asked meanwhile)."""
    got: dict = {}
    ep = live_episode(st, now)
    st.pop("episode", None)
    if ep:
        since = ep["since"]
        seen, until = ep.get("seen") or since, ep.get("until") or since
        got.update(reload_answers=int(ep.get("answers") or 0), reload_skips=int(ep.get("skips") or 0))
        if seen - since > DOWN_AFTER_S:
            got["outage_s"] = int(round(now - since))
        else:
            asked = started if started is not None else now
            end = now if asked <= max(until, seen) + RETRY_MAX_S else max(until, seen)
            got["reload_s"] = int(round(max(0.0, min(end, now) - since)))
            st["last_load"] = now
        keep_load(st, now, got.get("reload_s", got.get("outage_s", 0)))
    st["last_ok"] = now
    return got


def _note_failure(error: str, *, started: float) -> tuple[str, str]:
    """apply_failure on the stored state. Returns (class, form)."""
    now = _clock()
    got = {"v": ("error", error_form(error)[0])}
    _edit_reload(lambda st: got.update(v=apply_failure(st, error, now, started)))
    return got["v"]


def _note_ok(started: float | None = None) -> dict:
    """apply_ok on the stored state; no write when there is no episode and
    the last success it records is recent."""
    now = _clock()
    st = reload_state()
    if not st.get("episode") and (st.get("last_ok") or 0) > now - OK_WRITE_S:
        return {}
    got: dict = {}

    def edit(st):
        if st.get("episode") and "loads" not in st:
            # A state from before the loads were kept: the call log has them.
            st["loads"] = loads_from_log(read("calls.jsonl"), now)
        got.update(apply_ok(st, now, started))
    _edit_reload(edit)
    return got


def _note_skip() -> None:
    def edit(st):
        ep = st.get("episode")
        if ep:
            ep["skips"] = int(ep.get("skips") or 0) + 1
    _edit_reload(edit)


def reload_status(now: float | None = None) -> dict:
    """The load in force, for the light and the bot: {"state": "loading" |
    "down" | "", "since", "until", "minutes", "form"}. `down`: loading
    answers for longer than DOWN_AFTER_S."""
    now = _clock() if now is None else now
    ep = live_episode(reload_state(), now)
    if ep is None:
        return {"state": ""}
    until = ep.get("until") or now
    return {"state": "down" if _down(ep, now) else "loading", "since": ep["since"], "until": until,
            "minutes": loading_minutes(until, now), "form": ep.get("form") or ""}


def _rec_times(rec: dict) -> tuple[float, float] | None:
    """(sent, answered) epoch seconds of a call record, or None: `ts` is
    taken before the wait for a slot, so the request went out `queue_ms`
    later."""
    try:
        sent = datetime.fromisoformat(str(rec.get("ts") or "")).timestamp()
    except ValueError:
        return None
    sent += (_num(rec.get("queue_ms")) or 0) / 1000
    return sent, sent + (_num(rec.get("latency_ms")) or 0) / 1000


def replay(records: list[dict]) -> list[dict]:
    """The call records in the order their answers came, each with the
    `class` and `form` it has or (a record from before the
    classification) would have had, and `reload_s` on the answer that
    ended a load. A record that says nothing about the server (a full
    queue, a bad request) is left out."""
    rows = []
    for rec in records:
        times = _rec_times(rec) if isinstance(rec, dict) else None
        if times is None:
            continue
        err = str(rec.get("error") or "")
        if not rec.get("ok") and (err.startswith(("no free request slot", "circuit open"))
                                  or _client_fault(RemoteLLMError(err))):
            continue
        rows.append((times[1], times[0], rec))
    rows.sort(key=lambda r: r[0])
    st: dict = {}
    out = []
    for end, start, rec in rows:
        err = str(rec.get("error") or "")
        row = {"ts": rec.get("ts"), "end": end, "purpose": rec.get("purpose") or "", "ok": bool(rec.get("ok"))}
        if rec.get("ok") or err.startswith("empty completion"):
            got = apply_ok(st, end, start)
            for k in ("reload_s", "outage_s"):
                if _num(rec.get(k)) is not None:
                    row[k] = int(rec[k])
            if got and not ("reload_s" in row or "outage_s" in row):
                row.update({k: v for k, v in got.items() if k in ("reload_s", "outage_s")})
        else:
            cls, form = apply_failure(st, err, end, start)
            row["class"] = rec.get("class") if rec.get("class") in ("loading", "down", "error") else cls
            row["form"] = rec.get("form") if rec.get("form") in FORM_WORDS else form
        out.append(row)
    return out


def reload_stats(records: list[dict] | None = None, *, days: int = 7, now: float | None = None) -> dict:
    """Reloads apart from failures over the last `days`, counts only:
    {"days", "reloads", "lost_s", "outages", "outage_s", "loading", "down",
     "error", "by_day": {YYYY-MM-DD: the same counts}, "grace_s"}. `loading`,
    `down` and `error` count failed calls by class; a reload is a load that
    ended in an answer (apply_ok: its time lost), an outage an episode that
    went on past DOWN_AFTER_S. `grace_s` is load_grace_s of the log's loads
    over the last GRACE_DAYS: how long the light lets a load run."""
    now = _clock() if now is None else now
    records = records if records is not None else read("calls.jsonl")
    lo = now - days * 86400
    keys = ("reloads", "lost_s", "outages", "outage_s", "loading", "down", "error")
    out: dict = {"days": days, **{k: 0 for k in keys}, "by_day": {}}
    measured: dict = {}
    for row in replay(records):
        if now - GRACE_DAYS * 86400 <= row["end"] <= now + 60:
            for k in ("reload_s", "outage_s"):
                if row.get(k) is not None:
                    keep_load(measured, row["end"], row[k])
        if row["end"] < lo or row["end"] > now + 60:
            continue
        day = datetime.fromtimestamp(row["end"]).astimezone().date().isoformat()
        d = out["by_day"].setdefault(day, {k: 0 for k in keys})
        for t in (out, d):
            if row.get("reload_s") is not None:
                t["reloads"] += 1
                t["lost_s"] += int(row["reload_s"])
            elif row.get("outage_s") is not None:
                t["outages"] += 1
                t["outage_s"] += int(row["outage_s"])
            elif not row["ok"]:
                t[row["class"]] += 1
    out["grace_s"] = int(load_grace_s(measured, now))
    return out


def call_lane(purpose: str, wait: bool | None = None) -> str:
    """INTERACTIVE when someone waits on the answer, else BACKGROUND: `wait`
    when the caller says (True: background), a purpose in
    INTERACTIVE_PURPOSES, else the process's lane (retry_policy.graph_lane:
    a chat turn's CLIs and the mediator's children for them are
    interactive, cron lanes background)."""
    if wait is not None:
        return BACKGROUND if wait else INTERACTIVE
    if str(purpose or "").startswith(INTERACTIVE_PURPOSES):
        return INTERACTIVE
    try:
        try:
            import retry_policy
        except ModuleNotFoundError:
            from preprocessor import retry_policy
        return INTERACTIVE if retry_policy.graph_lane() == retry_policy.INTERACTIVE else BACKGROUND
    except Exception:
        return BACKGROUND


def _take_loader() -> int | None:
    """The loader's lock, or None when another caller holds it."""
    fd = os.open(store_dir() / LOADER_LOCK,
                 os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BlockingIOError:
        os.close(fd)
        return None


def _let_go(fd: int | None) -> None:
    if fd is None:
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _loader_busy() -> bool:
    fd = _take_loader()
    _let_go(fd)
    return fd is None


def _loading_error(ep: dict | None, now: float, *, sent: bool) -> ModelLoadingError:
    ep = ep or {}
    return ModelLoadingError(ep.get("until") or now + RETRY_FIRST_S, now=now, form=ep.get("form") or "",
                             sent=sent)


def _await_loader(deadline: float) -> int | None:
    """A job's wait while another caller loads: no request, a look at the
    state every POLL_S. Returns None once the load is over (or turned
    down), the loader's lock when the loader let go of it with the load
    still on, and raises ModelLoadingError at the deadline."""
    while True:
        _sleep(POLL_S)
        now = _clock()
        ep = live_episode(reload_state(), now)
        if ep is None or _down(ep, now):
            return None
        fd = _take_loader()
        if fd is not None:
            return fd
        if now >= deadline:
            _note_skip()
            raise _loading_error(ep, now, sent=False)


def _gate(lane: str, purpose: str) -> int | None:
    """Before a call, while a load is on: an interactive caller gets
    ModelLoadingError (unless the estimate passed and no one is loading,
    when its call is the probe), a background one becomes the loader
    (returns the lock), or skips (a tick) or waits for the loader (a job).
    None: call as usual."""
    now = _clock()
    ep = live_episode(reload_state(), now)
    if ep is None or _down(ep, now):
        return None
    if lane == INTERACTIVE:
        if now < (ep.get("until") or 0) or _loader_busy():
            _note_skip()
            raise _loading_error(ep, now, sent=False)
        return None
    fd = _take_loader()
    if fd is not None:
        return fd
    if purpose.startswith(TICK_PURPOSES):
        _note_skip()
        raise _loading_error(ep, now, sent=False)
    return _await_loader(now + LOADER_TIMEOUT_S)


# ── the client ────────────────────────────────────────────────────────

def _breaker(purpose: str = ""):
    """The breaker for this kind of call. Tuning runs have their own, so a
    failing experiment never blocks the live tick or the scheduling agent."""
    # The tool gateway's turns have their own too: a harness that
    # overruns the context must not close the mail gate's breaker. So do
    # the chat bot's small jobs (`chat-*`: the dash rewrite, context
    # export), whose short timeouts expire while the
    # server loads a cold model.
    # An image read has its own: a model that times out on a large picture
    # must not close the mail gate's breaker.
    name = ("remote-llm-tune" if purpose.startswith("mail-tune")
            else "remote-llm-gateway" if purpose == "tool-gateway"
            else "remote-llm-image" if purpose == "mail-image"
            else "remote-llm-chat" if purpose.startswith("chat-") else "remote-llm")
    try:
        import retry_policy
        return retry_policy.CircuitBreaker(name, threshold=BREAKER_THRESHOLD,
                                           cooldown=BREAKER_COOLDOWN_S)
    except Exception:
        return None


def answers_now() -> bool:
    """Whether a mail call made now is sent to the server: the breaker is
    closed, and no load is on or its estimate has passed with no one loading
    (_gate). Asks and records nothing."""
    breaker = _breaker()
    if breaker is not None and breaker.is_open():
        return False
    now = _clock()
    ep = live_episode(reload_state(), now)
    return ep is None or _down(ep, now) or (now >= (ep.get("until") or 0) and not _loader_busy())


def _log_call(rec: dict) -> None:
    try:
        append("calls.jsonl", rec)
    except OSError:
        pass


def _work_record(messages: list[dict], payload: dict, rec: dict, *, timeout: float,
                 contents: list | None = None, usage: dict | None = None) -> None:
    """The call, its input and its output in the work record (item_work.py),
    when the owner turned it on. Never raises."""
    try:
        import item_work
        if not item_work.enabled():
            return
        fmt = payload.get("response_format") or {}
        settings = {k: payload.get(k) for k in ("temperature", "max_tokens", "n", "top_p", "top_k",
                                                "presence_penalty", "repetition_penalty", "min_p")}
        settings.update(thinking=bool((payload.get("chat_template_kwargs") or {}).get("enable_thinking")),
                        schema=(fmt.get("json_schema") or {}).get("name"), timeout=timeout)
        item_work.local_call(messages, lane=rec.get("purpose") or "", model=rec.get("model") or "",
                             settings=settings, ok=bool(rec.get("ok")), contents=contents, usage=usage,
                             latency_ms=rec.get("latency_ms"), queue_ms=rec.get("queue_ms"),
                             error=rec.get("error") or "", finish=rec.get("finish"))
    except Exception:
        pass


def _post(url: str, key: str, payload: dict, timeout: float, opener=None) -> dict:
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            body = resp.read()
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read() or b"{}").get("error", {}).get("message", "")
        except Exception:
            pass
        raise RemoteLLMError(f"HTTP {e.code}: {detail[:200]}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RemoteLLMError(f"request failed: {e}") from None
    try:
        return json.loads(body)
    except ValueError:
        raise RemoteLLMError("response is not JSON") from None


def _client_fault(e: Exception) -> bool:
    """A 4xx answer this caller caused (a bad request), which says nothing
    about the server. A refused key (401, 403) is the server down for every
    caller, and too-many-requests (408, 429) is the server's own state."""
    m = re.match(r"HTTP (\d{3})", str(e))
    return bool(m) and m.group(1).startswith("4") and m.group(1) not in ("401", "403", "408", "429")


# Whose fault a failed call is, for a caller that keeps mail to try again.
ANSWER, TEXT, SERVER = "answer", "text", "server"
# urllib wraps a failure to connect in "<urlopen error ...>": a timeout there
# is a computer that is off, one without it a request that got no answer.
_TEXT_FAULTS = re.compile(r"HTTP 500\b|server error|request failed: (?:(?!<urlopen error).*timed out"
                          r"|.*(?:connection reset|closed connection))", re.I)


def fault(e: Exception) -> str:
    """Whose fault the failed call `e` (a RemoteLLMError) is: ANSWER, the
    server answered this text and the answer is no use (empty, not JSON, a
    refused request); TEXT, the server broke on the call (a crash, a
    timeout, a dropped connection), which this text or an outage can cause;
    SERVER, the server answers nobody now (a timeout while connecting
    included). A 404 is SERVER: the endpoint does not have the model,
    whatever the text is."""
    text = str(e)
    if text.startswith("HTTP 404"):
        return SERVER
    if isinstance(e, ModelOutputError) or _client_fault(e):
        return ANSWER
    if isinstance(e, ModelLoadingError):
        # This call's own timeout, read as a load because others were answered.
        return TEXT if e.sent and e.form == "timeout" else SERVER
    return TEXT if _TEXT_FAULTS.match(text) else SERVER


def _acquire_slot(n: int, wait_s: float | None = None) -> int:
    """Hold one of `n` request slots (lock files in the store) and return
    its descriptor; while all are taken, wait for the first to free. With
    `wait_s`, raise NoSlotError once that many seconds pass without one."""
    deadline = None if wait_s is None else time.monotonic() + max(0.0, wait_s)
    while True:
        for i in range(n):
            fd = os.open(store_dir() / f"endpoint-{i}.lock",
                         os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
                         0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return fd
            except BlockingIOError:
                os.close(fd)
        if deadline is not None and time.monotonic() >= deadline:
            raise NoSlotError(f"no free request slot within {wait_s:g}s")
        time.sleep(SLOT_POLL_S)


def _content_chars(content) -> int:
    """The text length of one message's content: a string, or the text
    parts of a content list (an image part counts nothing)."""
    if isinstance(content, list):
        return sum(len(str(p.get("text") or "")) for p in content
                   if isinstance(p, dict) and p.get("type") == "text")
    return len(str(content or ""))


def chat(messages: list[dict], *, purpose: str, schema: dict | None = None,
         schema_name: str = "answer", max_tokens: int = 1500,
         timeout: float = TIMEOUT_S, cfg: dict | None = None, opener=None,
         model: str | None = None, thinking: bool = False,
         temperature: float = 0.0, n: int = 1, sampling: dict | None = None,
         slot_wait: float | None = None, wait: bool | None = None) -> dict:
    """One chat completion. Returns {"content", "contents", "usage",
    "latency_ms", "model"}. With `schema`, the server constrains the reply
    to that JSON schema. `model` overrides the configured one for this call
    (the tuning harness compares models; on a server that holds one model a
    request for another evicts ours for every caller); thinking is off and
    temperature 0 unless asked. `n` asks for that many answers in one
    request (`contents`). Raises RemoteLLMError.

    At most max_parallel() requests are in flight across all processes;
    a caller beyond that waits for a slot. `slot_wait` bounds that wait
    (NoSlotError past it); a `chat-*` purpose defaults to CHAT_SLOT_WAIT_S,
    every other purpose waits as long as it takes.

    While the server loads the model (the section "A reload"), `wait`
    says what this caller does: True a background lane's (it may be the
    one loader, a tick skips while another loads, a job waits for it),
    False an interactive one's (ModelLoadingError at once, so its fallback
    runs); None reads it from the purpose and the process (call_lane). The
    loader's request gets a read timeout of up to LOADER_TIMEOUT_S, so the
    first answer after a load is not cut off. A `ping` always asks."""
    if not _owner():
        raise RemoteLLMError("the remote endpoint is used by owner processes only")
    cfg = cfg if cfg is not None else config()
    if not cfg.get("endpoint") or not cfg.get("model"):
        raise RemoteLLMError("remote-llm.json names no endpoint and model")
    key = api_key()
    if not key:
        raise RemoteLLMError(f"{SECRET_NAME} is not in the private secrets.env")
    breaker = _breaker(purpose)
    if breaker is not None and breaker.is_open():
        raise BreakerOpenError("circuit open after repeated failures")
    use_model = (model or cfg["model"]).strip()

    payload = {
        "model": use_model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "chat_template_kwargs": {"enable_thinking": bool(thinking)},
    }
    if n > 1:
        payload["n"] = int(n)
    # `sampling` carries the model's own recommended knobs for a lane
    # (top_p, top_k, presence_penalty, repetition_penalty); the tool
    # gateway sets them, the record lanes keep greedy decoding.
    for k in ("top_p", "top_k", "presence_penalty", "repetition_penalty", "min_p"):
        if sampling and sampling.get(k) is not None:
            payload[k] = sampling[k]
    if schema is not None:
        payload["response_format"] = {"type": "json_schema", "json_schema": {
            "name": schema_name, "schema": schema, "strict": True}}
    if slot_wait is None and purpose.startswith("chat-"):
        slot_wait = CHAT_SLOT_WAIT_S

    def attempt(read_timeout: float) -> dict:
        return _attempt(messages, payload, purpose=purpose, use_model=use_model, cfg=cfg, key=key,
                        timeout=read_timeout, opener=opener, slot_wait=slot_wait, breaker=breaker)

    lane = call_lane(purpose, wait)
    loader = None
    try:
        if purpose != "ping":
            loader = _gate(lane, purpose)
        deadline = None
        for _try in range(MAX_LOAD_TRIES):
            read_timeout = timeout
            if loader is not None:
                # The loader: wait until about when the model is up, then
                # ask with a read timeout the first answer after a load fits.
                now = _clock()
                ep = live_episode(reload_state(), now)
                if ep is not None and not _down(ep, now):
                    if deadline is None:
                        deadline = min(now + LOADER_TIMEOUT_S, ep["since"] + DOWN_AFTER_S)
                    wake = min(ep.get("until") or now, deadline)
                    if wake > now:
                        _sleep(wake - now)
                        now = _clock()
                    if now >= deadline:
                        raise _loading_error(live_episode(reload_state(), now), now, sent=_try > 0)
                    read_timeout = max(timeout, LOADER_TIMEOUT_S)
            try:
                return attempt(read_timeout)
            except RemoteLLMError as e:
                if getattr(e, "load_class", "") != "loading" or purpose == "ping":
                    raise
                now = _clock()
                ep = live_episode(reload_state(), now)
                if lane == INTERACTIVE:
                    raise _loading_error(ep, now, sent=True) from None
                if loader is None:
                    loader = _take_loader()
                    if loader is None:
                        if purpose.startswith(TICK_PURPOSES):
                            raise _loading_error(ep, now, sent=True) from None
                        loader = _await_loader(now + LOADER_TIMEOUT_S)
        raise _loading_error(live_episode(reload_state(), _clock()), _clock(), sent=True)
    finally:
        _let_go(loader)


# The threads of this process whose request is at the server now.
_asking: set[int] = set()


def is_asking(thread_id: int) -> bool:
    """Whether this thread's request is at the server now. A thread that
    waits for a slot or for a load has none there."""
    return thread_id in _asking


def _attempt(messages: list[dict], payload: dict, *, purpose: str, use_model: str, cfg: dict,
             key: str, timeout: float, opener, slot_wait: float | None, breaker) -> dict:
    """One request: a slot, the post, the answer checked, the call record,
    the breaker and the reload state. A failure the server caused carries
    `load_class` and `load_form` (classify) on the RemoteLLMError it
    raises; only `down` and `error` count toward the breaker."""
    prompt_chars = sum(_content_chars(m.get("content")) for m in messages)
    rec = {"ts": datetime.fromtimestamp(_clock()).astimezone().isoformat(timespec="seconds"),
           "purpose": purpose, "model": use_model, "prompt_chars": prompt_chars}
    waited = time.monotonic()
    try:
        lock_fd = _acquire_slot(max_parallel(cfg), slot_wait)
    except NoSlotError as e:
        # A full queue says nothing about the endpoint: no breaker count.
        rec.update(ok=False, error=str(e), queue_ms=int((time.monotonic() - waited) * 1000))
        _log_call(rec)
        raise
    try:
        rec["queue_ms"] = int((time.monotonic() - waited) * 1000)
        started = _clock()
        try:
            _asking.add(threading.get_ident())
            try:
                data = _post(cfg["endpoint"] + "/chat/completions", key, payload,
                             timeout, opener=opener)
            finally:
                _asking.discard(threading.get_ident())
            if "error" in data:
                msg = data["error"].get("message", "") if isinstance(data["error"], dict) else str(data["error"])
                raise RemoteLLMError(f"server error: {msg[:200]}")
            got_model = str(data.get("model") or "")
            if got_model != use_model:
                raise RemoteLLMError(f"answered by {got_model or '?'}, not {use_model}")
            choices = data.get("choices") or [{}]
            choice = choices[0]
            content = (choice.get("message") or {}).get("content") or ""
            contents = [(c.get("message") or {}).get("content") or "" for c in choices]
            if not content.strip():
                raise ModelOutputError(f"empty completion (finish: {choice.get('finish_reason')})")
        except RemoteLLMError as e:
            rec.update(ok=False, error=str(e)[:300], latency_ms=int((_clock() - started) * 1000))
            # An empty completion is the model's answer: the server is up.
            # A bad request (4xx other than a refused key or too-many-
            # requests) is this caller's fault, not the endpoint's. Neither
            # counts toward the breaker, nor does a loading answer.
            counts = not isinstance(e, ModelOutputError) and not _client_fault(e)
            if isinstance(e, ModelOutputError):
                _note_ok(started)
            elif counts:
                cls, form = _note_failure(str(e), started=started)
                rec.update({"class": cls, "form": form})
                e.load_class, e.load_form = cls, form
                counts = cls != "loading"
            _log_call(rec)
            _work_record(messages, payload, rec, timeout=timeout)
            if breaker is not None and counts:
                breaker.record_failure(str(e))
            raise
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)

    latency_ms = int((_clock() - started) * 1000)
    usage = data.get("usage") or {}
    rec.update(ok=True, latency_ms=latency_ms,
               prompt_tokens=usage.get("prompt_tokens"),
               completion_tokens=usage.get("completion_tokens"),
               finish=choice.get("finish_reason"))
    # The answer that ends a load carries how long the load cost (the
    # weekly report's reloads and time lost).
    rec.update(_note_ok(started))
    _log_call(rec)
    _work_record(messages, payload, rec, timeout=timeout, contents=contents, usage=usage)
    if breaker is not None:
        breaker.record_success()
    return {"content": content, "contents": contents, "usage": usage,
            "latency_ms": latency_ms, "model": got_model, "finish": choice.get("finish_reason")}


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def _parse_obj(text: str) -> dict:
    try:
        obj = json.loads(_FENCE.sub("", text.strip()))
    except ValueError:
        raise ModelOutputError("completion is not valid JSON") from None
    if not isinstance(obj, dict):
        raise ModelOutputError("completion is not a JSON object")
    return obj


def chat_json(messages: list[dict], *, purpose: str, schema: dict, **kw) -> tuple[dict, dict]:
    """chat() with a schema, parsed. Returns (object, call metadata); with
    n > 1 the metadata's `objects` holds every parsed answer that is valid
    JSON (the first answer must be)."""
    res = chat(messages, purpose=purpose, schema=schema, **kw)
    obj = _parse_obj(res["content"])
    if len(res.get("contents") or []) > 1:
        objs = [obj]
        for text in res["contents"][1:]:
            try:
                objs.append(_parse_obj(text))
            except RemoteLLMError:
                continue
        res["objects"] = objs
    return obj, res


# ── CLI ───────────────────────────────────────────────────────────────

SWITCHES = {"mail": ("off", "shadow", "enforce", "ghost", "sealed"),
            "scheduling": ("off", "shadow", "enforce"),
            "drafting": ("off", "ab", "remote"), "digests": ("off", "remote"),
            "briefings": ("off", "remote"), "audits": ("off", "remote"),
            "reconcile": ("off", "nightly"),
            "housekeeping": ("off", "nightly"),
            # The writer is shown the user's own emails closest to the brief
            # (sent_index.py, email_writer.voice_examples).
            "voice_examples": ("off", "on"),
            # The writer's decoding (email_writer.SAMPLING): off is greedy.
            "writer_sampling": ("off", "warm", "hot"),
            # The work record (item_work.py): every model call, code's
            # choices and the owner's outcomes, kept owner-private.
            "work_record": ("off", "on"),
            # The item context shadow (item_context.py), in the local
            # briefing run: codes and hashed keys only.
            "item_context": ("off", "shadow"),
            # A chat turn the owner started reads any mail at full
            # (item_context.reads, the chat-reads rule: the mediator's
            # reads, the bot's prefetch, the item blocks, the resident's
            # ledger reads); `off` keeps each keep level.
            "chat_reads": ("off", "full"),
            # A hand-off file for the Claude app may hold any mail at full
            # (handoff_file.py); `off` keeps each keep level for a hosted
            # reader on its own and names what the file left out.
            "handoff_reads": ("off", "full"),
            # The people shadow (people.py), in the local briefing run:
            # salted hashes and counts only.
            "people": ("off", "shadow")}

# What `init` writes for a switch when the install has no config file yet;
# every other switch starts `off`. Never a default at read time: config()
# reads a missing key, a damaged file and an unreadable one as `off`.
FRESH_SWITCHES = {"chat_reads": "full"}
# With the mail gate off `chat_reads` limits a read only of mail that a rule the
# user stated keeps (mail_privacy._release), so no text may name `set chat_reads
# off` as a protection of all kept mail without the gate and the keep list.
FRESH_NOTE = ("note: on this new install, a chat message you type lets the assistant read any of your mail in "
              "full. The mail gate starts off, and while it is off scheduled runs read mail in full too, but "
              "for what a privacy rule you state keeps back. "
              "To hold back the mail your keep list and privacy rules keep, run both: "
              "python3 preprocessor/remote_llm.py set mail enforce, and "
              "python3 preprocessor/remote_llm.py set chat_reads off. If a mailbox holds regulated data, read "
              "\"A mailbox with regulated data\" in docs/remote-llm.md before you connect it")
GATE_OFF_NOTE = ("note: the mail gate is off, so every run still reads mail in full, but for what a privacy rule you "
                 "stated keeps back. Your keep list and the rule for applicant mail hold only while the gate is on; "
                 "to turn it on, run: "
                 "python3 preprocessor/remote_llm.py set mail enforce")


# The switches the routing table can move (model_routing.py): the task
# each one serves and the value it reads when the task is local.
ROUTED = {"drafting": ("drafting", "remote"), "digests": ("digests", "remote"),
          "briefings": ("briefing", "remote"), "audits": ("audit", "remote")}


def routed(task: str, cfg: dict | None = None) -> str:
    """model_routing.choice for a task: `local`, `hosted`, or `auto` (the
    switch decides), and `auto` when the table cannot be read."""
    try:
        try:
            import model_routing
        except ModuleNotFoundError:
            from preprocessor import model_routing
        return model_routing.choice(task, cfg=cfg if cfg is not None else config())
    except Exception as e:
        print(f"remote_llm: routing table unread, the {task} switch stands: {e}", file=sys.stderr)
        return "auto"


def local_for(task: str, switch_local: bool, cfg: dict | None = None) -> bool:
    """True when the local model does `task` now: the routing table's
    `local` or `hosted`, else what the lane's own switch says
    (`switch_local`). The check each lane makes at its decision point."""
    c = routed(task, cfg)
    return bool(switch_local) if c == "auto" else c == "local"


def switches(cfg: dict | None = None, today: date | None = None) -> dict:
    """{switch: {"set": value in the file, "effective": value in force}}.
    They differ when a shadow switch is past `shadow_until`, or when the
    owner's routing table moves the task the switch serves."""
    cfg = cfg if cfg is not None else config()
    out = {}
    for key in SWITCHES:
        eff = mode(key, cfg, today) if key in PARTS else cfg.get(key, "off")
        if key in ROUTED:
            task, on = ROUTED[key]
            c = routed(task, cfg)
            eff = on if c == "local" else "off" if c == "hosted" else eff
        out[key] = {"set": cfg.get(key, "off"), "effective": eff}
    return out


# The cutover values: each is refused unless the part's ghost week ended
# in a GO (ghost_week.gate), or the caller forces it.
CUTOVER = {("mail", "sealed"), ("scheduling", "enforce")}
# The ghost values: each opens a dated window the reports measure.
GHOSTS = {("mail", "ghost"), ("scheduling", "shadow")}


class ConfigUnreadable(RemoteLLMError):
    """The config file is there and does not read as one JSON object."""


REPAIR = ("Correct the file, or move it away and run init again. The new file starts with the mail gate off, "
          "chat reads full and an empty keep list, so copy your settings back from the old file")


def edit_config(change, *, create: bool = False) -> bool:
    """change(raw, fresh) edits the private config's dict in place, under
    the file's lock, so no writer puts back what another one replaced.
    `fresh` is True only when no file exists, and then only with `create`;
    a file that is empty, damaged or unreadable is refused and left as it
    is. Returns `fresh`. The first file is made only where none is, so one
    that appears meanwhile is never replaced. Raises RemoteLLMError, also in
    a process that does not own the private directory; an exception from
    `change` leaves the file as it was."""
    path = _owner_trust.private_dir() / CONFIG_FILE
    made = []

    def step(_old):
        # The bytes config() reads, so a file it calls damaged is damaged here.
        try:
            data = _owner_trust.read_owner_file(path)
        except FileNotFoundError:
            if not create:
                raise RemoteLLMError(f"{path} does not exist; write the endpoint and model first") from None
            raw: dict = {}
            change(raw, True)
            if not _owner_trust.append_owner_file(path, json.dumps(raw, indent=2) + "\n", create_only=True):
                raise RemoteLLMError(f"{path} was written by another process; nothing was changed. "
                                     "Run the command again") from None
            made.append(True)
            return None
        try:
            raw = json.loads(data)
        except ValueError as e:
            raise ConfigUnreadable(f"{path} is not valid JSON ({e}); nothing was changed. {REPAIR}") from None
        if not isinstance(raw, dict):
            raise ConfigUnreadable(f"{path} is not a JSON object; nothing was changed. {REPAIR}")
        change(raw, False)
        return json.dumps(raw, indent=2) + "\n"

    try:
        _owner_trust.update_owner_file(path, step)
    except (_owner_trust.OwnerTrustError, OSError) as e:
        raise ConfigUnreadable(f"{path} cannot be read or written ({e}); nothing was changed") from None
    return bool(made)


def set_switch(key: str, value: str, *, days: int | None = None, force: bool = False,
               today: date | None = None) -> dict:
    """Write one switch into the private config, keeping every other key.
    Owner process only; the value must be one that switch takes. A ghost
    value (`mail ghost`, `scheduling shadow`) opens a window of `days`
    (default GHOST_DAYS) from today, and for scheduling moves
    `shadow_until` to its end. A cutover value (`mail sealed`,
    `scheduling enforce`) needs the ghost week's GO, or `force`."""
    if key not in SWITCHES:
        raise ValueError(f"no switch {key!r}; the switches are {', '.join(SWITCHES)}")
    if value not in SWITCHES[key]:
        raise ValueError(f"{key} takes {' | '.join(SWITCHES[key])}, not {value!r}")
    if days is not None and (key, value) not in GHOSTS:
        raise ValueError("--days applies to `mail ghost` and `scheduling shadow` only")
    if not _owner():
        raise RemoteLLMError("only the owner can set a switch" + _root_step_first())
    if (key, value) in CUTOVER and not force:
        try:
            import ghost_week
            ok, why = ghost_week.gate(key)
        except Exception as e:
            ok, why = False, f"the ghost week could not be checked ({str(e)[:100]})"
        if not ok:
            raise RemoteLLMError(f"{key} {value} refused: {why}. Pass --force to set it anyway.")
    out = {"switch": key, "before": "off", "after": value}

    def change(raw: dict, _fresh: bool) -> None:
        before = out["before"] = raw.get(key, "off")
        raw[key] = value
        if (key, value) in GHOSTS and (days is not None or before != value or key == "mail"):
            start = today or date.today()
            n = max(1, int(days if days is not None else GHOST_DAYS))
            window = {"from": start.isoformat(), "until": (start + timedelta(days=n - 1)).isoformat()}
            ghost = raw.get("ghost") if isinstance(raw.get("ghost"), dict) else {}
            ghost[key] = window
            raw["ghost"] = ghost
            if key == "scheduling":
                raw["shadow_until"] = window["until"]
            out["window"] = window

    edit_config(change)
    out["effective"] = switches(today=today)[key]["effective"]
    return out


def _root_step_first() -> str:
    """What a refusal adds before the root step of setup: why, and what to
    do first. "" on any other refusal."""
    if not _owner_trust.before_root_step():
        return ""
    return (". Setup is not finished: the assistant's files are still in your own account, so these "
            "settings cannot be protected yet. First type `sudo bash deploy/apply-host.sh` in a "
            "terminal, in the folder you installed from (it asks for your computer's password), then run this "
            "command again")


def init_config(endpoint: str, model: str, *, drafting: str | None = None) -> dict:
    """Write <private_dir>/remote-llm.json with the endpoint and model, every
    switch off unless the file already sets one. On an install with no file
    yet, `chat_reads` is written `full` (FRESH_SWITCHES): a chat turn the
    owner starts reads any of his mail. A file that is there keeps the
    reading it has, a missing key as `off`. `drafting` ("remote" or "off")
    sets that switch in the same write, so a writer-only install is one
    command. Owner only; the endpoint must be https."""
    if not _owner():
        raise RemoteLLMError("only the owner can write the remote-LLM config" + _root_step_first())
    endpoint = (endpoint or "").strip().rstrip("/")
    model = (model or "").strip()
    if not endpoint.startswith("https://"):
        raise ValueError("the endpoint must start with https://")
    if not model:
        raise ValueError("the model name is empty")
    if drafting is not None and drafting not in SWITCHES["drafting"]:
        raise ValueError(f"drafting must be one of {', '.join(SWITCHES['drafting'])}")
    switches_now: dict = {}

    def change(raw: dict, fresh: bool) -> None:
        raw["endpoint"], raw["model"] = endpoint, model
        for key in SWITCHES:
            raw.setdefault(key, FRESH_SWITCHES.get(key, "off") if fresh else "off")
        if isinstance(raw.get(LEGACY_KEEP_KEY), dict) and KEEP_KEY not in raw:
            # A rewrite of the file carries the keep list under its new name.
            raw[KEEP_KEY] = raw.pop(LEGACY_KEEP_KEY)
        raw.setdefault(KEEP_KEY, {"domains": [], "addresses": [], "admissions": True})
        if drafting is not None:
            raw["drafting"] = drafting
        switches_now.update({k: raw[k] for k in SWITCHES})

    created = edit_config(change, create=True)
    return {"path": str(_owner_trust.private_dir() / CONFIG_FILE), "created": created,
            "endpoint": endpoint, "model": model, "switches": switches_now,
            "key_present": bool(api_key()), "key_name": SECRET_NAME}


def _status() -> dict:
    cfg = config()
    calls = read("calls.jsonl") if _owner() else []
    files = {}
    if _owner():
        for p in sorted(store_dir().rglob("*")):
            if p.is_file():
                files[str(p.relative_to(store_dir()))] = p.stat().st_size
    return {
        "owner_process": bool(_owner()),
        "endpoint": cfg["endpoint"], "model": cfg["model"],
        "shadow_until": cfg["shadow_until"], "ghost": cfg.get("ghost"),
        "mail": mode("mail", cfg), "scheduling": mode("scheduling", cfg),
        "drafting": cfg["drafting"], "digests": cfg["digests"], "briefings": cfg["briefings"],
        "audits": cfg["audits"], "reconcile": cfg["reconcile"], "housekeeping": cfg["housekeeping"],
        KEEP_KEY: cfg[KEEP_KEY], "keep_unread": cfg.get("keep_unread") or [],
        "key_present": bool(_owner() and api_key()),
        "store": files,
        "calls": len(calls),
        "errors": sum(1 for c in calls if not c.get("ok")),
        "last_calls": calls[-3:],
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("switches", help="each switch: the value set and the one in effect")
    ip = sub.add_parser("init", help="write the endpoint and model into the private config")
    ip.add_argument("--endpoint", required=True, help="https URL of an OpenAI-compatible server, ending in /v1")
    ip.add_argument("--model", required=True, help="the model name the server expects")
    ip.add_argument("--drafting", choices=SWITCHES["drafting"], default=None,
                    help="also set the drafting switch (remote = the writer is on)")
    sp = sub.add_parser("set", help="write one switch into the private config")
    sp.add_argument("switch", choices=sorted(SWITCHES))
    sp.add_argument("value")
    sp.add_argument("--days", type=int, default=None,
                    help="length of the ghost window (mail ghost, scheduling shadow); default 7")
    sp.add_argument("--force", action="store_true",
                    help="set a cutover value (mail sealed, scheduling enforce) without a GO")
    sub.add_parser("status")
    sub.add_parser("ping")
    rp = sub.add_parser("reloads", help="reloads of the model apart from failures, from the call log (counts)")
    rp.add_argument("--days", type=int, default=7)
    a = ap.parse_args(argv)
    if a.cmd == "reloads":
        print(json.dumps({**reload_stats(days=max(1, a.days)), "now": reload_status()}, indent=2))
        return 0
    if a.cmd == "switches":
        print(json.dumps(switches(), indent=2))
        return 0
    if a.cmd == "init":
        try:
            out = init_config(a.endpoint, a.model, drafting=a.drafting)
        except (ValueError, RemoteLLMError) as e:
            print(f"init refused: {e}", file=sys.stderr)
            return 2
        print(json.dumps(out, indent=2))
        if out["created"]:
            print(FRESH_NOTE, file=sys.stderr)
        if not out["key_present"]:
            print(f"note: {SECRET_NAME} is not set; add it to the private secrets.env",
                  file=sys.stderr)
        return 0
    if a.cmd == "set":
        try:
            print(json.dumps(set_switch(a.switch, a.value, days=a.days, force=a.force)))
        except (ValueError, RemoteLLMError) as e:
            print(f"set refused: {e}", file=sys.stderr)
            return 2
        if (a.switch, a.value) == ("chat_reads", "off") and not enforcing("mail"):
            print(GATE_OFF_NOTE, file=sys.stderr)
        return 0
    if a.cmd == "status":
        print(json.dumps(_status(), indent=2))
        return 0
    try:
        res = chat([{"role": "user", "content": "Reply with the single word: ready"}],
                   purpose="ping", max_tokens=20)
    except RemoteLLMError as e:
        cls = getattr(e, "load_class", "")
        print(f"ping failed{f' ({cls}: {e.load_form})' if cls else ''}: {e}", file=sys.stderr)
        return 1
    print(json.dumps({"model": res["model"], "latency_ms": res["latency_ms"],
                      "reply": res["content"].strip()[:40]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
