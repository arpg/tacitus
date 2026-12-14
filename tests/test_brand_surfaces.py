"""The brand on the surfaces a person meets (docs/brand.md).

The web front end sends the names in /api/me and, when the product has a
name of its own, writes the app's web manifest with it and signs that file
with the app's; the files under webui/ stay the same. With the engine's
default brand nothing changes: no branded manifest, the same signed files.

End to end, a brand of product and assistant "Marlow" given by
EA_BRAND_FILE reaches the served app, a push title, a status light line, a
Home line, the chat bot's strings and the install overlay, and no surface
covered here names the engine but the powered-by line. Made-up names only.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import textwrap
import tokenize
import ast
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "botcore"))

pytest.importorskip("cryptography")

from botcore.chat import names  # noqa: E402
from botcore.chat import web_frontend as wf  # noqa: E402
from botcore.chat.web_frontend import WebFrontend  # noqa: E402

WEBUI = ROOT / "botcore" / "botcore" / "chat" / "webui"
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
MARLOW = {"product": "Marlow", "assistant": "Marlow", "engine": "Tacitus"}


def _web(tmp_path) -> WebFrontend:
    root = tmp_path / "webui"
    root.mkdir(exist_ok=True)
    (root / "index.html").write_text("<!doctype html><title>t</title>")
    (root / "manifest.webmanifest").write_bytes((WEBUI / "manifest.webmanifest").read_bytes())
    f = WebFrontend({"port": 0, "public_url": "https://host.example.test/chat"},
                    store_path=tmp_path / "priv" / "webchat.sqlite", webui_dir=root, trusted_config=True)
    f.poll_s = f.pair_delay_s = 0.02
    return f


def _get(f, path, owner=False):
    h = {"Cookie": f"ea_web={f.pair_token()}"} if owner else {}
    try:
        with NO_PROXY.open(urllib.request.Request(f.url + path, headers=h), timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        with e:
            return e.code, e.headers, e.read()


@pytest.fixture
def named():
    """botcore's names from a test's own source, put back after."""
    saved = list(names._source)

    def use(doc):
        names.use(lambda: doc)
    yield use
    names._source[:] = saved


def test_the_default_brand_changes_nothing_the_app_is_served(tmp_path, named):
    named({"product": "Tacitus", "assistant": "Tacitus", "engine": "Tacitus"})
    f = _web(tmp_path)
    f.start()
    try:
        me = json.loads(_get(f, "/api/me", owner=True)[2])
        assert me["brand"] == {**dict.fromkeys(("product", "assistant", "engine"), "Tacitus"),
                               "powered_by": "", "manifest": None}
        assert set(f.bundle.files) == {"index.html", "manifest.webmanifest", "headers.json"}
        assert f.written_files() == {} and f.brand_manifest() is None
        assert _get(f, f"/{wf.BRAND_MANIFEST}")[0] == 404
    finally:
        f.stop()


def test_a_product_name_of_its_own_gets_a_signed_web_manifest(tmp_path, named):
    named(MARLOW)
    f = _web(tmp_path)
    static = (tmp_path / "webui" / "manifest.webmanifest").read_bytes()
    f.start()
    try:
        me = json.loads(_get(f, "/api/me", owner=True)[2])
        assert me["brand"] == {**MARLOW, "powered_by": "Powered by Tacitus", "manifest": wf.BRAND_MANIFEST}
        status, h, body = _get(f, f"/{wf.BRAND_MANIFEST}")
        assert status == 200 and h["Content-Type"] == "application/manifest+json"
        doc = json.loads(body)
        assert (doc["name"], doc["short_name"]) == ("Marlow", "Marlow")
        assert doc["start_url"] == json.loads(static)["start_url"] and doc["icons"] == json.loads(static)["icons"]
        # Signed with the app's files, and served to a phone off the tailnet as signed.
        assert f.bundle.files[wf.BRAND_MANIFEST] == hashlib.sha256(body).hexdigest()
        status, h, app_copy = _get(f, f"/api/app/{wf.BRAND_MANIFEST}", owner=True)
        assert status == 200 and app_copy == body and h["Content-Type"] == "application/manifest+json"
        # The app's own files are the same bytes on every install.
        assert _get(f, "/manifest.webmanifest")[2] == static
        assert f.bundle.files["manifest.webmanifest"] == hashlib.sha256(static).hexdigest()
    finally:
        f.stop()


def test_without_a_signing_the_web_manifest_is_still_served(tmp_path, named, monkeypatch):
    named(MARLOW)
    monkeypatch.setattr(wf.relay_crypto, "AVAILABLE", False)
    f = _web(tmp_path)
    f.start()
    try:
        assert f.bundle is None
        status, _h, body = _get(f, f"/{wf.BRAND_MANIFEST}")
        assert status == 200 and json.loads(body)["name"] == "Marlow"
    finally:
        f.stop()


def test_a_bundle_refuses_a_written_file_it_cannot_name(tmp_path):
    from botcore.chat import relay_crypto, web_bundle
    (tmp_path / "index.html").write_text("x")
    key = relay_crypto.signing_keypair()[0]
    for bad in ("headers.json", "manifest.sig.json", "../x", "a b"):
        with pytest.raises(ValueError):
            web_bundle.Bundle(tmp_path, key, None, {bad: b"{}"})
    (tmp_path / "brand.webmanifest").write_text("on disk")
    b = web_bundle.Bundle(tmp_path, key, None, {"brand.webmanifest": b"{}"})
    assert b.written["brand.webmanifest"] == b"{}" and "brand.webmanifest" in b.skipped
    assert b.changes() == []


# -- end to end ---------------------------------------------------------------

E2E = textwrap.dedent(r"""
    import ast, dataclasses, json, sys, urllib.request
    from pathlib import Path
    root = Path(sys.argv[1])
    sys.path[:0] = [str(root / "preprocessor"), str(root)]
    import brand
    import chat  # gives botcore the brand
    from chat.web_frontend import WebFrontend
    from botcore.chat import thread_state, web_push, web_push_policy as wpp, names
    import case_surface, commute, home_deeper, home_items, home_screen, install_overlay, model_routing
    import status_light

    out = {"brand": brand.load().as_dict(), "names": names.current()}

    # The served app.
    priv = Path(sys.argv[2])
    fe = WebFrontend({"port": 0, "public_url": "https://host.example.test/chat"},
                     store_path=priv / "webchat.sqlite", webui_dir=root / "botcore/botcore/chat/webui",
                     trusted_config=True)
    fe.start()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        def get(path, owner=False):
            h = {"Cookie": "ea_web=" + fe.pair_token()} if owner else {}
            with opener.open(urllib.request.Request(fe.url + path, headers=h), timeout=10) as r:
                return r.read()
        out["me"] = json.loads(get("/api/me", owner=True))["brand"]
        out["manifest"] = json.loads(get("/brand.webmanifest"))
        out["signed"] = sorted(fe.bundle.files) if fe.bundle else []
    finally:
        fe.stop()

    # A push title, as the bot's own push for a notice in Action requests.
    class Store:
        def channel(self, c): return {"kind": "dm", "name": "dm"}
        def nudge_ids(self, c, k): return set()
        def thread_origin(self, c, k): return "notice"
    row = {"author": wpp.BOT, "kind": "message", "text": "A card waits for your tap.", "channel": "dm",
           "thread_key": "t1", "id": "m1", "seq": 1}
    out["push"] = wpp.message_push(Store(), row, wpp.Settings.from_config({})).title
    out["status"] = status_light.SENTINEL_WORDS["service_active"][1:4]
    out["home"] = [home_items.NOTE_STARTED, home_screen.NOTE_WORKING]
    # The chat bot's strings: its own assignments and its parts'
    # (preprocessor/chatbot/), run here.
    bot = [root / "ea-chat-bot.py", *sorted((root / "preprocessor" / "chatbot").glob("*.py"))]
    body = [n for f in bot for n in ast.parse(f.read_text()).body if isinstance(n, ast.Assign)
            and any(getattr(t, "id", "") in ("_WEB_CHANNEL_NAMES", "HOLD_SAID") for t in n.targets)]
    ns = {"_brand": brand}
    exec(compile(ast.Module(body=body, type_ignores=[]), "ea-chat-bot.py", "exec"), ns)
    out["bot"] = [ns["_WEB_CHANNEL_NAMES"]["main"], ns["HOLD_SAID"]]
    out["overlay"] = "\n".join(install_overlay._chat_section({"chat": {"frontend": "web"}}, {}))

    # Every string a covered module keeps at import, nested ones too.
    def strings(v, seen):
        if id(v) in seen:
            return
        seen.add(id(v))
        if isinstance(v, str):
            yield v
        elif isinstance(v, dict):
            for x in list(v.keys()) + list(v.values()):
                yield from strings(x, seen)
        elif isinstance(v, (list, tuple, set, frozenset)):
            for x in v:
                yield from strings(x, seen)
        elif dataclasses.is_dataclass(v) and not isinstance(v, type):
            for f in dataclasses.fields(v):
                yield from strings(getattr(v, f.name), seen)
    mods = [case_surface, commute, home_deeper, home_items, home_screen, model_routing, status_light,
            thread_state, wpp, web_push]
    import chat.web_frontend as wfm
    left = []
    for m in mods + [wfm]:
        for k, v in vars(m).items():
            if k.startswith("__") or callable(v) and not isinstance(v, (dict, list, tuple)):
                continue
            left += [f"{m.__name__}.{k}: {s[:80]}" for s in strings(v, set()) if "Tacitus" in s]
    left += [f"WebFrontend.PROMPT_STRINGS: {s[:80]}" for s in strings(WebFrontend.PROMPT_STRINGS, set())
             if "Tacitus" in s]
    out["left"] = left
    print(json.dumps(out))
""")

# Strings that name the engine on purpose: a header, the HTTP server's name,
# the engine itself, a word list that also holds the engine's name.
ENGINE_ON_PURPOSE = ("X-Tacitus-Relay", "chat.web_frontend.ENGINE", "names.ENGINE", "home_deeper._ALWAYS",
                     "Tacitus is the engine underneath")


def test_a_marlow_brand_reaches_every_surface_and_leaves_no_tacitus(tmp_path):
    brand_file = tmp_path / "marlow.json"
    brand_file.write_text(json.dumps({**MARLOW, "tagline": "Your week, sorted.",
                                      "home_url": "https://marlow.example.test/"}))
    brand_file.chmod(0o600)
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    (tmp_path / "ea" / "config").mkdir(parents=True)
    script = tmp_path / "e2e.py"
    script.write_text(E2E)
    env = {**os.environ, "EA_BRAND_FILE": str(brand_file), "EA_DIR": str(tmp_path / "ea"),
           "EA_PRIVATE_DIR": str(priv)}
    run = subprocess.run([sys.executable, str(script), str(ROOT), str(priv)], env=env, capture_output=True,
                         text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-3000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    assert out["names"] == MARLOW and out["brand"]["product"] == "Marlow"
    assert out["me"] == {**MARLOW, "powered_by": "Powered by Tacitus", "manifest": "brand.webmanifest"}
    assert (out["manifest"]["name"], out["manifest"]["short_name"]) == ("Marlow", "Marlow")
    assert "brand.webmanifest" in out["signed"]
    assert out["push"] == "Marlow"
    assert out["status"] == ["Marlow stopped", "Marlow stopped running on its computer.",
                             "Marlow needs to be started again on its computer. If someone set Marlow up "
                             "for you, ask them."]
    assert out["home"] == ["Marlow is working on it.", "Marlow is working on your note."]
    assert out["bot"] == ["Ask Marlow", "Not done. Marlow holds it for a week, or until something changes."]
    assert "Ask Marlow in the app" in out["overlay"]
    assert "The user knows you as Marlow, and the app as Marlow." in out["overlay"]
    left = [s for s in out["left"] if not any(p in s for p in ENGINE_ON_PURPOSE)]
    assert not left, left


# Covered files whose every string literal (docstrings aside) that names the
# engine is one of these: what a person never reads as the assistant's name
# (a header, a log line, the engine's folder, a line only the model reads).
COVERED = ["preprocessor/status_light.py", "preprocessor/home_items.py", "preprocessor/home_screen.py",
           "preprocessor/home_deeper.py", "preprocessor/case_surface.py", "preprocessor/commute.py",
           "preprocessor/model_routing.py", "preprocessor/install_overlay.py",
           "botcore/botcore/chat/thread_state.py", "botcore/botcore/chat/web_frontend.py",
           "botcore/botcore/chat/web_push_policy.py", "botcore/botcore/chat/web_push.py", "ea-chat-bot.py",
           # the bot's parts (docs/dev/bot-split.md)
           *sorted(f"preprocessor/chatbot/{p.name}" for p in (ROOT / "preprocessor" / "chatbot").glob("*.py"))]
ALLOWED_LITERALS = ("X-Tacitus-Relay", '"Tacitus", "OK", "Outlook"', "log.warning(", 'server_version = "Tacitus"',
                    'b"<title>Tacitus</title>', "in the Tacitus folder on the computer", "is the engine underneath",
                    "Tacitus puts a line at its top", "What Tacitus holds on it")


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
        if t.type in kinds and "Tacitus" in t.string and t.start[0] not in docs:
            yield t.start[0], lines[t.start[0] - 1]


@pytest.mark.parametrize("rel", COVERED)
def test_no_covered_string_names_the_engine_where_a_person_reads_the_assistant(rel):
    left = [f"{rel}:{n}: {line.strip()}" for n, line in _literals(ROOT / rel)
            if not any(a in line for a in ALLOWED_LITERALS)]
    assert not left, "take the name from brand.py (docs/brand.md):\n" + "\n".join(left)


def test_no_app_string_names_the_engine():
    """app.js names the engine only as ENGINE, in identifiers and in
    comments; every text takes B.product or B.assistant."""
    src = (WEBUI / "app.js").read_text(encoding="utf-8")
    code = []
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith(("//", "/*", "*")):
            continue
        code.append(line.split(" // ")[0])
    left = [line.strip() for line in code if "Tacitus" in line.replace("TacitusWorker", "")
            .replace("X-Tacitus-", "").replace("const ENGINE = 'Tacitus';", "")
            .replace("const KIND_NAMES = { main: 'Ask Tacitus',", "")]
    assert not left, left
