"""The line that tells a model who the user is names the institution by its
name, never the profile's institution block, and every lane that builds it
falls back to the pack's own words when the profile says nothing."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

# mail_tagger reads the role vocabulary once on import, and a pytest process
# imports it for the first file that names it: give it the academic words,
# as tests/test_mail_tagger.py expects, whichever file collects first.
import academic_vocabulary  # noqa: E402
academic_vocabulary.use()

import institution  # noqa: E402
import mail_privacy  # noqa: E402
import mail_tagger  # noqa: E402
import mail_tuning  # noqa: E402
import packs  # noqa: E402

BLOCK = {"name": "Hollowmere University", "domains": ["hollowmere.example.edu"],
         "video": {"platform": "Zoom", "link": "https://zoom.example/pq"}}
BASE = {"name": "Pat Quill", "title": "Professor", "department": "Hydrology"}


@pytest.fixture
def profile(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    monkeypatch.setenv("EA_DIR", str(tmp_path))
    monkeypatch.setattr(mail_tagger, "EA_DIR", tmp_path)
    monkeypatch.setattr(mail_privacy, "EA_DIR", tmp_path)
    monkeypatch.setattr(packs, "_CACHE", {})
    monkeypatch.setattr(packs, "_WARNED", set())

    def write(data):
        (tmp_path / "config" / "user-profile.json").write_text(json.dumps(data))
    return write


def _lines() -> list[str]:
    return [mail_tagger._profile_line(), mail_privacy._profile_line(), mail_tuning._profile_line()]


@pytest.mark.parametrize("extra, named", [
    ({"institution": BLOCK, "university": "Hollowmere Univ."}, "Hollowmere University"),
    ({"institution": {"domains": ["hollowmere.example.edu"]}, "university": "Hollowmere Univ."},
     "Hollowmere Univ."),
    ({"institution": "Hollowmere College"}, "Hollowmere College"),
    ({"university": "Hollowmere Univ."}, "Hollowmere Univ."),
])
def test_the_line_names_the_institution_never_its_block(profile, extra, named):
    profile(dict(BASE, **extra))
    for line in _lines():
        assert line == f"The user: Pat Quill, Professor, Hydrology, {named}.", line
        assert "{" not in line and "domains" not in line


def test_a_profile_with_no_institution_leaves_it_out(profile):
    profile(dict(BASE, institution={}))
    for line in _lines():
        assert line == "The user: Pat Quill, Professor, Hydrology."


def test_name_in_reads_a_profile_already_read():
    assert institution.name_in({"institution": BLOCK}) == "Hollowmere University"
    assert institution.name_in({"institution": " Hollowmere College "}) == "Hollowmere College"
    assert institution.name_in({"institution": {}, "university": "Hollowmere Univ."}) == \
        "Hollowmere Univ."
    assert institution.name_in({"institution": ["not", "a", "name"]}) == ""
    assert institution.name_in({}) == "" and institution.name_in("not a profile") == ""


def test_the_tuning_line_falls_back_to_the_packs_words(profile, monkeypatch, tmp_path):
    """When the record lane's line cannot be built, the tuning set says
    what that lane says of a profile with nothing in it: the pack's
    `profile.none`, a professor only on an academic install."""
    profile({"name": "Dana Reyes", "email": "dana@studio.example.com",
             "institution": {"name": "Reyes Studio", "domains": ["studio.example.com"]}})
    (tmp_path / "config" / packs.FILE_NAME).write_text(json.dumps({"pack": "general"}))

    def broken():
        raise RuntimeError("no line")
    monkeypatch.setattr(mail_privacy, "_profile_line", broken)
    line = mail_tuning._profile_line()
    assert line == packs.fragment("profile.none", who="The user")
    assert line == "The user handles their own mail, meetings and paperwork."
    assert "professor" not in line.lower()


def test_a_profile_with_only_an_address_gets_the_neutral_line(profile):
    """No name, title, role, department or institution: the tagger's line
    is the sentence an unreadable profile gets, never "The user: ."."""
    profile({"email": "pat@example.com"})
    line = mail_tagger._profile_line()
    assert line == mail_tagger._VOCAB["profile_fallback"]
    assert not line.startswith("The user: .")
    assert mail_privacy._profile_line() == packs.fragment("profile.none", who="The user")
