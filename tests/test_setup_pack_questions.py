"""Setup asks the academic questions only on the academic pack.

An install that picks the general pack is not asked for a style for
external academics, a style for students or a tier for uploading letters
of recommendation, and its organization question says Organization. The
keys are still written, with their defaults, so every config file has
what it had. An academic install answers and writes exactly what it did
before the questions depended on the pack:
tests/fixtures/setup_config_before.json is the config the code before
that change wrote from the academic answers file, by path under the run's
directory; ea-config.json is kept as the keys the run wrote over the
template's, so a later change to the template leaves it as it is.
"""
from __future__ import annotations

import builtins
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "install"))
sys.path.insert(0, str(ROOT / "preprocessor"))

import setup_questions as Q  # noqa: E402
import user_init  # noqa: E402

ANSWERS_FILE = ROOT / "tests" / "install" / "answers-reviewer.json"
BEFORE = ROOT / "tests" / "fixtures" / "setup_config_before.json"
TEMPLATE = json.loads((ROOT / "config" / "ea-config.json").read_text())
ACADEMIC_ONLY = ("style-external-academic", "style-student",
                 "tier-upload-letter-of-recommendation")
DEFAULTS = {"style-external-academic": "Professional, slightly more formal. Include timezone.",
            "style-student": "Warm, brief.",
            "tier-upload-letter-of-recommendation": "do-and-tell"}


@pytest.fixture(autouse=True)
def _mail_can_be_sorted(monkeypatch):
    """The mail sorting question is not asked on a Mac where Claude would
    sort (test_setup_mail_sorting.py has that case). Here it is asked on
    every computer."""
    monkeypatch.setattr(user_init, "mac_claude_sorts", lambda: False)


def _answers(kind: str) -> dict:
    """The reviewer answers file for `kind`: academic as it is, another
    pack with the answers only the academic pack is asked left out."""
    data = {k: v for k, v in json.loads(ANSWERS_FILE.read_text()).items()
            if not k.startswith("_")}
    data["work-kind"] = kind
    if kind != Q.ACADEMIC:
        data = {k: v for k, v in data.items() if k not in ACADEMIC_ONLY}
    return data


def _own_keys(text: str) -> str:
    """ea-config.json as the keys whose values are not the template's."""
    data = json.loads(text)
    return json.dumps({k: v for k, v in data.items() if k not in TEMPLATE or TEMPLATE[k] != v},
                      indent=1, sort_keys=True) + "\n"


def _install(tmp_path: Path, monkeypatch, answers: dict, *extra: str) -> dict[str, str]:
    """A `user_init.py --answers` run into a scratch tree: every file it
    writes, by path under the run's directory, the directory itself
    written as <tmp>; ea-config.json as its own keys (_own_keys)."""
    run = tmp_path / "run"
    run.mkdir(exist_ok=True)
    path = tmp_path / "answers.json"
    path.write_text(json.dumps(answers))

    def no_input(p=""):
        raise AssertionError(f"input() was called with --answers: {p!r}")
    monkeypatch.setattr(builtins, "input", no_input)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(run / "private"))
    monkeypatch.setattr(user_init, "detect_system_timezone", lambda: "America/Denver")
    monkeypatch.setattr(sys, "argv", ["scripts/install/user_init.py", "--ea-dir",
                                      str(run / "ea"), "--answers", str(path), *extra])
    user_init.main()
    out = {str(p.relative_to(run)): p.read_text().replace(str(run), "<tmp>")
           for p in sorted(run.rglob("*")) if p.is_file()}
    if "ea/config/ea-config.json" in out:
        out["ea/config/ea-config.json"] = _own_keys(out["ea/config/ea-config.json"])
    return out


def _walk(pid: str, pack: str, raw: dict) -> tuple[list[str], dict, dict]:
    """(the keys a terminal walk asks, in order, their labels, the values
    the phase's writer gets) for one phase on `pack`."""
    asked, labels = [], {}
    ctx = {"pack": pack, "profile": "assistant", "chat": "web", "ex": {}, "files": {}}

    def answer(q, default, values):
        asked.append(q["key"])
        labels[q["key"]] = Q.label_of(q, values)
        value = Q.parse(q["kind"], raw.get(q["key"]), default)
        return Q.typed(q, value)
    return asked, labels, Q.walk(pid, ctx, answer, "terminal")


def test_the_question_list_follows_the_pack():
    """The terminal and the page ask the three academic questions on the
    academic pack only; on the general pack the phase's writer still gets
    each one, at its default."""
    raw = {"conservative-defaults": False}
    for pack in (Q.ACADEMIC, "general"):
        asked = []
        for pid in ("style", "autonomy"):
            keys, _labels, values = _walk(pid, pack, raw)
            asked += keys
            for key in ACADEMIC_ONLY:
                if key in {q["key"] for q in Q.questions(pid)}:
                    assert values[key] == DEFAULTS[key], (pack, key)
        page = {q["key"] for ph in Q.describe({"pack": pack, "profile": "assistant",
                                               "chat": "web", "ex": {}, "files": {}})
                for q in ph["questions"]}
        for key in ACADEMIC_ONLY:
            assert (key in asked) is (pack == Q.ACADEMIC), (pack, key)
            assert (key in page) is (pack == Q.ACADEMIC), (pack, key)
        assert "style-default" in asked and "tier-draft-email-response" in asked
    # the conservative defaults ask no tier at all, on either pack
    for pack in (Q.ACADEMIC, "general"):
        keys, _labels, _values = _walk("autonomy", pack, {"conservative-defaults": True})
        assert not [k for k in keys if k.startswith("tier-")], pack


def test_the_organization_question_names_a_university_on_the_academic_pack_only():
    """The key and what it writes stay; the label follows the work-kind
    answer above it, at the terminal and on the page."""
    for kind, label in ((Q.ACADEMIC, "University/Organization"), ("general", "Organization")):
        keys, labels, values = _walk("identity", kind, {
            "full-name": "Robin Vale", "work-email": "robin@quill.example",
            "work-kind": kind, "university": "Quill Studio"})
        assert labels["university"] == label, kind
        assert values["university"] == "Quill Studio"
    q = next(q for q in Q._all_questions() if q["key"] == "university")
    assert "universit" not in Q.WHY["university"].lower()
    (row,) = [r for ph in Q.describe({"pack": "general", "profile": "assistant", "chat": "web",
                                      "ex": {}, "files": {}})
              for r in ph["questions"] if r["key"] == "university"]
    assert row["label"] == "Organization"
    assert row["variants"] == [{"when": [{"key": "work-kind", "is": "academic"}],
                                "label": "University/Organization"}]
    # an empty answer to the institution's name points at the neutral label
    inst = next(q for q in Q._all_questions() if q["key"] == "institution-name")
    assert Q.default_hint(inst) == 'Left empty, it takes your answer to "Organization".'
    assert q["label"] == "Organization"


def test_the_related_domains_question_names_a_campus_on_the_academic_pack_only():
    key = "institution-related-domains"
    for kind, campus in ((Q.ACADEMIC, True), ("general", False)):
        _keys, labels, values = _walk("identity", kind, {
            "full-name": "Robin Vale", "work-email": "robin@quill.example",
            "work-kind": kind, key: "med.quill.example"})
        assert ("admissions" in labels[key]) is campus, kind
        assert values[key] == ["med.quill.example"]
    assert "campus" not in Q.WHY[key] and "admissions" not in Q.WHY[key]
    (row,) = [r for ph in Q.describe({"pack": "general", "profile": "assistant", "chat": "web",
                                      "ex": {}, "files": {}})
              for r in ph["questions"] if r["key"] == key]
    assert row["label"].startswith("Other domains of your organization")
    assert row["variants"][0]["when"] == [{"key": "work-kind", "is": "academic"}]


def test_an_academic_install_writes_what_it_wrote_before(tmp_path, monkeypatch, capsys):
    """The #518 rule: the academic pack answers the same questions and
    writes the same bytes as before the questions depended on the pack."""
    got = _install(tmp_path, monkeypatch, _answers(Q.ACADEMIC))
    assert got == json.loads(BEFORE.read_text())
    # the file keeps the conservative defaults, so no tier is asked
    assert {"style-external-academic", "style-student"} <= user_init.ANSWERS_USED
    assert "answers never asked for" not in capsys.readouterr().out


def test_a_general_install_writes_the_same_keys_with_the_defaults(tmp_path, monkeypatch, capsys):
    """Asked none of the three, a general install writes every file the
    academic one writes, byte for byte (the answers file gives the
    defaults), save the pack it records."""
    got = _install(tmp_path, monkeypatch, _answers("general"))
    before = json.loads(BEFORE.read_text())
    assert sorted(got) == sorted(before)
    for name, text in before.items():
        if name != "ea/config/pack-choice.json":
            assert got[name] == text, name
    assert json.loads(got["ea/config/pack-choice.json"])["pack"] == "general"
    assert not set(ACADEMIC_ONLY) & user_init.ANSWERS_USED
    assert "answers never asked for" not in capsys.readouterr().out
    style = json.loads(got["ea/config/scheduling-preferences.json"])["response_style"]
    assert style["external_academic"] == DEFAULTS["style-external-academic"]
    assert style["student"] == DEFAULTS["style-student"]


def test_one_phase_run_follows_the_recorded_pack(tmp_path, monkeypatch, capsys):
    """`--phase style` on its own reads the pack the install recorded: a
    general install's answers for the academic styles are never asked for,
    and the file gets the defaults."""
    answers = {**_answers("general"), "style-student": "Short."}
    _install(tmp_path, monkeypatch, answers, "--phase", "identity")
    got = _install(tmp_path, monkeypatch, answers, "--phase", "style")
    style = json.loads(got["ea/config/scheduling-preferences.json"])["response_style"]
    assert style["student"] == DEFAULTS["style-student"]
    assert "style-student" not in user_init.ANSWERS_USED
    answers["work-kind"] = Q.ACADEMIC
    _install(tmp_path, monkeypatch, answers, "--phase", "identity")
    got = _install(tmp_path, monkeypatch, answers, "--phase", "style")
    assert json.loads(got["ea/config/scheduling-preferences.json"])["response_style"]["student"] \
        == "Short."
