"""packs: the pack format and its checks, the install's choice and who may
set it, the fragments and lists with general behind every pack, the guides,
skills and first-week questions a pack brings, the setup question, and the
two proofs: an academic install builds every lane's prompt and makes every
keyword decision byte for byte as before packs (the committed recording),
and an install of the general pack builds no prompt with an academic word
outside the files read whole that are pinned below."""
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
import packs  # noqa: E402
import role_vocabulary as rv  # noqa: E402

SNAPSHOT = REPO / "tests" / "pack_snapshot.py"
BEFORE = REPO / "tests" / "fixtures" / "pack_academic_before.json"
FRONT_KEYS = ("id", "title", "for", "mode", "add_ons", "first_questions", "vocabulary",
              "examples", "guides")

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
ACADEMIC_WORDS = re.compile(
    r"\b(professors?|faculty|students?|advisors?|deans?|program officers?|grants?|nsf|nih|darpa|"
    r"afosr|onr|admissions|letters? of recommendation|recommendation letters?|manuscripts?|"
    r"ph\.?d|postdocs?|tenure|university|universities|sabbaticals?)\b", re.I)
# Files read whole into prompts, the same file for every install: CLAUDE.md
# (the CLI loads it from the deployed tree), the guides and the skills. Each
# still carries the academic words named here. Changing a word in one
# changes the academic install's prompt, so they stay until a change made
# to reword them; this list may only shrink.
KNOWN_LEFT = {
    "CLAUDE.md": {"admissions", "deans", "manuscripts", "program officers"},
    "docs/ea/admissions-inquiries.md": {"admissions", "phd", "student", "students"},
    "docs/ea/briefing-data.md": {"grant", "manuscript"},
    "docs/ea/doc-review.md": {"letters of recommendation", "manuscripts", "student", "tenure"},
    "docs/ea/drafting-voice.md": {"students"},
    "docs/ea/gmail.md": {"admissions"},
    "docs/ea/inbox-completion.md": {"admissions", "manuscript"},
    "docs/ea/letters.md": {"student"},
    "docs/ea/onboarding.md": {"grants"},
    "docs/ea/outlook-categories.md": {"manuscripts", "nsf"},
    "docs/ea/sites.md": {"students"},
    "skills/afternoon-catchup.md": {"nsf"},
    "skills/calendar-bridge.md": {"faculty", "university"},
    "skills/claude-handoff.md": {"manuscript", "student"},
    "skills/compose-letter.md": {"grants", "postdocs", "recommendation letter", "student",
                                 "students"},
    "skills/deadline-watchdog.md": {"grant", "grants", "university"},
    "skills/fill-poll.md": {"dean", "program officer"},
    "skills/list-digest.md": {"faculty", "grant", "nsf", "phd", "university"},
    "skills/morning-briefing.md": {"deans", "manuscript", "nsf", "program officers"},
    "skills/rsvp-handler.md": {"faculty"},
    "skills/scheduling-rules.md": {"dean", "deans", "program officer", "student", "students"},
    "skills/triage.md": {"dean"},
    "skills/weekly-audit.md": {"grant", "program officer", "program officers"},
}
# The recording's parts assembled from those files, its decisions (code
# names such as the rail key "dean", never prompt text) and the admissions
# lane, which only the academic pack runs.
FILE_PARTS = ("chat", "scheduling", "briefing_skills", "decisions", "admissions_skill",
              "admissions_digest")


def _tree(tmp_path: Path, profile: dict | None = None, name: str = "ea", choice=None) -> Path:
    base = tmp_path / name
    (base / "config").mkdir(parents=True)
    (base / "state").mkdir()
    if profile is not None:
        (base / "config" / "user-profile.json").write_text(json.dumps(profile))
    if choice is not None:
        (base / "config" / packs.FILE_NAME).write_text(json.dumps({"pack": choice}))
    return base


def _private(tmp_path: Path, name: str = "private") -> Path:
    p = tmp_path / name
    p.mkdir(mode=0o700)
    return p


def _owner_file(private: Path, name: str, doc) -> None:
    path = private / name
    path.write_text(json.dumps(doc))
    os.chmod(path, 0o600)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(packs, "_WARNED", set())
    monkeypatch.setattr(packs, "_CACHE", {})
    monkeypatch.setattr(rv, "_WARNED", set())
    monkeypatch.setattr(rv, "_CACHE", {})


@pytest.fixture
def owner(tmp_path, monkeypatch):
    """This process as the owner, with an owner-private directory."""
    private = _private(tmp_path)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(packs, "_owner", lambda: True)
    monkeypatch.setattr(rv, "_owner", lambda: True)
    return private


# ── the format ───────────────────────────────────────────────────────

def test_the_shipped_packs_pass_their_checks():
    assert packs.names() == ["general", "academic"]
    for n in packs.names():
        assert packs.check_dir(packs.PACKS_DIR / n) == [], n
    assert packs.main(["check"]) == 0


def test_general_defines_every_fragment_and_list():
    g = packs._pack("general")
    assert set(g["fragments"]) == set(packs.FRAGMENTS)
    assert set(g["lists"]) == set(packs.LISTS)
    for key, text in g["fragments"].items():
        assert chr(0x2014) not in text and chr(0x2013) not in text, key


def test_every_fragment_code_names_is_one_a_pack_may_set():
    named = set()
    for path in (REPO / "preprocessor").glob("*.py"):
        src = path.read_text()
        named |= set(re.findall(r"<<([a-z][a-z0-9_.]*)>>", src))
        named |= set(re.findall(r"_packs\.fragment\(\"([a-z0-9_.]+)\"", src))
    named.discard("key")  # packs.py's own docstring names the mark as <<key>>
    assert named, "the lanes read fragments"
    assert named == set(packs.FRAGMENTS)


def test_the_pack_json_keys_cover_the_front_packs_keys():
    for n in packs.names():
        meta = packs._pack(n)["meta"]
        assert set(FRONT_KEYS) <= set(meta), n
        assert meta["mode"] in packs.MODES


def test_front_pack_names_map_to_engine_packs():
    assert packs.resolve_name("professor") == "academic"
    assert packs.resolve_name("independent") == "general"
    assert packs.resolve_name("office") == "general"
    assert packs.resolve_name("Academic ") == "academic"
    assert packs.resolve_name("astronaut") is None


@pytest.mark.parametrize("bad, why", [
    ({"fragments": {"briefing.morning": "Plan {now} for them."}}, "brace"),
    ({"fragments": {"briefing.unknown": "x"}}, "not one code asks for"),
    ({"fragments": {"briefing.morning": ""}}, "is empty"),
    ({"fragments": {"briefing.morning": "a\x07b"}}, "control character"),
])
def test_a_bad_fragment_fails_the_check(tmp_path, bad, why):
    d = tmp_path / "solo"
    d.mkdir()
    meta = dict(packs._pack("general")["meta"], id="solo")
    (d / "pack.json").write_text(json.dumps(meta))
    (d / "prompts.json").write_text(json.dumps(bad))
    problems = packs.check_dir(d)
    assert any(why in p for p in problems), problems


def test_a_pack_that_fails_its_check_is_left_out(tmp_path, monkeypatch, capsys):
    root = tmp_path / "packs"
    root.mkdir()
    for n in ("general", "academic"):
        (root / n).symlink_to(packs.PACKS_DIR / n)
    (root / "broken").mkdir()
    (root / "broken" / "pack.json").write_text(json.dumps({"id": "other"}))
    monkeypatch.setattr(packs, "PACKS_DIR", root)
    base = _tree(tmp_path, STUDIO_PROFILE, choice="broken")
    assert packs.chosen(base) == ("general", "default")
    assert "broken" in capsys.readouterr().err


# ── the choice ───────────────────────────────────────────────────────

def test_no_choice_reads_the_profile(tmp_path):
    assert packs.chosen(_tree(tmp_path, ACADEMIC_PROFILE, "a")) == ("academic", "academic-profile")
    assert packs.chosen(_tree(tmp_path, STUDIO_PROFILE, "s")) == ("general", "default")
    assert packs.chosen(_tree(tmp_path, None, "n")) == ("general", "default")


def test_a_recorded_choice_wins_over_the_profile(tmp_path):
    assert packs.chosen(_tree(tmp_path, ACADEMIC_PROFILE, "a", "general")) == ("general", "chosen")
    assert packs.chosen(_tree(tmp_path, STUDIO_PROFILE, "s", "professor")) == ("academic", "chosen")


@pytest.mark.parametrize("text", ["{not json", '["academic"]', '{"pack": "astronaut"}',
                                  '{"pack": 3}'])
def test_a_bad_choice_is_left_out_and_never_raises(tmp_path, text, capsys):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    (base / "config" / packs.FILE_NAME).write_text(text)
    assert packs.chosen(base) == ("academic", "academic-profile")
    assert packs.FILE_NAME in capsys.readouterr().err


def test_a_link_at_the_choice_is_not_followed(tmp_path, capsys):
    base = _tree(tmp_path, STUDIO_PROFILE)
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"pack": "academic"}))
    (base / "config" / packs.FILE_NAME).symlink_to(target)
    assert packs.chosen(base) == ("general", "default")
    assert "link" in capsys.readouterr().err


def test_choose_records_the_copy_outside_an_owner_process(tmp_path):
    base = _tree(tmp_path, STUDIO_PROFILE)
    res = packs.choose("professor", base)
    assert res["written"] and res["pack"] == "academic"
    assert json.loads((base / "config" / packs.FILE_NAME).read_text())["pack"] == "academic"
    assert packs.chosen(base) == ("academic", "chosen")
    assert not packs.choose("astronaut", base)["written"]


def test_the_owner_reads_only_the_owner_file(tmp_path, owner):
    base = _tree(tmp_path, ACADEMIC_PROFILE, choice="general")
    # the resident's copy names general; the owner chose nothing: the profile decides
    assert packs.chosen(base) == ("academic", "academic-profile")
    _owner_file(owner, packs.FILE_NAME, {"pack": "general"})
    packs._CACHE.clear()
    assert packs.chosen(base) == ("general", "chosen")


def test_an_owner_file_others_may_write_is_refused(tmp_path, owner, capsys):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    path = owner / packs.FILE_NAME
    path.write_text(json.dumps({"pack": "general"}))
    os.chmod(path, 0o666)
    assert packs.chosen(base) == ("academic", "academic-profile")
    assert "owner checks" in capsys.readouterr().err


def test_owner_choose_writes_the_private_file_and_the_copy(tmp_path, owner):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    res = packs.choose("general", base)
    assert res["written"] and res["path"] == str(owner / packs.FILE_NAME)
    assert (os.stat(owner / packs.FILE_NAME).st_mode & 0o777) == 0o600
    copy = json.loads((base / "config" / packs.FILE_NAME).read_text())
    assert copy["pack"] == "general" and "never read" in copy["_doc"]


def test_sync_puts_back_a_copy_the_resident_changed(tmp_path, owner):
    base = _tree(tmp_path, STUDIO_PROFILE)
    packs.choose("general", base)
    (base / "config" / packs.FILE_NAME).write_text(json.dumps({"pack": "academic"}))
    assert packs.sync_view(base) is True
    assert json.loads((base / "config" / packs.FILE_NAME).read_text())["pack"] == "general"
    assert packs.sync_view(base) is False


def test_sync_is_a_no_op_outside_an_owner_process(tmp_path):
    assert packs.sync_view(_tree(tmp_path, STUDIO_PROFILE)) is False


def test_the_bot_syncs_the_copy_with_the_other_views():
    src = (REPO / "preprocessor" / "owner_staged.py").read_text()
    assert '"role_vocabulary", "packs")' in src


# ── fragments, lists, guides, skills, questions ──────────────────────

def test_a_fragment_the_pack_lacks_comes_from_general(tmp_path, monkeypatch):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    assert packs.fragment("briefing.morning", base).startswith("You plan a professor's")
    acad = packs._pack("academic")
    monkeypatch.setitem(acad["fragments"], "briefing.morning", None)
    del acad["fragments"]["briefing.morning"]
    assert packs.fragment("briefing.morning", base) == \
        packs._pack("general")["fragments"]["briefing.morning"]
    with pytest.raises(KeyError):
        packs.fragment("no.such.key", base)


def test_fill_and_placeholders(tmp_path):
    base = _tree(tmp_path, STUDIO_PROFILE)
    assert packs.fill("<<ask.role>> Rest {x}.", base) == \
        "You answer one question about the email below for the user's assistant. Rest {x}."
    assert packs.fragment("profile.none", base, who="The user") == \
        "The user handles their own mail, meetings and paperwork."
    assert "{what}" in packs.fragment("review.role", base)


def test_an_empty_word_list_matches_nothing(tmp_path, monkeypatch):
    base = _tree(tmp_path, STUDIO_PROFILE)
    assert packs.words_pattern("rail_roles", base).search("a board member asked")
    monkeypatch.setattr(packs, "words", lambda key, base=None: [])
    assert packs.words_pattern("rail_roles", base).search("anything at all") is None


def test_guides_follow_the_pack(tmp_path, monkeypatch):
    import prompt_logic
    acad = _tree(tmp_path, ACADEMIC_PROFILE, "a")
    gen = _tree(tmp_path, STUDIO_PROFILE, "g")
    assert packs.loads_guide("overleaf.md", acad) and not packs.loads_guide("overleaf.md", gen)
    assert packs.loads_guide("scheduling.md", gen), "a core guide always loads"
    monkeypatch.setenv("EA_DIR", str(gen))
    assert prompt_logic.topic_text({"overleaf"}) == ""
    assert "<!-- topic guide: docs/ea/letters.md -->" in prompt_logic.topic_text({"lor"})
    monkeypatch.setenv("EA_DIR", str(acad))
    assert "<!-- topic guide: docs/ea/overleaf.md -->" in prompt_logic.topic_text({"overleaf"})


def test_a_pack_carries_its_own_guide_and_skill(tmp_path, monkeypatch):
    root = tmp_path / "packs"
    root.mkdir()
    (root / "general").symlink_to(packs.PACKS_DIR / "general")
    d = root / "studio"
    (d / "guides").mkdir(parents=True)
    (d / "skills").mkdir()
    meta = dict(packs._pack("general")["meta"], id="studio", aliases=[], guides=["overleaf"],
                skills=["lesson-plan"])
    (d / "pack.json").write_text(json.dumps(meta))
    (d / "guides" / "overleaf.md").write_text("### The studio's own guide\n")
    (d / "skills" / "lesson-plan.md").write_text("A skill.\n")
    monkeypatch.setattr(packs, "PACKS_DIR", root)
    base = _tree(tmp_path, STUDIO_PROFILE, choice="studio")
    assert packs.guide_path("overleaf.md", base) == d / "guides" / "overleaf.md"
    assert packs.guide_path("scheduling.md", base) == packs.CORE_GUIDES / "scheduling.md"
    assert packs.skill_path("lesson-plan", base) == d / "skills" / "lesson-plan.md"
    assert packs.skill_path("reply", base) == packs.CORE_SKILLS / "reply.md"


def test_the_admissions_skill_and_prompt_are_the_academic_packs(tmp_path):
    acad = _tree(tmp_path, ACADEMIC_PROFILE, "a")
    gen = _tree(tmp_path, STUDIO_PROFILE, "g")
    assert packs.skill_path("admissions-digest", acad).is_file()
    assert not packs.skill_path("admissions-digest", gen).exists()
    assert packs.prompt_text("admissions-digest", acad).startswith("Prospective PhD")
    assert packs.prompt_text("admissions-digest", gen) is None
    src = (REPO / "run-agent.sh").read_text()
    assert "skill-path admissions-digest" in src and "has no admissions digest" in src


def test_the_first_week_questions_follow_the_pack(tmp_path):
    import onboarding
    bank = json.loads(onboarding.BANK_FILE.read_text())["questions"]
    acad = packs.first_week_questions(bank, _tree(tmp_path, ACADEMIC_PROFILE, "a"))
    gen = packs.first_week_questions(bank, _tree(tmp_path, STUDIO_PROFILE, "g"))
    assert [q["id"] for q in acad][-3:] == ["funding-skip", "reviewing-asks", "applicant-mail"]
    assert len(acad) == 13 and len(gen) == 10
    by_id = {q["id"]: q for q in acad}
    assert "students" in by_id["vip-senders"]["example"]
    text = json.dumps(gen)
    assert not ACADEMIC_WORDS.search(text), ACADEMIC_WORDS.search(text)
    assert onboarding.validate_bank(acad) == [] and onboarding.validate_bank(gen) == []


def test_every_shared_first_week_question_is_in_each_packs_order():
    """A pack's first_questions is the order, and a question it does not
    list is not asked: a question added to the bank goes in every list."""
    import onboarding
    shared = [q["id"] for q in json.loads(onboarding.BANK_FILE.read_text())["questions"]]
    for n in packs.names():
        order = packs._pack(n)["meta"]["first_questions"]
        assert [i for i in order if i in shared] == shared, n


# ── setup ────────────────────────────────────────────────────────────

def test_setup_asks_the_kind_of_work_and_defaults_from_the_address():
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import setup_questions as Q
    q = next(q for q in Q._all_questions() if q["key"] == "work-kind")
    assert Q.first_run(q) and q["label"] == "What kind of work do you do"
    assert [c[0] for c in q["choices"]] == ["academic", "general"]
    assert Q.default_of(q, {"work-email": "pat@hollowmere.edu"}, {}) == "academic"
    assert Q.default_of(q, {"work-email": "dana@quillstudio.example.com"}, {}) == "general"
    assert Q.default_of(q, {"work-email": "pat@hollowmere.edu"},
                        {"recorded_pack": "general"}) == "general"
    assert Q._choice(q, "professor") == "academic" and Q._choice(q, "office") == "general"


def test_setup_records_the_choice_before_the_vocabulary(tmp_path):
    sys.path.insert(0, str(REPO / "scripts" / "install"))
    import user_init
    src = (REPO / "scripts" / "install" / "user_init.py").read_text()
    assert src.index('choose_pack(values.get("work-kind"))') < \
        src.index("adopt_role_vocabulary(earlier=")
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    user_init.use_ea_dir(base)
    assert user_init.choose_pack("general")["written"]
    assert user_init.recorded_pack() == "general"
    # an install that chose another pack gets no academic vocabulary file
    assert rv.adopt(base)["why"] == "the install chose the general pack"


def test_a_later_change_is_one_command(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    env = dict(os.environ, EA_DIR=str(base))
    p = subprocess.run([sys.executable, str(REPO / "preprocessor" / "packs.py"), "choose",
                        "general"], capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0, p.stderr
    p = subprocess.run([sys.executable, str(REPO / "preprocessor" / "packs.py"), "show"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert p.stdout.strip() == "pack: general (chosen)"


# ── byte for byte: an academic install builds what it built before ───

def _snapshot(base: Path, private: Path | None = None, full: bool = False) -> dict:
    env = dict(os.environ, EA_DIR=str(base))
    argv = [sys.executable, str(SNAPSHOT), "--tree", str(REPO)]
    if private is not None:
        env["EA_PRIVATE_DIR"] = str(private)
        argv.append("--owner")
    if full:
        argv.append("--full")
    p = subprocess.run(argv, capture_output=True, text=True, timeout=180, env=env, cwd=str(REPO))
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout)


def _same_as_before(got: dict) -> None:
    want = json.loads(BEFORE.read_text())
    assert set(got) == set(want)
    for key in want:
        assert got[key] == want[key], key


def test_an_academic_install_with_no_choice_builds_what_it_built_before(tmp_path):
    _same_as_before(_snapshot(_tree(tmp_path, ACADEMIC_PROFILE)))


def test_an_academic_install_with_its_files_builds_what_it_built_before(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE)
    assert rv.adopt(base)["written"]
    _same_as_before(_snapshot(base))
    assert packs.choose("academic", base)["written"]
    _same_as_before(_snapshot(base))


def test_the_owner_side_builds_what_it_built_before(tmp_path):
    base = _tree(tmp_path, ACADEMIC_PROFILE, choice="general")
    private = _private(tmp_path)
    # an owner with no file of its own, as an install from before both
    _same_as_before(_snapshot(base, private=private))
    adopted = rv.adoption_doc(earlier=True)
    _owner_file(private, rv.FILE_NAME, adopted)
    # no owner choice: the profile decides, whatever the resident's copy says
    _same_as_before(_snapshot(base, private=private))
    _owner_file(private, packs.FILE_NAME, {"pack": "academic"})
    _same_as_before(_snapshot(base, private=private))


# ── the general pack: no academic word in what its lanes build ───────

def _words(text: str) -> set[str]:
    return {m.group(0).lower() for m in ACADEMIC_WORDS.finditer(text)}


def _texts(v, path=""):
    if isinstance(v, str):
        yield path, v
    elif isinstance(v, dict):
        for k, x in v.items():
            yield from _texts(x, f"{path}/{k}")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            yield from _texts(x, f"{path}[{i}]")


def test_the_general_packs_prompts_carry_no_academic_word(tmp_path):
    snap = _snapshot(_tree(tmp_path, STUDIO_PROFILE), full=True)
    found = [(p, sorted(_words(t))) for k, v in snap.items() if k not in FILE_PARTS
             for p, t in _texts(v, k) if _words(t)]
    assert found == [], found
    for p, t in _texts(snap):
        assert not re.search(r"<<[a-z]+\.[a-z0-9_.]+>>", t), ("a fragment mark left", p)
    assert snap["remote_briefing"]["morning"].startswith("You plan the user's morning briefing")
    assert snap["intake"]["prompt"].count("- domain: work, admin, professional or personal.") == 1
    # the general pack's roles: a board member is the user's decision, a dean is not
    rail = snap["decisions"]["rail"]
    assert rail["board"] == "dean" and rail["dean"] != "dean" and rail["provost"] == ""
    assert snap["admissions_skill"] is None and snap["admissions_digest"]["prompt"] == ""
    assert snap["chat"]["overleaf"]["guides_only"] == ""
    assert not any(snap["decisions"]["grant_matches"].values())


def test_the_files_read_whole_carry_only_the_pinned_words():
    files = [REPO / "CLAUDE.md", *sorted((REPO / "docs" / "ea").glob("*.md")),
             *sorted((REPO / "skills").glob("*.md")), *sorted((REPO / "prompts").glob("*.md"))]
    for f in files:
        rel = str(f.relative_to(REPO))
        got = _words(f.read_text())
        assert got <= KNOWN_LEFT.get(rel, set()), (rel, sorted(got - KNOWN_LEFT.get(rel, set())))


def test_the_general_packs_file_parts_carry_only_the_pinned_words(tmp_path):
    snap = _snapshot(_tree(tmp_path, STUDIO_PROFILE), full=True)
    pinned = set().union(*KNOWN_LEFT.values())
    for part in ("chat", "scheduling", "briefing_skills"):
        for p, t in _texts(snap[part], part):
            assert _words(t) <= pinned, (p, sorted(_words(t) - pinned))
