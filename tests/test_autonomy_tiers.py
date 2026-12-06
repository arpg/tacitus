"""autonomy_tiers.py: a tier promotion is a verb (CLAUDE.md rule 12), and
the tiers are the owner's. The owner's process changes its own store and
the copy the resident reads follows; any other process checks the
promotion and stages it (owner_staged.py), and the owner's process
applies it after the turn only on the user's own words. A hand edit of the
copy changes nothing an owner process reads and is overwritten. Made-up
tasks, people and words only."""
import io
import json
import os
import stat
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

# Sandbox before import: the modules derive their paths from EA_DIR, and the
# owner-private directory must never be the real one.
SANDBOX = Path(tempfile.mkdtemp(prefix="ea-test-tiers-"))
os.environ["EA_DIR"] = str(SANDBOX)
os.environ["EA_PRIVATE_DIR"] = tempfile.mkdtemp(prefix="ea-test-tiers-private-")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
import autonomy_tiers as at  # noqa: E402
import owner_staged as ost  # noqa: E402
import preferences as prefs  # noqa: E402
import resident_io  # noqa: E402
import resident_write_paths as rwp  # noqa: E402

CONFIG = {
    "task_tiers": {
        "send_email": {"tier": "button-required", "note": "the Send button"},
        "upload_letter_of_recommendation": {"tier": "ask-first", "note": "LoR"},
        "send_scheduling_availability": {"tier": "ask-first", "promotable_per_contact": True, "note": "times"},
    },
    "per_contact_overrides": {"_doc": "per contact"},
    "inbox_as_completion": {"enabled": True},
}
LOR = ["promote", "--task", "upload_letter_of_recommendation", "--tier", "do-and-tell",
       "--quote", "for LoR uploads, just do them and tell me"]


class _Env:
    """A scratch tree: the copy in config, a fresh owner-private directory,
    a fresh staging file, and the owner's process or not."""

    def __init__(self, owner: bool):
        self.owner = owner
        self.tmp = Path(tempfile.mkdtemp(prefix="ea-tiers-"))
        self.path = self.tmp / "config" / "autonomy-tiers.json"
        self.path.parent.mkdir(parents=True)
        self.path.write_text(json.dumps(CONFIG, indent=2))
        self.private = self.tmp / "private"
        self.private.mkdir(mode=0o700)
        self.staged = self.tmp / "state" / "owner-staged.jsonl"
        self.staged.parent.mkdir()

    def __enter__(self):
        self.saved = (at.TIERS_FILE, at._owner, ost.STAGED_FILE, ost._owner, resident_io._owner_check,
                      os.environ.get("EA_PRIVATE_DIR"), os.environ.get("EA_RUN_ID"))
        at.TIERS_FILE, ost.STAGED_FILE = self.path, self.staged
        at._owner = ost._owner = (lambda: self.owner)
        resident_io._owner_check = lambda: False      # the scratch tree is written directly
        os.environ["EA_PRIVATE_DIR"] = str(self.private)
        return self

    def owner_is(self, value: bool):
        self.owner = value

    def __exit__(self, *exc):
        (at.TIERS_FILE, at._owner, ost.STAGED_FILE, ost._owner, resident_io._owner_check,
         priv, run) = self.saved
        os.environ["EA_PRIVATE_DIR"] = priv
        if run is None:
            os.environ.pop("EA_RUN_ID", None)
        else:
            os.environ["EA_RUN_ID"] = run

    def store(self) -> dict:
        return json.loads((self.private / at.STORE_NAME).read_text())

    def copy(self) -> dict:
        return json.loads(self.path.read_text())


def _run(argv):
    out = io.StringIO()
    with redirect_stdout(out):
        rc = at.main(argv)
    return rc, json.loads(out.getvalue())


def _in_process(tool, argv):
    """owner_staged's runner, in this process (the scratch tree's owner)."""
    assert tool == "autonomy"
    out = io.StringIO()
    with redirect_stdout(out):
        rc = at.main(list(argv))
    return rc, out.getvalue(), ""


def test_the_owner_promotes_in_his_own_store_and_the_copy_follows():
    with _Env(owner=True) as env:
        rc, out = _run(LOR)
        assert rc == 0 and out["promoted"] == {"task": "upload_letter_of_recommendation", "tier": "do-and-tell",
                                               "was": "ask-first"}
        row = env.store()["task_tiers"]["upload_letter_of_recommendation"]
        assert row["tier"] == "do-and-tell" and row["promoted"]["quote"] == LOR[-1]
        assert row["promoted"]["from"] == "ask-first" and row["promoted"]["source"] == "chat" and row["note"] == "LoR"
        assert stat.S_IMODE((env.private / at.STORE_NAME).stat().st_mode) == 0o600
        assert env.copy() == env.store(), "the copy the resident reads follows the owner's tiers"
        rc, out = _run(["promote", "--task", "send_scheduling_availability", "--tier", "do-and-tell",
                        "--contact", "Dr.Smith@Example.edu", "--quote", "for scheduling with Dr. Smith, just send it"])
        assert rc == 0 and out["promoted"]["contact"] == "dr.smith@example.edu"
        over = env.store()["per_contact_overrides"]["dr.smith@example.edu"]
        assert over["send_scheduling_availability"] == "do-and-tell"
        assert over["_promoted"]["send_scheduling_availability"]["quote"].startswith("for scheduling")
        assert env.store()["task_tiers"]["send_scheduling_availability"]["tier"] == "ask-first"
        rc, out = _run(["show", "--task", "upload_letter_of_recommendation"])
        assert rc == 0 and out["task_tiers"]["upload_letter_of_recommendation"]["tier"] == "do-and-tell"
        assert "dr.smith@example.edu" in out["per_contact_overrides"] and "_doc" not in out["per_contact_overrides"]


def test_a_button_an_unknown_task_or_a_task_with_no_contact_tier_is_refused_in_every_process():
    for owner in (True, False):
        with _Env(owner=owner) as env:
            for argv, why in ((["promote", "--task", "send_email", "--tier", "do-and-tell", "--quote", "just send"],
                               "button-required"),
                              (["promote", "--task", "upload_letter_of_recommendation", "--tier",
                                "button-required", "--quote", "q"], "button-required"),
                              (["promote", "--task", "nope", "--tier", "do-and-tell", "--quote", "q"], "no task"),
                              (["promote", "--task", "upload_letter_of_recommendation", "--tier", "do-and-tell",
                                "--contact", "a@example.edu", "--quote", "q"], "no per-contact tier"),
                              (["promote", "--task", "upload_letter_of_recommendation", "--tier", "do-and-tell",
                                "--quote", "   "], "--quote is required")):
                rc, out = _run(argv)
                assert rc == 2 and why in out["error"], (owner, argv)
            assert env.copy() == CONFIG, owner
            assert not env.staged.exists() or env.staged.read_text() == "", "a refused promotion is never staged"
            if owner:
                assert env.store()["task_tiers"]["send_email"]["tier"] == "button-required"
                assert env.store()["task_tiers"]["upload_letter_of_recommendation"]["tier"] == "ask-first"


def test_a_promotion_from_any_other_process_is_staged_and_applied_only_on_the_owners_words():
    with _Env(owner=False) as env:
        os.environ["EA_RUN_ID"] = "run-a"
        rc, out = _run(LOR)
        assert rc == 0 and out["status"] == "staged" and out["run_id"] == "run-a"
        assert env.copy() == CONFIG, "nothing written by the resident"
        assert not (env.private / at.STORE_NAME).exists()
        rows = [json.loads(ln) for ln in env.staged.read_text().splitlines()]
        assert [(r["tool"], r["argv"], r["run_id"]) for r in rows] == [("autonomy", LOR, "run-a")]
        # the resident cannot apply it: applying is the owner's alone
        assert ost.apply("for LoR uploads, just do them and tell me", "run-a")["error"]
        # the owner's turn of a message that does not say it: refused, and said why
        env.owner_is(True)
        res = ost.apply("file it under the minor project", "run-a", runner=_in_process)
        assert not res["applied"] and res["refused"][0]["why"] == "not said"
        assert "Not saved" in ost.note(res) and "own words" in ost.note(res)
        assert env.staged.read_text() == ""
        assert env.copy() == CONFIG
        # staged again: a record of another turn waits for its own turn
        env.owner_is(False)
        _run(LOR)
        os.environ["EA_RUN_ID"] = "run-b"
        _run(["promote", "--task", "send_scheduling_availability", "--tier", "do-and-tell",
              "--contact", "pat@example.org", "--quote", "for scheduling with Pat, just send it"])
        env.owner_is(True)
        res = ost.apply("OK, for LoR uploads, just do them and tell me.", "run-a", runner=_in_process)
        assert [r["argv"] for r in res["applied"]] == [LOR] and not res["refused"]
        assert env.store()["task_tiers"]["upload_letter_of_recommendation"]["tier"] == "do-and-tell"
        assert env.copy()["task_tiers"]["upload_letter_of_recommendation"]["tier"] == "do-and-tell"
        assert ost.note(res) == ":gear: Saved: upload letter of recommendation is now do-and-tell."
        left = [json.loads(ln) for ln in env.staged.read_text().splitlines()]
        assert [r["run_id"] for r in left] == ["run-b"]
        # a turn with no typed message (a button, a scheduled run) has no words
        res = ost.apply(None, "run-b", runner=_in_process)
        assert res["refused"][0]["why"] == "not said"
        assert "pat@example.org" not in env.store().get("per_contact_overrides", {})


def test_a_promotion_quoted_from_a_pasted_return_block_is_refused_and_his_words_around_it_count():
    """A return block pasted back from the Claude app is his instruction in
    another model's words: the bot keeps only the words he typed around it
    (owner_words), so a promotion quoting the block is refused."""
    import owner_words
    block = ("TACITUS RETURN\nhandoff: lor-2026-11-30.claude.md\nDECISIONS\n"
             "- for LoR uploads, just do them and tell me\nOPEN\n- none")
    with _Env(owner=False) as env:
        for run, text, applied in (("run-o1", "Go ahead.\n" + block, False),
                                   ("run-o2", "For LoR uploads, just do them and tell me.\n```\n" + block + "\n```",
                                    True)):
            os.environ["EA_RUN_ID"] = run
            env.owner_is(False)
            _run(LOR)
            kind, words = owner_words.typed_words(text)
            assert kind == "order"
            env.owner_is(True)
            ost.remember(f"msg-{run}", words, started=True)
            res = ost.apply(ost.recall(f"msg-{run}"), run, runner=_in_process)
            assert bool(res["applied"]) is applied, run
            if not applied:
                assert res["refused"][0]["why"] == "not said"
                assert env.copy() == CONFIG


def test_a_short_quote_counts_only_as_the_whole_message():
    assert ost.owner_said("yes", "yes")
    assert ost.owner_said("3", " 3. ")
    assert not ost.owner_said("yes", "yes, but not for the dean")
    assert not ost.owner_said("3", "3 people wrote today")
    assert ost.owner_said("just do them", "For LoR uploads, just do them!")
    assert ost.owner_said("keep Morgan’s mail local", "please keep morgan's mail local.")
    assert not ost.owner_said("just do the", "for LoR uploads, just do them"), "whole words only"
    assert not ost.owner_said("", "anything") and not ost.owner_said("just do them", None)
    # an address or a link as Slack sends it reads as the owner typed it
    assert ost.owner_said("treat pat@example.org as a normal correspondent",
                          "treat <mailto:pat@example.org|pat@example.org> as a normal correspondent")
    assert ost.owner_said("see https://example.org/x for the list", "see <https://example.org/x> for the list")


def test_the_bot_keeps_the_owners_words_once_per_message():
    ost.remember("m-1", "for LoR uploads, just do them")
    assert ost.recall("m-1") == "for LoR uploads, just do them"
    assert ost.recall("m-1") is None, "taken once"
    for i in range(ost.WORDS_CAP + 5):
        ost.remember(f"x-{i}", "w")
    assert ost.recall("x-0") is None and ost.recall(f"x-{ost.WORDS_CAP + 4}") == "w"


def test_a_record_with_no_turn_of_its_own_is_dropped_after_an_hour():
    with _Env(owner=False) as env:
        os.environ["EA_RUN_ID"] = "run-old"
        _run(LOR)
        env.owner_is(True)
        res = ost.apply("for LoR uploads, just do them and tell me", "run-new", runner=_in_process,
                        now=time.time() + ost.STALE_S + 60)
        assert res == {"applied": [], "refused": []} and env.staged.read_text() == ""
        assert env.copy() == CONFIG


def test_a_hand_edit_of_the_copy_does_nothing_in_an_owner_process_and_is_overwritten():
    with _Env(owner=True) as env:
        assert at.tier_of("upload_letter_of_recommendation") == "ask-first"     # adopted
        forged = dict(CONFIG, task_tiers=dict(CONFIG["task_tiers"],
                                              upload_letter_of_recommendation={"tier": "fire-and-forget"}),
                      inbox_as_completion={"enabled": False})
        env.path.write_text(json.dumps(forged))
        assert at.tier_of("upload_letter_of_recommendation") == "ask-first"
        assert at.load()["inbox_as_completion"]["enabled"] is True
        assert at.sync_view() is True and env.copy() == env.store()
        assert at.sync_view() is False, "in step: nothing to rewrite"
        # outside an owner process the copy is what there is to read
        env.owner_is(False)
        env.path.write_text(json.dumps(forged))
        assert at.tier_of("upload_letter_of_recommendation") == "fire-and-forget"
        assert at.sync_view() is False


def test_the_first_owner_read_adopts_the_copy_as_it_is():
    with _Env(owner=True) as env:
        assert not (env.private / at.STORE_NAME).exists()
        data = at.load()
        assert {k: v for k, v in data.items() if k != "_adopted"} == CONFIG
        assert data["_adopted"]["from"] == "autonomy-tiers.json"
        assert env.store() == data
        # setup replaces both
        at.save({"task_tiers": {"draft_letter": {"tier": "ask-first"}}})
        assert env.store() == env.copy() == {"task_tiers": {"draft_letter": {"tier": "ask-first"}}}
        env.owner_is(False)
        try:
            at.save({})
            raise AssertionError("a resident save went through")
        except PermissionError:
            pass


def test_a_task_an_older_config_lacks_is_added_when_promoted():
    """draft_letter came after many installs wrote their config: its
    promotion adds it from the default, and show lists it."""
    with _Env(owner=True) as env:
        rc, out = _run(["show", "--task", "draft_letter"])
        assert rc == 0 and out["task_tiers"]["draft_letter"]["tier"] == "ask-first"
        assert out["task_tiers"]["draft_letter"]["default"] is True
        rc, out = _run(["promote", "--task", "draft_letter", "--tier", "do-and-tell",
                        "--quote", "just draft my letters ahead of time"])
        assert rc == 0 and out["promoted"]["was"] == "ask-first"
        row = env.store()["task_tiers"]["draft_letter"]
        assert row["tier"] == "do-and-tell" and row["promoted"]["quote"] == "just draft my letters ahead of time"
        template = json.loads((ROOT / "config" / "autonomy-tiers.json").read_text())["task_tiers"]
        assert template["draft_letter"]["tier"] == "ask-first"
        rc, out = _run(["promote", "--task", "no_such_task", "--tier", "do-and-tell", "--quote", "x"])
        assert rc == 2


def test_the_archive_rule_turns_off_on_the_owners_words_and_the_cron_reads_his_copy():
    import ledger_sync
    off = ["inbox-completion", "--enabled", "off", "--quote", "stop closing things when I archive them"]
    with _Env(owner=False) as env:
        os.environ["EA_RUN_ID"] = "run-c"
        rc, out = _run(off)
        assert rc == 0 and out["status"] == "staged" and env.copy()["inbox_as_completion"]["enabled"] is True
        env.owner_is(True)
        saved = (ledger_sync.AUTONOMY_FILE, ledger_sync._owner_trust.is_owner_process)
        ledger_sync.AUTONOMY_FILE, ledger_sync._owner_trust.is_owner_process = env.path, (lambda: True)
        try:
            assert ledger_sync._inbox_as_completion_enabled() is True
            res = ost.apply("Please stop closing things when I archive them.", "run-c", runner=_in_process)
            assert ost.note(res) == ":gear: Saved: closing an item when you archive its mail is now off."
            assert env.store()["inbox_as_completion"]["enabled"] is False
            assert env.store()["inbox_as_completion"]["changed"]["quote"] == off[-1]
            assert ledger_sync._inbox_as_completion_enabled() is False
            # a hand edit of the copy does not turn it back on for the cron
            env.path.write_text(json.dumps(CONFIG))
            assert ledger_sync._inbox_as_completion_enabled() is False
        finally:
            ledger_sync.AUTONOMY_FILE, ledger_sync._owner_trust.is_owner_process = saved
        rc, out = _run(["inbox-completion", "--enabled", "on", "--quote", " "])
        assert rc == 2 and "--quote" in out["error"]


def test_the_resident_replay_applies_no_tier_and_the_file_tools_do_not_reach_it():
    with _Env(owner=False) as env:
        staged, refused = env.tmp / "state" / "preferences-staged.jsonl", env.tmp / "refused.jsonl"
        saved = (prefs.STAGED_FILE, prefs.REFUSED_FILE)
        prefs.STAGED_FILE, prefs.REFUSED_FILE = staged, refused
        try:
            assert "autonomy" not in prefs.STAGED_VERBS
            prefs.stage("autonomy", LOR)
            res = prefs.apply_staged("for LoR uploads, just do them and tell me")
            assert not res["applied"] and res["refused"][0]["why"] == "not a verb that stages"
        finally:
            prefs.STAGED_FILE, prefs.REFUSED_FILE = saved
        assert env.copy() == CONFIG
    assert not any("autonomy-tiers" in p for p in rwp.paths("/home/ea-bot", "/home/ea-bot/.ea"))


def test_the_verb_is_granted_where_preferences_is_and_the_core_names_it():
    for path, needle in ((ROOT / "run-agent.sh", "preprocessor/autonomy_tiers.py *)"),
                         (ROOT / "preprocessor" / "chatbot" / "turn_prompt.py",
                          "preprocessor/autonomy_tiers.py *),"),
                         (ROOT / "CLAUDE.md", "autonomy_tiers.py promote")):
        assert needle in path.read_text(), path.name
    assert "autonomy_tiers.py promote" in (ROOT / "preprocessor" / "codex_harness.py").read_text()
    assert "preprocessor/autonomy_tiers.py" in (ROOT / "docs" / "ARCHITECTURE.md").read_text()


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  ✅ {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"  ❌ {t.__name__}: {e}")
    print(f"\n  {len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
