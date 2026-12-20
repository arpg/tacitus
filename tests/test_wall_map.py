"""The coverage map behind `run_wall.py --changed` (tests/wall_map.py): the
chunks of a file, the map used on made-up modules in a scratch repository,
and the checks that stop a stale map from choosing fewer files."""
import json
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))

import pytest  # noqa: E402
import wall_map as M  # noqa: E402
import wall_select as W  # noqa: E402

HUB = "def a():\n    return 1\n\n\ndef b():\n    return 2\n\n\nclass K:\n    def m(self):\n        return 3\n"


def _git(root, *a):
    return subprocess.run(["git", "-C", str(root), "-c", "user.email=a@b.c", "-c", "user.name=t", *a],
                          capture_output=True, text=True, check=True).stdout.strip()


def _repo(tmp_path: Path):
    files = {
        "preprocessor/hub.py": HUB,
        "preprocessor/lazy1.py": "def f():\n    import lazy2\n    return lazy2.g()\n",
        "preprocessor/lazy2.py": "def g():\n    import hub\n    return hub.a()\n",
        "tests/test_uses_a.py": "import hub\n",
        "tests/test_uses_b.py": "import hub\n",
        "tests/test_chain.py": "import lazy1\n",
        "tests/test_kids.py": "import hub\n",
        "preprocessor/other.py": "def h():\n    return 1\n\n\ndef g():\n    return 2\n",
        "tests/test_both.py": "import hub\nimport other\n",
    }
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "base")
    tests = sorted(f for f in files if f.startswith("tests/"))
    ix = {t: i for i, t in enumerate(tests)}
    blobs = M.blob_ids(tmp_path, list(files))
    hits = {"a": ["tests/test_uses_a.py", "tests/test_chain.py"], "b": ["tests/test_uses_b.py"],
            "K.m": ["tests/test_kids.py"]}
    chunks = {n: sorted(ix[t] for t in ts) for n, ts in hits.items()}
    chunks[M.MODULE] = sorted(ix.values())
    both = ix["tests/test_both.py"]
    chunks["K.m"] = sorted(set(chunks["K.m"]) | {both})
    other = {M.MODULE: [ix["tests/test_both.py"]], "h": [ix["tests/test_uses_a.py"]]}
    data = {"version": M.VERSION, "commit": _git(tmp_path, "rev-parse", "HEAD"), "made": "2000-01-01T00:00Z",
            "tests": {t: blobs[t] for t in tests},
            "files": {"preprocessor/hub.py": {"blob": blobs["preprocessor/hub.py"], "chunks": chunks},
                      "preprocessor/other.py": {"blob": blobs["preprocessor/other.py"], "chunks": other}}}
    (tmp_path / M.MAP_FILE).write_text(json.dumps(data))
    return data


def _names(sel):
    return {Path(t).name for t in sel.tests}


def _pick(tmp_path, data, changed, **kw):
    g = W.Graph(tmp_path)
    cover = M.Cover(data, tmp_path, _git(tmp_path, "rev-parse", "HEAD"), **kw)
    return W.select(changed, g, tmp_path, cover=cover), g


def test_a_body_is_a_chunk_and_a_signature_is_the_module():
    spans = M.spans_of(HUB)
    assert [s[2] for s in spans] == ["a", "b", "K.m"]
    assert M.chunks_for_lines(spans, [1, 2]) == {M.MODULE, "a"}
    assert M.chunks_for_lines(spans, [9]) == {M.MODULE}
    assert M.spans_of("def (:") is None


def test_a_changed_function_selects_the_tests_that_ran_it_not_every_importer(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 22"))
    sel, g = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert _names(sel) == {"test_uses_b.py"}
    assert _names(W.select(["preprocessor/hub.py"], g, tmp_path)) >= {"test_uses_a.py", "test_uses_b.py", "test_kids.py"}


def test_a_file_only_a_function_level_chain_reaches_is_chosen_from_the_data(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 1", "return 11"))
    sel, g = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert {"test_uses_a.py", "test_chain.py"} <= _names(sel)
    assert "test_chain.py" not in _names(W.select(["preprocessor/hub.py"], g, tmp_path))


def test_a_change_outside_every_function_selects_each_test_that_ran_the_file(tmp_path):
    data = _repo(tmp_path)
    for text in (HUB.replace("class K:", "class K(object):"), "import os\n" + HUB,
                 HUB + "\n\ndef later(x=print()):\n    return x\n"):
        (tmp_path / "preprocessor/hub.py").write_text(text)
        sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"])
        assert {"test_uses_a.py", "test_uses_b.py", "test_chain.py", "test_kids.py"} <= _names(sel), text


def test_a_new_name_that_cannot_fail_to_load_and_a_comment_change_nothing_a_test_sees(tmp_path):
    data = _repo(tmp_path)
    for text in ("LIMIT = 5\n" + HUB, HUB + "\n\n# a note\n\n\ndef later(x, y=1):\n    return x\n",
                 HUB.replace("def b():", "# about b\ndef b():")):
        (tmp_path / "preprocessor/hub.py").write_text(text)
        sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"])
        assert not {"test_uses_a.py", "test_uses_b.py", "test_kids.py"} & _names(sel), text


def test_a_blank_line_inside_a_string_is_a_change(tmp_path):
    base = 'def a():\n    return """x\n\ny"""\n'
    (tmp_path / "preprocessor").mkdir()
    (tmp_path / "preprocessor/hub.py").write_text(base)
    shape = M.Shape(base)
    assert 3 not in shape.inert
    assert 3 in M.Shape("def a():\n    return 1\n\n").inert


def test_a_new_method_may_override_one_the_tests_ran(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "preprocessor/hub.py").write_text(HUB + "\n\nclass Sub(K):\n    def m(self):\n        return 4\n")
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert "test_kids.py" in _names(sel)


def test_a_deleted_file_selects_every_test_that_ran_it(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "preprocessor/hub.py").unlink()
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert {"test_uses_a.py", "test_uses_b.py", "test_kids.py"} <= _names(sel)


def test_a_map_that_is_stale_for_the_file_keeps_the_import_rule(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 20"))
    _git(tmp_path, "commit", "-qam", "moved on")  # the map has not seen this
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 21"))
    sel, g = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert _names(sel) >= {"test_uses_a.py", "test_uses_b.py", "test_kids.py"}


def test_a_change_since_the_map_distrusts_only_the_tests_that_ran_what_it_touched(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 20"))  # b, since the map
    _git(tmp_path, "commit", "-qam", "moved on")
    (tmp_path / "preprocessor/other.py").write_text("def h():\n    return 10\n\n\ndef g():\n    return 2\n")
    sel, _ = _pick(tmp_path, data, ["preprocessor/other.py"])
    # test_uses_b ran b, which moved: its map is not trusted, and it imports nothing here, so only
    # the map speaks; test_both ran other.py's module but not h, and ran K.m, which did not move
    assert "test_uses_a.py" in _names(sel)
    assert "test_both.py" not in _names(sel)
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 21").replace("return 3", "return 31"))
    _git(tmp_path, "commit", "-qam", "K.m moved too")
    sel, _ = _pick(tmp_path, data, ["preprocessor/other.py"])
    assert "test_both.py" in _names(sel)  # it ran K.m, which moved: the import rule decides for it


def test_a_test_file_changed_since_the_map_keeps_the_import_rule(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "tests/test_uses_a.py").write_text("import hub\nhub.a()\n")
    _git(tmp_path, "commit", "-qam", "test moved on")
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 22"))
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert {"test_uses_a.py", "test_uses_b.py"} <= _names(sel)
    assert "test_kids.py" not in _names(sel)


def test_a_new_test_file_and_an_opaque_one_keep_the_import_rule(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "tests/test_new.py").write_text("import hub\n")
    _git(tmp_path, "add", "-A")
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 22"))
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert {"test_new.py", "test_uses_b.py"} <= _names(sel) and "test_uses_a.py" not in _names(sel)
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"], opaque=["tests/test_kids.py"])
    assert "test_kids.py" in _names(sel)


def test_a_test_file_the_map_cannot_vouch_for_is_chosen_whatever_changed(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "tests/test_new.py").write_text("import loner_that_imports_nothing_here\n")
    _git(tmp_path, "add", "-A")
    (tmp_path / "preprocessor/hub.py").write_text(HUB.replace("return 2", "return 22"))
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"])
    assert "test_new.py" in _names(sel)
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"], opaque=["tests/test_kids.py"])
    assert "test_kids.py" in _names(sel)
    sel, _ = _pick(tmp_path, data, ["preprocessor/hub.py"], assume_fresh=True)
    assert "test_new.py" in _names(sel)  # a test file the map never saw is unknown even then


def test_a_changed_test_file_is_always_chosen(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "tests/test_uses_a.py").write_text("import hub\n# edit\n")
    sel, _ = _pick(tmp_path, data, ["tests/test_uses_a.py"])
    assert "test_uses_a.py" in _names(sel)


def test_a_file_the_map_does_not_know_keeps_the_import_rule(tmp_path):
    data = _repo(tmp_path)
    (tmp_path / "preprocessor/lazy2.py").write_text("def g():\n    import hub\n    return 2\n")
    sel, _ = _pick(tmp_path, data, ["preprocessor/lazy2.py"])
    assert "test_chain.py" in _names(sel)


def test_the_note_says_how_old_the_map_is_and_warns_when_it_is_far_behind(tmp_path):
    data = _repo(tmp_path)
    for i in range(M.STALE_COMMITS + 1):
        _git(tmp_path, "commit", "-q", "--allow-empty", "-m", f"c{i}")
    cover = M.Cover(data, tmp_path, _git(tmp_path, "rev-parse", "HEAD"))
    assert f"{M.STALE_COMMITS + 1} commits behind" in cover.note()
    assert "re-make it" in cover.warning()


def test_the_map_writer_makes_valid_json_the_loader_reads(tmp_path):
    data = {"version": M.VERSION, "commit": "abc", "made": "x", "tests": {"tests/t.py": "1"},
            "files": {"a.py": {"blob": "2", "chunks": {M.MODULE: [0]}}, "b.py": {"blob": "3", "chunks": {M.MODULE: [0]}}},
            "others": {"d.md": "abc"}, "reads": {"d.md": [0]}}
    (tmp_path / "tests").mkdir()
    M.write(data, tmp_path)
    assert M.load(tmp_path) == data


def test_every_listed_opaque_test_file_exists_and_the_real_map_matches_its_format():
    g = W.Graph(W.ROOT)
    assert set(M.opaque_tests(g)) <= set(g.test_files)
    data = M.load(W.ROOT)
    if data is None:
        pytest.skip("no map made yet")
    assert data["commit"] and data["made"]
    n = len(data["tests"])
    for rel, v in data["files"].items():
        assert (W.ROOT / rel).is_file(), rel
        assert all(0 <= i < n for ts in v["chunks"].values() for i in ts), rel
