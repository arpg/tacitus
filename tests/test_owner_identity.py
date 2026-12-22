"""The owner's own copy of his addresses and his institution's domains
(preprocessor/owner_identity.py, issue 390).

user-profile.json is the resident's to write. An address added there made
that address's mail count as the owner's own in every owner process (his
reply in a thread, his engagement with a sender), and a domain added there
made its mail internal. Pinned here:

  1. `adopt` copies the lists from user-profile.json, once (every
     scheduled run calls it); a read never writes, and until the copy
     exists the file decides as before.
  2. From then on an owner process counts an address or a domain only when
     both copies name it: the resident's file can take one away, never add
     one. The resident reads its own file as before.
  3. The owner accepts a value (`accept`, setup's answers) and drops one.
  4. A copy that fails the checks counts nothing; a profile with no
     address yet is not copied.
  5. The doctor counts what waits, and never prints a value.

Made-up addresses and domains, scratch trees.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(1, str(ROOT / "scripts" / "install"))
sys.path.insert(2, str(ROOT))

import institution  # noqa: E402
import owner_identity as oi  # noqa: E402

ME = "owner@example.edu"
ALIAS = "owner.alias@mail.example.net"
PLANTED = "someone.else@elsewhere.example.org"


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A scratch EA tree with a profile and a private dir; no process is
    the owner's until a test says so."""
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    priv = tmp_path / "priv"
    priv.mkdir(mode=0o700)
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_PRIVATE_DIR", str(priv))
    monkeypatch.setattr(oi, "_is_owner", lambda: False)
    monkeypatch.setattr(oi, "_WARNED", set())
    t = {"ea": ea, "priv": priv}
    _profile(t, email=ME, alt_emails=[ALIAS],
             institution={"domains": ["example.edu"], "related_domains": ["med.example.edu"]})
    return t


def _profile(tree, **kw) -> None:
    (tree["ea"] / "config" / "user-profile.json").write_text(json.dumps(kw))


def _as_owner(monkeypatch) -> None:
    monkeypatch.setattr(oi, "_is_owner", lambda: True)


def _copy() -> dict:
    return json.loads(oi.path().read_text())


def test_the_copy_is_made_once_and_a_later_addition_does_not_count(tree, monkeypatch):
    """Bypass: an address or a domain written into user-profile.json counted
    as the owner's own, or as internal, in every owner process."""
    assert institution.owner_addresses() == {ME, ALIAS}
    assert oi.adopt() == {"written": False, "why": "not the owner's process"}
    _as_owner(monkeypatch)
    # a read never writes: until the copy is made the file decides, as before
    assert institution.owner_addresses() == {ME, ALIAS} and institution.domains() == ("example.edu",)
    assert oi.held() is None and list(tree["priv"].iterdir()) == []
    assert oi.adopt() == {"written": True, "why": "copied from user-profile.json"}
    assert oi.adopt() == {"written": False, "why": "the copy exists"}
    assert institution.owner_addresses() == {ME, ALIAS}
    doc = _copy()
    assert doc["addresses"] == sorted([ME, ALIAS]) and doc["domains"] == ["example.edu"]
    assert doc["related_domains"] == ["med.example.edu"] and set(doc["adopted"]) == set(oi.LISTS)
    assert oi.path().stat().st_mode & 0o777 == 0o600
    _profile(tree, email=ME, alt_emails=[ALIAS, PLANTED], gmail_accounts=[PLANTED],
             institution={"domains": ["example.edu", "elsewhere.example.org"],
                          "related_domains": ["med.example.edu", "other.example.net"]})
    assert institution.owner_addresses() == {ME, ALIAS}
    assert institution.domains() == ("example.edu",)
    assert institution.related_domains() == ("med.example.edu",)
    assert not institution.is_internal(PLANTED) and institution.is_internal("dean@example.edu")
    assert not institution.is_internal_or_related("x@other.example.net")
    # a profile the caller read with the resident's access is held to the same copy
    assert institution.owner_addresses({"email": PLANTED, "aliases": [ME]}) == {ME}
    assert oi.waiting() == {"addresses": [PLANTED], "domains": ["elsewhere.example.org"],
                            "related_domains": ["other.example.net"]}
    # the resident reads its own file, as before
    monkeypatch.setattr(oi, "_is_owner", lambda: False)
    assert PLANTED in institution.owner_addresses() and institution.is_internal(PLANTED)
    assert oi.waiting() == {}


def test_the_residents_file_can_take_a_value_away(tree, monkeypatch):
    _as_owner(monkeypatch)
    assert oi.adopt()["written"]
    assert institution.owner_addresses() == {ME, ALIAS}
    _profile(tree, email=ME, institution={"domains": []})
    assert institution.owner_addresses() == {ME}
    assert institution.domains() == ("example.edu",), "the fallback to his own domain still holds"
    assert institution.related_domains() == ()


def test_a_changed_work_address_gives_no_domain_until_the_owner_accepts_it(tree, monkeypatch):
    """The internal domain falls back to the domain of the profile's own
    address, so a rewritten `email` must not move it."""
    _profile(tree, email=ME)
    _as_owner(monkeypatch)
    assert oi.adopt()["written"]
    assert institution.domains() == ("example.edu",) and institution.own_suffix() == "@example.edu"
    _profile(tree, email=PLANTED)
    assert institution.owner_addresses() == set()
    assert institution.own_domain() == "" and institution.domains() == ()
    assert institution.own_suffix() == "" and not institution.is_internal(PLANTED)


def test_the_owner_accepts_and_drops_a_value(tree, monkeypatch, capsys):
    assert oi.main(["accept", "--address", PLANTED]) == 1
    assert "Nothing changed" in capsys.readouterr().out and not oi.path().exists()
    _as_owner(monkeypatch)
    assert oi.main(["show"]) == 0 and "not made yet" in capsys.readouterr().out
    assert oi.main(["adopt", "--quiet"]) == 0 and "copy made" in capsys.readouterr().out
    assert oi.main(["adopt", "--quiet"]) == 0 and capsys.readouterr().out == ""
    _profile(tree, email=ME, alt_emails=[ALIAS, "Second.Alias@Example.NET"],
             institution={"domains": ["example.edu", "lab.example.com"]})
    assert "second.alias@example.net" not in institution.owner_addresses()
    assert oi.main(["show"]) == 0
    shown = capsys.readouterr().out
    assert "not in your copy" in shown and "--address second.alias@example.net" in shown
    assert oi.main(["accept", "--address", "Second.Alias@Example.NET", "--domain", "@lab.example.com"]) == 0
    assert json.loads(capsys.readouterr().out)["changed"] is True
    assert "second.alias@example.net" in institution.owner_addresses()
    assert institution.domains() == ("example.edu", "lab.example.com")
    assert oi.waiting() == {}
    assert oi.main(["drop", "--address", ALIAS]) == 0
    capsys.readouterr()
    assert ALIAS not in institution.owner_addresses()
    assert oi.main(["accept", "--address", "not an address"]) == 1
    assert "not an address or a domain" in capsys.readouterr().out
    # accept --all takes what waits, and only that
    _profile(tree, email=ME, alt_emails=[ALIAS])
    assert oi.main(["accept", "--all"]) == 0
    assert institution.owner_addresses() == {ME, ALIAS}


def test_a_copy_that_fails_the_checks_counts_nothing(tree, monkeypatch, capsys):
    _as_owner(monkeypatch)
    oi.path().write_text("{broken")
    oi.path().chmod(0o600)
    assert institution.owner_addresses() == set() and institution.domains() == ()
    assert "no address counts as yours" in capsys.readouterr().err
    assert oi.adopt()["written"] is False and oi.path().read_text() == "{broken"
    oi.path().write_text(json.dumps({"addresses": [ME], "domains": ["example.edu"],
                                     "related_domains": []}))
    oi.path().chmod(0o666)
    monkeypatch.setattr(oi, "_WARNED", set())
    assert institution.owner_addresses() == set()
    assert "refused" in capsys.readouterr().err
    oi.path().chmod(0o600)
    assert institution.owner_addresses() == {ME}


def test_a_profile_with_no_address_is_not_copied(tree, monkeypatch):
    """A profile that is missing or did not read when the copy would be
    made is not the install's answer: nothing is written, the file decides
    as before, and the next run copies it."""
    (tree["ea"] / "config" / "user-profile.json").write_text("{not json")
    _as_owner(monkeypatch)
    assert oi.adopt() == {"written": False, "why": "user-profile.json names no address yet"}
    assert institution.owner_addresses() == set() and not oi.path().exists()
    assert oi.held() is None
    _profile(tree, email=ME)
    assert oi.adopt()["written"]
    assert institution.owner_addresses() == {ME} and _copy()["addresses"] == [ME]


def test_setup_records_the_addresses_and_domains_it_writes(tree, monkeypatch):
    """Setup writes user-profile.json as before; run as the owner, it also
    accepts the answers in his copy, so a new address counts at once."""
    import user_init
    monkeypatch.setattr(user_init, "CONFIG_DIR", tree["ea"] / "config")
    user_init.add_gmail_account_to_profile("owner.mail@example.com")
    assert not oi.path().exists(), "outside the owner's process nothing is written"
    _as_owner(monkeypatch)
    user_init.add_gmail_account_to_profile("second.mail@example.com")
    assert "second.mail@example.com" in institution.owner_addresses()
    assert "owner.mail@example.com" in _copy()["addresses"], "the profile as it stood is copied too"
    assert user_init.record_identity(["third@example.com"], ["dept.example.edu"], []) is True
    doc = _copy()
    assert "third@example.com" in doc["addresses"] and "dept.example.edu" in doc["domains"]
    src = (ROOT / "scripts" / "install" / "user_init.py").read_text()
    body = src[src.index("def write_identity"):src.index("PLACEHOLDER_EMAILS")]
    assert "record_identity(" in body


def test_every_scheduled_run_makes_the_copy():
    src = (ROOT / "run-agent.sh").read_text()
    assert '"$SCRIPT_DIR/preprocessor/owner_identity.py" adopt --quiet' in src


def test_the_doctor_counts_what_waits_and_prints_no_value(tree, monkeypatch):
    spec = importlib.util.spec_from_file_location("ea_doctor_identity", ROOT / "scripts" / "ea-doctor.py")
    doctor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(doctor)
    doctor.RESULTS.clear()
    doctor.check_owner_identity()
    assert doctor.RESULTS == [], "not the owner's process: no row"
    _as_owner(monkeypatch)
    doctor.check_owner_identity()
    assert [(r["status"], r["name"]) for r in doctor.RESULTS] == [("INFO", "your addresses and domains")]
    assert not oi.path().exists(), "the doctor writes nothing"
    doctor.RESULTS.clear()
    assert oi.adopt()["written"]
    doctor.check_owner_identity()
    assert [(r["status"], r["name"]) for r in doctor.RESULTS] == [("PASS", "your addresses and domains")]
    doctor.RESULTS.clear()
    _profile(tree, email=ME, alt_emails=[ALIAS, PLANTED],
             institution={"domains": ["example.edu", "elsewhere.example.org"]})
    doctor.check_owner_identity()
    (row,) = doctor.RESULTS
    assert row["status"] == "WARN" and "2 address(es) or domain(s)" in row["detail"]
    assert PLANTED not in json.dumps(row) and "elsewhere.example.org" not in json.dumps(row)
    assert "owner_identity.py show" in row["fix"]


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
