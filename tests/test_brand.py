"""brand.py: the names a person meets (docs/brand.md).

Five strings with the engine's default in config/brand.json. Each value is
checked, and a refused or missing one falls back for that key alone. An
owner process reads the install's own file in the owner-private directory;
any other process reads the copy the owner keeps in the EA tree and never
opens a file in the owner-private directory. botcore's names take the
brand through the EA's chat package. Made-up names only.
"""
import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "botcore"))

import brand  # noqa: E402
import owner_trust  # noqa: E402
import resident_io  # noqa: E402
from botcore.chat import names  # noqa: E402
import bot_source  # noqa: E402  (the bot's source, its parts included)

MARLOW = {"product": "Marlow", "assistant": "Marlow", "engine": "Tacitus",
          "tagline": "Your week, sorted.", "home_url": "https://marlow.example.test/"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A scratch EA tree and owner-private directory, no EA_BRAND_FILE, a
    process that is not the owner's, and a fresh brand."""
    ea, priv = tmp_path / "ea", tmp_path / "private"
    (ea / "config").mkdir(parents=True)
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.delenv(brand.ENV_FILE, raising=False)
    monkeypatch.setattr(brand, "_owner", lambda: False)
    monkeypatch.setattr(resident_io, "_owner_check", lambda: False)  # the scratch tree is written directly
    brand.reset()
    yield ea, priv
    brand.reset()


def _write(path: Path, doc, mode: int = 0o600) -> Path:
    path.write_text(json.dumps(doc) if not isinstance(doc, str) else doc)
    path.chmod(mode)
    return path


# -- the default ------------------------------------------------------------

def test_the_repository_default_is_the_engine_s_own_names(env):
    doc = json.loads(brand.REPO_DEFAULT.read_text())
    assert doc["_doc"] and {k: doc[k] for k in brand.KEYS} == brand.DEFAULT.as_dict()
    assert brand.check(doc) == (brand.DEFAULT.as_dict(), [])
    assert brand.load() == brand.DEFAULT
    assert (brand.product(), brand.assistant(), brand.engine()) == ("Tacitus",) * 3
    assert brand.powered_by() == "" and brand.home_url().startswith("https://")


def test_a_missing_repository_default_still_gives_the_engine_s_names(env, monkeypatch, tmp_path):
    monkeypatch.setattr(brand, "REPO_DEFAULT", tmp_path / "gone.json")
    assert brand.load() == brand.DEFAULT


# -- the checks -------------------------------------------------------------

@pytest.mark.parametrize("name", ["Marlow", "Zoë", "O'Neil Desk", "R2-D2", "St. Clair", "M", "A" * 24])
def test_a_name_of_letters_digits_and_marks_passes(name):
    assert brand.check_name(name) == name and names.valid(name) == name


@pytest.mark.parametrize("name", ["", " Marlow", "1Marlow", "-Marlow", "A" * 25, "Mar<b>low", "Mar&low",
                                  "Mar‮low", "Mar\nlow", "Mar\tlow", "Mar_low", "Mar/low", None, 7,
                                  ["Marlow"]])
def test_a_name_with_anything_else_is_refused(name):
    assert brand.check_name(name) is None and names.valid(name) is None


def test_a_decomposed_letter_is_taken_in_its_composed_form():
    assert brand.check_name("Zoë") == "Zoë"


@pytest.mark.parametrize("line", ["Your week, sorted.", "Mail & meetings: handled!", "x" * 80])
def test_a_plain_tagline_passes(line):
    assert brand.check_tagline(line) == line


@pytest.mark.parametrize("line", ["", "   ", "x" * 81, "<script>", "a > b", "tab\there", "new\nline",
                                  "bidi‮turn", None])
def test_a_tagline_with_brackets_or_control_characters_is_refused(line):
    assert brand.check_tagline(line) is None


@pytest.mark.parametrize("url", ["https://marlow.example.test/", "https://marlow.example.test:8443/a/b?c=d#e"])
def test_an_https_home_page_passes(url):
    assert brand.check_url(url) == url


@pytest.mark.parametrize("url", ["http://marlow.example.test/", "javascript:alert(1)", "https://", "https:///x",
                                 "https://user:pw@marlow.example.test/", "https://user@marlow.example.test/",
                                 "https://marlow.example.test/a b", 'https://marlow.example.test/"x',
                                 "https://marlow.example.test/<x>", "https://bücher.example.test/",
                                 "https://marlow.example.test/" + "a" * 200, "", None])
def test_any_other_home_page_is_refused(url):
    assert brand.check_url(url) is None


# -- where it comes from ------------------------------------------------------

def test_the_copy_in_the_ea_tree_gives_a_process_that_is_not_the_owner_s_its_names(env):
    ea, _priv = env
    _write(ea / "config" / "brand.json", MARLOW, 0o664)
    b = brand.load()
    assert b.as_dict() == MARLOW
    assert b.powered_by() == "Powered by Tacitus"
    assert brand.load() is b, "read once and kept"


def test_a_missing_key_takes_the_default_key_by_key(env):
    ea, _priv = env
    _write(ea / "config" / "brand.json", {"_doc": "made up", "assistant": "Marlow"}, 0o664)
    assert brand.load().as_dict() == {**brand.DEFAULT.as_dict(), "assistant": "Marlow"}
    assert brand.powered_by() == "", "the product still goes by the engine's name"


def test_a_refused_value_falls_back_alone_and_is_logged_once(env, capsys):
    ea, _priv = env
    _write(ea / "config" / "brand.json", {**MARLOW, "assistant": "<img src=x>", "home_url": "http://x.test/"},
           0o664)
    b = brand.load()
    assert (b.product, b.assistant, b.home_url) == ("Marlow", "Tacitus", brand.DEFAULT.home_url)
    err = capsys.readouterr().err
    assert err.count("assistant in") == 1 and err.count("home_url in") == 1
    brand._CACHE.clear()  # read again, the warnings kept
    brand.load()
    assert "assistant in" not in capsys.readouterr().err, "once per process"


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '"Marlow"'])
def test_a_broken_file_gives_the_default_and_never_raises(env, text, capsys):
    ea, _priv = env
    _write(ea / "config" / "brand.json", text, 0o664)
    assert brand.load() == brand.DEFAULT
    assert "is not used" in capsys.readouterr().err


def test_ea_brand_file_comes_before_the_copy(env, tmp_path, monkeypatch):
    ea, _priv = env
    _write(ea / "config" / "brand.json", {"product": "Copywell"}, 0o664)
    named = _write(tmp_path / "install-brand.json", MARLOW)
    monkeypatch.setenv(brand.ENV_FILE, str(named))
    assert brand.load().product == "Marlow"
    brand.reset()
    monkeypatch.setenv(brand.ENV_FILE, str(tmp_path / "missing.json"))
    assert brand.load() == brand.DEFAULT, "a named file that is gone gives the default, not the copy"


def test_ea_brand_file_is_no_setting_the_resident_can_give_an_owner_process():
    assert brand.ENV_FILE not in owner_trust.DOTENV_SETTING_KEYS
    assert brand.ENV_FILE not in owner_trust.SECRET_KEYS


def test_an_owner_process_reads_the_private_file_and_never_the_copy(env, monkeypatch):
    ea, priv = env
    monkeypatch.setattr(brand, "_owner", lambda: True)
    _write(ea / "config" / "brand.json", {"product": "Copywell", "assistant": "Copywell"}, 0o664)
    assert brand.load() == brand.DEFAULT, "no private file: the default, whatever the copy says"
    brand.reset()
    _write(priv / "brand.json", MARLOW)
    assert brand.load().as_dict() == MARLOW


def test_an_owner_process_refuses_a_private_file_another_user_may_write(env, monkeypatch, capsys):
    _ea, priv = env
    monkeypatch.setattr(brand, "_owner", lambda: True)
    _write(priv / "brand.json", MARLOW, 0o666)
    assert brand.load() == brand.DEFAULT
    assert "writable by" in capsys.readouterr().err


# -- the resident never opens the owner-private file ------------------------

RESIDENT_RUN = textwrap.dedent("""
    import json, os, sys
    sys.path.insert(0, sys.argv[1])
    import brand
    brand._owner = lambda: False
    priv = os.path.realpath(os.environ["EA_PRIVATE_DIR"])
    opened = []
    def hook(event, args):
        if event == "open" and args and isinstance(args[0], (str, bytes)):
            path = os.fsdecode(args[0])
            if os.path.realpath(path).startswith(priv):
                opened.append(path)
    sys.addaudithook(hook)
    print(json.dumps({"brand": brand.load().as_dict(), "opened": opened}))
""")


def _resident(env_over: dict, tmp_path) -> dict:
    script = tmp_path / "resident_run.py"
    script.write_text(RESIDENT_RUN)
    out = subprocess.run([sys.executable, str(script), str(ROOT / "preprocessor")],
                         env={**os.environ, **env_over}, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_a_resident_process_never_opens_the_owner_private_file(env, tmp_path):
    ea, priv = env
    _write(priv / "brand.json", MARLOW)
    got = _resident({}, tmp_path)
    assert got == {"brand": brand.DEFAULT.as_dict(), "opened": []}
    # Named by EA_BRAND_FILE, it is still not opened: the copy in the EA tree is read instead.
    _write(ea / "config" / "brand.json", {"assistant": "Copywell"}, 0o664)
    got = _resident({brand.ENV_FILE: str(priv / "brand.json")}, tmp_path)
    assert got["opened"] == [] and got["brand"]["assistant"] == "Copywell"
    assert got["brand"]["product"] == "Tacitus"


# -- the copy the owner keeps -------------------------------------------------

def test_the_owner_keeps_the_copy_in_step(env, monkeypatch):
    ea, priv = env
    copy = ea / "config" / "brand.json"
    assert brand.sync_view() is False, "a process that is not the owner's writes nothing"
    monkeypatch.setattr(brand, "_owner", lambda: True)
    assert brand.sync_view() is False and not copy.exists(), "the default needs no copy"
    _write(copy, json.loads(brand.REPO_DEFAULT.read_text()), 0o664)
    assert brand.sync_view() is False, "the template the install copied says the same names"
    _write(priv / "brand.json", MARLOW)
    brand.reset()
    assert brand.sync_view() is True
    doc = json.loads(copy.read_text())
    assert {k: doc[k] for k in brand.KEYS} == MARLOW and "does nothing" in doc["_doc"]
    assert brand.sync_view() is False, "in step: nothing to rewrite"
    copy.write_text(json.dumps({**MARLOW, "assistant": "Copywell"}))
    assert brand.sync_view() is True and json.loads(copy.read_text())["assistant"] == "Marlow"
    # The resident reads the copy as the owner wrote it.
    monkeypatch.setattr(brand, "_owner", lambda: False)
    brand.reset()
    assert brand.load().as_dict() == MARLOW


def test_the_bot_keeps_the_copy_with_the_other_copies():
    src = (ROOT / "preprocessor" / "owner_staged.py").read_text()
    assert '("autonomy_tiers", "privacy_rules", "brand", "role_vocabulary", "packs")' in src
    assert "_brand.sync_view()" in bot_source.text()


# -- the CLI ----------------------------------------------------------------------

def test_check_names_each_refused_value(env, tmp_path, capsys):
    good = _write(tmp_path / "good.json", MARLOW)
    assert brand.main(["check", str(good)]) == 0
    bad = _write(tmp_path / "bad.json", {**MARLOW, "product": "<Marlow>"})
    assert brand.main(["check", str(bad)]) == 1
    assert "refused: product" in capsys.readouterr().out


def test_install_writes_the_private_file_for_the_owner_only(env, tmp_path, monkeypatch, capsys):
    _ea, priv = env
    src = _write(tmp_path / "front.json", MARLOW)
    assert brand.main(["install", str(src)]) == 2 and not (priv / "brand.json").exists()
    monkeypatch.setattr(brand, "_owner", lambda: True)
    bad = _write(tmp_path / "bad.json", {**MARLOW, "home_url": "http://x.test/"})
    assert brand.main(["install", str(bad)]) == 1 and not (priv / "brand.json").exists()
    assert brand.main(["install", str(src)]) == 0
    assert json.loads((priv / "brand.json").read_text()) == MARLOW
    assert (priv / "brand.json").stat().st_mode & 0o777 == 0o600
    assert brand.load().as_dict() == MARLOW


def test_show_prints_the_names_and_the_powered_by_line(env, capsys):
    ea, _priv = env
    _write(ea / "config" / "brand.json", MARLOW, 0o664)
    assert brand.main(["show", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {**MARLOW, "powered_by": "Powered by Tacitus"}


# -- botcore's names ----------------------------------------------------------------

def test_botcore_names_take_a_source_and_fall_back_name_by_name():
    saved = list(names._source)
    try:
        names.use(None)
        assert names.current() == {"product": "Tacitus", "assistant": "Tacitus", "engine": "Tacitus"}
        assert names.powered_by() == ""
        names.use(lambda: {"product": "Marlow", "assistant": "<b>x</b>"})
        assert names.current() == {"product": "Marlow", "assistant": "Tacitus", "engine": "Tacitus"}
        assert names.powered_by() == "Powered by Tacitus"
        names.use(lambda: 1 / 0)
        assert names.product() == "Tacitus"
    finally:
        names._source[:] = saved


def test_the_ea_s_chat_package_gives_botcore_the_brand(env):
    ea, _priv = env
    _write(ea / "config" / "brand.json", MARLOW, 0o664)
    saved = list(names._source)
    try:
        import chat  # noqa: F401  (installs the source)
        assert names.current() == {"product": "Marlow", "assistant": "Marlow", "engine": "Tacitus"}
    finally:
        names._source[:] = saved
