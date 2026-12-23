#!/usr/bin/env python3
"""Static check that each owner-held fact has one reader.

Some facts decide a security question: which addresses are the owner's,
which mail domains are internal, whether the assistant is paused, which
gates are open, a task's autonomy tier, which evidence closes an item at
once, which model reads mail, whose chat actions count as the owner's,
which plugins the owner installed and from which sources, which calendar
the assistant writes with no button, which mail stays on the owner's
machine, which standing rules are the owner's own. Each has an owner-private source
(a file in the owner-private directory) and a copy in the assistant's
tree, which the assistant account can write. An owner process must take
the fact from the owner's source. So each fact has ONE reader: the
function that applies the owner's source in an owner process. Any other
read of the assistant-writable copy, from code that can run in an owner
process, is a second answer to the same question, and this check reports
it.

Not in the table, each for its reason:

  * the install mode (`profile` in ea-config.json) has no owner-private
    source. That file is the one place the mode is written, so there is
    no owner's answer a second reader could differ from. What a mode
    turns on that an owner process guards has a fact of its own
    (switch.gates, chat.owner, plugins.lock). The owner-private
    profile.json is another thing: the one name the assistant may put on
    an outside poll (owner_trust.owner_profile_name);
  * the remote model's settings (remote-llm.json) have no copy in the
    assistant's tree: remote_llm.config reads the owner-private file in
    an owner process and answers "every switch off" in any other. The
    one value of it that the assistant's tree also holds, which model
    reads which mail, is the fact `routing`.

FACTS is the table: the fact, the assistant-writable copy (file and, when
the file holds other values too, the keys), the owner-private source, and
the module that holds the one reader. EXCEPTIONS lists each accepted read
outside the reader with its reason: one entry per file and fact, with the
source line of each accepted read, so a new read in an excepted file still
fails.

What counts as a read. For a fact with keys: a `.get("<key>")`,
`.pop("<key>")`, `.setdefault("<key>")` or `["<key>"]` on a value that came
from the copy. A value comes from the copy when it is the result of a raw
loader the fact names (`ea_config.load`, `institution.profile`), of any
call handed an expression that names the file (its path, the text read from
it, or the handle `with open(...) as f` binds), unless the call only builds
a path or reads text (_PATH_ONLY), of a function in the same module that
returns such a value, or when it is a name the fact lists as a hint
(`profile`, `prof`). A value is followed through a plain, a tuple and a
walrus assignment, and into the items of a list or the values of a dict:
a subscript whose key is no constant, `.values()`, `.items()`, the
name a `for` or a comprehension binds, and the parameter of a lambda
handed to a call beside the value (`filter`, `sorted(..., key=...)`) stand
for any one of them (ANY in a key path). A loader whose result holds the
items at a depth the table does not spell (EACH: `preferences.select`,
rules grouped by kind) is followed through every subscript and loop down
to the item's key. For a whole-file fact (the file holds nothing else): any
expression that builds the copy's path, which is the file's name not joined
to the owner-private directory in that same path expression, or a name of
another module that stands for that path (Fact.names:
`privacy_rules.view_path()`, `privacy_rules.VIEW_FILE`).

What it leaves out. Code on the resident side of an owner check (the body
of `if not is_owner_process(): ...`), which never runs in an owner process;
the modules that run only as the resident (boundary_lint.RESIDENT_MODULES);
tests. It follows a value inside one function, through module-level names
and through a call of a function in the same module, not into another
module or an object attribute, and it does not see a key held in a
variable.

Usage:
    owner_facts_lint.py            scan; exit 1 on a read not in EXCEPTIONS
    owner_facts_lint.py --all      list every read outside a reader, the accepted ones too
    owner_facts_lint.py --table    print the table of facts
"""
from __future__ import annotations

import argparse
import ast
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boundary_lint as bl  # noqa: E402

REPO = bl.REPO

_PROFILE_ADDRESS_KEYS = ("email", "secondary_email", "work_email", "personal_email", "gmail",
                         "alt_emails", "aliases", "gmail_accounts")


# In a key path: any one key or any one item of a list (`rules[i]`, the
# name a `for` binds, `settings[key]`).
ANY = "*"
# At the end of a loader's start path: the result holds the items of that
# list somewhere inside it, grouped or filtered, at no depth the table
# spells. Every subscript and loop stays there until an item's own key.
EACH = "**"


@dataclass(frozen=True)
class Fact:
    name: str
    says: str                      # the security question it decides
    copy: str                      # the assistant-writable copy's file name
    keys: tuple = ()               # key paths in the copy; () means the whole file
    owner_source: str = ""         # the owner-private file
    reader: str = ""               # module:function, the one reader
    reader_files: tuple = ()       # the files that hold the reader and the two-copy rule
    loaders: tuple = ()            # (module, function, key path the result starts at)
    hints: tuple = ()              # local names that hold the copy's parsed content
    names: tuple = ()              # (module, attribute) that stands for the copy's path there
    # In the path expression that holds the file's name: joined to the
    # owner-private directory, or to the repository's own template
    # (`__file__`), so not the install's copy.
    private_markers: tuple = ("private_dir", "owner_path", ".ea-private", "private", "__file__")


FACTS = (
    Fact(name="owner.addresses",
         says="which mail addresses are the owner's own",
         copy="user-profile.json",
         keys=tuple((k,) for k in _PROFILE_ADDRESS_KEYS),
         owner_source="identity.json",
         reader="preprocessor/institution.py:owner_addresses",
         reader_files=("preprocessor/institution.py", "preprocessor/owner_identity.py"),
         loaders=(("institution", "profile", ()),),
         hints=("profile", "prof", "user_profile")),
    Fact(name="institution.domains",
         says="which mail domains are internal or related",
         copy="user-profile.json",
         keys=(("institution", "domains"), ("institution", "related_domains"),
               ("institution", "safety_rail_domain")),
         owner_source="identity.json",
         reader="preprocessor/institution.py:domains",
         reader_files=("preprocessor/institution.py", "preprocessor/owner_identity.py"),
         loaders=(("institution", "profile", ()), ("institution", "block", ("institution",))),
         hints=("profile", "prof", "user_profile")),
    Fact(name="owner.draft_account",
         says="which Gmail account the chat bot drafts and sends from when a card names none",
         copy="user-profile.json",
         keys=(("calendar_accounts",),),
         owner_source="identity.json",
         reader="preprocessor/institution.py:own_draft_gmail",
         reader_files=("preprocessor/institution.py", "preprocessor/owner_identity.py"),
         loaders=(("institution", "profile", ()),),
         hints=("profile", "prof", "user_profile")),
    Fact(name="switch.paused",
         says="whether the assistant is paused",
         copy="ea-config.json",
         keys=(("ea_enabled",),),
         owner_source="policy.json",
         reader="preprocessor/ea_config.py:is_ea_enabled",
         reader_files=("preprocessor/ea_config.py", "preprocessor/policy_switches.py"),
         loaders=(("ea_config", "load", ()), ("ea_config", "stored_config", ()))),
    Fact(name="switch.gates",
         says="which gates are open (drafting, guestless events, the closure hill climb, "
              "the admissions filter)",
         copy="ea-config.json",
         keys=(("drafting",), ("guestless_events",), ("closure", "hill_climb"),
               ("admissions_filter",)),
         owner_source="policy.json",
         reader="preprocessor/ea_config.py:owner_allows",
         reader_files=("preprocessor/ea_config.py", "preprocessor/policy_switches.py"),
         loaders=(("ea_config", "load", ()), ("ea_config", "stored_config", ()))),
    Fact(name="routing",
         says="which model reads which kind of mail",
         copy="ea-config.json",
         keys=(("routing",),),
         owner_source="routing.json",
         reader="preprocessor/ea_config.py:get_routing_source",
         reader_files=("preprocessor/ea_config.py",),
         loaders=(("ea_config", "load", ()), ("ea_config", "stored_config", ()))),
    Fact(name="chat.owner",
         says="whose chat actions count as the owner's, and where the chat is served",
         copy="ea-config.json",
         keys=(("chat",),),
         owner_source="chat.json",
         reader="preprocessor/ea_config.py:get_chat_source",
         reader_files=("preprocessor/ea_config.py",),
         loaders=(("ea_config", "load", ()), ("ea_config", "stored_config", ()))),
    Fact(name="autonomy.tiers",
         says="what the assistant may do without asking",
         copy="autonomy-tiers.json",
         owner_source="autonomy-tiers.json",
         reader="preprocessor/autonomy_tiers.py:load",
         reader_files=("preprocessor/autonomy_tiers.py",)),
    Fact(name="closure.policy",
         says="which evidence closes an item at once or without a card",
         copy="closure-policy.json",
         owner_source="closure-policy.json",
         reader="preprocessor/closure_policy.py:load",
         reader_files=("preprocessor/closure_policy.py",)),
    Fact(name="plugins.lock",
         says="which plugins the owner installed, at which content",
         copy="plugins.lock.json",
         owner_source="plugins.lock.json",
         reader="preprocessor/plugin_registry.py:read_lock",
         reader_files=("preprocessor/plugin_registry.py",)),
    Fact(name="plugins.policy",
         says="which plugin sources install without the owner's consent, and which never install",
         copy="ea-config.json",
         keys=(("plugins", "trusted_sources"), ("plugins", "blocked_sources")),
         owner_source="plugins-policy.json",
         reader="preprocessor/plugin_registry.py:install_policy",
         reader_files=("preprocessor/plugin_registry.py",),
         loaders=(("ea_config", "load", ()), ("ea_config", "stored_config", ()))),
    Fact(name="calendar.ea_managed",
         says="which calendar, in which Google account, the assistant may write with no button",
         copy="scheduling-preferences.json",
         keys=(("ea_managed_calendar", "calendar_id"), ("ea_managed_calendar", "email")),
         owner_source="calendars.json",
         reader="preprocessor/mail_mediation.py:ea_managed_calendar_id",
         reader_files=("preprocessor/mail_mediation.py", "preprocessor/google_calendar_client.py")),
    Fact(name="privacy.rules",
         says="which mail stays on the owner's machine",
         copy="privacy-rules-view.json",
         owner_source="privacy-rules.json",
         reader="preprocessor/privacy_rules.py:rules_data",
         reader_files=("preprocessor/privacy_rules.py",),
         names=(("privacy_rules", "view_path"), ("privacy_rules", "VIEW_FILE"))),
    Fact(name="owner.rules",
         says="which standing rules and settings are the owner's own, so a close may cite them",
         copy="preferences.json",
         keys=(("rules", ANY, "provenance"), ("settings", ANY, "provenance")),
         owner_source="owner-rules.json",
         reader="preprocessor/preferences.py:rule_provenance",
         reader_files=("preprocessor/preferences.py", "preprocessor/owner_rules.py"),
         loaders=(("preferences", "load", ()), ("preferences", "with_privacy", ()),
                  ("preferences", "select", ("rules", EACH)),
                  ("preferences", "add_rule", ("rules", ANY)), ("preferences", "retire_rule", ("rules", ANY)),
                  ("preferences", "set_setting", ("settings", ANY)),
                  ("preferences", "learn_setting", ("settings", ANY)))),
)

BY_NAME = {f.name: f for f in FACTS}

# Accepted reads of a copy outside the fact's reader: {file, fact, reason,
# lines}. `lines` holds the source line of each accepted read, whitespace
# collapsed. A read not listed fails; a listed line no read matches fails
# too, so the list only shrinks. `lines: None` accepts every read of that
# fact in the file: only for a step the owner runs by hand at a terminal
# whose job is to write the copy or to compare the two copies.
_SETUP = ("setup writes the copy from the answers the owner types at the terminal and "
          "hands the same answers to the owner's source")
_DOCTOR = "the doctor names the copy to check that it exists and to say where it differs from the owner's source"
_CORPUS = ("an offline study tool the owner runs by hand over his own mail; it labels a corpus "
           "and decides nothing in the install")
_NOTES = ("renders the assistant's own notes (CLAUDE.local.md) from the assistant's own "
          "files; what it prints is shown to the assistant and gates nothing")
EXCEPTIONS: tuple = (
    {"file": "preprocessor/ledger_sync.py", "fact": "autonomy.tiers",
     "reason": "an owner process reads the tiers through autonomy_tiers.owner_load; the copy's "
               "path is tested for existence only there, and read on the resident's side",
     "lines": ['AUTONOMY_FILE = EA_DIR / "config" / "autonomy-tiers.json"']},
    {"file": "preprocessor/letters_work.py", "fact": "autonomy.tiers",
     "reason": "the path is handed to autonomy_tiers.tier_of, which reads the owner's tiers in "
               "an owner process and this copy only in any other",
     "lines": ['return (autonomy_tiers.tier_of(task, EA_DIR / "config" / "autonomy-tiers.json")']},
    {"file": "preprocessor/persistence_digest.py", "fact": "autonomy.tiers",
     "reason": "the digest names the copy to report a change to it to the owner; it takes no "
               "tier from it",
     "lines": ['"{ea}/config/autonomy-tiers.json": ("per_contact_overrides", "tiers"),']},
    {"file": "preprocessor/role_vocabulary.py", "fact": "owner.addresses",
     "reason": "chooses which words the install shows (academic or general); no mail is kept, "
               "closed or sent on it",
     "lines": ['values = [prof.get("email")]']},
    {"file": "preprocessor/role_vocabulary.py", "fact": "institution.domains",
     "reason": "chooses which words the install shows (academic or general); no mail is kept, "
               "closed or sent on it",
     "lines": ['doms = inst.get("domains")', 'values.append(inst.get("safety_rail_domain"))']},
    {"file": "preprocessor/install_overlay.py", "fact": "owner.addresses", "reason": _NOTES,
     "lines": ['if profile.get("email"):', 'lines.append(f"- Work address: {profile[\'email\']}")',
               'gmail = [a for a in profile.get("gmail_accounts") or [] if isinstance(a, str)]']},
    {"file": "preprocessor/install_overlay.py", "fact": "owner.draft_account", "reason": _NOTES,
     "lines": ['cals = [a for a in profile.get("calendar_accounts") or [] if isinstance(a, str)]']},
    {"file": "ea-chat-bot.py", "fact": "owner.draft_account",
     "reason": "lists the calendars by name in the prompt text the assistant reads; no draft or "
               "send takes an account from it",
     "lines": ['for cal in profile.get("calendar_accounts") or []:']},
    {"file": "preprocessor/chatbot/event_cards.py", "fact": "owner.draft_account",
     "reason": "matches the calendar a staged event names to an account for the Create card; the "
               "event is made only on the owner's click and no mail account is taken from it",
     "lines": ['for cal in profile.get("calendar_accounts") or []:']},
    {"file": "preprocessor/install_overlay.py", "fact": "chat.owner", "reason": _NOTES,
     "lines": ['chat = cfg.get("chat") if isinstance(cfg.get("chat"), dict) else {}']},
    {"file": "scripts/build_closure_corpus.py", "fact": "owner.addresses", "reason": _CORPUS,
     "lines": None},
    {"file": "scripts/build_closure_corpus.py", "fact": "institution.domains", "reason": _CORPUS,
     "lines": None},
    {"file": "preprocessor/sched_agent.py", "fact": "calendar.ea_managed",
     "reason": "the account goes on a create request for the EA-Managed calendar; the mediator checks "
               "the calendar id against the owner's file, and the account only picks which of the "
               "owner's sign-ins makes the write",
     "lines": ['return str((cfg.get("ea_managed_calendar") or {}).get("email") or "")']},
    {"file": "scripts/ea-doctor.py", "fact": "calendar.ea_managed", "reason": _DOCTOR, "lines": None},
    {"file": "scripts/ea-doctor.py", "fact": "autonomy.tiers", "reason": _DOCTOR, "lines": None},
    {"file": "scripts/ea-doctor.py", "fact": "chat.owner", "reason": _DOCTOR, "lines": None},
    {"file": "scripts/install/install_plan.py", "fact": "chat.owner",
     "reason": "the install plan shows the owner both chat blocks and which one applies; the "
               "owner's process still reads only the owner's",
     "lines": None},
    {"file": "scripts/install/setup_accounts.py", "fact": "owner.addresses", "reason": _SETUP,
     "lines": None},
    {"file": "scripts/install/user_init.py", "fact": "chat.owner", "reason": _SETUP, "lines": None},
    {"file": "scripts/install/user_init.py", "fact": "switch.gates", "reason": _SETUP, "lines": None},
)


@dataclass(frozen=True)
class Read:
    file: str
    line: int
    fact: str
    code: str

    @property
    def key(self) -> tuple:
        return (self.file, self.fact, self.code)

    def render(self) -> str:
        f = BY_NAME[self.fact]
        return (f"{self.file}:{self.line}: {self.fact}: a second read of {f.copy} for "
                f"{f.says}; use {f.reader}")


# ── the scan ──────────────────────────────────────────────────────────

# A local name that holds the copy's path or its text, not yet parsed.
_FILE = ("<file>",)


def _parses(callee: str) -> bool:
    low = callee.lower()
    return "json" in low or "load" in low


_COPIES = frozenset({"dict", "deepcopy", "copy"})
# Calls that build a path, test it or read its text: what they return still
# names the file and is not yet its parsed content.
_PATH_ONLY = frozenset({
    "Path", "PurePath", "PosixPath", "str", "open", "join", "joinpath", "expanduser", "resolve",
    "abspath", "realpath", "normpath", "fspath", "dirname", "basename", "with_name", "with_suffix",
    "as_posix", "exists", "lexists", "is_file", "isfile", "is_dir", "stat", "lstat", "getmtime",
    "getsize", "read", "read_text", "read_bytes", "strip", "decode", "encode", "format"})
_KEYED = frozenset({"get", "pop", "setdefault"})


def _strings(node) -> list[str]:
    return [n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def _names(node) -> set[str]:
    out = set()
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            out.add(n.id)
        elif isinstance(n, ast.Attribute):
            out.add(n.attr)
    return out


def _is_file_string(s: str, copy: str) -> bool:
    return s == copy or s.endswith("/" + copy)


def _module_of(expr, aliases: dict) -> str | None:
    """The module an attribute's receiver names: an imported name, a lazy
    import function (`_ea_config()`), or `_mod("ea_config")`."""
    if isinstance(expr, ast.Name):
        return aliases.get(expr.id)
    if isinstance(expr, ast.Call):
        if expr.args and isinstance(expr.args[0], ast.Constant) and isinstance(expr.args[0].value, str):
            return expr.args[0].value.rsplit(".", 1)[-1]
        name = bl._callee(expr.func).strip("_")
        return name or None
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


class _Module:
    def __init__(self, rel: str, tree: ast.Module):
        self.rel = rel
        self.tree = tree
        self.aliases: dict[str, str] = {}        # local name -> module stem
        self.imported: dict[str, tuple] = {}     # local name -> (module stem, function)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    stem = a.name.rsplit(".", 1)[-1]
                    self.aliases[a.asname or a.name.split(".", 1)[0]] = stem
            elif isinstance(node, ast.ImportFrom):
                mod = (node.module or "").rsplit(".", 1)[-1]
                for a in node.names:
                    self.aliases.setdefault(a.asname or a.name, a.name)
                    if mod:
                        self.imported[a.asname or a.name] = (mod, a.name)
        self.stem = Path(rel).stem


def _file_names(m: _Module, copy: str) -> set:
    """The module-level names whose value names the copy's file."""
    consts: set[str] = set()
    changed = True
    while changed:
        changed = False
        for node in m.tree.body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = [t.id for t in targets if isinstance(t, ast.Name)]
            if not names or set(names) <= consts:
                continue
            if (any(_is_file_string(s, copy) for s in _strings(node.value))
                    or _names(node.value) & consts):
                consts.update(names)
                changed = True
    return consts


class _Scan:
    """One module against one fact."""

    def __init__(self, m: _Module, fact: Fact, lines: list[str]):
        self.m, self.fact, self.lines = m, fact, lines
        self.consts = _file_names(m, fact.copy)
        # What this module's own functions return from the copy: {function:
        # key path}, filled as their return statements are seen.
        self.returns: dict[str, tuple] = {}
        self.reads: list[Read] = []
        self._seen: set = set()
        self.leaves = {k[-1] for k in fact.keys}
        # Only a fact whose keys sit in list items or under any key has its
        # values followed into loops and subscripts with no constant key.
        self.deep = any(ANY in k for k in fact.keys)
        self._file_nodes: dict[int, tuple] = {}
        # What this module's own calls hand to its functions: {(function,
        # parameter): key path}, filled as the calls are seen.
        self.handed: dict[tuple, tuple] = {}
        self.params: dict[str, list] = {}
        for fn in ast.walk(m.tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = fn.args
                self.params.setdefault(fn.name, [x.arg for x in a.posonlyargs + a.args])

    # a value's place in the copy: a key path, or None when it is not from it
    def path(self, node, env: dict):
        f = self.fact
        if isinstance(node, ast.Await):
            return self.path(node.value, env)
        if isinstance(node, ast.NamedExpr):
            p = self._bind(node.target, node.value, env)
            return None if p == _FILE else p
        if isinstance(node, ast.Name):
            got = env.get(node.id)
            return None if got == _FILE else got
        if isinstance(node, ast.BoolOp):
            for v in node.values:
                p = self.path(v, env)
                if p is not None:
                    return p
            return None
        if isinstance(node, ast.IfExp):
            for v in (node.body, node.orelse):
                p = self.path(v, env)
                if p is not None:
                    return p
            return None
        if isinstance(node, ast.Subscript):
            base = self.path(node.value, env)
            key = bl._const_str(node.slice)
            if base is not None and base[-1:] == (EACH,):
                return self._keyed(base, key)
            if base is not None and key is not None:
                return base + (key,)
            if base is not None and self.deep and not isinstance(node.slice, ast.Slice):
                return base + (ANY,)
            return None
        if isinstance(node, ast.Call):
            callee = bl._callee(node.func)
            if isinstance(node.func, ast.Attribute):
                if callee in _KEYED and node.args:
                    base = self.path(node.func.value, env)
                    key = bl._const_str(node.args[0])
                    if base is not None and base[-1:] == (EACH,):
                        return self._keyed(base, key)
                    if base is not None and key is not None:
                        return base + (key,)
                    if base is not None and self.deep:
                        return base + (ANY,)
                if callee == "values" and self.deep and not node.args:
                    base = self.path(node.func.value, env)
                    if base is not None:
                        return self._item(base)
                mod = _module_of(node.func.value, self.m.aliases)
                for lmod, lfn, start in f.loaders:
                    if callee == lfn and mod == lmod:
                        return tuple(start)
            elif isinstance(node.func, ast.Name):
                got = self.m.imported.get(callee)
                for lmod, lfn, start in f.loaders:
                    if got == (lmod, lfn) or (self.m.stem == lmod and callee == lfn):
                        return tuple(start)
                if callee in self.returns:
                    return self.returns[callee]
            handed = list(node.args) + [k.value for k in node.keywords]
            if callee not in _PATH_ONLY and any(self._names_file(a, env) for a in handed):
                # json.loads(path.read_text()), json.load(fh), _read(path):
                # any call handed the file gives back what it holds
                return ()
            if (callee in _COPIES or _parses(callee)) and node.args:
                return self.path(node.args[0], env)   # json.loads(text) of a value already from it
        return None

    def _keyed(self, base: tuple, key) -> tuple:
        """A key of a value that holds the items somewhere (EACH): an
        item's own key the fact names is that key of any one item; any
        other key, constant or not, is still somewhere in the same value."""
        return base[:-1] + (ANY, key) if key in self.leaves else base

    @staticmethod
    def _item(base: tuple) -> tuple:
        """Any one item of the value at `base`."""
        return base if base[-1:] == (EACH,) else base + (ANY,)

    def _bind(self, target, value, env: dict):
        """Bind an assignment's names to the place of its value in the
        copy; returns the value's place (a key path, _FILE or None)."""
        if isinstance(target, (ast.Tuple, ast.List)):
            if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(target.elts):
                for t, v in zip(target.elts, value.elts):
                    self._bind(t, v, env)
                return None
            p = self._place(value, env)
            for t in target.elts:
                self._set(t.value if isinstance(t, ast.Starred) else t, p, env)
            return p
        p = self._place(value, env)
        self._set(target, p, env)
        return p

    def _place(self, value, env: dict):
        p = self.path(value, env)
        if p is None and self.fact.keys and self._names_file(value, env):
            p = _FILE   # the copy's path or text, parsed later
        return p

    def _set(self, target, p, env: dict) -> None:
        if isinstance(target, ast.Name):
            if p is not None:
                env[target.id] = p
            elif target.id not in self.fact.hints:
                env.pop(target.id, None)

    def _names_file(self, node, env: dict | None = None) -> bool:
        got = self._file_nodes.get(id(node))
        if got is None:
            got = (any(_is_file_string(s, self.fact.copy) for s in _strings(node)), _names(node))
            self._file_nodes[id(node)] = got
        literal, names = got
        if literal or names & self.consts:
            return True
        return bool(env) and any(env.get(n) == _FILE for n in names)

    def _bind_each(self, target, iterable, env: dict) -> None:
        """`for target in iterable`: the target is any one item of a value
        from the copy; `for k, v in x.items()` gives v."""
        if not self.deep:
            return
        if (isinstance(iterable, ast.Call) and isinstance(iterable.func, ast.Attribute)
                and iterable.func.attr == "items" and not iterable.args):
            base = self.path(iterable.func.value, env)
            if base is not None and isinstance(target, (ast.Tuple, ast.List)) and len(target.elts) == 2:
                self._set(target.elts[1], self._item(base), env)
            return
        if (isinstance(iterable, ast.Call) and isinstance(iterable.func, ast.Attribute)
                and iterable.func.attr == "values" and not iterable.args):
            each = self.path(iterable, env)      # path() gives `.values()` its ANY
            if each is not None and isinstance(target, ast.Name):
                self._set(target, each, env)
            return
        if (isinstance(iterable, ast.Call) and bl._callee(iterable.func) in ("enumerate", "sorted", "reversed", "list")
                and iterable.args):
            inner = self.path(iterable.args[0], env)
            if inner is not None:
                if bl._callee(iterable.func) == "enumerate":
                    if isinstance(target, (ast.Tuple, ast.List)) and len(target.elts) == 2:
                        self._set(target.elts[1], self._item(inner), env)
                else:
                    self._set(target, self._item(inner), env)
            return
        base = self.path(iterable, env)
        if base is not None and isinstance(target, ast.Name):
            self._set(target, self._item(base), env)

    def _bind_lambdas(self, call: ast.Call, env: dict) -> None:
        """`filter(lambda r: ..., rules)`, `sorted(rules, key=lambda r: ...)`:
        a lambda handed to a call beside a value from the copy is called
        with any one item of it."""
        handed = list(call.args) + [k.value for k in call.keywords]
        lambdas = [a for a in handed if isinstance(a, ast.Lambda) and a.args.args]
        if not lambdas:
            return
        for other in handed:
            if isinstance(other, ast.Lambda):
                continue
            if self.path(other, env) is not None:
                for lam in lambdas:
                    self._bind_each(ast.Name(id=lam.args.args[0].arg, ctx=ast.Store()), other, env)
                return

    def _report(self, node) -> None:
        line = getattr(node, "lineno", 0)
        code = bl._norm(self.lines[line - 1]) if 0 < line <= len(self.lines) else ""
        key = (line, self.fact.name)
        if key not in self._seen:
            self._seen.add(key)
            self.reads.append(Read(self.m.rel, line, self.fact.name, code))

    @staticmethod
    def _last_key(n) -> str | None:
        """The constant key of `x.get("k")` or `x["k"]`, else None."""
        if isinstance(n, ast.Subscript):
            return bl._const_str(n.slice)
        if (isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and n.func.attr in _KEYED and n.args):
            return bl._const_str(n.args[0])
        return None

    def _note_handed(self, call: ast.Call, env: dict) -> None:
        """A call of one of this module's functions with a value from the
        copy: that function's parameter holds the same value."""
        if not isinstance(call.func, ast.Name) or call.func.id not in self.params:
            return
        names = self.params[call.func.id]
        pairs = list(zip(names, call.args)) + [(k.arg, k.value) for k in call.keywords if k.arg]
        for name, value in pairs:
            p = self.path(value, env)
            if p is not None:
                self.handed.setdefault((call.func.id, name), p)

    def _check_expr(self, node, env: dict) -> None:
        keys = set(self.fact.keys)
        parents = {}
        if not keys:
            for par in ast.walk(node):
                for child in ast.iter_child_nodes(par):
                    parents[id(child)] = par
        if self.deep:
            # a comprehension binds its names before its element reads them,
            # and a lambda's parameter is bound by the call it is handed to
            for n in ast.walk(node):
                if isinstance(n, ast.comprehension):
                    self._bind_each(n.target, n.iter, env)
                elif isinstance(n, ast.Call):
                    self._bind_lambdas(n, env)
        named = {attr: mod for mod, attr in self.fact.names} if not keys else {}
        for n in ast.walk(node):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                continue
            if isinstance(n, ast.Call):
                self._note_handed(n, env)
            if keys:
                if self._last_key(n) in self.leaves and self.path(n, env) in keys:
                    self._report(n)
            elif isinstance(n, ast.Constant) and isinstance(n.value, str) \
                    and _is_file_string(n.value, self.fact.copy) \
                    and not self._private_expr(self._path_expr(n, parents)):
                self._report(n)
            elif named and self._stands_for_copy(n, named) \
                    and not self._private_expr(self._path_expr(n, parents)):
                self._report(n)

    def _stands_for_copy(self, n, named: dict) -> bool:
        """`privacy_rules.view_path`, `_privacy_rules().VIEW_FILE`, or the
        same name imported by itself: another module's name for the copy."""
        if isinstance(n, ast.Attribute):
            return named.get(n.attr) is not None and _module_of(n.value, self.m.aliases) == named[n.attr]
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            return self.m.imported.get(n.id) in {(mod, attr) for attr, mod in named.items()}
        return False

    def _path_expr(self, const, parents: dict):
        """The path expression a file-name constant sits in: the joins, the
        f-string, the path-building calls and the methods called on the
        path, up to the first call that takes the path as an argument."""
        node = const
        while True:
            par = parents.get(id(node))
            if isinstance(par, (ast.BinOp, ast.JoinedStr, ast.FormattedValue, ast.Attribute)):
                node = par
                continue
            if isinstance(par, ast.Call):
                callee = bl._callee(par.func)
                if par.func is node or callee in _PATH_ONLY \
                        or any(mark in callee for mark in self.fact.private_markers):
                    node = par
                    continue
            return node

    def _private_expr(self, expr) -> bool:
        """A path expression that joins the name to the owner-private
        directory (or to the repository's own template)."""
        marks = self.fact.private_markers
        return (any(mark in n for n in _names(expr) for mark in marks)
                or any(mark in s for s in _strings(expr) for mark in marks))

    def _own_exprs(self, st) -> list:
        """The expressions a statement holds itself, not its nested blocks."""
        out = []
        for name, value in ast.iter_fields(st):
            if name in ("body", "orelse", "finalbody", "handlers", "cases"):
                continue
            for v in value if isinstance(value, list) else [value]:
                if isinstance(v, ast.AST):
                    out.append(v)
        return out

    @staticmethod
    def _bare_name(st) -> bool:
        """NAME = "file.json": a bare name, no place yet."""
        return isinstance(st, (ast.Assign, ast.AnnAssign)) and bl._const_str(st.value) is not None

    def block(self, stmts: list, env: dict, resident: bool = False) -> None:
        aliases = bl.predicate_aliases(bl._assignments(stmts, {})) if stmts else {}

        def visit(st, res):
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.function(st, env, res)
                return
            if isinstance(st, ast.ClassDef):
                self.block(st.body, dict(env), res)
                return
            if isinstance(st, (ast.Assign, ast.AnnAssign)) and st.value is not None:
                targets = st.targets if isinstance(st, ast.Assign) else [st.target]
                for t in targets:
                    self._bind(t, st.value, env)
            elif isinstance(st, (ast.With, ast.AsyncWith)):
                # `with open(path) as fh`: fh is the file
                for item in st.items:
                    if item.optional_vars is not None:
                        self._bind(item.optional_vars, item.context_expr, env)
            elif isinstance(st, (ast.For, ast.AsyncFor)):
                self._bind_each(st.target, st.iter, env)
            # a walrus anywhere in the statement binds before its uses
            for e in self._own_exprs(st):
                for n in ast.walk(e):
                    if isinstance(n, ast.NamedExpr):
                        self._bind(n.target, n.value, env)
            if res:
                return
            if self.fact.keys or not self._bare_name(st):
                for e in self._own_exprs(st):
                    self._check_expr(e, env)

        bl.visit_blocks(stmts, resident, visit, aliases)

    def _note_returns(self, fn, env: dict) -> None:
        for n in ast.walk(fn):
            if isinstance(n, ast.Return) and n.value is not None:
                p = self.path(n.value, env)
                if p is not None:
                    self.returns.setdefault(fn.name, p)

    def function(self, fn, outer: dict, resident: bool) -> None:
        env = dict(outer)
        args = fn.args
        for a in args.posonlyargs + args.args + args.kwonlyargs:
            env.pop(a.arg, None)
            if a.arg in self.fact.hints:
                env[a.arg] = ()
            elif (fn.name, a.arg) in self.handed:
                env[a.arg] = self.handed[(fn.name, a.arg)]
        self.block(fn.body, env, resident)
        self._note_returns(fn, env)

    def run(self) -> list[Read]:
        for _ in range(5):   # until the calls and returns hand on nothing new
            before = (len(self.handed), len(self.returns))
            self.reads, self._seen = [], set()
            self.block(self.m.tree.body, {}, False)
            if (len(self.handed), len(self.returns)) == before:
                break
        return self.reads


def owner_code(files: list[str]) -> list[str]:
    """The Python files that can run in an owner process."""
    out = []
    for rel in files:
        if not rel.endswith(".py") or rel.startswith("tests/") or "/tests/" in rel:
            continue
        if rel in bl.RESIDENT_MODULES or rel in bl.HELPER_FILES or rel.startswith("scripts/owner_facts_lint"):
            continue
        if any(part in bl.SKIP_DIRS for part in Path(rel).parts):
            continue
        out.append(rel)
    return out


def lint_sources(sources: dict[str, str], facts=FACTS) -> tuple[list[Read], list[str]]:
    reads: list[Read] = []
    errors: list[str] = []
    for rel in sorted(sources):
        text = sources[rel]
        if not any(f.copy in text for f in facts) and not any(
                lfn in text for f in facts for _, lfn, _ in f.loaders) and not any(
                h in text for f in facts for h in f.hints) and not any(
                attr in text for f in facts for _, attr in f.names):
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError as e:
            errors.append(f"{rel}: {e}")
            continue
        m = _Module(rel, tree)
        lines = text.splitlines()
        for f in facts:
            if rel in f.reader_files:
                continue
            if f.keys:
                if not any(f'"{k[-1]}"' in text or f"'{k[-1]}'" in text for k in f.keys):
                    continue
            elif f.copy not in text and not any(attr in text for _, attr in f.names):
                continue
            reads.extend(_Scan(m, f, lines).run())
    reads.sort(key=lambda r: (r.file, r.line, r.fact))
    return reads, errors


def lint(root: Path = REPO) -> tuple[list[Read], list[str]]:
    sources = {}
    for rel in owner_code(bl.repo_files(root)):
        text = bl._read(root, rel)
        if text is not None:
            sources[rel] = text
    return lint_sources(sources)


def compare(reads: list[Read], exceptions=None) -> tuple[list[Read], list[tuple]]:
    """(reads no exception accepts, exception lines no read matches)."""
    exceptions = EXCEPTIONS if exceptions is None else exceptions
    left: dict[tuple, int] = {}
    whole: dict[tuple, int] = {}
    for e in exceptions:
        if e["lines"] is None:
            whole[(e["file"], e["fact"])] = 0
            continue
        for line in e["lines"]:
            k = (e["file"], e["fact"], line)
            left[k] = left.get(k, 0) + 1
    new = []
    for r in reads:
        if (r.file, r.fact) in whole:
            whole[(r.file, r.fact)] += 1
        elif left.get(r.key, 0) > 0:
            left[r.key] -= 1
        else:
            new.append(r)
    stale = sorted(k for k, n in left.items() for _ in range(n))
    stale += sorted((f, fact, "(every read in the file)") for (f, fact), n in whole.items() if not n)
    return new, stale


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--table", action="store_true")
    args = ap.parse_args(argv)
    if args.table:
        for f in FACTS:
            keys = ", ".join(".".join(k) for k in f.keys) or "the whole file"
            print(f"{f.name}: {f.says}\n  copy: {f.copy} ({keys})\n"
                  f"  owner source: {f.owner_source}\n  reader: {f.reader}")
        return 0
    reads, errors = lint()
    for e in errors:
        print(f"owner_facts_lint: {e}", file=sys.stderr)
    new, stale = compare(reads)
    for r in (reads if args.all else new):
        print(r.render() + f"\n    {r.code}")
    for file, fact, line in stale:
        print(f"{file}: {fact}: an accepted line no read matches any more: {line}")
    return 1 if (new or stale or errors) else 0


if __name__ == "__main__":
    raise SystemExit(main())
