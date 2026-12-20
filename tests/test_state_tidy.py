"""The state tidy (preprocessor/state_tidy.py): old scratch files of the
named classes go into their month's archive and are then removed; report
changes nothing; a name no class holds, a link, a file with more links and
a file of another user are left alone; the sweep runs as the resident, and
the owner's daily step starts it as a child, reads its counts as data,
keeps a record and tells at most once a week. The near-miss log of the
closure check is the owner's own in an owner process. Made-up files in a
scratch tree; the clock is the one the test gives."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tarfile
import time
import types
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
import resident_io as rio  # noqa: E402
import state_tidy as T  # noqa: E402

NOW = 1_800_000_000.0        # 2027-01-15, UTC
DAY = 86400

# Names the tidy must never take, in any folder: staged files the buttons
# read, registries, stores and the briefing (CLAUDE.md, docs/ea).
NEVER = ("pending-event.json", "pending-event-update.json", "pending-event-delete.json",
         "pending-schedule-send.json", "pending-publish.json", "pending-channel.json",
         "pending-rename.json", "pending-google-signin.json", "briefing-latest.json",
         "snoozed-messages.json", "scheduling-decisions.json", "onboarding.json",
         "closure-policy.json", "auto-bridge.json", "muted-groups.json", "bridged-events.json",
         "usage-tips.json", "obligations-ledger.db", "obligations-ledger.db-wal",
         "project-store.db", "list-digest-history.jsonl", "closure-scrubber.log",
         "missed-closures.log", "open-claims-audit.jsonl", "item-feedback.jsonl",
         "fetch-url.log", "notes.txt", "letter.pdf", "debrief.txt", "brief.md",
         ".hidden-brief.txt", "draft-ids.json", "poll-coffee-sol-w1.json",
         "doc-review-12-check.md", "reply-body.txt.bak")


@pytest.fixture(autouse=True)
def resident(monkeypatch):
    """A process that is not the owner's, unless a test says so."""
    monkeypatch.setattr(rio, "_owner_check", lambda: False)


@pytest.fixture
def ea(tmp_path):
    root = tmp_path / "ea"
    for d in ("state", "state/id-handles", "state/mcp", "logs", "letters", "docs"):
        (root / d).mkdir(parents=True)
    return root


def _file(path: Path, text: str = "x", age_days: float = 0.0) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    t = NOW - age_days * DAY
    os.utime(path, (t, t))
    return path


def _archive(ea: Path, name: str) -> dict[str, bytes]:
    with tarfile.open(ea / "state" / T.ARCHIVE_DIR / name, "r:gz") as tf:
        return {m.name: tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()}


def _stamp(age_days: float) -> str:
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime(NOW - age_days * DAY))


# ── the classes ──────────────────────────────────────────────────────

@pytest.mark.parametrize("name,cls", [
    ("reply-brief-w3.txt", "brief"), ("sched-brief.txt", "brief"), ("sched-brief-1a2b3c4d.txt", "brief"),
    ("letter-c1-decline-brief.txt", "brief"), ("morgan-genesis-brief2.txt", "brief"),
    ("reply-body.txt", "body"), ("reply-body-20261201T0101.txt", "body"),
    ("body-pat-2026-01-02.txt", "body"), ("speaker-briefing-body.txt", "body"),
    ("reply-pat.txt", "reply"), ("poll-slots-coffee.json", "poll-slots"), ("doc-review-12.md", "doc-review"),
])
def test_a_name_in_the_state_folder_falls_in_its_class(name, cls):
    assert T.classify("state", name).name == cls


def test_the_other_folders_hold_their_own_names_only():
    assert T.classify("state/mcp", "reply-0123456789abcdef.txt").name == "mcp-reply"
    assert T.classify("state/mcp", "reply-pat.txt") is None
    assert T.classify("state/id-handles", "cron-morning-briefing-20270101.json").name == "id-handles"
    assert T.classify("state", "cron-morning-briefing-20270101.json") is None
    assert T.classify("logs", "closure-scrubber-suppressed.log").name == "near-miss-log"
    assert T.classify("logs", "closure-scrubber-suppressed-seen.json").name == "near-miss-seen"
    assert T.classify("state", "closure-scrubber-suppressed.log") is None


@pytest.mark.parametrize("name", NEVER)
def test_a_record_a_staged_file_or_an_unknown_name_is_in_no_class(name):
    # state/id-handles holds the tables id_handles.save writes and nothing
    # else; state/scratch holds the assistant's scratch and nothing else
    for folder in {c.folder for c in T.CLASSES} - {"state/id-handles", "state/scratch"}:
        got = T.classify(folder, name)
        assert got is None or (folder, name) == ("logs", "closure-scrubber-suppressed.log"), (folder, name)


def test_no_class_reaches_the_owner_s_documents_or_settings():
    for c in T.CLASSES:
        assert c.folder.split("/")[0] in ("state", "logs"), c
        assert c.how in ("pack", "drop") and c.days >= 7 and c.label
    # only the scratch folder's class holds any name, and goes below it
    assert [(c.name, c.folder) for c in T.CLASSES if c.deep] == [("scratch", "state/scratch")]
    assert T.classify("state", "scratch") is None and T.classify("state", "letter.pdf") is None
    # every class with mail or document text is packed before it goes
    assert {c.name for c in T.CLASSES if c.how == "drop"} == {"id-handles", "near-miss-seen"}


# ── the sweep ────────────────────────────────────────────────────────

def _plant(ea: Path) -> dict[str, Path]:
    s, logs = ea / "state", ea / "logs"
    outside = _file(ea.parent / "outside" / "kept.txt", "not the tidy's", 90)
    files = {
        "old_brief": _file(s / "pat-brief.txt", "SAY: yes", 40),
        "young_brief": _file(s / "lee-brief.txt", "SAY: no", 5),
        "old_body": _file(s / "reply-body.txt", "Dear Pat", 40),
        "old_poll": _file(s / "poll-slots-coffee.json", "[\"1\"]", 31),
        "old_mcp": _file(s / "mcp" / "reply-0123456789abcdef.txt", "Thanks", 45),
        "old_handles": _file(s / "id-handles" / "cron-x-1.json", "{}", 10),
        "young_handles": _file(s / "id-handles" / "cron-x-2.json", "{}", 1),
        "near_log": _file(logs / "closure-scrubber-suppressed.log", "{\"id\": \"a\"}\n" * 50, 10),
        "near_seen": _file(logs / "closure-scrubber-suppressed-seen.json", "{}", 40),
        "notes": _file(s / "notes.txt", "mine", 200),
        "staged": _file(s / "pending-event.json", "{}", 200),
        "letter": _file(ea / "letters" / "pat" / "pat-brief.txt", "a letter brief", 200),
        "doc": _file(ea / "docs" / "p" / "reply-body.txt", "a document", 200),
        "outside": outside,
    }
    link = s / "planted-brief.txt"
    link.symlink_to(outside)
    os.utime(link, (NOW - 90 * DAY,) * 2, follow_symlinks=False)
    linked = _file(s / "two-brief.txt", "two links", 90)
    os.link(linked, s / "two.txt")
    files.update(link=link, linked=linked)
    return files


def test_report_counts_what_would_go_and_changes_nothing(ea):
    files = _plant(ea)
    before = {p: p.lstat().st_mtime_ns for p in files.values()}
    res = T.sweep(ea, now=NOW)
    assert res["mode"] == "report" and res["errors"] == []
    got = {k: v["files"] for k, v in res["classes"].items() if v["files"]}
    assert got == {"brief": 1, "body": 1, "poll-slots": 1, "mcp-reply": 1, "id-handles": 1,
                   "near-miss-log": 1, "near-miss-seen": 1}
    assert res["classes"]["brief"]["left"] == 3            # too new, a link, two links
    assert all(p.exists() or p.is_symlink() for p in files.values())
    assert {p: p.lstat().st_mtime_ns for p in files.values()} == before
    assert not (ea / "state" / T.ARCHIVE_DIR).exists()


def test_apply_packs_each_old_file_into_its_month_and_then_removes_it(ea):
    files = _plant(ea)
    res = T.sweep(ea, apply=True, now=NOW)
    assert res["mode"] == "apply" and res["errors"] == []
    for key in ("old_brief", "old_body", "old_poll", "old_mcp", "old_handles", "near_log", "near_seen"):
        assert not files[key].exists(), key
    for key in ("young_brief", "young_handles", "notes", "staged", "letter", "doc", "outside", "linked"):
        assert files[key].exists(), key
    assert files["link"].is_symlink() and files["outside"].read_text() == "not the tidy's"
    assert (ea / "state" / "two.txt").exists()
    month = time.strftime("%Y%m", time.gmtime(NOW - 40 * DAY))
    assert _archive(ea, f"brief-{month}.tar.gz") == {f"{_stamp(40)}-pat-brief.txt": b"SAY: yes"}
    assert _archive(ea, f"body-{month}.tar.gz") == {f"{_stamp(40)}-reply-body.txt": b"Dear Pat"}
    near = time.strftime("%Y%m", time.gmtime(NOW - 10 * DAY))
    assert list(_archive(ea, f"near-miss-log-{near}.tar.gz").values()) == [b"{\"id\": \"a\"}\n" * 50]
    names = sorted(p.name for p in (ea / "state" / T.ARCHIVE_DIR).iterdir())
    assert not any(n.startswith(("id-handles", "near-miss-seen")) for n in names)   # dropped, not packed
    assert all(not n.startswith(".") for n in names)
    assert res["classes"]["brief"] == {"files": 1, "bytes": len("SAY: yes"), "left": 3}
    # a second run finds nothing more
    again = T.sweep(ea, apply=True, now=NOW)
    assert sum(v["files"] for v in again["classes"].values()) == 0 and again["errors"] == []


def test_a_name_used_again_is_a_second_member_of_the_archive(ea):
    s = ea / "state"
    _file(s / "reply-body.txt", "first", 40)
    T.sweep(ea, apply=True, now=NOW)
    _file(s / "reply-body.txt", "second", 35)
    T.sweep(ea, apply=True, now=NOW)
    month = time.strftime("%Y%m", time.gmtime(NOW - 40 * DAY))
    assert _archive(ea, f"body-{month}.tar.gz") == {f"{_stamp(40)}-reply-body.txt": b"first",
                                                     f"{_stamp(35)}-reply-body.txt": b"second"}


def test_a_file_of_another_user_is_left_and_the_old_near_miss_files_go_whoever_made_them(ea, monkeypatch):
    s, logs = ea / "state", ea / "logs"
    theirs = _file(s / "other-brief.txt", "theirs", 60)
    near = _file(logs / "closure-scrubber-suppressed.log", "old", 60)
    seen = _file(logs / "closure-scrubber-suppressed-seen.json", "{}", 60)
    real_stat = os.stat

    def stat_as_another_user(path, *a, **kw):
        st = real_stat(path, *a, **kw)
        if str(path) in (theirs.name, near.name, seen.name):
            fields = {k: getattr(st, k) for k in dir(st) if k.startswith("st_")}
            return types.SimpleNamespace(**{**fields, "st_uid": st.st_uid + 1})
        return st
    monkeypatch.setattr(T.os, "stat", stat_as_another_user)
    res = T.sweep(ea, apply=True, now=NOW)
    assert theirs.exists() and res["classes"]["brief"] == {"files": 0, "bytes": 0, "left": 1}
    assert not near.exists() and not seen.exists()


def test_a_folder_that_is_a_link_is_not_followed(ea):
    elsewhere = ea.parent / "elsewhere"
    old = _file(elsewhere / "cron-x-1.json", "{}", 30)
    (ea / "state" / "id-handles").rmdir()
    (ea / "state" / "id-handles").symlink_to(elsewhere)
    res = T.sweep(ea, apply=True, now=NOW)
    assert old.exists() and res["classes"]["id-handles"]["files"] == 0
    assert any(e.startswith("state/id-handles") for e in res["errors"])


def test_an_archive_that_does_not_read_keeps_every_file_it_would_hold(ea):
    brief = _file(ea / "state" / "pat-brief.txt", "SAY: yes", 40)
    month = time.strftime("%Y%m", time.gmtime(NOW - 40 * DAY))
    _file(ea / "state" / T.ARCHIVE_DIR / f"brief-{month}.tar.gz", "not an archive", 1)
    res = T.sweep(ea, apply=True, now=NOW)
    assert brief.read_text() == "SAY: yes" and res["classes"]["brief"]["files"] == 0
    assert any(e.startswith("brief:") for e in res["errors"])


def test_archives_go_when_their_month_is_six_months_old(ea):
    arch = ea / "state" / T.ARCHIVE_DIR
    for name in ("brief-202607.tar.gz", "brief-202608.tar.gz", "body-202512.tar.gz", "notes-202001.tar.gz"):
        _file(arch / name, "x", 1)
    tmp = _file(arch / ".brief-202612.tar.gz.0123456789ab.tmp", "cut short", 2)
    assert T.sweep(ea, now=NOW)["archives_dropped"] == 2          # report: counted, kept
    assert (arch / "brief-202607.tar.gz").exists()
    res = T.sweep(ea, apply=True, now=NOW)
    assert res["archives_dropped"] == 2
    assert sorted(p.name for p in arch.iterdir()) == ["brief-202608.tar.gz", "notes-202001.tar.gz"]
    assert not tmp.exists()


def test_one_run_takes_at_most_max_files(ea, monkeypatch):
    monkeypatch.setattr(T, "MAX_FILES", 2)
    for i in range(4):
        _file(ea / "state" / "id-handles" / f"run-{i}.json", "{}", 30)
    res = T.sweep(ea, apply=True, now=NOW)
    assert res["classes"]["id-handles"] == {"files": 2, "bytes": 4, "left": 2}


# ── the scratch folder ───────────────────────────────────────────────

def _plant_scratch(ea: Path) -> dict[str, Path]:
    sc = ea / "state" / "scratch"
    outside = _file(ea.parent / "outside" / "old.py", "not the tidy's", 90)
    files = {
        "old_body": _file(sc / "b-pat.txt", "Dear Pat", 40),
        "young_body": _file(sc / "rb-lee.txt", "Dear Lee", 3),
        "old_preview": _file(sc / "draft-preview-1.png", "PNG", 31),
        "old_script": _file(sc / "slots" / "count.py", "print(1)", 50),
        "old_out": _file(sc / "slots" / "run" / "count.out", "1", 50),
        "young_in_folder": _file(sc / "deck" / "notes.md", "today", 1),
        "doc": _file(ea / "docs" / "p" / "proposal.pdf", "a document", 200),
        "unknown": _file(ea / "state" / "proposal-v2.pdf", "left where it is", 200),
        "outside": outside,
    }
    old_empty = sc / "old-empty"
    old_empty.mkdir()
    young_empty = sc / "young-empty"
    young_empty.mkdir()
    for d, age in ((old_empty, 45), (young_empty, 2)):
        os.utime(d, (NOW - age * DAY,) * 2)
    link = sc / "linked"
    link.symlink_to(outside.parent)
    files.update(old_empty=old_empty, young_empty=young_empty, link=link)
    return files


def test_report_counts_the_scratch_folder_at_every_depth_and_changes_nothing(ea):
    files = _plant_scratch(ea)
    res = T.sweep(ea, now=NOW)
    assert res["errors"] == []
    assert res["classes"]["scratch"] == {"files": 4, "bytes": len("Dear Pat" "PNG" "print(1)" "1"),
                                         "left": 3, "folders": 1}   # young body, young note, the link
    assert all(p.exists() for p in files.values())
    assert not (ea / "state" / T.ARCHIVE_DIR).exists()


def test_apply_packs_scratch_by_age_alone_with_its_path_and_removes_an_old_empty_folder(ea):
    files = _plant_scratch(ea)
    res = T.sweep(ea, apply=True, now=NOW)
    assert res["errors"] == []
    for key in ("old_body", "old_preview", "old_script", "old_out", "old_empty"):
        assert not files[key].exists(), key
    for key in ("young_body", "young_in_folder", "young_empty", "doc", "unknown", "outside"):
        assert files[key].exists(), key
    assert files["link"].is_symlink() and files["outside"].read_text() == "not the tidy's"
    got = {}
    for name in sorted(p.name for p in (ea / "state" / T.ARCHIVE_DIR).iterdir()):
        assert name.startswith("scratch-"), name
        got.update(_archive(ea, name))
    assert got == {f"{_stamp(40)}-b-pat.txt": b"Dear Pat", f"{_stamp(31)}-draft-preview-1.png": b"PNG",
                   f"{_stamp(50)}-slots/count.py": b"print(1)", f"{_stamp(50)}-slots/run/count.out": b"1"}
    assert res["classes"]["scratch"]["folders"] == 1
    # a folder the run emptied changed then: it goes once that is 30 days old
    run_dir = ea / "state" / "scratch" / "slots" / "run"
    assert run_dir.is_dir()
    os.utime(run_dir, (NOW, NOW))
    later = T.sweep(ea, apply=True, now=NOW + 31 * DAY)
    assert not run_dir.exists() and not files["young_empty"].exists()
    assert later["classes"]["scratch"]["files"] == 2              # the body and the note, now old
    assert files["doc"].read_text() == "a document" and files["unknown"].read_text() == "left where it is"


def test_the_sweep_goes_no_deeper_than_scratch_depth(ea, monkeypatch):
    monkeypatch.setattr(T, "SCRATCH_DEPTH", 2)
    sc = ea / "state" / "scratch"
    shallow = _file(sc / "a" / "b" / "x.txt", "two down", 40)
    deep = _file(sc / "a" / "b" / "c" / "y.txt", "three down", 40)
    res = T.sweep(ea, apply=True, now=NOW)
    assert not shallow.exists() and deep.exists()
    assert res["classes"]["scratch"]["left"] == 1                # the folder it does not enter


def test_a_scratch_folder_that_is_a_link_or_another_user_s_is_left(ea, monkeypatch):
    elsewhere = _file(ea.parent / "elsewhere" / "old.txt", "x", 90)
    (ea / "state" / "scratch").symlink_to(elsewhere.parent)
    res = T.sweep(ea, apply=True, now=NOW)
    assert elsewhere.exists() and any(e.startswith("state/scratch") for e in res["errors"])
    (ea / "state" / "scratch").unlink()
    theirs = _file(ea / "state" / "scratch" / "theirs" / "old.txt", "x", 90)
    real_open = T._open_dir

    def another_user(name, parent=None):
        if name == "theirs":
            raise PermissionError(f"{name} is not a folder of this user")
        return real_open(name, parent)
    monkeypatch.setattr(T, "_open_dir", another_user)
    res = T.sweep(ea, apply=True, now=NOW)
    assert theirs.exists()
    assert res["errors"] == ["scratch: a folder below state/scratch: PermissionError"]


def test_a_scratch_folder_that_does_not_list_is_named_and_the_rest_goes_on(ea):
    sc = ea / "state" / "scratch"
    shut = sc / "shut"
    _file(shut / "x.txt", "x", 40)
    old = _file(sc / "b-pat.txt", "Dear Pat", 40)
    shut.chmod(0o300)
    try:
        res = T.sweep(ea, apply=True, now=NOW)
    finally:
        shut.chmod(0o700)
    if os.geteuid() == 0:
        pytest.skip("root lists any folder")
    assert res["errors"] == ["scratch: a folder below state/scratch: PermissionError"]
    assert not old.exists() and (shut / "x.txt").exists()


def test_what_no_class_holds_at_the_top_of_state_is_counted_by_kind_and_left(ea):
    s = ea / "state"
    kept = [_file(s / "proposal-v2.pdf", "p" * 10, 200), _file(s / "budget.XLSX", "b" * 5, 90),
            _file(s / "preview-1.png", "i" * 3, 40), _file(s / "count_slots.py", "c", 40),
            _file(s / "run.err", "e", 40), _file(s / "ledger.db", "d", 40), _file(s / "notes.txt", "n", 40),
            _file(s / "browser" / "shot.png", "s", 40), _file(ea / "docs" / "p" / "proposal.pdf", "d", 200)]
    (s / "link.pdf").symlink_to(kept[0])
    res = T.sweep(ea, apply=True, now=NOW)
    assert res["left_in_state"] == {"documents": {"files": 2, "bytes": 15},
                                    "images": {"files": 1, "bytes": 3},
                                    "scripts": {"files": 2, "bytes": 2}}
    assert all(p.exists() for p in kept)
    assert T.left_kind(".pdf") is None and T.left_kind("x.tar.gz") is None


def test_the_line_and_the_tell_name_what_is_left_in_state(owner, monkeypatch, capsys):
    def child(argv):
        owner.argv.append(argv)
        res = T.empty("report")
        res["classes"]["scratch"] = {"files": 4, "bytes": 2_000_000, "left": 1, "folders": 2}
        res["left_in_state"]["documents"] = {"files": 146, "bytes": 117_000_000}
        res["left_in_state"]["scripts"] = {"files": 92, "bytes": 300_000}
        return 0, json.dumps(res) + "\n", ""
    monkeypatch.setattr(T, "RUN", child)
    T.run(now=NOW)
    line = capsys.readouterr().out
    assert "scratch 4 (2.0 MB)" in line and "empty folders 2" in line
    assert "left in state, never taken: 146 documents (117.0 MB), 92 scripts (0.3 MB)" in line
    told = owner.told[-1]
    assert "- Scratch files: 4 (2.0 MB)" in told
    assert "never removes these files in my state folder: 146 documents (117.0 MB), 92 scripts" in told
    assert "Move or delete the old files yourself." in told


def test_the_sweep_refuses_to_run_in_an_owner_process(ea, monkeypatch, capsys):
    monkeypatch.setattr(rio, "_owner_check", lambda: True)
    brief = _file(ea / "state" / "pat-brief.txt", "SAY: yes", 40)
    with pytest.raises(PermissionError):
        T.sweep(ea, apply=True, now=NOW)
    assert T.main(["sweep", "--apply", "--ea-dir", str(ea), "--now", str(NOW)]) == 2
    assert brief.exists()


def test_the_sweep_command_prints_one_line_of_counts(ea, capsys):
    _file(ea / "state" / "pat-brief.txt", "SAY: yes", 40)
    assert T.main(["sweep", "--ea-dir", str(ea), "--now", str(NOW)]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["mode"] == "report" and out["classes"]["brief"]["files"] == 1


# ── the switch and the daily step ────────────────────────────────────

@pytest.fixture
def owner(tmp_path, monkeypatch, ea):
    """An owner process: its private dir, the resident's home, a child
    that answers with the counts the test gives, and a tell that is kept."""
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setenv("EA_BOT_HOME", str(tmp_path / "bot"))
    monkeypatch.setattr(rio, "_owner_check", lambda: True)
    box = types.SimpleNamespace(argv=[], told=[], answer=None, private=private)

    def child(argv):
        box.argv.append(argv)
        res = T.empty("apply" if "--apply" in argv else "report")
        res["classes"]["brief"] = {"files": 316, "bytes": 580_000, "left": 179}
        res["classes"]["id-handles"] = {"files": 999, "bytes": 24_180_000, "left": 50}
        return 0, (box.answer if box.answer is not None else json.dumps(res)) + "\n", ""
    monkeypatch.setattr(T, "RUN", child)
    monkeypatch.setattr(T, "tell", lambda text: box.told.append(text) or True)
    return box


def test_with_no_switch_the_step_reports_and_starts_the_sweep_as_the_resident(owner, capsys):
    assert T.mode() == "report"
    rec = T.run(now=NOW)
    (argv,) = owner.argv
    assert argv[1:5] == ["-n", "-u", "ea-bot", T._python()] and argv[5] == "-I"
    assert argv[6] == str(Path(os.environ["EA_BOT_HOME"]) / "ea-system" / "preprocessor" / "state_tidy.py")
    assert argv[7] == "sweep" and "--apply" not in argv
    assert argv[argv.index("--ea-dir") + 1] == os.path.realpath(os.environ["EA_DIR"])
    line = capsys.readouterr().out
    assert "state tidy (report only): would remove 1,315 files, 24.8 MB" in line
    assert "brief 316 (0.6 MB)" in line and "set apply" in line
    assert rec["told"] is True and len(owner.told) == 1
    assert "1,315 old scratch files" in owner.told[0] and "I removed nothing" in owner.told[0]
    assert "- Email briefs: 316 (0.6 MB)" in owner.told[0]
    stored = [json.loads(x) for x in (owner.private / "logs" / T.RUNS_FILE).read_text().splitlines()]
    assert stored[-1]["mode"] == "report" and stored[-1]["told"] is True


def test_the_owner_is_told_at_most_once_a_week(owner):
    T.run(now=NOW)
    T.run(now=NOW + 3 * DAY)
    assert len(owner.told) == 1
    T.run(now=NOW + 7 * DAY)
    assert len(owner.told) == 2


def test_apply_is_the_owner_s_choice_and_off_starts_nothing(owner, capsys):
    assert T.main(["set", "apply"]) == 0
    assert T.mode() == "apply"
    assert (owner.private / T.SWITCH_FILE).stat().st_mode & 0o777 == 0o600
    T.run(now=NOW)
    assert "--apply" in owner.argv[-1]
    assert "state tidy (apply): removed 1,315 files" in capsys.readouterr().out
    assert owner.told[-1].startswith("Tidy: I removed 1,315 old scratch files")
    T.run(now=NOW, dry_run=True)
    assert "--apply" not in owner.argv[-1]                      # a dry run counts only
    T.set_mode("off")
    n = len(owner.argv)
    assert T.run(now=NOW) == {"mode": "off"} and len(owner.argv) == n


def test_in_apply_the_tell_sums_what_went_since_the_last_one(owner):
    T.set_mode("apply")
    T.run(now=NOW)
    T.run(now=NOW + DAY)
    T.run(now=NOW + 7 * DAY)
    assert "2,630 old scratch files" in owner.told[-1]          # the two runs since the first tell


def test_a_switch_that_does_not_pass_the_owner_checks_means_report(owner):
    path = owner.private / T.SWITCH_FILE
    path.write_text(json.dumps({"mode": "apply"}))
    path.chmod(0o666)
    assert T.mode() == "report"
    path.chmod(0o600)
    path.write_text("not json")
    assert T.mode() == "report"


def test_settings_page_writes_the_switch_privately_and_shows_the_last_run(owner, capsys):
    page = T.WebSettings()
    assert page.get() == {"mode": "report", "last": None}
    for value in ("apply", "off", "report"):
        out = page.save({"mode": value}, who={"credential": "cookie"})
        assert out["mode"] == value and out["saved"] is True
        path = owner.private / T.SWITCH_FILE
        assert json.loads(path.read_text()) == {"mode": value}
        assert path.stat().st_mode & 0o777 == 0o600
        assert T.mode() == value
    for bad in ({"mode": "now"}, {"mode": "apply", "x": 1}, {}, "apply", None):
        with pytest.raises(ValueError, match="Report, On or Off"):
            page.save(bad)
    assert T.mode() == "report"
    T.run(now=NOW)
    last = page.get()["last"]
    assert last["mode"] == "report" and last["files"] == 1315 and last["at"] == int(NOW)
    assert "Settings" in T.tell_text(T.run(now=NOW), []) and "set apply" not in T.tell_text(T.run(now=NOW), [])


def test_home_s_settings_page_serves_the_tidy_switch_beside_it(owner):
    import home_screen
    fe = types.SimpleNamespace(settings_pages={}, cfg={}, home=None)
    home_screen.HomeSettings(fe)
    page = fe.settings_pages["tidy"]
    assert isinstance(page, T.WebSettings)
    home_screen.HomeSettings(fe)
    assert fe.settings_pages["tidy"] is page


def test_the_child_s_answer_is_data(owner, capsys):
    owner.answer = "Traceback: something"
    rec = T.run(now=NOW)
    assert T.totals(rec) == (0, 0) and rec["errors"][0].startswith("the sweep did not answer")
    assert owner.told == []
    got = T.clean(json.dumps({"classes": {"brief": {"files": True, "bytes": -4, "left": "9"},
                                          "made-up": {"files": 7}},
                              "errors": ["a\nb", 5], "archives_dropped": 10 ** 20}), "report")
    assert got["classes"]["brief"] == {"files": 0, "bytes": 0, "left": 0}
    assert "made-up" not in got["classes"] and got["errors"] == ["a b"] and got["archives_dropped"] == 0


def test_outside_an_owner_process_the_step_sweeps_in_process(tmp_path, monkeypatch, ea, capsys):
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(T, "RUN", lambda argv: pytest.fail("no child outside an owner process"))
    monkeypatch.setattr(T, "tell", lambda text: True)
    brief = _file(ea / "state" / "pat-brief.txt", "SAY: yes", 40)
    T.set_mode("apply")
    rec = T.run(now=NOW)
    assert not brief.exists() and rec["classes"]["brief"]["files"] == 1


def test_the_daily_tick_runs_the_tidy_after_the_rotation_and_survives_its_failure(monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("persistence_digest_tick", REPO / "scripts" / "persistence-digest.py")
    tick = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tick)
    src = (REPO / "scripts" / "persistence-digest.py").read_text()
    assert src.index("rotate_logs()\n        tidy_state()") > 0
    calls = []
    monkeypatch.setattr(T, "run", lambda: calls.append("run"))
    tick.tidy_state()
    assert calls == ["run"]
    monkeypatch.setattr(T, "run", lambda: 1 / 0)
    tick.tidy_state()
    assert "state tidy failed: ZeroDivisionError" in capsys.readouterr().err


# ── the closure check's near-miss log ────────────────────────────────

def test_an_owner_process_keeps_the_near_miss_log_in_its_private_log_folder(tmp_path, monkeypatch):
    import closure_scrubber as cs
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(private))
    monkeypatch.setattr(cs, "LOG_PATH", tmp_path / "ea" / "logs" / "closure-scrubber.log")
    monkeypatch.setattr(rio, "_owner_check", lambda: True)
    monkeypatch.setattr(rio, "_spawn", lambda argv: pytest.fail("the near-miss log went through the child"))
    assert cs._suppressed_log_path() == private / "logs" / cs.SUPPRESSED_LOG_NAME
    miss = {"id": "row-1", "signal": "calendar", "event_subject": "Made-up meeting",
            "suppressed_because": "0 usable overlap tokens", "why": "x"}
    cs._append_near_misses(cs._new_near_misses([miss]))
    cs._append_near_misses(cs._new_near_misses([miss]))        # the same miss is written once
    log = private / "logs" / cs.SUPPRESSED_LOG_NAME
    assert [json.loads(x)["id"] for x in log.read_text().splitlines()] == ["row-1"]
    assert log.stat().st_mode & 0o777 == 0o600
    assert (private / "logs" / cs.SUPPRESSED_SEEN_NAME).exists()
    assert not (tmp_path / "ea" / "logs").exists()             # nothing in the shared folder


def test_outside_an_owner_process_the_near_miss_log_stays_beside_the_audit_log(tmp_path, monkeypatch):
    import closure_scrubber as cs
    monkeypatch.setattr(cs, "LOG_PATH", tmp_path / "logs" / "closure-scrubber.log")
    assert cs._suppressed_log_path() == tmp_path / "logs" / cs.SUPPRESSED_LOG_NAME
    cs._append_near_misses(cs._new_near_misses([{"id": "row-2"}]))
    assert json.loads((tmp_path / "logs" / cs.SUPPRESSED_LOG_NAME).read_text())["id"] == "row-2"
