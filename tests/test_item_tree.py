"""Items and their parts in shadow (preprocessor/item_tree.py,
docs/ARCHITECTURE.md, Parts inside one item: the tree in shadow).

derive: a case with a request row makes that row the item and keeps its
other rows as parts; a case with no request row gets an item named for the
case; two open rows on one thread get an item made by code, whichever came
first; a single row stays plain; a merge joins nothing; one level only.
compare: each code. placements: each rule of the cluster study with a
near miss (a stream with digits masked is vetoed, a shared identifier
attaches, a name counts as a counterpart but not as text), the cap, the
one item over plain rows, never transitive, the items the attaches form.
The log: codes, rules and hashed keys only, once a day, nothing else
written; Home's switch, a failure that never reaches the tick, the pass off
the tick. The CLI: report and plan. Made-up data only, a pinned clock."""
from __future__ import annotations

import builtins
import io
import json
import os
import sqlite3
import sys
import threading
import types
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))
sys.path.insert(0, str(REPO / "tests"))

import home_fixtures as F  # noqa: E402
import home_screen as H  # noqa: E402
import item_registry as R  # noqa: E402
import item_tree as IT  # noqa: E402
import ledger  # noqa: E402
import test_not_done_hold as T  # noqa: E402

TODAY = date(2026, 11, 20)
NOW = datetime(2026, 11, 20, 20, 0, tzinfo=timezone.utc).timestamp()

# Ordinary words for the filler rows, which stand for the rest of a
# ledger: they give the words of the rows under test their usual weight
# (the study keeps terms in 2 to 20% of rows) and are closed long ago.
VOCAB = ("the for and with from about this that next week today review form budget revision grant rover "
         "quarterly parking permit renewal letter portal student admissions reference request meeting "
         "committee thesis defense spring travel reimbursement robotics workshop poster session room booking "
         "open house order lidar mount field quote decision due reviewer selection journal manuscript "
         "seminar date question schedule call visit lab digest weekly issue purchase invoice receive pay "
         "shipping arm match against logistics day agenda draft slides notes data access signed return "
         "badge renew office hours course syllabus grade exam proposal section abstract deadline submit "
         "update status report summary plan team project kickoff follow reminder confirm attend talk "
         "speaker invite panel award nomination survey feedback contract vendor equipment repair safety "
         "training account password system notice payment budgetary second pass final copy").split()
FILL = ("brovik talmet quessa dorvin plimsot gravek huntle mossik yarrow felbin zantor ockley "
        "pruvel snodge wimbel clarnet dustov fennig gorlap hextor ivvel jubbet kestro lumpen "
        "marrow nibbet orrin pashel quillon rundle sapper tovick umbrel vaskin wendel xylot "
        "yorrick zebbel abrisk bontel").split()


def iso(days_ago: float) -> str:
    return datetime.fromtimestamp(NOW - days_ago * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(rid: str, desc: str, conv: str = "", *, sender: str = "", name: str = "", age: float = 1,
        closed: float | None = None, typ: str = "response_needed", **kw) -> dict:
    """A core row `age` days old, closed `closed` days ago when given."""
    r = {"id": rid, "type": typ, "status": "completed" if closed is not None else "open", "description": desc,
         "from_email": sender, "from_name": name, "conversation_id": conv, "date_identified": iso(age),
         "created_at": iso(age), "closed_at": iso(closed) if closed is not None else None, "source": ""}
    r.update(kw)
    return r


def filler(n: int = 300) -> list[dict]:
    out = []
    for i in range(n):
        words = [VOCAB[(i * 7 + j * 31) % len(VOCAB)] for j in range(6)]
        out.append(row(f"task-fill{i:03d}", " ".join(words), f"conv-fill{i:03d}",
                       sender=f"fill{i}@example.net", age=200 + i % 50, closed=190))
    return out


def world(rows: list[dict], *, cases=(), merges=None, people=(), projects=()):
    """(tree, snap, corpus) over `rows` and the filler."""
    every = rows + filler()
    snap = R.Snap(today=TODAY, now=NOW, rows={r["id"]: r for r in rows if r["status"] == "open"},
                  closed=[r for r in rows if r["status"] != "open"], cases=list(cases), merges=dict(merges or {}))
    corpus = IT.Corpus.from_rows(every, people=list(people), projects=list(projects))
    return IT.derive(snap), snap, corpus


def placed(rows, **kw) -> list[dict]:
    tree, snap, corpus = world(rows, **kw)
    return IT.placements(tree, snap, corpus, now=NOW)


def lines_of(found, code=None, rule=None) -> list[dict]:
    return [d for d in found if (code is None or d["code"] == code) and (rule is None or d.get("rule") == rule)]


def tref(conv: str) -> str:
    """The ref of the item code makes for a thread, as a placement names it."""
    return f"item:item-{conv[-12:]}"


def letter_case(cid="lc-0a1b2c3d4e", req="task-ask1", parts=(("ld-p1", "conv-p1"), ("ld-p2", "conv-p2"),
                                                               ("ld-p3", "conv-p3")), status="open") -> dict:
    return {"id": cid, "case_kind": "letter", "kind": "letter", "status": status, "case_ledger_id": req,
            "parts": [{"id": f"d{i}", "ledger_id": lid, "conversation_id": conv, "state": "accepted"}
                      for i, (lid, conv) in enumerate(parts)]}


# ── derive ───────────────────────────────────────────────────────────

def test_a_case_with_a_request_row_makes_it_the_item_over_its_parts_on_three_threads():
    rows = [row("task-ask1", "Letter for a student", "conv-ask", typ="task"),
            row("ld-p1", "Portal one", "conv-p1", typ="task"), row("ld-p2", "Portal two", "conv-p2", typ="task"),
            row("ld-p3", "Portal three", "conv-p3", typ="task")]
    tree, snap, _ = world(rows, cases=[letter_case()])
    assert list(tree.items) == ["task-ask1"]
    plan = tree.items["task-ask1"]
    assert (plan.made, plan.kind, plan.case_id, plan.row_id) == ("request_row", "letter", "lc-0a1b2c3d4e", "task-ask1")
    assert plan.parts == ["ld-p1", "ld-p2", "ld-p3"] and "task-ask1" not in plan.parts
    assert plan.convs >= {"conv-p1", "conv-p2", "conv-p3"} and tree.plain == set()
    assert {tree.of_row[i] for i in ("task-ask1", "ld-p1", "ld-p2", "ld-p3")} == {"task-ask1"}
    found = IT.compare(tree, R.build(snap), snap)
    assert [d["key"] for d in lines_of(found, "part_other_thread")] == ["row:ld-p1", "row:ld-p2", "row:ld-p3"]
    assert not lines_of(found, "split") and not lines_of(found, "join")     # the registry keys it case:


def test_a_case_with_no_request_row_gets_an_item_named_for_the_case():
    rows = [row("ld-q1", "Portal one", "conv-q1", typ="task"), row("ld-q2", "Portal two", "conv-q2", typ="task")]
    case = letter_case("lc-9f8e7d6c5b", "", (("ld-q1", "conv-q1"), ("ld-q2", "conv-q2")))
    tree, snap, _ = world(rows, cases=[case])
    plan = tree.items["case:lc-9f8e7d6c5b"]
    assert (plan.made, plan.row_id, plan.parts) == ("case_id", "", ["ld-q1", "ld-q2"])
    found = IT.compare(tree, R.build(snap), snap)
    assert {"code": "case_no_row", "key": "case:lc-9f8e7d6c5b"} in found
    assert not lines_of(found, "part_other_thread")                         # no request row to differ from


def test_two_rows_on_one_thread_get_an_item_made_by_code_whichever_came_first():
    a = row("response-aa11", "Seminar date", "conv-seminar-0001", age=5)
    b = row("sched-bb22", "Scheduling request: seminar", "conv-seminar-0001", age=1, typ="scheduling")
    tree, snap, _ = world([a, b])
    assert list(tree.items) == ["item-seminar-0001"]
    plan = tree.items["item-seminar-0001"]
    assert plan.made == "thread" and plan.parts == ["response-aa11", "sched-bb22"] and plan.row_id == ""
    assert tree.plain == set()
    # the other order of arrival makes the same tree: the first row is never the item
    a2, b2 = dict(a, date_identified=iso(1), created_at=iso(1)), dict(b, date_identified=iso(5), created_at=iso(5))
    tree2, _, _ = world([a2, b2])
    assert tree2.items == tree.items
    assert not IT.compare(tree, R.build(snap), snap)                         # the registry keys it conv: too


def test_a_single_row_stays_plain_and_one_level_only():
    rows = [row("task-solo", "Order the poster tubes", "conv-solo"),
            row("task-ask1", "Letter for a student", "conv-p1", typ="task"),
            row("ld-p1", "Portal one", "conv-p1", typ="task"),
            row("response-x1", "A question on the portal", "conv-p1")]
    tree, snap, _ = world(rows, cases=[letter_case(parts=(("ld-p1", "conv-p1"),))])
    assert tree.plain == {"task-solo", "response-x1"}
    for ref, plan in tree.items.items():
        assert ref not in tree.of_row or tree.of_row[ref] == ref           # an item is never a part of another
        for lid in plan.parts:
            assert lid not in tree.items                                     # a part holds no parts
    assert IT.attach_plan({"id": "task-new"}, tree) == ("none", "")


def test_a_merge_is_the_same_thing_and_joins_nothing():
    rows = [row("task-m1", "Book the room", "conv-shared"), row("task-x2", "Send the agenda", "conv-shared"),
            row("task-p1", "Plan the review", "conv-p1")]
    tree, snap, _ = world(rows, merges={"task-m1": "task-p1"})
    assert tree.merge_pairs == [("task-m1", "task-p1")]
    assert tree.items == {} and tree.plain == {"task-x2", "task-p1"}      # the thread holds one row that counts
    assert "task-m1" not in tree.of_row and "task-m1" not in tree.plain
    found = IT.compare(tree, R.build(snap), snap)
    assert {"code": "merge_pair", "key": "row:task-m1", "with": "row:task-p1"} in found
    assert not lines_of(found, "split") and not lines_of(found, "join")


def test_the_codes_against_the_registry():
    case = letter_case(parts=(("ld-p1", "conv-p1"),))
    rows = [row("task-ask1", "Letter for a student", "conv-ask", typ="task"),
            row("ld-p1", "Portal one", "conv-p1", typ="task"),
            row("response-mix", "A question on the portal", "conv-p1"),        # a case thread, no case
            row("task-orph", "Old destination", "conv-o1", typ="task",
                letter={"case": "lc-gone000000", "destination": "d9"}),       # names a closed case
            row("response-g1", "Gmail ask", "", gmail_thread_id="thr-gmail-0001"),
            row("response-g2", "Gmail ask again", "", gmail_thread_id="thr-gmail-0001")]
    tree, snap, _ = world(rows, cases=[case])
    found = IT.compare(tree, R.build(snap), snap)
    codes = {(d["code"], d["key"]) for d in found}
    assert ("thread_case_mix", "conv:conv-p1") in codes
    assert ("split", "case:lc-0a1b2c3d4e") in codes                         # the registry puts it in the case
    assert ("orphan_part", "row:task-orph") in codes
    assert ("join", tref("thr-gmail-0001")) in codes                         # the registry keys a Gmail thread per row
    assert ("part_other_thread", "row:ld-p1") in codes
    assert {d["code"] for d in found} <= set(IT.CODES)


def test_attach_plan_follows_the_thread_rule():
    case = letter_case(parts=(("ld-p1", "conv-p1"),))
    other = letter_case("lc-1111111111", "task-ask9", (("ld-z1", "conv-p1"),))
    rows = [row("task-ask1", "Letter", "conv-ask", typ="task"), row("ld-p1", "Portal", "conv-p1", typ="task"),
            row("response-s1", "Plain ask", "conv-s1")]
    tree, _, _ = world(rows, cases=[case])
    assert IT.attach_plan({"id": "task-new", "conversation_id": "conv-p1"}, tree) == ("thread", "task-ask1")
    assert IT.attach_plan({"id": "task-new", "conversation_id": "conv-s1"}, tree) == ("thread_new", "row:response-s1")
    assert IT.attach_plan({"id": "response-s1", "conversation_id": "conv-s1"}, tree) == ("none", "")
    tree2, _, _ = world(rows + [row("task-ask9", "Letter two", "conv-a9", typ="task")], cases=[case, other])
    assert IT.attach_plan({"id": "task-new", "conversation_id": "conv-p1"}, tree2) == ("ambiguous_thread", "")


# ── placements: the cluster study's rules ────────────────────────────

def test_a_plain_row_on_an_items_thread_attaches_and_two_items_there_are_ambiguous():
    case = letter_case(parts=(("ld-p1", "conv-p1"),))
    rows = [row("task-ask1", "Letter", "conv-ask", typ="task"), row("ld-p1", "Portal", "conv-p1", typ="task"),
            row("response-mix", "A question on the portal", "conv-p1")]
    found = placed(rows, cases=[case])
    assert found == [{"code": "attach", "rule": "thread", "key": "row:response-mix", "with": "item:task-ask1"}]
    other = letter_case("lc-1111111111", "task-ask9", (("ld-z1", "conv-p1"),))
    found = placed(rows + [row("task-ask9", "Letter two", "conv-a9", typ="task")], cases=[case, other])
    assert lines_of(found, "ambiguous") == [{"code": "ambiguous", "rule": "thread", "key": "row:response-mix"}]
    assert not lines_of(found, "attach", "thread")


def test_a_row_on_a_thread_closed_within_30_days_is_renewed_and_not_after():
    rows = [row("response-new", "Field day logistics", "conv-r"),
            row("response-old", "Field day logistics", "conv-r", age=20, closed=10)]
    found = placed(rows)
    assert lines_of(found, "attach") == [{"code": "attach", "rule": "renew", "key": "row:response-new",
                                          "with": "row:response-old"}]
    assert lines_of(found, "form") == [{"code": "form", "rule": "renew", "key": "row:response-old", "n": 2}]
    rows[1] = row("response-old", "Field day logistics", "conv-r", age=50, closed=40)
    assert not lines_of(placed(rows), "attach")


def test_a_shared_reference_identifier_attaches_up_to_120_days_back():
    x = row("response-dec", "Decision due for JRNL-2026-0417", "conv-a", sender="editor@journal.example.org")
    c = row("response-sel", "Reviewer selection JRNL-2026-0417", "conv-b", sender="system@journal.example.org",
            age=100, closed=90)
    found = placed([x, c])
    assert lines_of(found, "attach") == [{"code": "attach", "rule": "ref", "key": "row:response-dec",
                                          "with": "row:response-sel"}]
    old = dict(c, closed_at=iso(130), date_identified=iso(140), created_at=iso(140))
    assert not lines_of(placed([x, old]), "attach")
    other = dict(c, description="Reviewer selection JRNL-2026-0418")
    assert not lines_of(placed([x, other]), "attach")


def test_r2_offers_the_same_counterpart_with_like_text_within_45_days_both_open():
    x = row("response-x", "Quarterly budget revision for the rover grant", "conv-x", sender="alex@example.org")
    y = row("response-y", "Budget revision for the rover grant, second pass", "conv-y",
            sender="alex@example.org", age=10)
    found = placed([x, y])
    assert found == [{"code": "offer", "rule": "r2", "key": "row:response-x", "with": "row:response-y"}]
    # near misses: unlike text; 50 days apart; the earlier closed before x came; another sender, no name
    assert not placed([x, dict(y, description="Parking permit renewal form")])
    assert not placed([x, dict(y, date_identified=iso(50), created_at=iso(50))])
    assert not placed([x, dict(y, status="completed", closed_at=iso(5))])
    assert placed([x, dict(y, status="completed", closed_at=iso(0.5))])     # still open when x came
    assert not placed([x, dict(y, from_email="sam@example.org")])


def test_a_shared_name_is_a_counterpart_but_never_the_text():
    people = [("Jordan Quill", ""), ("Morgan Pike", "")]
    x = row("task-lx", "Reference letter for Jordan Quill, admissions portal", "conv-l1",
            sender="registrar@example.edu", typ="task")
    y = row("response-ly", "Admissions portal reference letter request: Jordan Quill", "conv-l2",
            sender="portal@apply.example.com", age=3)
    assert lines_of(placed([x, y], people=people), "offer", "r2")
    z = dict(y, description="Admissions portal reference letter request: Morgan Pike")
    assert not placed([x, z], people=people)
    _, _, corpus = world([x, y], people=people)
    assert {"jordan", "quill"} <= corpus.names and corpus.person["task-lx"] == {"jordan", "quill"}
    assert "jordan" not in corpus.text.docs["task-lx"]                      # names never drive similarity


def test_two_rows_of_one_stream_are_vetoed_not_offered():
    rows = [row(f"response-dg{n}", f"Weekly lab digest issue {n}", f"conv-dg{n}", sender="digest@example.org",
                age=70 - n, closed=65 - n) for n in range(40, 44)]
    rows += [row("response-dg44", "Weekly lab digest issue 44", "conv-dg44", sender="digest@example.org", age=8),
             row("response-dg45", "Weekly lab digest issue 45", "conv-dg45", sender="digest@example.org", age=1)]
    found = placed(rows)
    assert not lines_of(found, "offer") and not lines_of(found, "attach")
    assert lines_of(found, "veto") == [{"code": "veto", "rule": "r2", "key": "row:response-dg45",
                                        "with": "row:response-dg44"}]
    _, _, corpus = world(rows)
    assert corpus.stream_row("response-dg45") >= IT.STREAM_MIN
    # a shared reference identifier lifts the veto, and then attaches
    rows[-2]["description"] += " LAB-445566"
    rows[-1]["description"] += " LAB-445566"
    assert lines_of(placed(rows), "attach", "ref")


def test_r3_offers_the_same_project_within_14_days_and_only_when_r2_finds_nothing():
    x = row("task-r3x", "Order the lidar mount for the field rover", "conv-3x", sender="buyer@example.edu",
            typ="task")
    y = row("response-r3y", "Lidar mount quote for the field rover", "conv-3y", sender="sales@vendor.example.com",
            age=6)
    projects = [("proj-rover", "task-r3x"), ("proj-rover", "response-r3y")]
    assert placed([x, y], projects=projects) == [{"code": "offer", "rule": "r3", "key": "row:task-r3x",
                                                   "with": "row:response-r3y"}]
    assert not placed([x, dict(y, date_identified=iso(20), created_at=iso(20))], projects=projects)
    assert not placed([x, y])                                                # no project, no counterpart
    z = row("response-r3z", "Lidar mount for the field rover, revised order", "conv-3z", sender="buyer@example.edu",
            age=4)
    found = placed([x, y, z], projects=projects)
    assert {d["rule"] for d in lines_of(found, "offer")} == {"r2"}
    assert [d["with"] for d in lines_of(found, "offer")] == ["row:response-r3z"]


def _items_like(n: int, *, sender, text: str, people=None) -> list[dict]:
    """n thread items, each with a row like `text` (from sender(i)) and a
    row unlike it."""
    out = []
    for i in range(n):
        extra = {"people": people} if people else {}
        out.append(row(f"response-l{i}", f"{text} {FILL[i]}", f"conv-like-{i:04d}", sender=sender(i), age=3 + i,
                       **extra))
        out.append(row(f"task-o{i}", f"{FILL[i + 10]} {FILL[i + 20]}", f"conv-like-{i:04d}", sender=sender(i),
                       age=3 + i, typ="task"))
    return out


def test_offers_are_capped_at_three_and_r3_at_two():
    text = "Travel reimbursement for the robotics workshop"
    who = [{"name": "Robin Vale", "role": "asker"}]
    x = row("response-cx", text, "conv-cx", sender="pat@example.org", people=who)
    items = _items_like(5, sender=lambda i: f"desk{i}@example.com", text=text, people=who)
    offers = lines_of(placed([x] + items), "offer", "r2")
    assert len(offers) == IT.OFFER_CAP == 3
    assert {d["with"] for d in offers} <= {tref(f"conv-like-{i:04d}") for i in range(5)}
    proj = [("proj-w", "response-cx")] + [("proj-w", f"response-l{i}") for i in range(5)]
    x3 = dict(x, from_email="other@example.org", people=None)
    items3 = _items_like(5, sender=lambda i: "desk@example.com", text=text)
    offers3 = lines_of(placed([x3] + items3, projects=proj), "offer")
    assert len(offers3) == IT.R3_SLOTS == 2 and {d["rule"] for d in offers3} == {"r3"}


def test_plain_rows_one_rule_matches_are_one_offer_over_all_of_them():
    x = row("response-px", "Poster session room booking for the open house", "conv-px", sender="lee@example.org")
    p1 = row("response-p1", "Room booking for the open house poster session", "conv-pp1", sender="lee@example.org",
             age=4)
    p2 = row("task-p2", "Open house poster session room booking", "conv-pp2", sender="lee@example.org", age=6,
             typ="task")
    offers = [d for d in lines_of(placed([x, p1, p2]), "offer") if d["key"] == "row:response-px"]
    assert len(offers) == 1 and offers[0]["with"] == "rows:response-p1,task-p2"


def test_never_transitive_one_item_per_row_and_two_items_never_put_together():
    t1 = [row("response-i1", "Purchase order LAB-770011", "conv-t1-000001", age=4),
          row("task-i1b", "Receive the order", "conv-t1-000001", age=4, typ="task")]
    t2 = [row("response-i2", "Purchase order LAB-770022", "conv-t2-000002", age=4),
          row("task-i2b", "Pay the invoice", "conv-t2-000002", age=4, typ="task")]
    x = row("task-ix", "Match LAB-770011 against LAB-770022", "conv-ix", typ="task")
    found = placed(t1 + t2 + [x])
    attach = lines_of(found, "attach")
    assert len(attach) == 1 and attach[0]["with"] in (tref("conv-t1-000001"), tref("conv-t2-000002"))
    assert not lines_of(found, "form")                                      # it joins an item; no item is made
    # offers name only what a row matched itself: a ~ x by sender, x ~ z by
    # a shared participant, a and z share nothing
    text = "Thesis committee meeting for the spring defense"
    a = row("response-ta", text, "conv-ta", sender="kim@example.org", age=9)
    xo = row("response-tx", f"Spring defense: {text.lower()}", "conv-tx", sender="kim@example.org", age=5,
             people=[{"name": "Dale Fenwick"}])
    z = row("response-tz", f"{text}, rooms", "conv-tz", sender="lou@example.org", age=1,
            people=[{"name": "Dale Fenwick"}])
    by_key: dict = {}
    for d in lines_of(placed([a, xo, z]), "offer"):
        by_key.setdefault(d["key"], []).append(d["with"])
    assert by_key == {"row:response-tx": ["row:response-ta"], "row:response-tz": ["row:response-tx"]}


def test_attaches_form_one_item_over_a_chain_and_two_plain_rows_attach_once():
    c = row("response-fc", "Quote PO-1234567 for the arm", "conv-f0", age=8, closed=5)
    x1 = row("response-f1", "Order PO-1234567 placed", "conv-f1", age=3)
    x2 = row("response-f2", "Shipping for PO-1234567", "conv-f2", age=1)
    found = placed([c, x1, x2])
    assert len(lines_of(found, "attach", "ref")) == 2
    assert lines_of(found, "form") == [{"code": "form", "rule": "ref", "key": "row:response-fc", "n": 3}]
    found = placed([x1, x2])                                                # two open plain rows: one line
    assert lines_of(found, "attach") == [{"code": "attach", "rule": "ref", "key": "row:response-f2",
                                          "with": "row:response-f1"}]
    assert lines_of(found, "form") == [{"code": "form", "rule": "ref", "key": "row:response-f1", "n": 2}]


def test_the_similarity_is_the_studys_tfidf():
    sk = pytest.importorskip("sklearn.feature_extraction.text")
    docs = {f"r{i}": f"{FILL[i % 40]} {FILL[(i * 3) % 40]} budget review {i}" for i in range(60)}
    docs.update({"a": "Budget revision for the rover grant", "b": "Rover grant budget revision, second pass"})
    ids = sorted(docs)
    for max_df in (0.2, None):
        mine = IT.Tfidf(docs, max_df=max_df)
        v = sk.TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), min_df=2, max_df=max_df or 1.0,
                               sublinear_tf=True)
        X = v.fit_transform([docs[i] for i in ids])
        S = (X @ X.T).toarray()
        assert len(mine.idf) == len(v.vocabulary_)
        for i in (0, 5, ids.index("a")):
            for j in (1, 7, ids.index("b")):
                assert abs(S[i, j] - mine.sim(ids[i], ids[j])) < 1e-9


# ── the log and the shadow ───────────────────────────────────────────

WORDS = ("budget", "rover", "grant", "Quarterly", "alex", "example", "jrnl", "decision", "letter", "portal",
         "student", "response-x", "task-ask1", "ld-p1", "conv-p1", "lc-0a1b2c3d4e", "seminar")


def _shadow_world():
    case = letter_case(parts=(("ld-p1", "conv-p1"),))
    rows = [row("task-ask1", "Letter for a student", "conv-ask", typ="task"),
            row("ld-p1", "Portal one", "conv-p1", typ="task"),
            row("response-mix", "A question on the portal", "conv-p1"),
            row("response-x", "Quarterly budget revision for the rover grant", "conv-x", sender="alex@example.org"),
            row("response-y", "Budget revision for the rover grant, second pass", "conv-y",
                sender="alex@example.org", age=10),
            row("response-dec", "Decision due for JRNL-2026-0417", "conv-a"),
            row("response-sel", "Reviewer selection JRNL-2026-0417", "conv-b", age=100, closed=90)]
    src = types.SimpleNamespace(now=NOW, zone=F.ZONE, rows={r["id"]: r for r in rows if r["status"] == "open"},
                                closed=[], briefing={}, requests={}, cases=[case])
    corpus = IT.Corpus.from_rows(rows + filler())
    return src, (lambda: corpus)


def _no_extras(src) -> dict:
    return {"cases": list(getattr(src, "cases", None) or []), "merges": {}}


def test_the_log_holds_codes_rules_and_hashed_keys_never_a_word(tmp_path):
    src, corpus = _shadow_world()
    log = tmp_path / "item-tree" / "shadow.jsonl"
    got = IT.shadow(src, {}, path=log, extras=_no_extras, corpus=corpus)
    text = log.read_text()
    assert got and len(text.splitlines()) == len(got)
    for word in WORDS:
        assert word.lower() not in text.lower(), word
    codes = set()
    for raw in text.splitlines():
        rec = json.loads(raw)
        assert set(rec) <= set(IT.LINE_KEYS) and rec["code"] in IT.CODES + IT.PLACE_CODES
        assert rec["day"] == "2026-11-20"
        assert all(r in IT.RULES for r in rec.get("rule", "").split("+") if r), rec
        for k in ("key", "with"):
            if k in rec:
                kind, _, h = rec[k].partition(":")
                assert kind in ("row", "item", "case", "conv", "rows") and h.startswith("#") and len(h) == 13
        codes.add((rec["code"], rec.get("rule", "")))
    assert {("thread_case_mix", ""), ("split", ""), ("attach", "thread"), ("attach", "ref"),
            ("offer", "r2")} <= codes
    assert (log.stat().st_mode & 0o777) == 0o600 and (log.parent.stat().st_mode & 0o777) == 0o700


def test_each_line_is_logged_once_a_day_even_after_a_restart(tmp_path):
    src, corpus = _shadow_world()
    log = tmp_path / "item-tree" / "shadow.jsonl"
    first = IT.shadow(src, {}, path=log, extras=_no_extras, corpus=corpus)
    assert first
    state: dict = {}
    assert IT.shadow(src, state, path=log, extras=_no_extras, corpus=corpus) == []     # read from the log
    assert IT.shadow(src, state, now=NOW + 60, path=log, extras=_no_extras, corpus=corpus) == []
    assert not IT.due(state, NOW + 60) and IT.due(state, NOW + IT.SHADOW_EVERY_S)
    assert len(log.read_text().splitlines()) == len(first)
    src.now = NOW + 86400
    again = IT.shadow(src, {}, path=log, extras=_no_extras, corpus=corpus)
    assert {(r["code"], r.get("rule"), r["key"]) for r in again} == {(r["code"], r.get("rule"), r["key"])
                                                                     for r in first}


def test_a_failed_placement_pass_leaves_the_trees_lines(tmp_path, capsys):
    src, _ = _shadow_world()
    log = tmp_path / "item-tree" / "shadow.jsonl"

    def broken():
        raise RuntimeError("the corpus broke")
    got = IT.shadow(src, {}, path=log, extras=_no_extras, corpus=broken)
    assert {r["code"] for r in got} == {"thread_case_mix", "split", "part_other_thread"}
    assert "placement pass failed" in capsys.readouterr().err


def _scratch_db(path: Path, rows: list[dict]) -> Path:
    import closure
    import project_store
    conn = sqlite3.connect(str(path))
    conn.executescript(ledger.SCHEMA)
    for m in ledger.MIGRATIONS:
        try:
            conn.execute(m)
        except sqlite3.OperationalError:
            pass
    closure.ensure_schema(conn)
    project_store.ensure_schema(conn)
    for r in rows:
        meta = {"thread_brief": {"people": r["people"]}} if r.get("people") else {}
        for k in ("letter", "work_case"):
            if r.get(k):
                meta[k] = r[k]
        conn.execute("INSERT INTO ledger (id, type, status, description, from_email, from_name, conversation_id, "
                     "gmail_thread_id, date_identified, metadata, created_at, updated_at, closed_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (r["id"], r["type"], r["status"], r["description"], r["from_email"], r["from_name"],
                      r["conversation_id"] or None, r.get("gmail_thread_id"), r["date_identified"],
                      json.dumps(meta), r["created_at"], r["created_at"], r["closed_at"]))
    conn.execute("INSERT INTO ledger (id, type, status, description, metadata, created_at, updated_at) "
                 "VALUES ('bad-meta', 'task', 'completed', 'Old row', '{not json', ?, ?)", (iso(300), iso(300)))
    conn.execute("INSERT INTO ledger_events (ts, entry_id, kind, signal, actor) "
                 "VALUES (?, 'response-sel', 'close', 'duplicate_of', 'owner')", (iso(90),))
    conn.execute("INSERT INTO item_merges (merged_id, primary_id, entity, merged_at, auto) "
                 "VALUES ('response-y', 'response-x', 'E1', ?, 1)", (iso(2),))
    conn.commit()
    conn.close()
    return path


def test_the_live_pass_reads_read_only_and_writes_nothing_but_its_log(tmp_path, monkeypatch):
    src, corpus = _shadow_world()
    rows = list(src.rows.values()) + [row("response-sel", "Reviewer selection JRNL-2026-0417", "conv-b", age=100,
                                          closed=90)] + filler()
    db = _scratch_db(tmp_path / "obligations-ledger.db", rows)
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", db)
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        live = IT.read_corpus(conn)
    assert set(live.recs) == set(corpus().recs) | {"bad-meta"}              # a broken record reads as none
    log = tmp_path / "private" / "item-tree" / "shadow.jsonl"
    IT._entities()
    writes: list = []
    real_os_open, real_open, real_mkdir, real_connect = os.open, builtins.open, os.mkdir, sqlite3.connect
    flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_TRUNC

    def os_open(path, fl, *a, **kw):
        if fl & flags:
            writes.append(str(path))
        return real_os_open(path, fl, *a, **kw)

    def py_open(file, mode="r", *a, **kw):
        if not isinstance(file, int) and any(c in str(mode) for c in "wax+"):
            writes.append(str(file))
        return real_open(file, mode, *a, **kw)

    def mkdir(path, *a, **kw):
        writes.append(str(path))
        return real_mkdir(path, *a, **kw)

    def connect(database, *a, **kw):
        if "mode=ro" not in str(database):
            writes.append(str(database))
        return real_connect(database, *a, **kw)
    monkeypatch.setattr(os, "open", os_open)
    monkeypatch.setattr(builtins, "open", py_open)
    monkeypatch.setattr(io, "open", py_open)
    monkeypatch.setattr(os, "mkdir", mkdir)
    monkeypatch.setattr(sqlite3, "connect", connect)
    state: dict = {}
    got = IT.shadow(src, state, path=log, extras=_no_extras)
    monkeypatch.undo()
    assert got and log.exists() and ("attach", "ref") in {(r["code"], r.get("rule")) for r in got}
    assert writes and set(writes) <= {str(log), str(log.parent), str(log.parent.parent)}, writes
    # the next pass with nothing changed builds no corpus
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    monkeypatch.setattr(ledger, "DB_PATH", db)
    monkeypatch.setattr(IT, "read_corpus", lambda *a, **kw: pytest.fail("rebuilt with nothing changed"))
    assert IT.shadow(src, state, now=NOW + IT.SHADOW_EVERY_S, path=log, extras=_no_extras) == []
    # a process that is not the owner's has no log, and reads and writes nothing
    assert IT.log_path() is None
    assert IT.shadow(src, {}, extras=lambda s: pytest.fail("read in a process not the owner's")) == []


# ── Home's switch and tick ───────────────────────────────────────────

class _FE(T._FE):
    def __init__(self, home=None):
        super().__init__()
        self.cfg = {"home": home} if home is not None else {}


def _src() -> H.Sources:
    """The fixture's afternoon with a work case that has no request row."""
    src = T.sources()
    src.cases = [letter_case("lc-5a5a5a5a5a", "", (("ld-h1", "conv-h1"),))]
    return src


def _home(src, block=None):
    return H.Home(_FE(block), clock=lambda: src.now, sources=lambda tz: src, background=False)


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    """The registry and the tree with their logs in tmp_path and nothing
    read from a live store."""
    monkeypatch.setattr(R, "log_path", lambda: tmp_path / "item-registry" / "disagreements.jsonl")
    monkeypatch.setattr(R, "live_extras", lambda src: {"cases": src.cases, "merges": {}, "drafts": {},
                                                       "threads": {}})
    log = tmp_path / "item-tree" / "shadow.jsonl"
    monkeypatch.setattr(IT, "log_path", lambda: log)
    monkeypatch.setattr(IT, "_merges", lambda: {})
    monkeypatch.setattr(IT, "_live_pass", lambda *a, **kw: [])
    return log


def test_with_the_switch_off_the_tick_never_asks_the_tree(quiet, monkeypatch):
    asked = []
    monkeypatch.setattr(H, "_item_tree", lambda: asked.append(1) or IT)
    for block in (None, {"registry": "off"}, {"tone": "dry"}):
        home = _home(_src(), block)
        assert home.tick()["left"] and home._tree_state == {}
    assert asked == [] and not quiet.parent.exists()


def test_with_the_switch_on_the_tick_logs_and_changes_nothing_home_shows(quiet):
    off = _home(_src()).tick()
    home = _home(_src(), {"registry": "shadow"})
    assert home.tick() == off
    rec = [json.loads(x) for x in quiet.read_text().splitlines()]
    assert ("case_no_row", IT.hashed("case:lc-5a5a5a5a5a")) in {(r["code"], r["key"]) for r in rec}
    assert home._tree_state["at"] == home.clock()
    home.tick()                                                              # not again within five minutes
    assert len(quiet.read_text().splitlines()) == len(rec)


def test_a_tree_failure_never_reaches_the_tick(quiet, monkeypatch):
    off = _home(_src()).tick()

    def boom(*a, **kw):
        raise RuntimeError("the tree broke")
    for target in ("derive", "compare", "shadow", "due", "_extras"):
        with monkeypatch.context() as m:
            m.setattr(IT, target, boom)
            assert _home(_src(), {"registry": "shadow"}).tick() == off
    monkeypatch.setattr(H, "_item_tree", boom)
    assert _home(_src(), {"registry": "shadow"}).tick() == off
    assert not quiet.exists()


def test_in_the_background_the_pass_runs_off_the_tick_one_at_a_time(quiet, monkeypatch):
    release, started, calls = threading.Event(), threading.Event(), []

    def slow(src, state, *, now=None, **kw):
        calls.append(now)
        started.set()
        release.wait(5)
        state["at"] = now
        return []
    monkeypatch.setattr(IT, "shadow", slow)
    src = _src()
    home = _home(src, {"registry": "shadow"})
    home._registry_src = src
    home.background = True
    try:
        home._shadow()
        assert started.wait(5) and home._tree_thread.is_alive()
        first = home._tree_thread
        home._shadow()                                                       # still running: no second pass
        assert home._tree_thread is first and len(calls) == 1
    finally:
        release.set()
        if home._tree_thread is not None:
            home._tree_thread.join(5)
    assert not home._tree_thread.is_alive() and calls == [src.now]


# ── the command line ─────────────────────────────────────────────────

def test_the_cli_refuses_outside_the_owner_process(monkeypatch, capsys):
    monkeypatch.setattr(IT._ot, "is_owner_process", lambda: False)
    for argv in (["report"], ["plan"]):
        assert IT.main(argv) == 2
    assert "as the owner" in capsys.readouterr().err


def test_the_report_counts_by_code_and_by_rule(tmp_path, capsys):
    log = tmp_path / "item-tree" / "shadow.jsonl"
    log.parent.mkdir(mode=0o700)
    lines = [{"day": "2026-11-18", "code": "split", "key": "case:#a"},
             {"day": "2026-11-19", "code": "split", "key": "case:#a"},
             {"day": "2026-11-20", "code": "merge_pair", "key": "row:#m", "with": "row:#p"},
             {"day": "2026-11-20", "code": "attach", "rule": "ref", "key": "row:#x", "with": "item:#i"},
             {"day": "2026-11-20", "code": "attach", "rule": "renew", "key": "row:#y", "with": "row:#z"},
             {"day": "2026-11-20", "code": "offer", "rule": "r2", "key": "row:#q", "with": "item:#i"},
             {"day": "2026-11-20", "code": "offer", "rule": "r2", "key": "row:#q", "with": "rows:#j"},
             {"day": "2026-11-20", "code": "veto", "rule": "r3", "key": "row:#q", "with": "row:#k"},
             {"day": "2026-11-20", "code": "form", "rule": "renew", "key": "row:#z", "n": 2},
             {"day": "2026-11-10", "code": "join", "key": "item:#old"}]
    log.write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n")
    log.chmod(0o600)
    rep = IT.report(3, today=TODAY, path=log)
    assert rep["since"] == "2026-11-18" and rep["codes"] == {"split": 2, "merge_pair": 1}
    assert rep["keys"] == {"split": 1, "merge_pair": 1}
    assert rep["placed"] == {"attach": {"renew": 1, "ref": 1}, "offer": {"r2": 2}, "veto": {"r3": 1}}
    assert rep["attach_to"] == {"item": 1, "row": 1} and rep["formed"] == {"items": 1, "rows": 2}
    assert IT.report(1, today=TODAY, path=log)["codes"] == {"merge_pair": 1}
    assert IT.report(7, today=TODAY, path=tmp_path / "item-tree" / "none.jsonl")["codes"] == {}
    IT._print_report(rep)
    out = capsys.readouterr().out
    assert "2026-11-18 to 2026-11-20" in out and "r2 2" in out and "would form: 1 over 2 rows" in out


def test_plan_gives_the_backfills_census_in_counts(tmp_path, monkeypatch, capsys):
    cases = [letter_case(),                                                  # a request row, three parts
             letter_case("lc-9f8e7d6c5b", "", (("ld-q1", "conv-q1"), ("ld-q2", "conv-q2"))),
             letter_case("lc-0c0c0c0c0c", "", (("ld-c1", "conv-c1"),), status="closed")]
    rows = [row("task-ask1", "Letter for a student", "conv-ask", typ="task"),
            row("ld-p1", "Portal one", "conv-p1", typ="task"), row("ld-p2", "Portal two", "conv-p2", typ="task"),
            row("ld-p3", "Portal three", "conv-p3", typ="task", age=9, closed=2),
            row("ld-q1", "Portal four", "conv-q1", typ="task"), row("ld-q2", "Portal five", "conv-q2", typ="task"),
            row("ld-c1", "Portal six", "conv-c1", typ="task", age=40, closed=30),
            row("response-t1", "Seminar date", "conv-seminar-0001"),
            row("sched-t2", "Scheduling request: seminar", "conv-seminar-0001", typ="scheduling"),
            row("response-x", "Quarterly budget revision", "conv-x"),
            row("response-y", "Budget revision again", "conv-y"),
            row("response-sel", "Reviewer selection", "conv-b", age=100, closed=90)]
    db = _scratch_db(tmp_path / "obligations-ledger.db", rows)
    with sqlite3.connect(str(db)) as conn:                                 # a repeat closed before events
        conn.execute("INSERT INTO ledger (id, type, status, description, metadata, created_at, updated_at) "
                     "VALUES ('response-rep', 'response_needed', 'completed', 'Old repeat', ?, ?, ?)",
                     (json.dumps({"closed_by": {"signal": "duplicate_of"}}), iso(200), iso(200)))
    monkeypatch.setattr(ledger, "_is_owner", lambda: False)
    with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as conn:
        got = IT.plan(conn=conn, cases=cases, today=TODAY)
    assert got["cases"] == 3 and got["cases_open"] == 2
    assert got["items"] == {"request_row": 1, "case_id": 2, "thread": 1} and got["items_total"] == 4
    assert got["request_rows"] == 1 and got["shared_threads"] == 1
    assert got["parts"] == {"case": 6, "case_open": 4, "thread": 2}
    assert got["open_rows"] == 9 and got["plain_open"] == 1                   # the merged row is not plain
    assert got["repeats"] == {"merges": 1, "merges_open_primary": 1, "folded": 2}
    assert got["codes"]["case_no_row"] == 2 and got["codes"]["merge_pair"] == 1
    text = json.dumps(got)
    for word in ("task-ask1", "ld-", "seminar", "budget", "conv-", "lc-"):
        assert word not in text
    monkeypatch.setattr(IT._ot, "is_owner_process", lambda: True)
    monkeypatch.setattr(IT, "plan", lambda **kw: got)
    assert IT.main(["plan"]) == 0
    out = capsys.readouterr().out
    assert "Items: 4 (1 request rows become the item, 2 made for a case" in out and "nothing written" in out


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
