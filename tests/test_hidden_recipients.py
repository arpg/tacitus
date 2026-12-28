"""Everyone on a message counts for its keep level: the people on the Bcc
line of the user's own mail, and the people late in a long address line, in
each reader and each record. Made-up people and domains only; nothing
reaches the network or the real private dir."""
import json
from types import SimpleNamespace

import pytest

from test_keep_levels import COLLEAGUE, ME, _extract, _rules, env  # noqa: F401
from test_keep_whole_text import (  # noqa: F401
    CHAT, NEW, OLD, _fresh, _level, _mail, _shows, lane, mode)

import admissions_filter as af
import gmail_backend as gb
import gmail_client as gc
import graph_actions as ga
import graph_client
import keep_gate
import mail_gate
import mail_privacy as mp
import mail_tagger as mt
import plugin_mail as pm
import privacy_rules as pr
import remote_llm as rl
import thread_keys

LEE = "lee.rowan@base.example.mil"            # on the keep list, by the domain
KIM = "kim@other.example.org"
KIM_LOCAL = {"text": "Kim's mail stays here.", "match": f"person:{KIM}", "level": "local"}
KIMS_LOCAL = {"text": "Their mail stays here.", "match": "domain:other.example.org", "level": "local"}
CASES = [((), LEE), ((KIM_LOCAL,), KIM), ((KIMS_LOCAL,), KIM)]
READS = [("get-message", "m1"), ("get-conversation", "c1")]


def _people(*addrs):
    return [{"emailAddress": {"address": a}} for a in addrs]


def _own(*hidden, body=NEW, to=(COLLEAGUE,), **kw):
    """The user's own sent message with `hidden` on its Bcc line."""
    return {**_mail(body=body, frm=ME), "parentFolderId": "f-sentitems", "toRecipients": _people(*to),
            "bccRecipients": _people(*hidden), **kw}


def _facts(msg, own=True, body=NEW):
    return mp.keep_decision(msg, body, rl.config(), own=own)


# ── the user's own sent mail ──────────────────────────────────────────

@pytest.mark.parametrize("rules,who", CASES)
def test_a_person_on_the_bcc_line_counts(env, rules, who):  # noqa: F811
    _rules(*rules)
    assert _facts(_own())[1]["level"] == "full"
    assert _facts(_own(who))[1]["level"] == "local"
    assert _extract(_own(who), NEW, own=True)["keep_level"] == "local" == _level()


@pytest.mark.parametrize("rules,who", CASES)
@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("stored", [True, False])
def test_an_outlook_read_of_it_is_closed(mode, lane, rules, who, read, stored):  # noqa: F811
    _rules(*rules)
    if stored:      # a record made before its reader saw the Bcc line
        assert _extract(_own(), NEW, own=True)["keep_level"] == "full"
    lane.use(_own())
    assert "kept_level" not in json.dumps(lane.read(*read))
    lane.use(_own(who))
    got = lane.read(*read)
    assert not _shows(got) and pr.plain("local") in json.dumps(got)


@pytest.mark.parametrize("rules,who", CASES)
@pytest.mark.parametrize("verb", ["search-mail", "list-mail"])
def test_an_outlook_listing_of_it_is_closed(mode, lane, monkeypatch, capsys, rules, who, verb):  # noqa: F811
    _rules(*rules)

    def listed(msg):
        lane.use(msg)
        for name in ("search_messages", "list_folder_messages"):
            monkeypatch.setattr(ga.graph, name, lambda *a, **k: ([{**msg, "bodyPreview": NEW}], False), raising=False)
        args = SimpleNamespace(query="slides", top=10, folder="sentitems", since=None, order=None, order_by=None)
        (ga.cmd_search_mail if verb == "search-mail" else ga.cmd_list_mail)(args)
        out, refusal = mp.release_filter("graph_actions", verb, [verb], CHAT, capsys.readouterr().out)
        _fresh()
        return refusal or json.loads(out)
    assert "kept_level" not in json.dumps(listed(_own()))
    assert not _shows(listed(_own(who)))


def _gmail(hidden):
    heads = {"Subject": "Monday", "From": ME, "To": COLLEAGUE, "Date": "Mon, 2 Nov 2026 09:00:00 +0000"}
    if hidden:
        heads["Bcc"] = f"The other one <{hidden}>"
    return {"id": "m1", "threadId": "c1", "labelIds": ["SENT"], "snippet": NEW, "internalDate": "1793610000000",
            "payload": {"mimeType": "text/plain", "headers": [{"name": k, "value": v} for k, v in heads.items()],
                        "body": {"data": gc.base64.urlsafe_b64encode(NEW.encode()).decode()}}}


class _Gmail:
    """The Gmail service of these reads: a metadata read gives only the
    headers it asks for."""

    def __init__(self, msg):
        self.msg = msg

    def users(self):
        return self
    messages = threads = users

    def list(self, **kw):
        return SimpleNamespace(execute=lambda: {"messages": [{"id": "m1"}]})

    def get(self, format="full", metadataHeaders=None, **kw):
        msg = json.loads(json.dumps(self.msg))
        if format == "metadata":
            asked = {h.lower() for h in metadataHeaders}
            msg["payload"]["headers"] = [h for h in msg["payload"]["headers"] if h["name"].lower() in asked]
        return SimpleNamespace(execute=lambda: {**msg, "messages": [msg]})


@pytest.mark.parametrize("rules,who", CASES)
def test_a_gmail_read_of_it_is_closed(env, monkeypatch, rules, who):  # noqa: F811
    _rules(*rules)
    cfg = rl.config()

    def levels(hidden):
        monkeypatch.setattr(gc, "_get_service", lambda email: _Gmail(_gmail(hidden)))
        rows = [gc.search_messages(ME, "slides")[0], gc.get_thread(ME, "c1")["messages"][0]]
        shapes = [mp._gmail_row(r) for r in rows] + [gb.to_message(_gmail(hidden), full_body=True)]
        return [mp.row_decision(r, mp.load_index(), cfg)[1]["level"] for r in shapes]
    assert set(levels("")) == {"full"}
    assert set(levels(who)) == {"local"}


def test_every_reader_asks_for_the_line():
    asked = [graph_client.MAIL_FIELDS.split(","), graph_client.MAIL_FIELDS_FULL.split(","), mt.WAIT_FIELDS,
             thread_keys.FIELDS]
    assert all("bccRecipients" in fields for fields in asked)


def test_a_plugin_an_item_and_a_message_with_no_record_follow(env):  # noqa: F811
    cfg = rl.config()
    assert not pm._kept(_own(), cfg) and pm._kept(_own(LEE), cfg)
    assert keep_gate._addresses({"to": [COLLEAGUE], "bcc": [LEE]}) == [COLLEAGUE, LEE]
    gate = mail_gate.Gate.__new__(mail_gate.Gate)
    gate.cfg, gate.msgs = cfg, {"m1": _own(LEE), "m2": _own()}
    assert gate._listed({"id": "m1"}) and not gate._listed({"id": "m2"})


# ── nobody on the line opens mail ─────────────────────────────────────

def test_a_person_on_the_bcc_line_opens_nothing(env):  # noqa: F811
    """A colleague there does not make a nameless quote a colleague's, and a
    rule that opens his mail is for mail he sends."""
    quote = f"{NEW}\n\nOn Mon, Nov 2, 2026 at 9:00 AM Morgan wrote:\n> {OLD}"
    inside = "dana@example.edu"
    _rules({"text": "Dana's mail is open.", "match": f"person:{inside}", "level": "full"}, KIM_LOCAL)
    for hidden in ((), (inside,)):
        msg = _own(*hidden, body=quote, to=(ME,))
        assert _facts(msg, body=af.whole_text(msg))[1]["level"] == "local"
    assert _facts(_own(inside, to=(KIM,)))[1]["level"] == "local"


# ── a long address line ───────────────────────────────────────────────

@pytest.mark.parametrize("rules,who", CASES)
@pytest.mark.parametrize("line", ["toRecipients", "ccRecipients", "bccRecipients"])
@pytest.mark.parametrize("own", [True, False])
def test_a_person_late_in_a_long_line_counts(env, rules, who, line, own):  # noqa: F811
    _rules(*rules)
    crowd = [f"person{i}@crowd.example.org" for i in range(60)]
    msg = {**_own(to=(ME,)), "from": _people(ME if own else COLLEAGUE)[0]}
    facts, dec = _facts({**msg, line: _people(*crowd)}, own=own)
    assert dec["level"] == "full" and len(facts["participants"]) == pr.PARTICIPANT_CAP
    assert _facts({**msg, line: _people(*crowd, who)}, own=own)[1]["level"] == "local"
    assert _extract({**msg, line: _people(*crowd, who)}, NEW, own=own)["keep_level"] == "local" == _level()
