#!/usr/bin/env python3
"""get-conversation, and the two smaller reads it grew out of.

Two reads that keep a Slack reply from costing dozens of Graph calls:

  * Reconstructing ONE thread by search-mail plus a get-message per hit
    pays for hits that are not even in the thread, because search-mail
    matches loosely. `get-conversation` is one GET on the exact join
    key.
  * get-message reads ccRecipients as well as toRecipients, so a caller
    who set a CC and read the draft back does not see `cc: []`.
"""

import os
import sys
import tempfile
import traceback
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Never touch production state (graph_client binds EA_DIR at import).
os.environ["EA_DIR"] = tempfile.mkdtemp(prefix="ea-test-conv-")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))

import pytest

import graph_actions as ga
import graph_client as gc
import mail_mediation as mm


def _msg(mid, sender, when, text, *, to=(), cc=(), draft=False, subject="Re: T"):
    return {
        "id": mid, "subject": subject,
        "from": {"emailAddress": {"address": sender, "name": sender}},
        "toRecipients": [{"emailAddress": {"address": a}} for a in to],
        "ccRecipients": [{"emailAddress": {"address": a}} for a in cc],
        "receivedDateTime": when, "isDraft": draft, "hasAttachments": False,
        "body": {"contentType": "text", "content": text},
        "conversationId": "AAQkCONV=",
    }


# ── the body extractors ────────────────────────────────────────────────

def test_html_body_becomes_text_and_keeps_urls():
    html = ('<html><style>p{color:red}</style><body><p>Hi Kit,</p>'
            '<p>See <a href="https://x.edu/rfp">the RFP</a>.</p>'
            '<script>evil()</script></body></html>')
    text = ga._body_to_text(html, "html")
    assert "color:red" not in text and "evil()" not in text
    assert "Hi Kit," in text
    assert "the RFP [https://x.edu/rfp]" in text


def test_a_blank_line_in_the_html_stays_one_blank_line():
    # The card's edit box loads a draft from this text and saves it back,
    # so a blank line the HTML holds must come through.
    for html in ('<div>Hi Kit,<br>\n<br>\nThanks!<br>\nMore<br>\n<br>\n<br>\nBye</div>',
                 '<div>Hi Kit,</div><div><br></div><div>Thanks!</div><div>More</div>'
                 '<div><span>&nbsp;</span></div><div>Bye</div>',
                 '<p>Hi Kit,</p><p class=MsoNormal><span><o:p>\xa0</o:p></span></p>'
                 '<p>Thanks!</p><p>More</p><p><o:p>&nbsp;</o:p></p><p>Bye</p>'):
        assert ga._body_to_text(html, "html") == "Hi Kit,\n\nThanks!\nMore\n\nBye"


def test_a_long_run_of_white_space_reads_in_linear_time():
    # Mail HTML comes from anyone: a run of white space after a <div> or
    # a <p> must not make the blank-line pattern backtrack over it.
    import time
    for html in ("<div>" + " " * 200_000 + "x", "<p>" + "\xa0" * 200_000 + "x</div>",
                 "<div><span>" + "\n" * 100_000 + "&nbsp;" + "\n" * 100_000 + "x"):
        start = time.monotonic()
        assert ga._body_to_text(html, "html") == "x"
        assert time.monotonic() - start < 2.0


def test_plain_body_is_returned_untouched():
    assert ga._body_to_text("Hi Kit,\n\nYes.", "text") == "Hi Kit,\n\nYes."


def test_quoted_history_is_cut_at_the_first_divider():
    """The whole token argument for get-conversation: message N of a thread
    quotes messages 1..N-1, which the response already carries as their own
    entries."""
    body = ("Works for me.\n\n"
            "________________________________\n"
            "From: Gale Hargrove\nSent: Monday\nSubject: Overflow\n\n"
            "Can we talk Thursday?")
    own = ga._own_text(body)
    assert own == "Works for me."
    assert "Gale Hargrove" not in own


def test_outlook_html_quote_header_is_cut():
    """The common case, and the one a name-on-the-same-line regex misses.
    Once the tags are gone, an Outlook HTML quote header puts every label
    on its own line: "From:\\nGus <...>\\nSent:\\n...". Found on the
    live Overflow thread, where 4 of 10 messages still carried
    their quoted history after the first pass."""
    body = ("Let's take a look at the 111 space.\n"
            "Kit\n"
            "From:\n"
            "Gus Rasmussen <lane.nakashima17@example.edu>\n"
            "Sent:\n"
            "Thursday, July 2, 2026 2:53 PM\n"
            "To:\n"
            "Kit Calloway\n")
    own = ga._own_text(body)
    assert own == "Let's take a look at the 111 space.\nKit"
    assert "Gus" not in own


def test_on_x_wrote_divider_is_also_cut():
    body = "Sounds good.\n\nOn Mon, Aug 24, 2026 at 9:02 AM Gale wrote:\n> old"
    assert ga._own_text(body) == "Sounds good."


def test_own_text_leaves_an_unquoted_body_alone():
    assert ga._own_text("Just the one paragraph.") == "Just the one paragraph."


# ── graph_client.get_conversation_messages ─────────────────────────────

def test_conversation_fetch_is_one_call_filtered_on_the_join_key():
    seen = {}

    def fake_get(endpoint, params=None, **kw):
        seen["endpoint"], seen["params"] = endpoint, params
        return {"value": [
            _msg("m2", "hollis.quillon51@example.edu", "2026-08-20T18:00:00Z", "second"),
            _msg("m1", "avery.foxworth36@example.edu", "2026-08-19T18:00:00Z", "first"),
        ]}

    with patch.object(gc, "graph_get", fake_get):
        msgs, truncated = gc.get_conversation_messages("AAQkCONV=")
    assert seen["endpoint"] == "/me/messages"
    assert seen["params"]["$filter"] == "conversationId eq 'AAQkCONV='"
    assert truncated is False
    # Oldest-first: a thread reads top to bottom.
    assert [m["id"] for m in msgs] == ["m1", "m2"]


def test_conversation_fetch_drops_drafts_unless_asked():
    payload = {"value": [
        _msg("m1", "hollis.quillon51@example.edu", "2026-08-19T18:00:00Z", "first"),
        _msg("d1", "avery.foxworth36@example.edu", "2026-08-21T18:00:00Z", "unsent",
             draft=True),
    ]}
    with patch.object(gc, "graph_get", lambda *a, **k: payload):
        assert [m["id"] for m in gc.get_conversation_messages("C")[0]] == ["m1"]
        keep = gc.get_conversation_messages("C", include_drafts=True)[0]
        assert [m["id"] for m in keep] == ["m1", "d1"]


def test_single_quotes_in_a_conversation_id_are_odata_escaped():
    """A stray quote would otherwise terminate the literal and 400."""
    seen = {}

    def fake_get(endpoint, params=None, **kw):
        seen["f"] = params["$filter"]
        return {"value": []}

    with patch.object(gc, "graph_get", fake_get):
        gc.get_conversation_messages("AA'QK")
    assert seen["f"] == "conversationId eq 'AA''QK'"


def test_more_messages_than_top_reports_truncation():
    with patch.object(gc, "graph_get",
                      lambda *a, **k: {"value": [], "@odata.nextLink": "u"}):
        assert gc.get_conversation_messages("C")[1] is True


def test_top_is_clamped_to_a_sane_graph_page():
    seen = {}

    def fake_get(endpoint, params=None, **kw):
        seen["top"] = params["$top"]
        return {"value": []}

    with patch.object(gc, "graph_get", fake_get):
        gc.get_conversation_messages("C", top=5000)
        assert seen["top"] == 100
        gc.get_conversation_messages("C", top=0)
        assert seen["top"] == 1


# ── the CLI verb ───────────────────────────────────────────────────────

def _conversation_output(**overrides):
    import io
    import json
    args = SimpleNamespace(conversation_id="AAQkCONV=", top=50, max_chars=2000,
                           full=False, include_drafts=False)
    for k, v in overrides.items():
        setattr(args, k, v)
    buf = io.StringIO()
    with patch("sys.stdout", buf):
        ga.cmd_get_conversation(args)
    return json.loads(buf.getvalue())


def test_get_conversation_prints_the_whole_thread_in_order():
    thread = [
        _msg("m1", "hollis.quillon51@example.edu", "2026-08-19T18:00:00Z",
             "Can we talk Thursday?", to=["avery.foxworth36@example.edu"],
             cc=["hale.zielinski59@example.edu"]),
        _msg("m2", "avery.foxworth36@example.edu", "2026-08-20T18:00:00Z",
             "Works for me.\n\nFrom: Gale Hargrove\nCan we talk Thursday?",
             to=["hollis.quillon51@example.edu"]),
    ]
    with patch.object(ga.graph, "get_conversation_messages",
                      lambda *a, **k: (thread, False)):
        out = _conversation_output()
    assert out["message_count"] == 2
    assert [m["id"] for m in out["messages"]] == ["m1", "m2"]
    assert out["messages"][0]["cc"] == ["hale.zielinski59@example.edu"]
    # Every participant, so the caller never needs a second read to answer
    # "who is on this thread?"
    assert set(out["participants"]) == {
        "hollis.quillon51@example.edu", "avery.foxworth36@example.edu", "hale.zielinski59@example.edu"}
    # Quoted history stripped by default.
    assert out["messages"][1]["text"] == "Works for me."


def test_full_flag_keeps_the_quoted_history():
    thread = [_msg("m2", "avery.foxworth36@example.edu", "2026-08-20T18:00:00Z",
                   "Works for me.\n\nFrom: Gale Hargrove\nCan we talk?")]
    with patch.object(ga.graph, "get_conversation_messages",
                      lambda *a, **k: (thread, False)):
        out = _conversation_output(full=True)
    assert "Gale Hargrove" in out["messages"][0]["text"]
    assert "_note" not in out


def test_max_chars_bounds_each_message():
    thread = [_msg("m1", "harper.juniper70@example.edu", "2026-08-19T18:00:00Z", "x" * 9000)]
    with patch.object(ga.graph, "get_conversation_messages",
                      lambda *a, **k: (thread, False)):
        out = _conversation_output(max_chars=100)
    assert len(out["messages"][0]["text"]) == 100


def test_empty_conversation_says_so_instead_of_looking_like_a_read_thread():
    with patch.object(ga.graph, "get_conversation_messages",
                      lambda *a, **k: ([], False)):
        out = _conversation_output()
    assert out["message_count"] == 0 and "hint" in out


def test_graph_failure_is_reported_not_raised():
    def boom(*a, **k):
        raise RuntimeError("Graph 503")

    with patch.object(ga.graph, "get_conversation_messages", boom):
        out = _conversation_output()
    assert "Graph 503" in out["error"]


def test_truncation_is_announced():
    thread = [_msg("m1", "harper.juniper70@example.edu", "2026-08-19T18:00:00Z", "hi")]
    with patch.object(ga.graph, "get_conversation_messages",
                      lambda *a, **k: (thread, True)):
        out = _conversation_output(top=1)
    assert "--top" in out["truncated"]


# ── get-message CC, the four wasted calls ──────────────────────────────

def test_get_message_reports_cc():
    import io
    import json
    msg = _msg("m1", "hollis.quillon51@example.edu", "2026-08-19T18:00:00Z", "hi",
               to=["avery.foxworth36@example.edu"], cc=["casey.underhill83@example.edu"])
    buf = io.StringIO()
    with patch.object(ga.graph, "get_message_full", lambda *a, **k: msg), \
            patch("sys.stdout", buf):
        ga.cmd_get_message(SimpleNamespace(message_id="m1", raw_html=False))
    out = json.loads(buf.getvalue())
    assert [r["address"] for r in out["cc"]] == ["casey.underhill83@example.edu"]
    assert [r["address"] for r in out["to"]] == ["avery.foxworth36@example.edu"]


def test_get_message_still_strips_html_bodies():
    import io
    import json
    msg = _msg("m1", "harper.juniper70@example.edu", "2026-08-19T18:00:00Z", "")
    msg["body"] = {"contentType": "html",
                   "content": "<html><body><p>Hi Kit,</p></body></html>"}
    buf = io.StringIO()
    with patch.object(ga.graph, "get_message_full", lambda *a, **k: msg), \
            patch("sys.stdout", buf):
        ga.cmd_get_message(SimpleNamespace(message_id="m1", raw_html=False))
    out = json.loads(buf.getvalue())
    assert out["body"] == "Hi Kit,"
    assert out["body_type"] == "text (extracted from html)"


# ── the join key on the two listing verbs ──────────────────────────────

def test_search_and_list_rows_carry_the_conversation_id():
    """Without this, a search hit -> its thread still costs a get-message."""
    import io
    import json
    rows = [_msg("m1", "harper.juniper70@example.edu", "2026-08-19T18:00:00Z", "hi")]
    for row in rows:
        row["bodyPreview"] = "hi"

    buf = io.StringIO()
    with patch.object(ga.graph, "search_messages", lambda *a, **k: (rows, False)), \
            patch("sys.stdout", buf):
        ga.cmd_search_mail(SimpleNamespace(query="overflow", top=10, folder=None))
    assert json.loads(buf.getvalue())[0]["conversation_id"] == "AAQkCONV="

    buf = io.StringIO()
    with patch.object(ga.graph, "list_folder_messages",
                      lambda *a, **k: (rows, False)), \
            patch("sys.stdout", buf):
        ga.cmd_list_mail(SimpleNamespace(folder="inbox", top=25, since=None))
    assert json.loads(buf.getvalue())[0]["conversation_id"] == "AAQkCONV="


def test_search_and_list_rows_flag_the_users_own_drafts():
    """"Finish the draft I wrote" needs the draft told apart from the
    thread's messages: a row from the user's address with isDraft set."""
    import io
    import json
    own = _msg("d1", "emerson.vasquez27@example.edu", "2026-08-19T18:00:00Z", "hi")
    own["isDraft"] = True
    other = _msg("m1", "harper.juniper70@example.edu", "2026-08-19T17:00:00Z", "hi")
    for row in (own, other):
        row["bodyPreview"] = "hi"
    for cmd, verb, kw in ((ga.cmd_search_mail, "search_messages", dict(query="x", top=10, folder=None)),
                          (ga.cmd_list_mail, "list_folder_messages", dict(folder="inbox", top=25, since=None))):
        buf = io.StringIO()
        with patch.object(ga.graph, verb, lambda *a, **k: ([own, other], False)), \
                patch.object(ga, "_user_addresses", lambda: {"emerson.vasquez27@example.edu"}), \
                patch("sys.stdout", buf):
            cmd(SimpleNamespace(**kw))
        out = json.loads(buf.getvalue())
        assert (out[0]["is_draft"], out[0]["own"]) == (True, True)
        assert (out[1]["is_draft"], out[1]["own"]) == (False, False)


# ── a folder-scoped miss is not proof of absence ───────────────────────
# Archiving a conversation carries the user's sent copy out of Sent
# Items, so `search-mail --query X --folder sentitems` can return a bare
# `[]` for a reply that exists. The same query with no --folder finds it,
# so a scoped miss must say so rather than read as "never sent".

def _empty_folder_search(folder):
    import io
    import json
    buf = io.StringIO()
    with patch.object(ga.graph, "search_messages", lambda *a, **k: ([], False)), \
            patch("sys.stdout", buf):
        ga.cmd_search_mail(SimpleNamespace(query="Gala", top=10,
                                           folder=folder))
    return json.loads(buf.getvalue())


def test_folder_scoped_miss_says_it_is_not_evidence_of_absence():
    out = _empty_folder_search("sentitems")
    assert len(out) == 1, f"expected a lone explanatory note, got {out}"
    note = out[0]["_note"]
    assert "sentitems" in note
    assert "NOT evidence" in note
    # The note has to name the two recovery moves, or it is just a longer
    # way of printing nothing.
    assert "NO --folder" in note
    assert "get-conversation" in note


def test_a_folderless_miss_stays_bare():
    """Only folder scope carries the hidden caveat. A search across all
    folders that finds nothing really did look everywhere, and bolting the
    note onto it would train the reader to skip it."""
    import io
    import json
    buf = io.StringIO()
    with patch.object(ga.graph, "search_messages", lambda *a, **k: ([], False)), \
            patch("sys.stdout", buf):
        ga.cmd_search_mail(SimpleNamespace(query="Gala", top=10, folder=None))
    assert json.loads(buf.getvalue()) == []


def test_a_folder_search_with_hits_is_not_annotated():
    import io
    import json
    row = _msg("m1", "avery.foxworth36@example.edu", "2026-08-24T15:51:07Z", "hi",
               subject="RE: Gala Invitation for Sept 3")
    row["bodyPreview"] = "I am sorry, I cannot make the Sept 3 gala."
    buf = io.StringIO()
    with patch.object(ga.graph, "search_messages", lambda *a, **k: ([row], False)), \
            patch("sys.stdout", buf):
        ga.cmd_search_mail(SimpleNamespace(query="Gala", top=10,
                                           folder="sentitems"))
    out = json.loads(buf.getvalue())
    assert len(out) == 1 and "_note" not in out[0], out
    assert out[0]["conversation_id"] == "AAQkCONV="


# ── web-links: the close card's link to a thread's newest mail ─────────

def _linked(mid, when, *, draft=False):
    m = _msg(mid, "pat.lindqvist@example.edu", when, "x", draft=draft)
    m["webLink"] = f"https://outlook.office365.com/owa/?ItemID={mid}"
    return m


def test_the_web_link_is_the_newest_non_draft_message_of_the_thread():
    seen = {}

    def fake_get(endpoint, params=None, **kw):
        seen["params"] = params
        return {"value": [_linked("m1", "2026-11-12T12:00:00Z"),
                          _linked("d1", "2026-11-15T12:00:00Z", draft=True),
                          _linked("m3", "2026-11-14T12:00:00Z"),
                          _linked("m2", "2026-11-13T12:00:00Z")]}

    with patch.object(gc, "graph_get", fake_get):
        got = gc.conversation_web_link("AAQk'CONV=")
    assert got == {"id": "m3", "web_link": "https://outlook.office365.com/owa/?ItemID=m3",
                   "received": "2026-11-14T12:00:00Z", "from": "pat.lindqvist@example.edu"}
    assert seen["params"]["$filter"] == "conversationId eq 'AAQk''CONV='"
    # Graph will not reliably order a conversationId filter: sorted here.
    assert "webLink" in seen["params"]["$select"] and "$orderby" not in seen["params"]
    with patch.object(gc, "graph_get", lambda *a, **k: {"value": []}):
        assert gc.conversation_web_link("AAQkCONV=") is None


def test_web_links_answers_each_thread_and_never_sends_an_odd_id_to_graph():
    import json as _json
    asked = []

    def fake(conv):
        asked.append(conv)
        if conv == "AAQkBAD=":
            raise RuntimeError("Graph 504")
        if conv == "AAQkGONE=":
            return None
        return {"id": "m", "web_link": f"https://outlook.office365.com/owa/?ItemID={conv}",
                "received": "2026-11-14T12:00:00Z", "from": "a@example.edu"}

    odd = "x' or 1 eq 1"
    with patch.object(ga.graph, "conversation_web_link", fake):
        out, _err = _capture(ga.cmd_web_links, SimpleNamespace(conversation_id=[
            "AAQkONE=", "AAQkONE=", "AAQkBAD=", "AAQkGONE=", odd]))
    got = _json.loads(out)
    assert asked == ["AAQkONE=", "AAQkBAD=", "AAQkGONE="]
    assert got["links"] == {"AAQkONE=": {
        "web_link": "https://outlook.office365.com/owa/?ItemID=AAQkONE=",
        "received": "2026-11-14T12:00:00Z", "from": "a@example.edu"}}
    assert "Graph 504" in got["errors"]["AAQkBAD="]
    assert set(got["errors"]) == {"AAQkBAD=", "AAQkGONE=", odd}


def test_web_links_is_the_owners_verb_only():
    """The bot runs it as the owner; ea-bot reads a thread with get-conversation."""
    assert not mm.is_safe("graph_actions", "web-links")
    assert not mm.is_allowed("graph_actions", "web-links",
                             ["web-links", "--conversation-id", "C"])


# ── draft-states: whether each open Send card's draft is still a draft ─

def _http_error(status):
    import requests
    resp = requests.Response()
    resp.status_code = status
    return requests.exceptions.HTTPError(f"{status} Client Error: for url", response=resp)


def test_draft_states_reads_each_draft_once_and_says_gone_only_on_a_404():
    """One small read per id (no body): a draft is "draft",
    a 404 or a message no longer a draft is "gone", and an outage is an
    error, never "gone". A draft comes with the time of its last change. An
    odd id never reaches Graph."""
    import json as _json
    asked = []

    def fake_get(endpoint, params=None, **kw):
        asked.append((endpoint, params))
        did = endpoint.rsplit("/", 1)[1]
        if did == "AAMkSENT=":
            raise _http_error(404)
        if did == "AAMkDOWN=":
            raise _http_error(503)
        return {"id": did, "isDraft": did != "AAMkMOVED=",
                **({"lastModifiedDateTime": "2026-09-21T14:20:00Z"} if did == "AAMkLIVE=" else {})}

    odd = "x' or 1 eq 1"
    with patch.object(ga.graph, "graph_get", fake_get):
        out, _err = _capture(ga.cmd_draft_states, SimpleNamespace(
            message_id=["AAMkLIVE=", "AAMkSENT=", "AAMkLIVE=", "AAMkMOVED=", "AAMkDOWN=", odd],
            email=""))
    got = _json.loads(out)
    assert got["states"] == {"AAMkLIVE=": "draft", "AAMkSENT=": "gone", "AAMkMOVED=": "gone"}
    assert got["changed"] == {"AAMkLIVE=": "2026-09-21T14:20:00Z"}
    assert set(got["errors"]) == {"AAMkDOWN=", odd} and "503" in got["errors"]["AAMkDOWN="]
    assert [e for e, _p in asked] == ["/me/messages/AAMkLIVE=", "/me/messages/AAMkSENT=",
                                      "/me/messages/AAMkMOVED=", "/me/messages/AAMkDOWN="]
    assert all(p == {"$select": "id,isDraft,lastModifiedDateTime"} for _e, p in asked)


def test_draft_states_reads_gmail_drafts_by_their_account():
    """With --email the ids are that account's Gmail drafts: a 404 (sent or
    deleted in Gmail) is "gone", any other failure an error."""
    import json as _json
    import types
    import gmail_client
    from googleapiclient.errors import HttpError
    asked = []

    def draft_get(userId, id, format):
        asked.append((userId, id, format))

        def execute():
            if id == "r2222222":
                raise HttpError(types.SimpleNamespace(status=404, reason="Not Found"), b"{}")
            if id == "r3333333":
                raise HttpError(types.SimpleNamespace(status=500, reason="Backend Error"), b"{}")
            return {"id": id, "message": {"id": "m1", "internalDate": "1790000420500"}}
        return types.SimpleNamespace(execute=execute)

    service = types.SimpleNamespace(users=lambda: types.SimpleNamespace(
        drafts=lambda: types.SimpleNamespace(get=draft_get)))
    with patch.object(gmail_client, "_get_service", lambda email, interactive=False: service):
        out, _err = _capture(ga.cmd_draft_states, SimpleNamespace(
            message_id=["r1111111", "r2222222", "r3333333"], email="rowan.okafor31@example.com"))
    got = _json.loads(out)
    assert got["states"] == {"r1111111": "draft", "r2222222": "gone"}
    assert got["changed"] == {"r1111111": "2026-09-21T14:20:20.500000+00:00"}
    assert list(got["errors"]) == ["r3333333"]
    assert all(f == "minimal" for _u, _i, f in asked)
    with patch.object(gmail_client, "_get_service", lambda email, interactive=False: None):
        assert gmail_client.draft_states("rowan.okafor31@example.com", ["r1111111"])["states"] == {}


def test_draft_states_is_the_owners_verb_only():
    """The bot runs it as the owner over its own card registry."""
    assert not mm.is_safe("graph_actions", "draft-states")
    args = ga.build_parser().parse_args(["draft-states", "--message-id", "AAMkA=",
                                         "--message-id", "AAMkB="])
    assert args.func is ga.cmd_draft_states and args.message_id == ["AAMkA=", "AAMkB="]


# ── mediation ──────────────────────────────────────────────────────────

def test_get_conversation_is_a_safe_mediated_read():
    """It only reads mail. ea-bot must be able to run it under mediation;
    a verb missing from SAFE is refused, not forwarded."""
    assert mm.is_safe("graph_actions", "get-conversation")
    assert mm.is_allowed("graph_actions", "get-conversation",
                         ["get-conversation", "--conversation-id", "C"])
    assert not mm.is_gated("graph_actions", "get-conversation")


def test_every_mediated_verb_has_a_subparser():
    """A verb named in SAFE/GATED but missing from argparse is forwarded
    to the mediator and dies there in argparse with exit 2, which reads to
    the caller as a Graph failure rather than a typo.
    graph_actions builds its parser inline under __main__, so read the
    source rather than importing a parser that does not exist."""
    import re
    src = (Path(__file__).resolve().parent.parent
           / "preprocessor" / "graph_actions.py").read_text()
    verbs = set(re.findall(r"""sub\.add_parser\(\s*["']([a-z-]+)["']""", src))
    declared = mm.SAFE["graph_actions"] | mm.GATED["graph_actions"]
    assert "get-conversation" in verbs
    assert not (declared - verbs), f"declared but unparseable: {declared - verbs}"




def _capture(fn, args):
    """Run a CLI verb and return its (stdout, stderr)."""
    import io
    out, err = io.StringIO(), io.StringIO()
    with patch("sys.stdout", out), patch("sys.stderr", err):
        fn(args)
    return out.getvalue(), err.getvalue()


_ROW_KEYS = {"id", "subject", "from", "is_draft", "own", "received", "has_attachments",
             "conversation_id", "to", "cc", "preview"}



def test_truncated_listings_keep_every_row_the_same_shape():
    """A truncated listing must not append a {"_note": ...} object to the
    array it fills with messages, or a caller looping
    `for m in rows: m["received"]` dies on the last row. The array holds
    messages and nothing else."""
    import json
    rows = [_msg("m1", "harper.juniper70@example.edu", "2026-08-19T18:00:00Z", "hi")]
    rows[0]["bodyPreview"] = "hi"

    for fn, attr, args in (
        (ga.cmd_search_mail, "search_messages",
         SimpleNamespace(query="overflow", top=5, folder=None)),
        (ga.cmd_list_mail, "list_folder_messages",
         SimpleNamespace(folder="inbox", top=5, since=None)),
    ):
        with patch.object(ga.graph, attr, lambda *a, **k: (rows, True)):
            out, err = _capture(fn, args)
        payload = json.loads(out)
        assert "_note" not in out
        assert [set(r) for r in payload] == [_ROW_KEYS]
        for m in payload:               # the loop a note row would break
            assert m["received"] == "2026-08-19T18:00:00Z"
        # the pagination hint is still told to the reader, on stderr
        assert "--top 10" in err



def test_a_note_row_never_travels_with_message_rows():
    """The rule both listing verbs follow, written so the NEXT reason to add a
    note has to obey it too: a results array carries message rows, or it
    carries one note saying why it carries none. Never a mix.

    The other note these verbs emit is the zero-hit --folder warning: an
    empty scoped search is not evidence of absence, because archiving a
    thread moves the user's own sent copy out of sentitems. That note
    stands in an array with nothing else in it, so no caller meets it
    mid-loop."""
    import json
    rows = [_msg("m1", "harper.juniper70@example.edu", "2026-08-19T18:00:00Z", "hi")]
    rows[0]["bodyPreview"] = "hi"

    def check(payload):
        notes = [r for r in payload if set(r) != _ROW_KEYS]
        assert not notes or len(payload) == len(notes), (
            f"a non-message row rides with {len(payload) - len(notes)} "
            f"message rows: {notes}")

    for attr, value, args in (
        # a truncated hit list, the case where a note could mix in
        ("search_messages", (rows, True),
         SimpleNamespace(query="x", top=5, folder=None)),
        # a scoped search that found nothing: a note here is alone, so allowed
        ("search_messages", ([], False),
         SimpleNamespace(query="x", top=5, folder="sentitems")),
        ("search_messages", (rows, False),
         SimpleNamespace(query="hi", top=5, folder="sentitems")),
    ):
        with patch.object(ga.graph, attr, lambda *a, **k: value):
            out, _ = _capture(ga.cmd_search_mail, args)
        check(json.loads(out))



def test_untruncated_listings_say_nothing_on_stderr():
    import json
    rows = [_msg("m1", "harper.juniper70@example.edu", "2026-08-19T18:00:00Z", "hi")]
    rows[0]["bodyPreview"] = "hi"
    with patch.object(ga.graph, "search_messages", lambda *a, **k: (rows, False)):
        out, err = _capture(ga.cmd_search_mail,
                            SimpleNamespace(query="x", top=5, folder=None))
    assert len(json.loads(out)) == 1 and err == ""



def test_calendar_view_prints_exactly_one_json_document():
    """One object per run, whatever the range: pagination happens inside
    graph_client.graph_get_all, not by printing a page at a time.
    Concatenated JSON documents make json.loads raise "Extra data" and
    force the caller to raw_decode from each bracket."""
    import json
    events = [{"id": f"AAMk{i}", "subject": f"E{i}",
               "start": {"dateTime": "2026-08-25T16:00:00.0000000"},
               "end": {"dateTime": "2026-08-25T17:00:00.0000000"},
               "isAllDay": False, "location": {"displayName": "Zoom"},
               "organizer": {"emailAddress": {"name": "Gale"}},
               "attendees": [{}], "responseStatus": {"response": "accepted"},
               "seriesMasterId": "", "type": "singleInstance",
               "showAs": "busy"} for i in range(250)]
    with patch.object(ga.graph, "get_calendar_view", lambda *a, **k: events):
        out, err = _capture(ga.cmd_calendar_view,
                            SimpleNamespace(start=None, end=None, days=365))
    doc, end = json.JSONDecoder().raw_decode(out.lstrip())
    assert out.lstrip()[end:].strip() == "", "a second document follows"
    assert doc["count"] == 250 and err == ""
    # Graph's UTC times stay as they were; the same instant in the user's
    # zone rides beside them with its offset, and the document says so.
    e0 = doc["events"][0]
    assert e0["start"] == "2026-08-25T16:00:00" and e0["start_local"] == "2026-08-25T10:00:00-06:00"
    assert e0["end_local"] == "2026-08-25T11:00:00-06:00"
    assert "start/end are UTC" in doc["times"] and "America/Denver" in doc["times"]


# ── mediation ──────────────────────────────────────────────────────────

def test_a_folder_search_asks_graph_to_search_that_folder():
    """--folder runs Graph's $search on the folder itself (its whole
    history, bodies included), not a filter over its recent messages."""
    seen = []
    with patch.object(ga.graph, "graph_get",
                      lambda path, params=None: seen.append((path, params["$search"]))
                      or {"value": []}), \
            patch.object(ga.graph, "resolve_folder",
                         lambda name: "FOLDERID" if name == "Admissions" else name):
        ga.graph.search_messages("Gala", folder="Admissions")
        ga.graph.search_messages("Gala")
    assert seen == [("/me/mailFolders/FOLDERID/messages", '"Gala"'),
                    ("/me/messages", '"Gala"')]


@pytest.mark.parametrize("query, sent", [
    ('"budget review"', r'"\"budget review\""'),
    ('from:"Ada Example" OR gala', r'"from:\"Ada Example\" OR gala"'),
    (r'from:\"Ada Example\"', r'"from:\"Ada Example\""'),
    ('one " mark', r'"one \" mark"'),
    ("back\\slash", r'"back\\slash"'),
])
def test_a_search_with_quotation_marks_goes_escaped(query, sent):
    """Graph takes $search as one quoted string: a bare quotation mark
    inside it ends the string early and Graph refuses the search."""
    seen = []
    with patch.object(ga.graph, "graph_get",
                      lambda path, params=None: seen.append(params["$search"]) or {"value": []}):
        ga.graph.search_messages(query)
    assert seen == [sent]


def test_a_contact_lookup_with_quotation_marks_goes_escaped():
    seen = []

    class Answer:
        ok = True

        @staticmethod
        def json():
            return {"value": []}

    with patch.object(ga.graph, "_headers", lambda: {}), \
            patch.object(ga.graph, "_http",
                         lambda *a, **k: seen.append(k["params"]["$search"]) or Answer()):
        ga.cmd_resolve_contact(SimpleNamespace(name='Ada "Ace" Example', top=5))
    assert seen == [r'"Ada \"Ace\" Example"']


# ── a throttled verb ends in one plain line ──────────────────────────

def _throttled_run(fn, args):
    """Run a verb the way graph_actions' __main__ does; (exit code,
    stdout, stderr)."""
    import contextlib
    import io
    out, err = io.StringIO(), io.StringIO()
    code = 0
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            with ga._plain_throttle_exit():
                fn(args)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


def _graph_throttled():
    import requests
    resp = requests.Response()
    resp.status_code = 429
    return gc.GraphThrottled(gc.THROTTLED_TEXT, response=resp, endpoint="/me/messages",
                             retry_after=5, retry_at=None)


def test_a_throttled_verb_exits_with_one_plain_line():
    """search-mail lets a Graph error through; a 429 (or an open breaker)
    ends the run with exit 75 and one plain line, never a traceback."""
    import retry_policy
    from time import time as _now

    def boom(*a, **k):
        raise _graph_throttled()
    with patch.object(ga.graph, "search_messages", boom):
        code, out, err = _throttled_run(ga.cmd_search_mail,
                                        SimpleNamespace(query="x", top=5, folder=None))
    assert code == ga.THROTTLED_EXIT == 75
    assert out == "" and err == gc.THROTTLED_TEXT + "\n"
    assert err == "Microsoft is limiting mail access right now. Try again in a few minutes.\n"

    def shut(*a, **k):
        raise retry_policy.CircuitOpen("graph-background circuit open (3 consecutive failures)",
                                       service="graph-background", reopens_at=_now() + 300)
    with patch.object(ga.graph, "search_messages", shut):
        code, out, err = _throttled_run(ga.cmd_search_mail,
                                        SimpleNamespace(query="x", top=5, folder=None))
    assert code == 75 and len(err.splitlines()) == 1
    assert err.startswith("Microsoft is limiting mail access right now. Try again in a few minutes (after ")
    assert "Traceback" not in err and "circuit" not in err


def test_any_other_error_still_raises():
    def boom(*a, **k):
        raise ValueError("not a throttle")
    with patch.object(ga.graph, "search_messages", boom):
        try:
            _throttled_run(ga.cmd_search_mail, SimpleNamespace(query="x", top=5, folder=None))
        except ValueError:
            return
    raise AssertionError("a non-throttle error was swallowed")


def test_the_cli_runs_every_verb_inside_the_plain_exit():
    """__main__ dispatches through run_verb, which runs the verb inside
    _plain_throttle_exit and keeps the retry notes off stderr (mail_actions
    runs an Outlook verb through the same function); the lane defaults to
    interactive."""
    src = (Path(__file__).resolve().parent.parent / "preprocessor" / "graph_actions.py").read_text()
    main = src[src.rindex('if __name__ == "__main__":'):]
    assert main.rstrip().endswith("run_verb(args)")
    verb = src[src.index("def run_verb("):src.index("\n\n\n", src.index("def run_verb("))]
    assert "with _plain_throttle_exit():\n        args.func(args)" in verb
    assert "graph.notes_to_file(" in verb and "_resolve_body(args)" in verb
    top = src[src.index('if __name__ == "__main__":'):src.index("import graph_client as graph")]
    assert "set_graph_lane(_retry_policy.INTERACTIVE, only_if_unset=True)" in top


if __name__ == "__main__":
    import pytest

    sys.exit(pytest.main([__file__, "-q"]))
