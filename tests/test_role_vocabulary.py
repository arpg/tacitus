"""role_vocabulary: the source order, the key-by-key fallback, the checks
on a bad file, the academic install that keeps its words (byte for byte),
the neutral default with no academic word, and the one-time adopt step."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
import role_vocabulary as rv  # noqa: E402
import prompt_logic  # noqa: E402

SNAPSHOT = REPO / "tests" / "role_vocabulary_snapshot.py"
BEFORE = REPO / "tests" / "fixtures" / "role_vocabulary_academic_before.json"

ACADEMIC_PROFILE = {
    "name": "Pat Quill",
    "email": "pat.quill@hollowmere.edu",
    "department": "Hydrology",
    "university": "Hollowmere University",
    "institution": {"name": "Hollowmere University", "domains": ["hollowmere.edu"],
                    "safety_rail_domain": "hollowmere.edu"},
}
STUDIO_PROFILE = {
    "name": "Dana Reyes",
    "email": "dana@quillstudio.example.com",
    "institution": {"name": "Quill Studio", "domains": ["quillstudio.example.com"]},
}
BANNED = ["professor", "faculty", "grant", "nsf", "nih", "student", "manuscript",
          "reviewer", "dean"]


def _tree(tmp_path: Path, profile: dict | None = None, vocab=None, name="ea") -> Path:
    base = tmp_path / name
    (base / "config").mkdir(parents=True)
    (base / "state").mkdir()
    if profile is not None:
        (base / "config" / "user-profile.json").write_text(json.dumps(profile))
    if vocab is not None:
        text = vocab if isinstance(vocab, str) else json.dumps(vocab)
        (base / "config" / rv.FILE_NAME).write_text(text)
    return base


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(rv, "_WARNED", set())
    monkeypatch.setattr(rv, "_CACHE", {})


# ── the shipped files ────────────────────────────────────────────────

def test_the_shipped_default_is_the_builtin_neutral_set():
    doc = json.loads(rv.DEFAULT_FILE.read_text())
    assert {k: v for k, v in doc.items() if not k.startswith("_")} == rv.BUILTIN


def test_every_shipped_file_passes_its_checks():
    for path in (rv.DEFAULT_FILE, rv.ACADEMIC_FILE, rv.EARLIER_FILE):
        _, problems = rv.validate(json.loads(path.read_text()))
        assert problems == [], (path, problems)


def test_no_installer_copies_the_default_into_an_install():
    # setup.sh and the Docker image copy the regular files at the top of
    # config/; the default is read in place from the general pack.
    assert not (REPO / "config" / rv.FILE_NAME).exists()
    assert rv.DEFAULT_FILE.parent == REPO / "packs" / "general"


# ── source order and fallback ────────────────────────────────────────

def test_no_file_and_no_academic_profile_reads_the_default(tmp_path):
    base = _tree(tmp_path, STUDIO_PROFILE)
    vocab, src = rv.resolve(base)
    assert src == "default"
    assert vocab == rv.BUILTIN


def test_the_install_file_replaces_the_keys_it_sets_and_no_others(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE,
                 {"_doc": "mine", "domains": ["gigs", "admin", "personal"],
                  "topics": {"bookings": "a request to book a lesson."}})
    vocab, src = rv.resolve(base)
    assert src == "install"
    assert vocab["domains"] == ["gigs", "admin", "personal"]
    assert vocab["topics"] == {"bookings": "a request to book a lesson."}
    # an academic profile does not bring the academic words in past a file
    assert vocab["mail_owner"] == rv.BUILTIN["mail_owner"]
    assert vocab["grant_keywords"] == []


def test_an_academic_profile_with_no_file_reads_the_academic_words(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    vocab, src = rv.resolve(base)
    assert src == "academic-earlier"
    academic = json.loads(rv.ACADEMIC_FILE.read_text())
    earlier = json.loads(rv.EARLIER_FILE.read_text())
    for key in ("mail_owner", "domains", "topics", "grant_keywords", "confirmation_senders"):
        assert vocab[key] == academic[key]
    assert vocab["style_rules"] == earlier["style_rules"]


def test_the_vocabulary_follows_ea_dir_and_a_changed_file(tmp_path, monkeypatch):
    base = _tree(tmp_path, STUDIO_PROFILE)
    monkeypatch.setenv("EA_DIR", str(base))
    assert rv.domains() == tuple(rv.BUILTIN["domains"])
    (base / "config" / rv.FILE_NAME).write_text(json.dumps({"domains": ["one", "two"]}))
    assert rv.domains() == ("one", "two")


def test_a_bad_key_falls_back_alone_and_is_logged_once(tmp_path, capsys):
    base = _tree(tmp_path, None, {"domains": ["fyi", "work"], "mail_owner": "a coach's"})
    for _ in range(3):
        rv._CACHE.clear()
        vocab = rv.load(base)
    assert vocab["domains"] == rv.BUILTIN["domains"]
    assert vocab["mail_owner"] == "a coach's"
    err = capsys.readouterr().err
    assert err.count("domains") == 1 and "left out" in err


@pytest.mark.parametrize("text, why", [
    ("{not json", "not valid JSON"),
    ('["a", "list"]', "is not a JSON object"),
    (json.dumps({"style_rules": ["x" * 900]}), "longer than 800"),
])
def test_a_bad_file_falls_back_and_never_raises(tmp_path, capsys, text, why):
    base = _tree(tmp_path, ACADEMIC_PROFILE, text)
    vocab, src = rv.resolve(base)
    assert src == "install"
    assert vocab["domains"] == rv.BUILTIN["domains"]
    assert why in capsys.readouterr().err


def test_a_file_too_large_is_left_out(tmp_path, capsys):
    base = _tree(tmp_path, None, json.dumps({"mail_owner": "a coach's", "pad": "x" * rv.MAX_FILE_BYTES}))
    assert rv.load(base)["mail_owner"] == rv.BUILTIN["mail_owner"]
    assert "larger than" in capsys.readouterr().err


def test_a_link_at_the_name_is_not_followed(tmp_path, capsys):
    base = _tree(tmp_path, STUDIO_PROFILE)
    other = tmp_path / "elsewhere.json"
    other.write_text(json.dumps({"mail_owner": "someone else's"}))
    (base / "config" / rv.FILE_NAME).symlink_to(other)
    assert rv.load(base)["mail_owner"] == rv.BUILTIN["mail_owner"]
    assert "is a link" in capsys.readouterr().err


@pytest.mark.parametrize("doc", [
    {"confirmation_senders": ["@a.io"]},             # too short: matches far too much
    {"confirmation_senders": ["noreply"]},           # no domain
    {"grant_keywords": ["(a+)+$"]},                  # a pattern, not text
    {"topics": {"work": "clashes with a domain word"}},
    {"topics": {"Bad Tag": "x"}},
    {"domains": ["solo"]},
    {"automated_sender_domains": ["not a host"]},
    {"automated_subjects": ["Mixed Case"]},
    {"mail_owner": "two\nlines"},
    {"unknown_key": 1},
])
def test_each_check_refuses_its_bad_value(doc):
    clean, problems = rv.validate(doc)
    assert problems and not clean, (doc, clean)


def test_topics_are_checked_against_the_domains_of_the_same_file():
    clean, problems = rv.validate({"domains": ["gigs", "admin"], "topics": {"work": "ok here."}})
    assert problems == [] and clean["topics"] == {"work": "ok here."}


@pytest.mark.parametrize("value, academic", [
    ("pat@hollowmere.edu", True), ("hollowmere.edu", True), ("pat@dept.hollowmere.edu", True),
    ("kit@ox-fen.ac.uk", True), ("kit@marsh.edu.au", True),
    ("you@example.edu", False), ("kit@cs.example.edu", False), ("dana@gmail.com", False),
    ("kit@edu.com", False), ("", False), (None, False),
])
def test_the_academic_signal(tmp_path, value, academic):
    base = _tree(tmp_path, {"email": value})
    assert rv.academic_signal(base) is academic


def test_the_signal_reads_the_institution_domains(tmp_path):
    base = _tree(tmp_path, {"email": "dana@gmail.com",
                            "institution": {"domains": ["fenwick.edu"]}})
    assert rv.academic_signal(base)


# ── the house style ──────────────────────────────────────────────────

def test_the_install_lines_go_before_the_last_rule():
    text = prompt_logic.house_style(["Sign off with first name only."])
    lines = text.splitlines()
    assert lines[0].startswith("=== HOUSE STYLE")
    assert lines[-1] == "=== END HOUSE STYLE ==="
    i = lines.index("- Sign off with first name only.")
    assert lines[i + 1].startswith("- Cut anything the recipient already knows")
    assert "em-dash" in text and "style_profiles.py" in text


# ── byte for byte: an academic install keeps every prompt and list ───

def _snapshot(base: Path, private: Path | None = None) -> dict:
    """The snapshot as a resident lane builds it, or with `private` as an
    owner process does, its own file in that owner-private directory."""
    env = dict(os.environ, EA_DIR=str(base))
    argv = [sys.executable, str(SNAPSHOT), "--tree", str(REPO)]
    if private is not None:
        env["EA_PRIVATE_DIR"] = str(private)
        argv.append("--owner")
    p = subprocess.run(argv, capture_output=True, text=True, timeout=120, env=env, cwd=str(REPO))
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout)


def _same_as_before(got: dict) -> None:
    want = json.loads(BEFORE.read_text())
    assert set(got) == set(want)
    for key in want:
        assert got[key] == want[key], key


def test_an_academic_install_with_no_file_builds_what_it_built_before(tmp_path):
    _same_as_before(_snapshot(_tree(tmp_path, ACADEMIC_PROFILE)))


def test_an_academic_install_after_adopt_builds_what_it_built_before(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    assert rv.adopt(base)["written"]
    assert rv.resolve(base)[1] == "install"
    _same_as_before(_snapshot(base))


def test_the_neutral_default_carries_no_academic_word(tmp_path):
    snap = _snapshot(_tree(tmp_path, STUDIO_PROFILE))
    text = "\n".join([snap["tagger_prompt"], snap["style_rules"],
                      json.dumps(snap["tagger_domains"]), json.dumps(snap["tagger_topics"]),
                      json.dumps(snap["confirmation_senders"]),
                      json.dumps(list(rv.BUILTIN.values()))])  # the words, not the key names
    found = [w for w in BANNED if re.search(rf"\b{w}", text, re.IGNORECASE)]
    assert found == [], found
    assert snap["grant_keywords"] == [] and snap["grant_pattern"] is None
    assert snap["tagger_prompt"].startswith("You label the user's email")


def test_the_neutral_prompt_without_profile_uses_the_neutral_fallback(tmp_path):
    snap = _snapshot(_tree(tmp_path, None))
    assert rv.BUILTIN["profile_fallback"] in snap["tagger_prompt"]
    assert not re.search(r"\bprofessor", snap["tagger_prompt"], re.IGNORECASE)


# ── adopt: once, never over a file ───────────────────────────────────

def test_adopt_writes_once_and_is_idempotent(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    first = rv.adopt(base)
    path = base / "config" / rv.FILE_NAME
    assert first["written"] and path.exists()
    text = path.read_bytes()
    second = rv.adopt(base)
    assert not second["written"] and second["why"] == "the install has its own file"
    assert path.read_bytes() == text
    doc = json.loads(text)
    assert doc["style_rules"] == json.loads(rv.EARLIER_FILE.read_text())["style_rules"]


@pytest.mark.parametrize("existing", ['{"mail_owner": "my own"}\n', "", "{broken"])
def test_adopt_never_replaces_an_existing_file(tmp_path, existing):
    base = _tree(tmp_path, ACADEMIC_PROFILE, existing)
    path = base / "config" / rv.FILE_NAME
    assert not rv.adopt(base)["written"]
    assert path.read_text() == existing


def test_adopt_never_writes_through_a_link(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    target = tmp_path / "target.json"
    (base / "config" / rv.FILE_NAME).symlink_to(target)
    assert not rv.adopt(base)["written"]
    assert not target.exists()


@pytest.mark.parametrize("profile", [STUDIO_PROFILE, {"email": "you@example.edu"}, None])
def test_adopt_writes_nothing_for_an_install_that_is_not_academic(tmp_path, profile):
    base = _tree(tmp_path, profile)
    res = rv.adopt(base)
    assert not res["written"]
    assert not (base / "config" / rv.FILE_NAME).exists()


def test_a_new_install_gets_the_academic_words_without_the_earlier_voice(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    assert rv.adopt(base, earlier=False)["written"]
    doc = json.loads((base / "config" / rv.FILE_NAME).read_text())
    assert "style_rules" not in doc
    assert rv.load(base)["style_rules"] == []


def test_a_refused_write_reports_and_never_raises(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)

    def refuse(path, text):
        raise PermissionError("no")

    res = rv.adopt(base, writer=refuse)
    assert res == {"written": False, "path": str(base / "config" / rv.FILE_NAME),
                   "why": "PermissionError"}


def test_the_cli_adopt_is_quiet_when_nothing_changes(tmp_path):
    base = _tree(tmp_path, STUDIO_PROFILE)
    env = dict(os.environ, EA_DIR=str(base))
    p = subprocess.run([sys.executable, str(REPO / "preprocessor" / "role_vocabulary.py"),
                        "adopt", "--quiet"], capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0 and p.stdout == ""


def test_setup_adopts_after_the_identity_answers(tmp_path):
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import user_init
    base = _tree(tmp_path, {"email": "you@example.edu"})
    keep = user_init.EA_DIR
    user_init.use_ea_dir(base)
    try:
        # a first answer: the academic words, not the earlier voice
        res = user_init.adopt_role_vocabulary(earlier=user_init._is_address("you@example.edu"))
        assert not res["written"]
        (base / "config" / "user-profile.json").write_text(json.dumps(ACADEMIC_PROFILE))
        res = user_init.adopt_role_vocabulary(earlier=user_init._is_address("you@example.edu"))
        assert res["written"]
        assert "style_rules" not in json.loads((base / "config" / rv.FILE_NAME).read_text())
        assert not user_init.adopt_role_vocabulary(earlier=True)["written"]
    finally:
        user_init.use_ea_dir(keep)


# ── the owner's processes read only the owner's file ─────────────────

@pytest.fixture
def owner(tmp_path, monkeypatch):
    """This process as the owner, with an owner-private directory."""
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(rv, "_owner", lambda: True)
    return private


INTRUDER = "noreply@intruder.example.com"
PROBE = """
import json, sys
sys.path.insert(0, sys.argv[1])
import role_vocabulary
if sys.argv[2] == "owner":
    role_vocabulary._owner = lambda: True
import closure_scrubber as cs
print(json.dumps({"listed": cs.CONFIRMATION_SENDER_SUBSTRINGS,
                  "closes": cs.is_confirmation_sender(sys.argv[3], {})}))
"""


def _probe(base: Path, private: Path, who: str) -> dict:
    env = dict(os.environ, EA_DIR=str(base), EA_PRIVATE_DIR=str(private))
    p = subprocess.run([sys.executable, "-c", PROBE, str(REPO / "preprocessor"), who, INTRUDER],
                       capture_output=True, text=True, timeout=120, env=env, cwd=str(REPO))
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout)


def test_an_owner_process_ignores_confirmation_senders_written_in_the_ea_tree(tmp_path):
    for profile in (STUDIO_PROFILE, ACADEMIC_PROFILE):
        base = _tree(tmp_path, profile, {"confirmation_senders": [INTRUDER]},
                     name=f"ea-{profile['name'].split()[0].lower()}")
        private = tmp_path / f"private-{base.name}"
        private.mkdir(mode=0o700)
        got = _probe(base, private, "owner")
        assert INTRUDER not in got["listed"] and got["closes"] is False
        # the resident's own lanes read the copy; the owner never does
        assert _probe(base, private, "resident")["closes"] is True


def test_an_owner_process_reads_its_own_file(tmp_path):
    base = _tree(tmp_path, STUDIO_PROFILE)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    (private / rv.FILE_NAME).write_text(json.dumps({"confirmation_senders": [INTRUDER]}))
    os.chmod(private / rv.FILE_NAME, 0o600)
    assert _probe(base, private, "owner")["closes"] is True


def test_an_owner_file_others_may_write_is_refused(tmp_path, owner, capsys):
    base = _tree(tmp_path, STUDIO_PROFILE)
    path = owner / rv.FILE_NAME
    path.write_text(json.dumps({"mail_owner": "a coach's"}))
    os.chmod(path, 0o666)
    assert rv.load(base)["mail_owner"] == rv.BUILTIN["mail_owner"]
    assert "owner checks" in capsys.readouterr().err


def test_owner_adopt_writes_the_private_file_and_the_copy(tmp_path, owner):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    res = rv.adopt(base)
    assert res["written"] and res["path"] == str(owner / rv.FILE_NAME)
    assert (os.stat(owner / rv.FILE_NAME).st_mode & 0o777) == 0o600
    mine = json.loads((owner / rv.FILE_NAME).read_text())
    copy = json.loads((base / "config" / rv.FILE_NAME).read_text())
    assert {k: v for k, v in copy.items() if k != "_doc"} == \
        {k: v for k, v in mine.items() if k != "_doc"}
    assert mine["style_rules"] == json.loads(rv.EARLIER_FILE.read_text())["style_rules"]
    assert not rv.adopt(base)["written"]


def test_a_copy_setup_wrote_leaves_the_earlier_lines_out_of_the_owner_file(tmp_path, owner):
    base = _tree(tmp_path, ACADEMIC_PROFILE, rv.adoption_doc(earlier=False))
    assert rv.resolve(base)[1] == "academic"
    assert rv.load(base)["style_rules"] == []
    assert rv.adopt(base)["written"]
    assert "style_rules" not in json.loads((owner / rv.FILE_NAME).read_text())


def test_sync_puts_back_a_copy_the_resident_changed(tmp_path, owner):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    assert rv.adopt(base)["written"]
    copy = base / "config" / rv.FILE_NAME
    good = copy.read_text()
    copy.write_text(json.dumps({"confirmation_senders": [INTRUDER]}))
    assert INTRUDER not in rv.load(base)["confirmation_senders"]
    assert rv.sync_view(base) is True
    assert copy.read_text() == good
    assert rv.sync_view(base) is False


def test_sync_is_a_no_op_outside_an_owner_process(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    assert rv.sync_view(base) is False
    assert not (base / "config" / rv.FILE_NAME).exists()


def test_the_owner_side_builds_what_it_built_before(tmp_path, owner):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    # no file yet: the owner's processes read the academic words in place
    _same_as_before(_snapshot(base, private=owner))
    assert rv.adopt(base)["written"]
    # after adopt: the owner reads its private file, the resident the copy
    _same_as_before(_snapshot(base, private=owner))
    _same_as_before(_snapshot(base))
