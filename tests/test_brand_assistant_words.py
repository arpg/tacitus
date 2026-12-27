"""The assistant's name in the setup, the first-week questions and the chat
lines comes from the brand (docs/brand.md), never "the EA".

Each case runs in a process of its own, under the engine's default brand
and under a made-up brand whose assistant is "Marlow" (EA_BRAND_FILE), so
a module that builds its text at import sees that brand. The setup page's
phases (Q.describe), the terminal's questions (user_init.ask_phase, its
input stubbed), the onboarding bank (onboarding.load_bank) and a sample of
chat lines, card lines and push titles each name the brand's assistant and
hold no visible "the EA". A static check keeps "the EA" out of the string
literals of the files this covers, a few on purpose aside. Made-up names
only.
"""
from __future__ import annotations

import ast
import io
import json
import os
import re
import subprocess
import sys
import textwrap
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MARLOW = {"product": "Marlow", "assistant": "Marlow", "engine": "Tacitus"}

# "the EA" as the assistant: not the EA channel, the EA tree or the EA user,
# and not the EA-Managed calendar or the EA Hold category.
PERSONA = re.compile(r"\b[Tt]he EA\b(?! channel| tree| user|-Managed)|\bEA (?:is|System|Bot)\b|"
                     r"\{assistant\}")

RUN = textwrap.dedent(r"""
    import contextlib, io, json, sys
    from pathlib import Path
    root, tmp = Path(sys.argv[1]), Path(sys.argv[2])
    sys.path[:0] = [str(root / "scripts" / "install"), str(root / "preprocessor"), str(root)]
    out = {}

    # -- the setup page and the terminal ------------------------------------
    import setup_questions as Q
    import user_init
    page = []
    for profile in ("reviewer", "assistant", "collaborator"):
        for chat in ("web", "slack"):
            ctx = {"profile": profile, "chat": chat, "acknowledged": False, "ex": {},
                   "private_dir": str(tmp / "priv")}
            page.append(Q.describe(ctx))
    out["page"] = page

    replies = {"Full name": "Pat Example", "Primary work email": "pat@example.edu",
               "Have you read the notice": "y", "Graph auth method": "skip"}
    asked = []

    def read(display):
        asked.append(display)
        return next((v for k, v in replies.items() if display.lstrip("\n").startswith(k)), "")
    user_init._read = read
    user_init.ANSWERS = None
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        for ph in Q.PHASES:
            ctx = {"profile": "collaborator", "chat": "slack", "acknowledged": False, "ex": {},
                   "private_dir": str(tmp / "priv")}
            user_init.print_intro(ph["id"], ctx)
            user_init.ask_phase(ph["id"], ctx)
    out["terminal"] = printed.getvalue() + "\n".join(asked)

    # -- the first-week questions -------------------------------------------
    import onboarding
    out["onboarding"] = onboarding.load_bank()

    # -- chat lines, card lines, push titles --------------------------------
    import ast, brand, types
    # the bot and its parts (preprocessor/chatbot/, docs/dev/bot-split.md)
    bot = [root / "ea-chat-bot.py", *sorted((root / "preprocessor" / "chatbot").glob("*.py"))]
    tree = ast.Module(body=[n for f in bot for n in ast.parse(f.read_text()).body], type_ignores=[])
    keep = [n for n in tree.body
            if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "_ROOM_PICKER_FOOTER" for t in n.targets)
            or isinstance(n, ast.FunctionDef) and n.name == "_login_lost_message"]
    ns = {"_brand": brand, "CLAUDE_BIN": "claude"}
    sys.modules["preprocessor.chatbot.model_signin"] = types.SimpleNamespace(_model_signin_app=lambda: True)
    exec(compile(ast.Module(body=keep, type_ignores=[]), "ea-chat-bot.py", "exec"), ns)
    import app_home, claude_usage, doc_write, google_signin, mail_links, owner_trust
    import persistence_digest, publish_gate, push_notify
    out["chat"] = {
        "room picker": ns["_ROOM_PICKER_FOOTER"],
        "offline": ns["_login_lost_message"]().split(":")[0],
        "push title": push_notify.title_for("morning-briefing"),
        "drive done": google_signin.SERVICES["drive"]["done"],
        "usage": claude_usage.format_usage_report({"age_s": 60, "source": "saved"}),
        "redirect": mail_links.redirect_warning(["https://www.google.com/url?q=https://example.test"]),
        "persistence": persistence_digest.render(
            {"changed": [], "added": ["/e/plugins/x/run.py"], "removed": []}, {},
            {"/e/plugins/x/run.py": {"kind": "file", "size": 3}}, "/h", "/e").split("\n")[0],
        "publish": publish_gate._reach_line({"repo": "pat/site", "visibility": "public"}),
        "ask modal": app_home.ask_modal()["title"]["text"],
        "author": doc_write.default_author(tmp / "no-ea"),
        "poll name": owner_trust._help("name")[0],
    }
    print(json.dumps(out))
""")


def _run(tmp_path, doc: dict | None) -> dict:
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700, exist_ok=True)
    (tmp_path / "ea" / "config").mkdir(parents=True, exist_ok=True)
    # the academic pack asks every first-week question there is (packs.py)
    (tmp_path / "ea" / "config" / "pack-choice.json").write_text('{"pack": "academic"}')
    env = {**os.environ, "EA_DIR": str(tmp_path / "ea"), "EA_PRIVATE_DIR": str(priv)}
    env.pop("EA_BRAND_FILE", None)
    if doc is not None:
        brand_file = tmp_path / "brand.json"
        brand_file.write_text(json.dumps(doc))
        brand_file.chmod(0o600)
        env["EA_BRAND_FILE"] = str(brand_file)
    script = tmp_path / "run.py"
    script.write_text(RUN)
    run = subprocess.run([sys.executable, str(script), str(ROOT), str(tmp_path)], env=env,
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-3000:]
    return json.loads(run.stdout.strip().splitlines()[-1])


def _texts(value):
    """Every string in a JSON value, keys aside."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _texts(v)
    elif isinstance(value, list):
        for v in value:
            yield from _texts(v)


def _persona(value) -> list[str]:
    return [t[:160] for t in _texts(value) if PERSONA.search(t)]


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    return {"default": _run(tmp_path_factory.mktemp("default"), None),
            "marlow": _run(tmp_path_factory.mktemp("marlow"), MARLOW)}


@pytest.mark.parametrize("brand", ["default", "marlow"])
def test_the_setup_page_names_the_assistant_and_never_the_ea(runs, brand):
    page = runs[brand]["page"]
    assert not _persona(page), _persona(page)
    name = "Tacitus" if brand == "default" else "Marlow"
    texts = list(_texts(page))
    assert sum(name in t for t in texts) > 40
    whys = {ph["id"]: ph["why"] for ph in page[-1]}
    assert whys["identity"].startswith(f"{name} writes and files under your name.")
    if brand == "marlow":
        # The Microsoft sign-in app is the engine's, and the notice is the
        # README's paragraph word for word, about the software itself.
        assert not [t for t in texts if "Tacitus" in t and "Tacitus app" not in t
                    and not t.startswith("Tacitus is not an ordinary program.")]


@pytest.mark.parametrize("brand", ["default", "marlow"])
def test_the_terminal_names_the_assistant_and_never_the_ea(runs, brand):
    text = runs[brand]["terminal"]
    assert not PERSONA.search(text), [ln for ln in text.splitlines() if PERSONA.search(ln)]
    name = "Tacitus" if brand == "default" else "Marlow"
    assert f"{name} reads your entire inbox on each run." in text
    assert f"Slack channel ID for {name} (C..., or 'skip')" in text


def test_the_tiers_read_in_plain_words_beside_their_keys(runs):
    autonomy = next(ph for ph in runs["default"]["page"][-1] if ph["id"] == "autonomy")
    intro = " ".join(autonomy["intro"])
    for words, key in (("ask first", "ASK-FIRST"), ("do it and tell me", "DO-AND-TELL"),
                       ("do it quietly", "FIRE-AND-FORGET")):
        assert f"{words} ({key})" in intro
    assert "Slack" not in intro and "in the chat" in intro
    tier = next(q for q in autonomy["questions"] if q["key"] == "tier-draft-email-response")
    assert tier["choices"] == [{"value": "ask-first", "label": "ask first (ask-first)"},
                               {"value": "do-and-tell", "label": "do it and tell me (do-and-tell)"},
                               {"value": "fire-and-forget", "label": "do it quietly (fire-and-forget)"}]


def test_a_tier_is_answered_by_its_words_or_its_key():
    sys.path.insert(0, str(ROOT / "scripts" / "install"))
    import setup_questions as Q
    q = next(q for q in Q.phase("autonomy")["questions"] if q["key"] == "tier-draft-email-response")
    assert Q.typed(q, "do it quietly") == "fire-and-forget"
    assert Q.typed(q, "do-and-tell") == "do-and-tell"
    assert Q.problem(q, "do it now")


@pytest.mark.parametrize("brand", ["default", "marlow"])
def test_the_first_week_questions_name_the_assistant(runs, brand):
    bank = runs[brand]["onboarding"]
    assert not _persona(bank), _persona(bank)
    name = "Tacitus" if brand == "default" else "Marlow"
    asked = {q["id"]: q["question"] for q in bank}
    assert asked["skip-lists"] == f"Which newsletters or mailing lists should {name} skip entirely?"
    assert sum(name in q for q in asked.values()) == 6
    assert "the assistant see?" in asked["applicant-mail"]


@pytest.mark.parametrize("brand", ["default", "marlow"])
def test_chat_lines_cards_and_push_titles_name_the_assistant(runs, brand):
    chat = runs[brand]["chat"]
    assert not _persona(chat), _persona(chat)
    name = "Tacitus" if brand == "default" else "Marlow"
    assert chat["room picker"].startswith(f"Create hands this thread to {name}, who registers")
    assert chat["offline"] == f"{name} is offline"
    assert chat["push title"] == f"{name}: Morning briefing"
    assert chat["drive done"] == f"{name} can now open the Google Docs your mail links to."
    assert f"_From {name}'s last Claude run," in chat["usage"]
    assert f"Tell {name} to replace it before you send." in chat["redirect"]
    assert chat["persistence"].startswith(f":mag: *{name} persistence watch*")
    assert chat["publish"].endswith(f"in github.json, which {name} can edit.")
    assert chat["ask modal"] == f"Ask {name}"
    assert chat["author"] == name
    assert chat["poll name"] == f"the only name {name} may put on a Doodle or When2Meet poll"


# -- no "the EA" left in the covered files ----------------------------------

COVERED = ["scripts/install/setup_questions.py", "preprocessor/onboarding.py", "preprocessor/app_home.py",
           "preprocessor/claude_usage.py", "preprocessor/doc_review.py", "preprocessor/doc_write.py",
           "preprocessor/google_signin.py", "preprocessor/mail_links.py", "preprocessor/persistence_digest.py",
           "preprocessor/project_rename.py", "preprocessor/publish_gate.py", "preprocessor/push_notify.py",
           "ea-chat-bot.py",
           # the bot's parts (docs/dev/bot-split.md)
           *sorted(str(p.relative_to(ROOT)) for p in (ROOT / "preprocessor" / "chatbot").glob("*.py"))]
# Lines that keep "the EA" on purpose: what only the model reads (a prompt),
# a log line or a startup failure on stderr.
ON_PURPOSE = ("You are the EA agent", "direct message with the EA", "Layer 1 of the EA security model",
              "The EA bot must run in a PRIVATE channel")


def _literals(path: Path):
    src = path.read_text(encoding="utf-8")
    docs = set()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Expr) and isinstance(getattr(node, "value", None), ast.Constant) \
                and isinstance(node.value.value, str):
            docs.update(range(node.lineno, node.end_lineno + 1))
    lines = src.splitlines()
    kinds = {tokenize.STRING, getattr(tokenize, "FSTRING_MIDDLE", -1)}
    for t in tokenize.generate_tokens(io.StringIO(src).readline):
        if t.type in kinds and re.search(r"\b[Tt]he EA\b(?! channel| tree| user|-Managed)", t.string) \
                and t.start[0] not in docs:
            yield t.start[0], lines[t.start[0] - 1]


@pytest.mark.parametrize("rel", COVERED)
def test_no_covered_string_says_the_ea_where_a_person_reads_it(rel):
    left = [f"{rel}:{n}: {line.strip()}" for n, line in _literals(ROOT / rel)
            if not any(a in line for a in ON_PURPOSE)]
    assert not left, "take the name from brand.py (docs/brand.md):\n" + "\n".join(left)


def test_the_onboarding_bank_says_the_ea_nowhere():
    doc = json.loads((ROOT / "config" / "onboarding-questions.json").read_text())
    for q in doc["questions"]:
        for field in ("topic", "question", "why", "example"):
            assert not re.search(r"\b[Tt]he EA\b(?!-Managed)", q[field]), (q["id"], field)
