"""scan-attachments reads a message's PDFs as the resident (#635).

The verb lists a message's files and fetches each PDF through the
provider's own mediated reads (get-attachments, then download-attachment
into a folder of its own under the EA state folder), and reads the text in
its own process: no PDF parser runs where the mail token is. Before, the
mediator ran the verb as the owner and the owner's child parsed the PDFs.

These tests hold that the answer is the one the owner-side scan gave: the
same hints for the same files, the same files skipped, and the keep levels
and sealed mail as before, per mode and lane, with the real gate
(mail_privacy.release_precheck and release_filter) and the real owner-side
handlers. The reference is the owner-side scan itself
(pdf_utils.scan_message_pdf_attachments, which the preprocessor still
runs) behind the gate the mediator put in front of the old verb. Made-up
people, domains and files only; nothing reaches the network or the real
private dir.
"""
import base64
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

# graph_client binds EA_DIR at import.
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-scan-")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "preprocessor"))
sys.path.insert(0, str(ROOT / "tests"))

import attachment_reads as ar  # noqa: E402
import file_check_mail  # noqa: E402
import graph_actions as ga  # noqa: E402
import item_context  # noqa: E402
import mail_gate as mg  # noqa: E402
import mail_mediation as MM  # noqa: E402
import mail_mediator  # noqa: E402
import mail_privacy as mp  # noqa: E402
import owner_trust  # noqa: E402
import pdf_utils  # noqa: E402
import preferences as prefs  # noqa: E402
import privacy_rules as pr  # noqa: E402
import remote_llm as rl  # noqa: E402

NOW = datetime(2026, 11, 3, 18, 0, tzinfo=timezone.utc)
ME = "owner@example.edu"
APPLICANT = "morgan.applicant@mail.example.net"
COLLEAGUE = "kim@partner.example.org"
APPLY_SUBJECT = "Prospective PhD student, Fall 2027"
APPLY_BODY = ("Dear Professor, I am a prospective PhD student and I am seeking PhD positions in "
              "your lab. My CV is attached.")
RECORD = {"sensitivity": "normal", "confidential_kind": "none", "needs_reply": True,
          "ask": "Asks to join the lab.", "deadline": "", "deadline_text": "",
          "scheduling": "none", "offered_times": [], "people": [], "tone": [],
          "state": "needs-reply", "domain": "research",
          "summary": "A prospective student asks about the lab."}

# The PDFs' bytes, and the text a PDF reader takes from each.
CALL = b"%PDF-1.4 made-up call for proposals"
FORM = b"%PDF-1.4 made-up form"
BROKEN = b"not a pdf"
TEXTS = {
    CALL: ("Please submit your application to apply@grants.example.org no later than March 3, 2027. "
           "Upload it at https://portal.example.org/apply before the deadline.\n\n"
           "Questions go to office@grants.example.org.", pdf_utils.OK),
    FORM: ("Return the form to forms@dept.example.edu.", pdf_utils.OK),
    BROKEN: ("", "failed: pypdf: PdfReadError: made-up"),
}


def _att(aid, name, ctype, data, size=None):
    return {"@odata.type": "#microsoft.graph.fileAttachment", "id": aid, "name": name,
            "contentType": ctype, "size": len(data) if size is None else size, "isInline": False,
            "contentId": None, "contentBytes": base64.b64encode(data).decode()}


# Four PDFs and a photo. The scan reads the first three PDFs: call.pdf,
# broken.pdf, and huge.pdf, which it skips for its size; "Form" (a PDF by
# its type alone) is the fourth and is not read.
WITH_PDFS = [
    _att("AAMkPHOTO1=", "photo.jpg", "image/jpeg", b"\xff\xd8\xff made-up"),
    _att("AAMkCALL1=", "call.pdf", "application/pdf", CALL),
    _att("AAMkBROKE1=", "broken.pdf", "application/pdf", BROKEN),
    _att("AAMkHUGE1=", "huge.pdf", "application/pdf", CALL, size=3_000_000),
    _att("AAMkFORM1=", "Form", "application/pdf", FORM),
]
NO_PDF = WITH_PDFS[:1]


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_cfg(d, **over):
    cfg = {"endpoint": "https://llm.example.edu/v1", "model": "m-1", "mail": "enforce",
           "scheduling": "off", "shadow_until": "2099-01-01",
           "keep_from_frontier": {"domains": ["mil"], "addresses": [], "admissions": True}}
    cfg.update(over)
    owner_trust.write_owner_file(d / rl.CONFIG_FILE, json.dumps(cfg).encode(), mode=0o600)
    mp._INDEX_CACHE.update(mtime=None, index=None)
    pr.reset()


class _BodyGraph:
    MAIL_FIELDS = "id"

    def __init__(self, body):
        self.body = body

    def get_message_full(self, mid):
        return {"body": {"contentType": "text", "content": self.body}}

    def get_attachments(self, mid):
        return []


def _msg(mid, conv, frm=APPLICANT, subject=APPLY_SUBJECT):
    return {"id": mid, "conversationId": conv, "receivedDateTime": _iso(NOW - timedelta(hours=2)),
            "subject": subject, "hasAttachments": True, "isDraft": False,
            "from": {"emailAddress": {"name": "Made Up", "address": frm}},
            "toRecipients": [{"emailAddress": {"address": ME}}], "ccRecipients": []}


def _extract(msg, body):
    rec = mp.process(msg, graph=_BodyGraph(body), cfg=rl.config(),
                     chat=lambda messages, **kw: (dict(RECORD), {"latency_ms": 5}))
    rl.append(mp.EXTRACTIONS, rec)
    mp._INDEX_CACHE.update(mtime=None, index=None)


def _rules(*rows):
    data = {"version": 1, "rules": [], "calibration": []}
    pr.seed(data)
    for r in rows:
        prefs.add_rule(data, kind="instruction", scopes=["privacy"], text=r["text"], quote="x",
                       source="chat", match=r["match"], level=r["level"], date_str="2026-11-01")
    pr.change(lambda d: d.update(rules=data["rules"]))
    pr.reset()


def _mid(tag):
    return f"AAMkAG{tag}" + "x" * 44 + "="


# The messages, by keep level (the records the remote model wrote):
#   local    an applicant's first message (kept on the machine)
#   summary  an applicant the user has written to
#   fullkept an applicant a rule opens to full: the text reads in full, the files stay
#   full     a colleague's message
#   unread   a colleague's message no record covers yet
MIDS = {k: _mid(k) for k in ("local", "summary", "fullkept", "full", "unread")}


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    monkeypatch.setenv("EA_PRIVATE_DIR", str(d))
    ea = tmp_path / "ea"
    (ea / "config").mkdir(parents=True)
    (ea / "state").mkdir()
    (ea / "config" / "user-profile.json").write_text(json.dumps({"email": ME}))
    monkeypatch.setenv("EA_DIR", str(ea))
    monkeypatch.setattr(ar, "EA_DIR", ea)
    # The mediator's own view: its EA tree's roots and a staging root of
    # the test's own (mail_mediation._allowed_roots, mail_mediator).
    monkeypatch.setattr(MM, "EA_DIR", ea)
    monkeypatch.setattr(mail_mediator, "STAGING_ROOT", tmp_path / "mediator-staging")
    monkeypatch.setattr(mail_mediator, "_run_as_resident", None)
    monkeypatch.setattr(prefs, "PREFS_FILE", ea / "config" / "preferences.json")
    monkeypatch.setattr(rl, "_owner", lambda: True)
    monkeypatch.setattr(rl, "_breaker", lambda *a: None)
    monkeypatch.setattr(mp, "_user_addresses", lambda: {ME})
    monkeypatch.setattr(mp, "_profile_line", lambda: "The user is a professor.")
    monkeypatch.setattr(mg, "_list_senders", lambda: set())
    _write_cfg(d)
    _extract(_msg(MIDS["local"], "c-local"), APPLY_BODY)
    _rules({"text": "Treat this applicant as normal.", "match": "person:open.applicant@mail.example.net",
            "level": "full"})
    pr.note_engaged({"engaged.applicant@mail.example.net": "2026-11-01T00:00:00Z"})
    pr.reset()
    _extract(_msg(MIDS["summary"], "c-summary", frm="engaged.applicant@mail.example.net"), APPLY_BODY)
    _extract(_msg(MIDS["fullkept"], "c-fullkept", frm="open.applicant@mail.example.net"), APPLY_BODY)
    _extract(_msg(MIDS["full"], "c-full", frm=COLLEAGUE, subject="Slides"), "The slides are attached.")
    # The mailbox itself, as the gate's check of a file read finds it.
    file_check_mail.install(monkeypatch, mp, [
        _msg(MIDS["local"], "c-local"),
        _msg(MIDS["summary"], "c-summary", frm="engaged.applicant@mail.example.net"),
        _msg(MIDS["fullkept"], "c-fullkept", frm="open.applicant@mail.example.net"),
        *(_msg(MIDS[k], f"c-{k}", frm=COLLEAGUE, subject="Slides") for k in ("full", "unread"))])
    return d


class Mailbox:
    """Graph for the owner-side handlers: each message's attachments."""

    def __init__(self, monkeypatch, atts):
        self.atts = atts
        self.fetched = []
        monkeypatch.setattr(ga.graph, "get_attachments", lambda mid: [dict(a) for a in self.atts])
        monkeypatch.setattr(ga.graph, "graph_get", self.one)

    def one(self, endpoint, params=None, **kw):
        aid = endpoint.rsplit("/", 1)[1]
        self.fetched.append(aid)
        return dict(next(a for a in self.atts if a["id"] == aid))


class Parser:
    """The PDF reader, stubbed with TEXTS. It fails the test when it runs
    while an owner-side handler runs (`owner` set by the mediator)."""

    def __init__(self, monkeypatch):
        self.owner = False
        self.ran = []
        monkeypatch.setattr(pdf_utils, "extract_text_from_pdf", self)

    def __call__(self, data, max_pages=10, *, resident_ok=False):
        if self.owner:
            raise AssertionError("a PDF parser ran owner-side")
        self.ran.append(data)
        return TEXTS[data]


class Mediator:
    """The mediator for the resident's sub-calls, as mail_mediator.handle
    and _execute run them: the path check and the real gate before each
    read; the file flags staged (_stage_paths), the real owner-side
    handler on the staged argv (with the parser guard up), the gate after
    it; then each output delivered to the path the caller named
    (_deliver: matched to an allowed root, every component below it
    walked without following a link) and the caller's path names put
    back. `delivery_errors` keeps what a delivery refused."""

    def __init__(self, parser, run_id):
        self.parser, self.run_id, self.calls, self.delivery_errors = parser, run_id, [], []

    def __call__(self, script, argv):
        tool, verb = script[:-len(".py")], argv[0]
        self.calls.append(verb)
        assert MM.is_safe(tool, verb), (tool, verb)
        assert not MM.sanitize(tool, verb, list(argv)), MM.sanitize(tool, verb, list(argv))
        refusal = mp.release_precheck(tool, verb, list(argv), self.run_id)
        if refusal:
            return 2, {"error": refusal}
        child_argv, stage_dir, deliveries, rewrites = mail_mediator._stage_paths(
            f"req-{len(self.calls)}", list(argv))
        buf, rc = io.StringIO(), 0
        self.parser.owner = True
        try:
            with redirect_stdout(buf):
                parsed = ga.build_parser().parse_args(child_argv)
                parsed.func(parsed)
        except SystemExit as e:
            rc = int(e.code or 0)
        finally:
            self.parser.owner = False
        out = buf.getvalue()
        try:
            if rc == 0:
                out, refusal = mp.release_filter(tool, verb, list(argv), self.run_id, out)
                if refusal:
                    return 2, {"error": refusal}
            errors = mail_mediator._deliver(deliveries)
        finally:
            if stage_dir is not None:
                shutil.rmtree(stage_dir, ignore_errors=True)
        for staged, original in rewrites:
            out = out.replace(staged, original)
        if errors:
            self.delivery_errors += errors
            rc = rc or 2
        return rc, json.loads(out)


def _old_scan(mid, run_id):
    """What the mediated verb answered before: the gate in front of the
    owner's own scan (cmd_scan_attachments as it was)."""
    argv = ["scan-attachments", "--message-id", mid]
    refusal = mp.release_precheck("graph_actions", "scan-attachments", argv, run_id)
    if refusal:
        return "refused", refusal
    hints = pdf_utils.scan_message_pdf_attachments(mid, ga.graph)
    out = json.dumps(hints, indent=2) if hints else json.dumps(
        {"result": "no actionable info found in PDF attachments"})
    out, refusal = mp.release_filter("graph_actions", "scan-attachments", argv, run_id, out)
    return ("refused", refusal) if refusal else ("served", json.loads(out))


def _scan(mid, call=None, *, owner=False):
    """The verb as the resident runs it: (rc, stdout JSON, stderr JSON)."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = ar.main(["scan-attachments", "--message-id", mid], call=call)
    last = (err.getvalue().strip().splitlines() or [""])[-1]
    return (rc, json.loads(out.getvalue()) if out.getvalue().strip() else None,
            json.loads(last) if last.startswith("{") else err.getvalue())


def _new_scan(mid, run_id, parser):
    med = Mediator(parser, run_id)
    rc, out, err = _scan(mid, call=med)
    if rc == 2:
        return ("refused", err["message"]), med
    assert rc == 0, (rc, out, err)
    return ("served", out), med


def _drop_files():
    drop = ar.EA_DIR / "state" / ar.READ_DROP
    return sorted(str(p.relative_to(drop)) for p in drop.rglob("*")) if drop.exists() else []


LANES = ("cron-morning-1", "1a2b-c3d4", "cron-ghost-codex-y1")


# ── the same answer as the owner-side scan ────────────────────────────

def test_the_resident_scan_gives_the_owner_scans_hints_and_reads_nothing_owner_side(env, monkeypatch):
    box = Mailbox(monkeypatch, WITH_PDFS)
    parser = Parser(monkeypatch)
    old = _old_scan(MIDS["full"], "1a2b-c3d4")
    assert parser.ran == [CALL, BROKEN], "the reference reads the first three PDFs but the large one"
    parser.ran.clear()
    new, med = _new_scan(MIDS["full"], "1a2b-c3d4", parser)
    assert new == old and new[0] == "served"
    hints = new[1]
    assert hints["scanned_attachments"] == ["call.pdf"]
    assert hints["submission_emails"] == ["apply@grants.example.org"]
    assert "https://portal.example.org/apply" in hints["portal_urls"]
    assert hints["unreadable_attachments"] == [{"name": "broken.pdf", "reason": TEXTS[BROKEN][1]}]
    # the parse ran here, on the two PDFs the owner-side scan read, after
    # the owner-side handlers had returned
    assert parser.ran == [CALL, BROKEN]
    # one listing, then one download per PDF read: not the large PDF, the
    # fourth PDF or the photo
    assert med.calls == ["get-attachments", "download-attachment", "download-attachment"]
    assert box.fetched == ["AAMkCALL1=", "AAMkBROKE1="]
    assert _drop_files() == []


def test_the_read_folder_lets_the_mediator_in_and_nobody_else(env):
    # The mediator writes the file as the owner, a member of the group, so
    # the folder lets the group in; others get nothing.
    import stat
    with ar.drop_folder() as drop:
        mode = stat.S_IMODE(drop.stat().st_mode)
        assert mode & stat.S_IRWXG == stat.S_IRWXG and not mode & stat.S_IRWXO, oct(mode)
    assert not drop.exists()


def test_a_message_with_nothing_to_read_answers_as_before(env, monkeypatch):
    Mailbox(monkeypatch, NO_PDF)
    parser = Parser(monkeypatch)
    old = _old_scan(MIDS["full"], "1a2b-c3d4")
    new, med = _new_scan(MIDS["full"], "1a2b-c3d4", parser)
    assert new == old == ("served", {"result": "no actionable info found in PDF attachments"})
    assert med.calls == ["get-attachments"] and parser.ran == []


def test_the_keep_levels_and_sealed_mail_hold_per_mode_and_lane(env, monkeypatch):
    """Every mode, lane and keep level: the resident's scan is refused
    where the mediated scan was, and serves the same hints where it
    served them. One difference in wording: a cron lane's read of a
    message kept on the machine is refused at the listing, with the cron
    lanes' kept-mail refusal, where the old verb gave the files refusal.
    Neither reads a file."""
    box = Mailbox(monkeypatch, WITH_PDFS)
    parser = Parser(monkeypatch)
    seen = {}
    for mode in ("off", "enforce", "sealed"):
        _write_cfg(env, mail=mode)
        for run in LANES:
            for level, mid in MIDS.items():
                old = _old_scan(mid, run)
                parser.ran.clear()
                box.fetched.clear()
                new, _med = _new_scan(mid, run, parser)
                key = (mode, run, level)
                seen[key] = old[0]
                assert new[0] == old[0], key
                if old[0] == "served":
                    assert new == old, key
                elif new != old:
                    assert run.startswith("cron-") and level == "local", key
                    assert (old[1], new[1]) == (mp.FILES_REFUSAL, mp.KEPT_REFUSAL), key
                if new[0] == "refused":
                    assert parser.ran == [] and box.fetched == [], key
                assert _drop_files() == [], key
    # what that holds: the files of applicant mail stay at every level and
    # lane while the gate is on; a colleague's files, and every file with
    # the gate off, are read
    for mode in ("enforce", "sealed"):
        for run in LANES:
            assert [seen[(mode, run, lv)] for lv in ("local", "summary", "fullkept")] == ["refused"] * 3
            assert seen[(mode, run, "full")] == seen[(mode, run, "unread")] == "served"
    assert all(seen[("off", run, lv)] == "served" for run in LANES for lv in MIDS)


def test_the_owners_own_chat_turn_reads_the_files_of_kept_mail_as_before(env, monkeypatch):
    Mailbox(monkeypatch, WITH_PDFS)
    parser = Parser(monkeypatch)
    turn = item_context.OwnerTurn("msg-1", "own-turn-1", "full", item_context._SEAL)
    monkeypatch.setattr(mp, "run_turn", lambda run_id: turn if run_id == "own-turn-1" else None)
    for level in ("local", "summary", "fullkept"):
        old = _old_scan(MIDS[level], "own-turn-1")
        new, _med = _new_scan(MIDS[level], "own-turn-1", parser)
        assert new == old and new[0] == "served", level


def test_on_kept_mail_with_no_pdf_nothing_is_read_either_way(env, monkeypatch):
    """The one answer that differs in kind: a message whose files are kept
    and that has no PDF to read. The mediated verb was refused before it
    looked; the resident's scan lists the files (as get-attachments always
    could), finds no PDF and fetches nothing."""
    Mailbox(monkeypatch, NO_PDF)
    parser = Parser(monkeypatch)
    old = _old_scan(MIDS["summary"], "1a2b-c3d4")
    new, med = _new_scan(MIDS["summary"], "1a2b-c3d4", parser)
    assert old == ("refused", mp.FILES_REFUSAL)
    assert new == ("served", {"result": "no actionable info found in PDF attachments"})
    assert med.calls == ["get-attachments"] and parser.ran == []


def test_with_a_real_pdf_reader_the_two_scans_agree(env, monkeypatch):
    if not pdf_utils.HAS_PDF:
        pytest.skip("no PDF reader on this host")
    sys.path.insert(0, str(ROOT / "tests"))
    from test_pdf_utils import _pdf_with_text
    pdf = _pdf_with_text("Send materials to nico.ellery6@example.edu to apply")
    Mailbox(monkeypatch, [_att("AAMkREAL1=", "real.pdf", "application/pdf", pdf)])
    old = _old_scan(MIDS["full"], "1a2b-c3d4")
    # the real reader, with only the mediator's owner flag beside it
    new, _med = _new_scan(MIDS["full"], "1a2b-c3d4", type("Flag", (), {"owner": False})())
    assert new == old and new[1]["scanned_attachments"] == ["real.pdf"]


@pytest.mark.parametrize("root_form,resident_form", [
    ("real", "real"),   # this host's shape: the mediator's EA_DIR and the lanes' are the real tree
    ("link", "real"),   # a mediator that reads the owner's ~/.ea, a link to the resident's tree
    ("real", "link"),   # a lane handed the link
    ("link", "link"),
])
def test_the_download_lands_through_a_symlinked_state_root(env, monkeypatch, tmp_path, root_form, resident_form):
    """The owner's ~/.ea is a link to the resident's tree, and macOS puts
    temp folders behind /var -> /private/var. Whichever form the
    mediator's root and the resident's EA tree take, the scan's download
    passes the path check, is delivered by the real staging and delivery
    code, and is read. Runs on every platform: the link is made here."""
    real = ar.EA_DIR
    link = tmp_path / "ea-link"
    link.symlink_to(real, target_is_directory=True)
    forms = {"real": real, "link": link}
    monkeypatch.setattr(MM, "EA_DIR", forms[root_form])
    monkeypatch.setattr(ar, "EA_DIR", forms[resident_form])
    Mailbox(monkeypatch, WITH_PDFS)
    parser = Parser(monkeypatch)
    new, med = _new_scan(MIDS["full"], "1a2b-c3d4", parser)
    assert med.delivery_errors == []
    assert new[0] == "served" and new[1]["scanned_attachments"] == ["call.pdf"], new
    assert parser.ran == [CALL, BROKEN]
    assert _drop_files() == []


# ── where it runs ─────────────────────────────────────────────────────

def test_a_refusal_reaches_the_caller_as_the_mediator_gave_it(env, monkeypatch):
    def refuse(script, argv):
        return 2, {"error": mp.FILES_REFUSAL}
    rc, out, err = _scan(MIDS["full"], call=refuse)
    assert rc == 2 and out is None and err == {"status": "error", "message": mp.FILES_REFUSAL}


def test_a_failed_listing_or_download_is_said_never_read_as_nothing_found(env, monkeypatch):
    rc, out, _err = _scan(MIDS["full"], call=lambda s, a: (1, {"error": "Graph 504"}))
    assert rc == 1 and out == {"error": "Could not list the attachments: Graph 504"}
    parser = Parser(monkeypatch)
    rows = [ga.attachment_row(a) for a in WITH_PDFS]

    def call(script, argv):
        if argv[0] == "get-attachments":
            return 0, rows
        return 1, {"error": "Graph 504"}
    rc, out, _err = _scan(MIDS["full"], call=call)
    assert rc == 0 and parser.ran == []
    assert out["unreadable_attachments"] == [
        {"name": "call.pdf", "reason": "not fetched: Graph 504"},
        {"name": "broken.pdf", "reason": "not fetched: Graph 504"}]
    assert _drop_files() == []


def test_the_verb_is_not_mediated_and_never_runs_in_an_owner_process(env, monkeypatch):
    assert not MM.is_safe("graph_actions", "scan-attachments")
    assert not MM.is_gated("graph_actions", "scan-attachments")
    assert "scan-attachments" in ar.LOCAL_VERBS
    calls = []
    monkeypatch.setattr(owner_trust, "is_owner_process", lambda: True)
    rc, out, _err = _scan(MIDS["full"], call=lambda *a: calls.append(a) or (0, []))
    assert rc == 1 and "runs as the resident" in out["error"] and calls == []
    # graph_actions' own handler, imported in an owner process, runs the
    # same code and is refused the same way
    buf = io.StringIO()
    with redirect_stdout(buf), pytest.raises(SystemExit) as e:
        ga.cmd_scan_attachments(ga.build_parser().parse_args(["scan-attachments", "--message-id", MIDS["full"]]))
    assert e.value.code == 1 and "runs as the resident" in json.loads(buf.getvalue())["error"]


def test_the_entry_point_runs_it_here_before_the_token_module_loads(tmp_path):
    """Under forced mediation the verb runs in the caller's process: a
    forward would refuse a verb the mediator no longer serves. The mail
    client module (which reads the token cache at import) never loads."""
    code = ("import runpy, sys\n"
            "sys.argv = ['graph_actions.py', 'scan-attachments', '--help']\n"
            "try:\n"
            "    runpy.run_path(%r, run_name='__main__')\n"
            "except SystemExit as e:\n"
            "    print('EXIT', e.code)\n"
            "print('LOADED', 'graph_client' in sys.modules)\n") % str(ROOT / "preprocessor" / "graph_actions.py")
    env = dict(os.environ, EA_FORCE_MEDIATE="1", EA_DIR=str(tmp_path))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60,
                       cwd=str(ROOT / "preprocessor"))
    assert "--message-id" in r.stdout and "EXIT 0" in r.stdout, r.stderr
    assert "LOADED False" in r.stdout
