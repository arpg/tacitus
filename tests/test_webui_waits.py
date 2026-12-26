"""No browser test asserts on a read the page may not have drawn yet.

A browser test that reads the page once (`all_inner_texts()`, `count()`,
`get_attribute(...)`, `evaluate(...)`, a bounding box, ...) and asserts on
what it read passes on a fast machine and fails on a slow one: the read
runs before the page has drawn what the test checks. A stub's record
(`stub.posts`, `stub.clicks`, ...) asserted straight after a step is the
same race on the other side: the page can show a step's effect before its
request reaches the stub. Both pass when the page is fast and fail when it
is not, and the wall's browser lane is where that shows (CONTRIBUTING.md,
Browser tests).

So in every file that drives a page, a read that reaches an `assert` is
made where it waits: a web-first assertion (`expect(locator).to_have_text`,
`to_have_count`, `to_have_attribute`, ...) or `wait_for(lambda: ...)`, which
asks again until the condition holds. A read whose value is a snapshot on
purpose (a scroll position to compare with after a step, a check that
nothing changed) carries `# settled: <the condition it reads after>` on its
line; there are at most ALLOWED of them, so a new one is a change a
reviewer sees. A stub record asserted after `wait_for` on that record, with
no step between, is waited; so is a check that nothing came (`== []`,
`not stub.x`).

tests/webui_stress.py is how a read like this is found: the stubs answer
late and the pages run slow, and a test that reads too early fails.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

# A Playwright read that answers once, at once, without waiting.
READS = {"all_inner_texts", "all_text_contents", "inner_text", "inner_html", "text_content", "count",
         "is_visible", "is_hidden", "is_enabled", "is_disabled", "is_checked", "is_editable",
         "get_attribute", "evaluate", "evaluate_all", "bounding_box", "input_value", "all", "content"}
# Of these, a str's or a list's method of the same name takes an argument.
NO_ARGS = {"count", "all", "content"}
# A step that changes the page or the stub (a stub method's call counts too).
STEPS = {"click", "dblclick", "tap", "press", "fill", "type", "check", "uncheck", "select_option",
         "set_input_files", "dispatch_event", "goto", "reload", "go_back", "go_forward", "press_sequentially",
         "set_checked", "clear", "drag_to", "hover", "focus", "set_viewport_size", "emulate_media"}
MARK = re.compile(r"#\s*settled:\s*(.*)$")
# The marked snapshots, each read by hand: raise this only with a read that
# no wait can replace, and name what it reads after.
ALLOWED = 19


def page_files() -> list[Path]:
    """Every test file that drives a page, and the browser fixtures."""
    out = []
    for p in sorted(TESTS.glob("*.py")):
        if p.name == Path(__file__).name:
            continue
        src = p.read_text(encoding="utf-8")
        if p.name == "webui_browser.py" or (p.name.startswith("test_") and re.search(
                r"\bplaywright\.sync_api\b|\bsync_playwright\b|\bwebui_browser\b", src)):
            out.append(p)
    return out


def stub_records() -> set[str]:
    """The stub's attributes its own code changes after it starts (outside
    __init__): what a page's request can change under a test."""
    tree = ast.parse((TESTS / "webui_stub_server.py").read_text(encoding="utf-8"))
    out = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef) or fn.name == "__init__":
            continue
        for n in ast.walk(fn):
            target = None
            if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                for t in (n.targets if isinstance(n, ast.Assign) else [n.target]):
                    target = t.value if isinstance(t, ast.Subscript) else t
                    if isinstance(target, ast.Attribute) and isinstance(target.value, (ast.Name, ast.Attribute)):
                        out.add(target.attr)
            elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in (
                    "append", "extend", "update", "insert", "pop", "remove", "clear", "add", "setdefault", "discard"):
                inner = n.func.value
                inner = inner.value if isinstance(inner, ast.Subscript) else inner
                if isinstance(inner, ast.Attribute) and isinstance(inner.value, ast.Name) and \
                        inner.value.id in ("self", "s", "stub"):
                    out.add(inner.attr)
    return out - {"cond", "events", "eseq", "seq", "generation", "closed"}


def _called(n: ast.AST) -> str:
    f = n.func if isinstance(n, ast.Call) else None
    return f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""


def _is_read(n: ast.AST, helpers: set) -> bool:
    if not isinstance(n, ast.Call):
        return False
    name = _called(n)
    if isinstance(n.func, ast.Attribute) and name in READS:
        return not (name in NO_ARGS and (n.args or n.keywords))
    return isinstance(n.func, ast.Name) and name in helpers


def _walk_now(node: ast.AST):
    """The nodes evaluated when `node` runs: not a lambda's or a nested
    function's body, which run when called (wait_for calls them again)."""
    todo = [node]
    while todo:
        n = todo.pop()
        yield n
        for c in ast.iter_child_nodes(n):
            if not isinstance(c, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef)):
                todo.append(c)


def _reads(node: ast.AST, helpers: set) -> list:
    return [n for n in _walk_now(node) if _is_read(n, helpers)]


def read_helpers(trees: list) -> set:
    """Functions whose answer is a read (directly or through another), in
    these modules: a call to one is a read too."""
    found: set = set()
    while True:
        more = set(found)
        for tree in trees:
            for fn in ast.walk(tree):
                if isinstance(fn, ast.FunctionDef) and fn.name not in more and fn.name != "wait_for":
                    if any(isinstance(r, ast.Return) and r.value is not None and _reads(r.value, more)
                           for r in _walk_now_body(fn)):
                        more.add(fn.name)
        if more == found:
            return found
        found = more


def _walk_now_body(fn):
    for st in fn.body:
        yield from _walk_now(st)


def _statements(body: list):
    """A function's statements in source order, a compound statement's own
    line first and then its blocks'."""
    for st in body:
        yield st
        if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue  # its own flow, read as a function of its own
        for field in ("body", "orelse", "finalbody"):
            yield from _statements(getattr(st, field, []) or [])
        for h in getattr(st, "handlers", []) or []:
            yield from _statements(h.body)


def _header(st: ast.stmt) -> list:
    """The parts of a statement that run as it starts (a loop's iterator, a
    test, a with's items), not its blocks."""
    if isinstance(st, (ast.For, ast.AsyncFor)):
        return [st.iter]
    if isinstance(st, (ast.If, ast.While)):
        return [st.test]
    if isinstance(st, (ast.With, ast.AsyncWith)):
        return [i.context_expr for i in st.items]
    if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Try)):
        return []
    return [st]


def _names(node: ast.AST) -> set:
    return {n.id for n in _walk_now(node) if isinstance(n, ast.Name)}


def _targets(st: ast.stmt) -> list:
    if isinstance(st, ast.Assign):
        return st.targets
    if isinstance(st, (ast.AugAssign, ast.AnnAssign, ast.For, ast.AsyncFor)):
        return [st.target]
    if isinstance(st, (ast.With, ast.AsyncWith)):
        return [i.optional_vars for i in st.items if i.optional_vars is not None]
    return []


def _value(st: ast.stmt):
    if isinstance(st, (ast.For, ast.AsyncFor)):
        return st.iter
    if isinstance(st, (ast.With, ast.AsyncWith)):
        return None
    return getattr(st, "value", None)


def _empty(test: ast.AST) -> bool:
    """A check that nothing came: `not x`, `x == []` (or {}, (), 0, None, "")."""
    if isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
        return True
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.Is)):
        right = test.comparators[0]
        return (isinstance(right, (ast.List, ast.Dict, ast.Tuple, ast.Set)) and not getattr(right, "elts", None)
                and not getattr(right, "keys", None)) or \
            (isinstance(right, ast.Constant) and right.value in (0, None, "", False))
    return False


def _stub_attrs(node: ast.AST, records: set) -> set:
    return {n.attr for n in _walk_now(node) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            and "stub" in n.value.id and n.attr in records}


def _lambda_stub_attrs(node: ast.AST, records: set) -> set:
    return {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
            and "stub" in n.value.id and n.attr in records}


def _is_step(node: ast.AST, steppers: set) -> bool:
    for n in _walk_now(node):
        if isinstance(n, ast.Call):
            name = _called(n)
            if isinstance(n.func, ast.Attribute) and (name in STEPS or (
                    isinstance(n.func.value, ast.Name) and "stub" in n.func.value.id)):
                return True
            if isinstance(n.func, ast.Name) and name in steppers:
                return True
    return False


def steppers(trees: list) -> set:
    """Functions that take a step on the page or the stub, directly or through another."""
    found: set = set()
    while True:
        more = set(found)
        for tree in trees:
            for fn in ast.walk(tree):
                if isinstance(fn, ast.FunctionDef) and fn.name not in more and \
                        any(_is_step(st, more) for st in fn.body):
                    more.add(fn.name)
        if more == found:
            return found
        found = more


def findings(src: str, *, helpers: set = frozenset(), records: set = frozenset(), steps: set = frozenset(),
             name: str = "<test>") -> list:
    """(line, what, marker or None, the marker's line) for each unwaited read that reaches an
    assert, and each stub record asserted with no wait on it since the
    last step."""
    tree = ast.parse(src)
    lines = src.splitlines()
    helpers = set(helpers) | read_helpers([tree])
    steps = set(steps) | steppers([tree])
    out = []

    def mark(a: int, b: int):
        for i in range(a, b + 1):
            m = MARK.search(lines[i - 1]) if 0 < i <= len(lines) else None
            if m:
                return m.group(1).strip(), i
        return None, None

    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        local = set(helpers)
        taint: dict[str, list] = {}   # a name -> the reads its value came from
        waited: set = set()            # stub records waited on since the last step
        for st in _statements(fn.body):
            if isinstance(st, (ast.FunctionDef, ast.AsyncFunctionDef)) and _reads_any(st, local):
                local.add(st.name)
            if isinstance(st, ast.Assign) and isinstance(st.value, ast.Lambda) and _reads(st.value.body, local):
                local.update(t.id for t in st.targets if isinstance(t, ast.Name))
                continue
            for part in _header(st):
                if isinstance(st, ast.Assert):
                    for r in _reads(st.test, local) + [r for n in _names(st.test) for r in taint.get(n, [])]:
                        out.append((r.lineno, f"{name}:{r.lineno}: {_called(r)}() read once, asserted at line "
                                    f"{st.lineno}", *mark(r.lineno, r.end_lineno)))
                    for attr in sorted(_stub_attrs(st.test, records) - waited):
                        if not _empty(st.test):
                            out.append((st.lineno, f"{name}:{st.lineno}: stub.{attr} asserted with no wait_for "
                                        "on it since the last step", *mark(st.lineno, st.end_lineno)))
                    continue
                if _is_step(part, steps):
                    waited.clear()
                for call in (n for n in _walk_now(part) if isinstance(n, ast.Call) and _called(n) == "wait_for"):
                    waited |= _lambda_stub_attrs(call, records)
                value = _value(st)
                got = _reads(value, local) if value is not None else []
                got += [r for n in (_names(value) if value is not None else ()) for r in taint.get(n, [])]
                waited_value = value is not None and isinstance(value, ast.Call) and _called(value) == "wait_for"
                for t in _targets(st):
                    for n in _walk_now(t):
                        if isinstance(n, ast.Name):
                            if got and not waited_value:
                                taint[n.id] = got
                            elif not isinstance(st, ast.AugAssign):
                                taint.pop(n.id, None)
    # one line per read, the first assert that reached it
    seen, uniq = set(), []
    for line, what, m, at in sorted(out, key=lambda f: f[:2]):
        key = (line, what.split(" asserted")[0].split(" read once")[0])
        if key not in seen:
            seen.add(key)
            uniq.append((line, what, m, at))
    return uniq


def _reads_any(fn, helpers) -> bool:
    return any(isinstance(r, ast.Return) and r.value is not None and _reads(r.value, helpers)
               for r in _walk_now_body(fn))


def _shared() -> tuple:
    """The read helpers and the steppers of the browser fixtures, which
    every browser file imports."""
    tree = ast.parse((TESTS / "webui_browser.py").read_text(encoding="utf-8"))
    return read_helpers([tree]), steppers([tree])


def all_findings() -> dict:
    helpers, steps = _shared()
    records = stub_records()
    return {p.name: findings(p.read_text(encoding="utf-8"), helpers=helpers, records=records, steps=steps,
                             name=p.name) for p in page_files()}


# -- the lint -----------------------------------------------------------------

def test_no_browser_test_asserts_on_a_read_it_did_not_wait_for():
    bad = [what for found in all_findings().values() for _line, what, m, _at in found if m is None]
    assert not bad, (
        f"{len(bad)} one-shot read(s) reach an assert: wait with expect(...) or wait_for(lambda: ...), "
        "or mark a snapshot `# settled: <the condition it reads after>` (tests/test_webui_waits.py):\n  "
        + "\n  ".join(bad))


def test_each_settled_mark_names_its_condition_and_they_stay_few():
    marks = [(what, m) for found in all_findings().values() for _line, what, m, _at in found if m is not None]
    vague = [what for what, m in marks if len(m.split()) < 3]
    assert not vague, f"a `# settled:` mark names the condition the read comes after: {vague}"
    assert len(marks) <= ALLOWED, f"{len(marks)} marked snapshots, past {ALLOWED}: wait instead"
    # A mark on a line with no read on it is a stale one.
    used = {(name, at) for name, found in all_findings().items() for _l, _w, m, at in found if m is not None}
    stale = [f"{p.name}:{i}" for p in page_files()
             for i, text in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
             if MARK.search(text) and (p.name, i) not in used]
    assert not stale, f"a `# settled:` mark with no read it allows: {stale}"


# -- the stub between tests ------------------------------------------------------

def test_a_stub_closed_at_a_tests_end_waits_for_its_answers_and_takes_no_more():
    """A stub patches Home's modules for its test and puts them back as it
    closes. A request of the test before, still on its way, answered after
    the next test's stub patched them would read and write that test's
    state: close waits for what it is answering, and a closed stub answers
    nothing."""
    import threading
    import time
    import urllib.request
    import webui_stub_server as W
    server, stub = W.serve(0)
    stub.slow["GET /channels"] = 0.6
    url = f"http://127.0.0.1:{server.server_address[1]}/chat/api/channels"
    got = []
    t = threading.Thread(target=lambda: got.append(urllib.request.urlopen(url, timeout=5).status))
    t.start()
    end = time.time() + 5
    while stub.answering == 0 and time.time() < end:
        time.sleep(0.01)
    assert stub.answering == 1
    t0 = time.time()
    stub.close()
    assert time.time() - t0 >= 0.3 and stub.answering == 0  # it waited for the answer on its way
    t.join(5)
    assert got == [200]
    assert stub.enter() is False  # and takes no more
    W.stop(server, stub)


# -- the lint's own rules, on made-up sources -----------------------------------

def _flag(src: str, records=frozenset({"posts", "clicks"})) -> list:
    return [what for _l, what, m, _at in findings(src, records=set(records)) if m is None]


def test_a_read_that_reaches_an_assert_is_flagged_and_a_waited_one_is_not():
    src = '''
def test_x(page, stub):
    labels = page.locator(".h-label").all_inner_texts()
    assert "Letter" in labels
    assert page.locator(".row").count() == 2
    names = [n.upper() for n in page.evaluate("names()")]
    first = names[0]
    assert first == "A"
    wait_for(lambda: page.locator(".row").count() == 2)
    got = wait_for(lambda: page.evaluate("S.ready"))
    assert got is True
    expect(page.locator(".row")).to_have_count(2)
    n = page.locator(".row").count()
    page.click(f".row >> nth={n - 1}")
'''
    bad = _flag(src)
    assert [b.split(":")[1] for b in bad] == ["3", "5", "6"], bad
    assert "asserted at line 8" in bad[2]


def test_a_read_through_a_helper_or_a_local_lambda_is_a_read():
    src = '''
def order(block):
    return block.evaluate("(e) => e.dataset.part")


def test_y(page, block):
    look = lambda: page.evaluate("1")
    assert order(block) == ["brief"]
    assert look() == 1
    assert wait_for(lambda: order(block) == ["brief"])
'''
    assert [b.split(":")[1] for b in _flag(src)] == ["8", "9"]


def test_a_stub_record_waits_for_its_own_wait_since_the_last_step():
    src = '''
def test_z(page, stub):
    page.click("#send")
    assert stub.posts == [{"text": "hi"}]
    wait_for(lambda: stub.posts)
    assert stub.posts[0]["text"] == "hi"
    expect(page.locator(".msg")).to_have_count(1)
    assert stub.posts[0]["text"] == "hi"
    page.click("#again")
    assert stub.posts[1]["text"] == "hi"
    assert stub.clicks == []
    assert not stub.clicks
    stub.posts.clear()
'''
    bad = _flag(src)
    assert [b.split(":")[1] for b in bad] == ["4", "10"], bad


def test_a_marked_snapshot_passes_and_carries_its_condition():
    src = '''
def test_m(page):
    top = page.evaluate("scrollY")  # settled: the thread drew its last message
    page.click("#more")
    expect(page.locator(".msg")).to_have_count(40)
    assert page.evaluate("scrollY") == top  # settled: the older messages are drawn above
'''
    found = findings(src)
    assert [m for _l, _w, m, _at in found] == ["the thread drew its last message", "the older messages are drawn above"]


def test_a_stream_dropped_while_an_event_is_on_its_way_ends_at_once(monkeypatch):
    """Else the page waits 15 s for the drop, longer than a test does."""
    import threading
    import urllib.request
    import webui_stub_server as W
    server, stub = W.serve()
    sending, go_on = threading.Event(), threading.Event()
    monkeypatch.setattr(stub, "lag", lambda: (sending.set(), go_on.wait(10)))
    try:
        ask = f"http://127.0.0.1:{server.server_port}{W.BASE}/api/events"
        go_on.set()                                             # the request's own wait
        with urllib.request.urlopen(ask, timeout=5) as stream:
            assert stream.readline().startswith(b"retry")
            go_on.clear()
            sending.clear()
            stub.add(W.MAIN, "an event", event="message")
            assert sending.wait(5)
            stub.drop_streams()
            go_on.set()
            assert b"an event" in stream.read()                 # to the stream's end, within the 5 s
    finally:
        go_on.set()
        W.stop(server, stub)


if __name__ == "__main__":
    import pytest
    sys.exit(pytest.main([__file__, "-q"]))
