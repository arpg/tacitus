"""The keep list and the rules for people count for the people whose words a
mail quotes: recorded as addresses alone, held to the rules in every reader
at every level, and never a way to open mail. Made-up people and domains
only; nothing reaches the network or the real private dir."""
import json
import time
import unicodedata

import pytest

import file_check_mail
from test_keep_levels import COLLEAGUE, ME, _extract, _rules, _write_cfg, env  # noqa: F401
from test_keep_whole_text import (  # noqa: F401
    CHAT, NEW, OLD, READS, Mailbox, _closed, _fresh, _level, _listed, _quoting, _row, _shows, lane, mode)
import test_keep_whole_text as W

import admissions_filter as af
import keep_gate
import mail_privacy as mp
import mail_tagger as mt
import plugin_mail as pm
import privacy_rules as pr
import remote_llm as rl

LEE = "lee.rowan@base.example.mil"            # on the keep list, by the domain
KIM = "kim@other.example.org"
WORDS = "The old plan is below, with the numbers of last week."
LOCAL_KIM = {"text": "Kim's mail stays here.", "match": f"person:{KIM}", "level": "local"}
FACTS_KIM = {"text": "Only the facts of Kim's mail.", "match": f"person:{KIM}", "level": "facts"}
DOMAIN = {"text": "Their mail stays here.", "match": "domain:other.example.org", "level": "local"}


def _mail(who=LEE, mid="m1", body=None, **kw):
    return W._mail(mid, body=_quoting(WORDS, who, own=NEW) if body is None else body, **kw)


def _record(mid="m1", conv="c1"):
    """A record with none of the people its message quotes."""
    rec = _extract(_mail(mid=mid, conv=conv), NEW)
    assert rec["keep_level"] == "full" and "quoted_from" not in rec["keep_facts"]
    return rec


def _decided(row):
    return mp.row_decision(row, mp.load_index(), rl.config())[1]


# ── who is quoted ─────────────────────────────────────────────────────

HTML = "<p>Mine.</p><div><b>From:</b>\n{}<br><b>Sent:</b> Monday<br><b>Subject:</b> Hi</div><p>Theirs.</p>"
FORMS = [
    ("text", f"Mine.\n\nOn Mon, Nov 2, 2026 at 9:00 AM Lee <{LEE}> wrote:\n> Theirs."),
    ("text", f"Mine.\n\nOn Mon, Nov 2, 2026 at 9:00 AM Lee Rowan of the Base <\n{LEE}> wrote:\n> Theirs."),
    ("text", f"Mine.\n\n> > On Mon, Lee <{LEE.upper()}> wrote:\n> > > Theirs."),
    ("text", f"Mine.\n\nFrom: Lee [mailto:{LEE}]\nSent: Monday\nTo: Pat\n\nTheirs."),
    ("text", f"Mine.\n\n*From:* Lee <{LEE}>\n*Sent:* Monday\n\nTheirs."),
    ("text", f"Mine.\n\nVon: Lee <{LEE}>\nGesendet: Montag\nAn: Pat\nBetreff: Plan\n\nTheirs."),
    ("text", f"Mine.\n\nDe : Lee <{LEE}>\nEnvoyé : lundi\nÀ : Pat\nObjet : Plan\n\nTheirs."),
    ("text", f"Mine.\n\nAm Mo., 2. Nov. 2026 um 09:00 Uhr schrieb Lee <{LEE}>:\n\n> Theirs."),
    ("text", f"Mine.\n\nLe lun. 2 nov. 2026 à 09:00, Lee Rowan <\n{LEE}> a écrit :\n\n> Theirs."),
    ("html", HTML.format(f"Lee Rowan\nof the Base\n&lt;{LEE}&gt;")),
    ("html", HTML.format(f'<a class="x"\nhref="mailto:{LEE}">Lee Rowan</a>')),
    ("html", f"<p>Mine.</p><div>On Mon, Nov 2, 2026\nat 9:00 AM Lee\nRowan &lt;<a\nhref='mailto:{LEE}'>{LEE}</a>&gt;"
             "\nwrote:<br></div><blockquote>Theirs.</blockquote>"),
    ("html", f"<div style='white-space:pre'>Mine.\n\nFrom: Lee &lt;{LEE}&gt;\nSent: Monday\nSubject: Hi\n\nTheirs.</div>"),
    # The wide colon and angle signs, and the marks of a text's direction.
    ("text", f"Mine.\n\nLee Rowan <{LEE}> 于2026年11月2日周一 09:00写道：\n\n> Theirs."),
    ("html", f"<p>Mine.</p><div>Lee Rowan &lt;<a href='mailto:{LEE}'>{LEE}</a>&gt; 于2026年11月2日周一 09:00写道：<br></div>"
             "<blockquote>Theirs.</blockquote>"),
    ("text", f"Mine.\n\n发件人： Lee Rowan ＜{LEE}＞\n发送时间： 2026年11月2日 9:00\n收件人： Pat\n主题： Plan\n\nTheirs."),
    ("html", f"<div><b>发件人：</b> Lee &lt;{LEE}&gt;<br><b>发送时间：</b> 2026年11月2日<br><b>收件人：</b> Pat</div>Theirs."),
    ("text", f"Mine.\n\nOn Mon, Nov 2, 2026 at 9:00 AM \u202aLee\u202c <\u202a{LEE}\u202c\u200f> wrote:\n> Theirs."),
    # A header block in other languages.
    ("text", f"Mine.\n\n差出人: Lee <{LEE}>\n送信日時: 2026年11月2日 9:00\n宛先: Pat\n件名: Plan\n\nTheirs."),
    ("text", f"Mine.\n\n보낸 사람: Lee <{LEE}>\n보낸 날짜: 2026년 11월 2일\n받는 사람: Pat\n\nTheirs."),
    ("text", f"Mine.\n\nОт: Lee <{LEE}>\nОтправлено: 2 ноября 2026 г.\nКому: Pat\n\nTheirs."),
    ("text", f"Mine.\n\nOd: Lee <{LEE}>\nWysłano: poniedziałek\nDo: Pat\nTemat: Plan\n\nTheirs."),
    # The line over a reply that has no word for "wrote", or wraps.
    ("text", f"Mine.\n\n2026年11月2日(月) 9:00 Lee Rowan <{LEE}>:\n\n> Theirs."),
    ("text", f"Mine.\n\nпн, 2 нояб. 2026 г. в 09:00, Lee Rowan <{LEE}>:\n\n> Theirs."),
    ("text", f"Mine.\n\n2026年11月2日(月) 9:00 Lee Rowan\n<{LEE}>:\n\n> Theirs."),
    ("text", f"Mine.\n\nLee Rowan <{LEE}> 于2026年11月2日周一\n09:00写道：\n\n> Theirs."),
    ("text", f"Mine.\n\nLee Rowan <{LEE}>\n于2026年11月2日周一 09:00写道：\n\n> Theirs."),
    ("text", f"Mine.\n\nQuoting Lee Rowan <{LEE}>:\n\n> Theirs."),
    # The line stands in the quote, as its first one, and over words with no mark of a quote.
    ("text", f"Mine.\n\n> Am 02.11.2026 um 09:00 schrieb Lee Rowan <{LEE}>:\n> \n> Theirs."),
    ("text", f"Mine.\n\n> Am 02.11.2026 um 09:00 schrieb Lee\n> Rowan <{LEE}>:\n> \n> Theirs."),
    ("html", f"<div>Mine.</div><blockquote type='cite'><div>Am 02.11.2026 um 09:00 schrieb Lee Rowan &lt;<a "
             f"href='mailto:{LEE}'>{LEE}</a>&gt;:</div><br><div>Theirs.</div></blockquote>"),
    ("text", f"Mine.\n\n> Le 2 nov. 2026 à 09:00, Lee Rowan <{LEE}> a écrit :\n> \n> Theirs."),
    ("text", f"Mine.\n\n> El 2 nov 2026, a las 9:00, Lee Rowan <{LEE}> escribió:\n> \n> Theirs."),
    ("html", f"<div>Mine.</div><blockquote type='cite'><div>El 2 nov 2026, a las 9:00, Lee &lt;{LEE}&gt; "
             "escribió:</div><div>Theirs.</div></blockquote>"),
    ("text", f"Mine.\n\n> 2026/11/02 9:00、Lee Rowan <{LEE}>のメール：\n> \n> Theirs."),
    ("text", f'Mine.\n\nAm 02.11.26, 09:00 schrieb "Lee Rowan" <{LEE}>:\n\nTheirs.'),
    # A sign that shows nothing before the label, a wide "@", and an accent written as a sign of its own.
    *[("text", f"Mine.\n\n{sign}From: Lee <{LEE}>\nSent: Monday\nSubject: Hi\n\nTheirs.")
      for sign in "\u200f\u200b\u2060\u061c\ufeff\u00ad\u034f\u180e\u202a\ufe0f"],
    ("text", f"Mine.\n\n发件人： Lee ＜{LEE.replace('@', '＠')}＞\n发送时间： 2026年11月2日\n\nTheirs."),
    ("text", unicodedata.normalize("NFD", f"Mine.\n\nLe 2 nov. 2026 à 09:00, Lee <{LEE}> a écrit :\n> Theirs.")),
    ("text", unicodedata.normalize("NFD", f"Mine.\n\nExpéditeur : Lee <{LEE}>\nEnvoyé : lundi\n\nTheirs.")),
    ("text", f"Mine.\n\nMittente: Lee <{LEE}>\nInviato: lunedì\n\nTheirs."),
    ("text", f"Mine.\n\nAbsender: {LEE}\nGesendet: Montag\n\nTheirs."),
    ("text", f"Mine.\n\nRemitente: Lee [mailto:{LEE}]\nEnviado: lunes\n\nTheirs."),
    ("text", f"Mine.\n\nVon: Lee Rowan {LEE}\nGesendet: Montag\nAn: Pat\n\nTheirs."),
    # "wrote" with the date behind it, and between two rules.
    ("text", f"Mine.\n\nLee Rowan <{LEE}> wrote on 11/02/2026 09:00:00 AM:\n\nTheirs."),
    ("text", f"Mine.\n\n---- On Mon, 02 Nov 2026 09:00:00 +0000 Lee <{LEE}> wrote ----\n\nTheirs."),
    ("text", f"Mine.\n\n---- On Mon, 02 Nov 2026 09:00:00 +0000 Lee\nRowan <{LEE}> wrote ----\n> Theirs."),
    ("text", f"Mine.\n\n---- El lun, 02 nov 2026 09:00:00 +0000 Lee <{LEE}> escribió ----\n\nTheirs."),
    ("html", f"<div>Mine.</div><div>From: Lee &lt;{LEE.replace('.', '.<wbr>')}&gt;<br>Sent: Monday</div><p>Theirs.</p>"),
    # Wrapped: a From line with nothing under it, one over four lines, and lines
    # that only the source of the HTML breaks.
    ("text", f"Mine.\n\nFrom: Lee Rowan\n<{LEE}>\n\nTheirs."),
    ("text", f"Mine.\n\nVon: Lee\nRowan\nof the\nBase <{LEE}>\nGesendet: Montag\n\nTheirs."),
    ("text", f"Mine.\n\nAm 02.11.2026\nschrieb\nLee Rowan\n<{LEE}>:\n\nTheirs."),
    ("text", f"Mine.\n\nLee Rowan <{LEE}>\nhat am\n2. November 2026\ngeschrieben:\n\nTheirs."),
    ("html", f"<p>Mine.</p><div>On Mon, Nov 2, 2026 at 9:00 AM Lee</div><div>&lt;{LEE}&gt; wrote:</div><p>Theirs.</p>"),
    ("html", f"<p>Mine.</p><div>Am 02.11.2026 um 09:00 schrieb Lee</div><div>Rowan &lt;{LEE}&gt;:</div><p>Theirs.</p>"),
    ("text", f"Mine.\n\nLee Rowan <{LEE}> wrote:\n> Theirs."),
    ("html", f"<p>Mine.</p><p>From: Lee\nRowan\nof the\nBase\nin the\nNorth &lt;{LEE}&gt;</p><p>Theirs.</p>"),
]
APPLE = next(n for n, (_k, t) in enumerate(FORMS) if "\n> Am 02" in t)
WIDE = next(n for n, (_k, t) in enumerate(FORMS) if "发件人：" in t)


@pytest.mark.parametrize("n", range(len(FORMS)))
def test_each_form_of_a_quote_names_who_wrote_it(n):
    kind, body = FORMS[n]
    assert af.whole_text(_mail(body=body, kind=kind)).quoted_from == [LEE]


# Ordinary mail that gives an address and quotes nobody.
PLAIN = [
    ("text", f"Please ask {LEE} on Monday.\nThank you."),
    ("text", f"Mine.\n\n> Please ask {LEE}.\n> Thank you."),
    ("text", f"Mine.\n\nOn Mon, Pat <{COLLEAGUE}> wrote:\n> To: {LEE}\n> Cc: {LEE}\n> Theirs."),
    ("text", f"The call is open.\n\nContact: {LEE}\nDeadline: May 5\nAmount: 100k"),
    ("html", f"<p>Join us.</p><p>Organizer: <a href='mailto:{LEE}'>Lee Rowan</a><br>When: Monday<br>Where: Room 4</p>"),
    ("text", f"Lee Rowan\nEmail: {LEE}\nPhone: 555 0100\nFax: 555 0101"),
    ("text", f"Contact: {LEE}\nPhone: 555 0100\nOffice: 4"),
    ("text", f"Contact: {LEE}\nDate: May 5, 2026 9:00\nSubject: Open day"),
    ("text", f"To: {LEE}\nSent: Monday\nSubject: Plan"),
    ("text", f"Please send the forms to {LEE} by May 5:\n> the travel form\n> the receipt"),
    ("text", f"Please send these to {LEE}:\n> the travel form\n> the receipt"),
    ("text", f"Mine.\n\n> Please send the 2 forms to {LEE}:\n> the travel form"),
    ("text", f"Please register with {LEE} before 2 Nov 2026:\n> the travel form"),
    ("text", f"Please see {LEE} at 9:00 with these:\n> the travel form"),
    ("text", f"Ask {LEE} for a badge\n\nAm 02.11.2026 um 09:00 schrieb Pat Doe:\n> Theirs."),
    ("text", f"Ask {LEE} for a badge.\nThese came on 2 Nov 2026 at 9:00:\n> Theirs."),
    # The user's own words stand over a line that quotes someone else.
    ("text", f"Please write to {LEE}\n\nPat Doe wrote:\n> Theirs."),
    ("text", f"Please write to {LEE}\nPat Doe wrote:\n> Theirs."),
    ("text", f"Please write to Lee <{LEE}>\n\nPat Doe wrote:\n> Theirs."),
    ("text", f"Please write to {LEE} by 2 Nov 2026\n\nPat Doe wrote:\n> Theirs."),
    ("html", f"<p>Please write to Lee &lt;{LEE}&gt;</p><p>Pat Doe wrote:</p><blockquote>Theirs.</blockquote>"),
    ("text", f"On Monday please write to {LEE}\n\nPat Doe wrote:\n> Theirs."),
    ("text", f"Je mets {LEE} en copie\nLe lun. 2 nov. à 09:00, Pat Doe a écrit :\n> Theirs."),
    ("text", f"Please register with {LEE} by 2 Nov 2026, 9:00:\n> the travel form"),
    ("text", f"Please register with Lee <{LEE}> by 2 Nov 2026, 9:00:\n> the travel form"),
    ("text", f"This is what {LEE} wrote:\n\nThe plan is late."),
    ("text", f"The 2 forms for {LEE}:\n\nThe plan is late."),
    ("text", f"Please ask {LEE} by 2 Nov 2026.\nPat Doe wrote:\n> Theirs."),
    ("text", f"Please ask {LEE} by 2 Nov 2026\nLe 3 nov. 2026 à 09:00, Pat Doe a écrit :\n> Theirs."),
    ("text", f"Please ask {LEE} by 2/11\nAm 03.11.26, 09:00 schrieb Pat Doe:\n> Theirs."),
    ("text", f"> Please ask Lee <{LEE}>\nPat Doe wrote:\n> Theirs."),
    ("text", f"Please send the 2 forms to Lee <{LEE}>:\n> the travel form"),
    ("text", f"Please send the forms of 2026 to Lee <{LEE}>:\n> the travel form"),
    # Words that are the name of a From line in another language.
    ("text", f"Van: 9:00 from the gate, ask {LEE}\nTrain: 10:00\nBus: 11:00"),
    ("text", f"Van: ask {LEE}\nThe gate opens at nine."),
    ("text", f"The gate opens at nine.\nVan: ask {LEE}"),
    ("text", f"Van: ask {LEE}\nTrain: ask Pat"),
    ("text", f"Van: the north gate\n<{LEE}>\nThe gate opens at nine."),
    ("text", f"From: Denver\n{LEE}\nThe gate opens at nine."),
]


@pytest.mark.parametrize("n", range(len(PLAIN)))
def test_an_address_in_the_words_themselves_names_nobody(n):
    kind, body = PLAIN[n]
    assert LEE not in af.whole_text(_mail(body=body, kind=kind)).quoted_from


def test_mail_with_no_quote_names_nobody():
    assert af.whole_text({}).quoted_from == [] and af.whole_text(_mail(body=NEW)).quoted_from == []


@pytest.mark.parametrize("n", range(3, 7))
def test_a_call_or_an_invitation_with_a_kept_contact_reads_as_ordinary_mail(mode, lane, n):  # noqa: F811
    kind, body = PLAIN[n]
    lane.use(_mail(body=body.replace("The call is open.", NEW), kind=kind))
    for verb, ident in READS:
        assert "kept_level" not in json.dumps(lane.read(verb, ident))
    assert _extract(_mail(body=body, kind=kind), body)["keep_level"] == "full"


# An applicant's words over a quote with wide signs, whose words count with them.
WIDE_QUOTE = ("{}I am a student and my CV is attached.\n\nFrom： Pat Doe ＜%s＞\nSent： Monday\nTo： Lee\n"
              "Subject： Plan\n\nYou can apply to the PhD program." % COLLEAGUE)


@pytest.mark.parametrize("sign", ["", "\u200f", "\u200b"])
def test_the_score_of_applicant_mail_is_of_its_own_lines(mode, lane, sign):  # noqa: F811
    text = WIDE_QUOTE.format(sign)
    msg = W._mail(body=text, frm=W.MORGAN)
    whole = af.whole_text(msg)
    assert whole.quoted_from == [COLLEAGUE]
    assert whole.splitlines() == [ln for ln in text.splitlines() if ln] and [a for a, _t in whole.blocks] == [None]
    assert af.match("Monday", whole)["alone"] is True
    lane.use(msg)
    for verb, ident in READS:
        got = json.dumps(lane.read(verb, ident))
        assert "CV is attached" not in got and pr.plain("local") in got
    assert _extract(msg, text)["keep_level"] == "local"


def test_the_record_holds_the_addresses_and_no_text(env):  # noqa: F811
    rec = _extract(_mail(), _mail()["body"]["content"])
    assert rec["keep_facts"]["quoted_from"] == [LEE]
    assert "old plan" not in json.dumps(rec) and "Someone" not in json.dumps(rec["keep_facts"])
    # Whoever sends it: a colleague of the institution, the user, a sender with no address.
    for m, own in ((_mail(mid="m2", frm="staff@example.edu"), False), (_mail(mid="m3", frm=ME), True),
                   (_mail(mid="m4", frm=""), False)):
        assert _extract(m, m["body"]["content"], own=own)["keep_facts"]["quoted_from"] == [LEE]
        assert _level(m["id"]) == "local"
    _write_cfg(env, keep_from_frontier={"domains": ["mil"], "addresses": [], "admissions": False})
    assert _extract(_mail(mid="m5"), _mail()["body"]["content"])["keep_level"] == "local"


# ── the decision ──────────────────────────────────────────────────────

@pytest.mark.parametrize("rule,who,level", [
    (None, LEE, "local"), (LOCAL_KIM, KIM, "local"), (FACTS_KIM, KIM, "facts"), (DOMAIN, KIM, "local"),
    ({**FACTS_KIM, "level": "summary"}, KIM, "summary"), (None, KIM, "full")])
@pytest.mark.parametrize("opened", ["", "engaged", "rule", "thread", "own"])
def test_the_strictest_of_the_sender_and_the_quoted_people_holds(env, rule, who, level, opened):  # noqa: F811
    opens = [{"text": "Pat's mail is open.", "match": f"person:{COLLEAGUE}", "level": "full"}]
    _rules(*(opens if opened == "rule" else []), *([rule] if rule else []))
    if opened == "engaged":
        pr.note_engaged({COLLEAGUE: "2026-11-01T00:00:00Z", KIM: "2026-11-01T00:00:00Z"})
    if opened == "thread":
        pr.open_thread("c1", True)
    pr.reset()
    own = opened == "own"
    got = pr.decide({"participants": [ME, COLLEAGUE], "quoted_from": [who, ME]},
                    sender=ME if own else COLLEAGUE, conv="c1", own=own, ctx=pr.context())
    assert (got["level"], got["files_kept"]) == (level, level != "full")
    assert bool(got["reason"]) == (level != "full")


def test_a_rule_that_opens_a_person_lifts_nothing_where_he_is_quoted(env):  # noqa: F811
    _rules({"text": "Kim's mail is open.", "match": f"person:{KIM}", "level": "full"},
           {"text": "Pat's mail stays here.", "match": f"person:{COLLEAGUE}", "level": "local"})
    facts = {"participants": [COLLEAGUE, ME], "quoted_from": [KIM]}
    assert pr.decide(facts, sender=COLLEAGUE, ctx=pr.context())["level"] == "local"
    _rules({"text": "Kim's mail is open.", "match": f"person:{KIM}", "level": "full"}, DOMAIN)
    # His own message is open by the same two rules, so one that quotes him is.
    assert pr.decide({"participants": [KIM, ME]}, sender=KIM, ctx=pr.context())["level"] == \
        pr.decide(facts, sender=COLLEAGUE, ctx=pr.context())["level"]
    # Applicant mail stays kept, whoever else is quoted in it.
    topic = {**facts, "topic": True, "quoted": []}
    assert pr.decide(topic, sender=COLLEAGUE, ctx=pr.context())["level"] == "local"


def test_the_users_own_address_on_a_quote_closes_nothing(env):  # noqa: F811
    _write_cfg(env, keep_from_frontier={"domains": ["example.edu"], "addresses": [], "admissions": True})
    facts = {"participants": [COLLEAGUE], "quoted_from": [ME]}
    assert pr.decide(facts, sender=COLLEAGUE, ctx=pr.context())["level"] == "full"


def test_more_people_than_the_bound_are_not_decided_one_by_one(env):  # noqa: F811
    body = "\n".join(f"From: a{i}@list.example.net\nSent: Monday\nWords." for i in range(pr.QUOTED_FROM_CAP + 50))
    rec = _extract(_mail(body=body), body)
    assert len(rec["keep_facts"]["quoted_from"]) == pr.QUOTED_FROM_CAP + 1 and rec["keep_level"] == "local"
    assert mp.decision_of(rec)["reason"] == pr.MANY_QUOTED
    # With no rule for an address or a domain there is nothing to hold them to.
    _write_cfg(env, keep_from_frontier={"domains": [], "addresses": [], "admissions": True})
    assert _level() == "full"


def test_a_rule_by_name_covers_a_quote_with_the_name_alone(env):  # noqa: F811
    body = "Mine.\n\nFrom: Rowan, Kim\nSent: Monday\nTo: Pat Doe\n\n" + WORDS
    wrote = f"Mine.\n\nOn Mon, Nov 2, 2026 at 9:00 AM Kim Rowan wrote:\n> {WORDS}"
    german = "Mine.\n\nVon: Kim Rowan\nGesendet: Montag\nAn: Pat Doe\n\n" + WORDS
    schrieb = f"Mine.\n\nAm 02.11.26 um 09:00 schrieb Kim Rowan:\n> {WORDS}"
    assert _extract(_mail(body=body), body)["keep_level"] == "full"      # no rule names the person
    _rules({"text": "Kim Rowan's mail stays here.", "match": "name:Kim Rowan", "level": "local"})
    first = f"Mine.\n\n> Am 02.11.26 um 09:00 schrieb Kim Rowan:\n> {WORDS}"
    for i, text in enumerate((body, wrote, german, schrieb, first)):
        rec = _extract(_mail(mid=f"n{i}", conv=f"c{i}", body=text), text)
        assert rec["keep_level"] == "local" and "Rowan" not in json.dumps(rec["keep_facts"])
    signed = f"Mine.\nKim Rowan\n\nPat Doe wrote:\n> {WORDS}"
    assert _extract(_mail(mid="n7", conv="c7", body=signed), signed)["keep_level"] == "full"
    other = body.replace("Rowan, Kim", "Rowan, Alex")
    assert _extract(_mail(mid="n9", conv="c9", body=other), other)["keep_level"] == "full"
    # The rule withdrawn, the mail is ordinary mail again.
    _rules()
    assert _level("n0") == "full"


def test_a_rule_by_name_counts_in_a_read_that_shows_a_part_of_the_text(mode, lane):  # noqa: F811
    lane.use(_mail(body=f"{NEW}\n\nOn Mon, Nov 2, 2026 at 9:00 AM Kim Rowan wrote:\n> {WORDS}"))
    assert _shows(lane.read("get-conversation", "c1")) or mode == "sealed"
    _rules({"text": "Kim Rowan's mail stays here.", "match": "name:Kim Rowan", "level": "local"})
    assert _closed(lane.read("get-conversation", "c1"))
    # The rule made after the record counts from the read above on.
    assert _level() == "local"


def test_a_mark_with_the_people_alone_leaves_the_text_to_its_own_score(env):  # noqa: F811
    msg = W._mail(body="", frm=KIM)
    facts = pr.message_facts({**msg, af.WHOLE_SCORE: {"score": 0, "from": [LEE]}}, OLD, ctx=pr.context())
    assert facts["topic"] and facts["quoted_from"] == [LEE]


def test_one_read_decides_each_person_once(env, monkeypatch):  # noqa: F811
    people = [f"a{i}@list.example.net" for i in range(300)]
    text = "\n".join(f"From: {a}\nSent: Monday\nWords." for a in people)
    for i in range(50):
        _extract(_mail(mid=f"m{i}", body=text), text)
    asked, real = [], pr.decide
    monkeypatch.setattr(pr, "decide", lambda facts, **kw: asked.append(kw.get("sender")) or real(facts, **kw))
    rows = [_row(mid=f"m{i}") for i in range(50)]
    index, ctx = mp.load_index(), mp.keep_context(rl.config())
    for row in rows:
        mp.row_decision(row, index, rl.config(), ctx)
        assert mp.conversation_level("c1", index, ctx) == "full"
    assert max(asked.count(a) for a in people) == 1
    # A rule made since counts in the next read.
    _rules({"text": "Its mail stays here.", "match": "person:a7@list.example.net", "level": "local"})
    assert mp.conversation_level("c1", index, mp.keep_context(rl.config())) == "local"


# ── every reader ──────────────────────────────────────────────────────

RULES = {"keep list": ([], LEE), "person": ([LOCAL_KIM], KIM), "domain": ([DOMAIN], KIM)}


@pytest.fixture(params=list(RULES))
def kept(mode, request):  # noqa: F811
    rules, who = RULES[request.param]
    _rules(*rules)
    return who


@pytest.mark.parametrize("read", READS + [("get-message", "raw"), ("get-conversation", "full")])
@pytest.mark.parametrize("kind", ["text", "html"])
@pytest.mark.parametrize("stored", [True, False])
def test_every_read_of_the_message_is_closed_and_the_next_reader_too(kept, lane, read, kind, stored):  # noqa: F811
    if stored:
        _record()
    body = _mail(kept)["body"]["content"]
    if kind == "html":
        body = "".join(f"<p>{ln.replace('<', '&lt;').replace('>', '&gt;')}</p>" for ln in body.splitlines())
    lane.use(_mail(body=body, kind=kind))
    verb, how = read
    got = lane.read(verb, "m1" if verb == "get-message" else "c1",
                    **({"raw_html": True} if how == "raw" else {"full": True} if how == "full" else {}))
    assert _closed(got) and kept not in json.dumps(got)
    for name in ("search-mail", "list-mail"):
        assert not _shows(_listed(name, _row()))
        assert not _shows(_listed(name, _row(), run="cron-morning-1"))
    assert lane.read(verb, "m1" if verb == "get-message" else "c1", run="cron-morning-1") == mp.KEPT_REFUSAL
    assert keep_gate.levels([{"id": "i1", "message_id": "m1", "conversation_id": "c1"}])["i1"] == "local"


def test_the_mail_tick_records_them(kept, lane):  # noqa: F811
    msg = _mail(kept)
    lane.use(msg)
    mp.run_pass([msg], graph=lane.mail, cfg=rl.config(), state={"seen": {}, "attempts": {}, "waits": {}},
                cap=None, user={ME})
    _fresh()
    assert _level() == "local" and not _shows(_listed("search-mail", _row()))


def test_the_files_of_the_message_stay(kept, monkeypatch):
    cfg = rl.config()
    box = file_check_mail.install(monkeypatch, mp, [_mail(kept)])
    dec = mp.file_decision("m1", index=mp.load_index(), cfg=cfg, ctx=mp.keep_context(cfg), graph=box)
    assert (dec["level"], dec["files_kept"]) == ("local", True)


def test_a_plugin_the_tagger_and_the_thread_keys_follow(kept, monkeypatch):
    import model_routing
    import thread_keys
    monkeypatch.setattr(model_routing, "local_ready", lambda cfg=None: True)
    msg = _mail(kept)
    head = {k: v for k, v in msg.items() if k != "body"}
    assert pm._kept(head, rl.config(), msg)
    assert thread_keys.keep_check()("e1", msg) == "local"
    _extract(msg, msg["body"]["content"])
    assert mt.kept_ids([{**head, "bodyPreview": NEW}], rl.config()) == {"m1"}


@pytest.mark.parametrize("form", [0, 3, 5, 7, APPLE, WIDE])
def test_a_gmail_read_follows_in_every_form(env, monkeypatch, form):  # noqa: F811
    monkeypatch.setattr(mp, "_gmail_thread", lambda *a, **k: {"thread_id": "t1", "messages": []})
    monkeypatch.setattr(mp, "_gmail_default_account", lambda: "owner.home@mail.example.com")
    monkeypatch.setattr(mp, "_transient_records", lambda *a, **k: {}, raising=False)
    msg = {"id": "g1", "thread_id": "t1", "subject": "Monday", "from": f"Pat Doe <{COLLEAGUE}>", "to": ME, "cc": "",
           "date": "Tue, 03 Nov 2026 18:00:00 +0000", "body": f"{NEW}\n\n{FORMS[form][1]}", "attachments": []}
    argv = ["get-message", "--message-id", "g1"]
    out, refusal = mp.release_filter("gmail_client", "get-message", argv, CHAT, json.dumps(msg))
    assert refusal or not _shows(json.loads(out))
    out, refusal = mp.release_filter("gmail_client", "get-message", argv, CHAT, json.dumps({**msg, "body": NEW}))
    assert not refusal and json.loads(out)["body"] == NEW
    # The quote only in another part of the message, or in its HTML form.
    for more in ({"text_parts": [NEW, FORMS[form][1]]}, {"html": HTML.format(f"Lee &lt;{LEE}&gt;")}):
        row = mp._gmail_row({**msg, "body": NEW, **more})
        assert LEE in row[af.WHOLE_SCORE]["from"]


@pytest.mark.parametrize("form", [APPLE, WIDE])
def test_a_read_is_closed_in_the_other_layouts_too(mode, lane, form):  # noqa: F811
    lane.use(_mail(body=FORMS[form][1].replace("Mine.", NEW)))
    for verb, ident in READS:
        assert _closed(lane.read(verb, ident))
    assert not _shows(_listed("search-mail", _row()))


def test_the_admissions_digest_shows_no_mark_where_no_local_model_is_set_up(monkeypatch):
    import model_routing
    import preprocess
    monkeypatch.setattr(model_routing, "local_ready", lambda cfg=None: False)
    row = {"id": "m1", "body": NEW, **af.whole_score(_mail(), NEW)}
    assert af.WHOLE_SCORE in row
    got = preprocess.keep_admissions_digest({"digests": [{"messages": [row]}]}, {})
    assert got["digests"][0]["messages"] == [{"id": "m1", "body": NEW}]


# ── the records that do not say it ────────────────────────────────────

def test_a_record_without_the_people_decides_as_before_until_a_read_shows_them(mode, lane):  # noqa: F811
    _record()
    n = len(rl.read(mp.EXTRACTIONS))
    assert _shows(_listed("search-mail", _row())) or mode == "sealed"
    assert _level() == "full" and len(rl.read(mp.EXTRACTIONS)) == n
    lane.use(_mail())
    assert _closed(lane.read("get-message", "m1"))
    assert _level() == "local" and mp.load_index()["by_id"]["m1"]["keep_facts"]["quoted_from"] == [LEE]


@pytest.mark.parametrize("own", [True, False])
def test_a_record_of_applicant_mail_takes_them_too(env, own):  # noqa: F811
    """What the user opened by its record stays open for the applicant, and
    closes for the other person it quotes."""
    text = _quoting(OLD, "morgan.applicant@mail.example.net", own=NEW)
    pr.open_thread("c1", True)
    pr.reset()
    frm = ME if own else COLLEAGUE
    rec = _extract(W._mail(body=text, frm=frm), text, own=own)
    facts = {k: v for k, v in rec["keep_facts"].items() if k != "quoted_from"}
    rl.append(mp.EXTRACTIONS, {**rec, "keep_facts": facts})
    _fresh()
    row = _row(frm=frm, preview="", text=text)
    assert _level() == _decided(row)["level"] == "full"
    closer: dict = {}
    more = {**row, "text": text + "\n\n" + _quoting(WORDS, LEE, own="")}
    dec = mp.row_decision(more, mp.load_index(), rl.config(), {**mp.keep_context(rl.config()), "closer": closer})[1]
    assert dec["level"] == "local" and list(closer) == ["m1"]
    assert mp._store_closer(closer, rl.config()) == 1
    _fresh()
    assert _level() == "local"


def test_two_records_of_one_message_keep_the_people_of_both(env):  # noqa: F811
    a, b = (_extract(_mail(who), _mail(who)["body"]["content"]) for who in (LEE, KIM))
    for one, two in ((a, b), (b, a)):
        got = mp._keep_closest(one, two, rl.config())
        assert set(got["keep_facts"]["quoted_from"]) == {LEE, KIM} and got["keep_level"] == "local"


# ── the marks of a row, and the button ────────────────────────────────

def test_ordinary_mail_with_a_quote_reads_as_it_did_and_shows_no_mark(mode, lane):  # noqa: F811
    lane.use(_mail(KIM))
    for verb, ident in READS:
        for run in (CHAT, "cron-morning-1"):
            got = json.dumps(lane.read(verb, ident, run=run))
            assert af.WHOLE_SCORE not in got and "kept_level" not in got and KIM not in got.replace(WORDS, "") \
                or verb == "get-message"
            assert af.WHOLE_SCORE not in got
    data = json.loads(lane.printed)
    assert af.WHOLE_SCORE not in json.dumps(mp.read_view(READS[-1][0], data))


def test_with_the_gate_off_a_row_shows_no_mark(env, lane):  # noqa: F811
    _write_cfg(env, mail="off")
    lane.use(_mail())
    got = lane.read("get-conversation", "c1")
    assert af.WHOLE_SCORE in lane.printed and af.WHOLE_SCORE not in json.dumps(got) and _shows(got)


def test_a_thread_that_quotes_a_kept_person_has_no_button(env, monkeypatch):  # noqa: F811
    import ledger
    import model_routing as mr
    import thread_keep as tk
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["claude"])
    monkeypatch.setattr(ledger, "get_open_entries", lambda: [])
    monkeypatch.setattr(ledger, "records", lambda ids, convs, **kw: {"by_conv": {}})
    text = _quoting(OLD, "morgan.applicant@mail.example.net", own=NEW)
    _extract(W._mail(body=text), text)
    assert tk.state("c1")["can"] is True
    for i, (rules, who, why) in enumerate(((([]), LEE, "list"), ([LOCAL_KIM], KIM, "rule"))):
        _rules(*rules)
        more = text + "\n\n" + _quoting(WORDS, who, own="")
        _extract(W._mail(f"b{i}", conv=f"c{i + 5}", body=more), more)
        state = tk.state(f"c{i + 5}")
        assert (state["can"], state["why"]) == (False, tk.WHY[why])
        assert tk.show(f"c{i + 5}", True).get("ok") is not True
        assert who not in json.dumps(state)


def test_a_thread_with_too_many_people_says_so(env, monkeypatch):  # noqa: F811
    import model_routing as mr
    import thread_keep as tk
    monkeypatch.setattr(mr, "set_up", lambda home=None: ["claude"])
    body = "\n".join(f"From: a{i}@list.example.net\nSent: Monday\nWords." for i in range(pr.QUOTED_FROM_CAP + 1))
    _extract(_mail(body=body), body)
    state = tk.state("c1")
    assert (state["can"], state["why"]) == (False, tk.WHY["many"])


DATED = "".join("1 " * 60 + ":\n" for _ in range(4_000))         # many short lines of numbers
LONG = "".join("1 " * 250 + ":\n" for _ in range(1_000))
HOSTILE = {
    "from lines": ("text", "".join(f"From: a{i}@list.example.net\n" for i in range(20_000))),
    "open links": ("html", "<a " * 200_000 + ">"), "on": ("text", "On " * 200_000),
    "addresses": ("text", "a@b.c:\n" * 50_000), "wrote": ("text", "1 schrieb " * 100_000 + ":\n> a"),
    "from in html": ("html", "From:\n" * 100_000), "quoted on": ("text", "> on\n" * 100_000),
    "numbers": ("text", DATED), "numbers in html": ("html", DATED), "long numbers": ("text", LONG),
    "long numbers in html": ("html", LONG), "accents": ("text", "a" + "\u0301\u0316" * 200_000),
    "rules": ("text", "-" * 500_000), "brackets": ("text", "Von: " + "(a" * 250_000),
    "angles": ("text", ("<@" * 249 + ":\n") * 1_000), "breaks": ("html", "<wbr" * 100_000 + ">")}


@pytest.mark.parametrize("shape", HOSTILE)
def test_the_people_are_read_in_time_with_the_length_of_the_text(shape):
    kind, body = HOSTILE[shape]
    start = time.process_time()
    af.whole_text(_mail(body=body, kind=kind))
    took = time.process_time() - start
    assert took < 4, took
