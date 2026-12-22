"""The docs editing pass (scripts/dev/doc_edit_pass.py) with a fake model.

What this file pins:
  1. BLOCKS     the splitter gives a document back byte for byte, and code,
                tables, diagrams, quotes, HTML and headings are never sent.
  2. CHECK      a rewrite that loses a code span, a link target, a number, a
                path, a setting name, a flag, an issue number, a negation or
                a limit word, adds a number, changes the list or writes an
                em-dash is refused; one that keeps them is taken.
  3. PASS       a refused segment is asked once more with the reasons, then
                kept as it was; the notes file holds the model's lists; a
                second run reads the cache and asks nothing.
  4. MODEL      the request names the configured model only, has the shape
                remote_llm.chat() sends, waits out a load, backs off on a
                server failure and stops the run when failures persist.
  5. INPUTS     only tracked Markdown in the checkout, never `.claude/` or
                the operating file.

No test reaches a server or the owner's files: the model and the
remote_llm module are fakes.
"""
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts" / "dev"))
import doc_edit_pass as dep  # noqa: E402

DOC = """# Title

The doctor checks `EA_DIR` and runs every 15 minutes. It never writes to
[the private dir](docs/private.md); see #123.

```bash
python3 scripts/ea-doctor.py --share
```

| Row | What |
|---|---|
| one | two |

    an indented block

```
+-----+    +-----+
| bot | -> | gate|
+-----+    +-----+
```

> :lock: **Confirm send**
> a mock card

## Second

- First item with `--flag` only.
- Second item with docs/SETUP.md unless told.

<details>
<summary>More</summary>
</details>
"""


class FakeModel:
    """Answers each prompt with `fn(prompt) -> dict` and records prompts."""

    def __init__(self, fn):
        self.fn = fn
        self.prompts = []
        self.calls = 0
        self.slept = []

    def sleep(self, s):
        self.slept.append(s)

    def complete(self, messages, max_tokens):
        self.calls += 1
        prompt = messages[-1]["content"]
        self.prompts.append(prompt)
        return json.dumps(self.fn(prompt))


def _segments(prompt):
    """The S<n> segments of a prompt, by id."""
    out, cur, buf = {}, None, []
    for ln in prompt.splitlines():
        if ln.startswith("[S") and ln.endswith("]"):
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur, buf = ln.strip("[]"), []
        elif ln.startswith("[B") or ln.startswith("Return {") or ln.startswith("Your last answer"):
            if cur:
                out[cur] = "\n".join(buf).strip()
            cur, buf = None, []
        elif cur:
            buf.append(ln)
    if cur:
        out[cur] = "\n".join(buf).strip()
    return out


def echo(change=lambda s: s, notes=None):
    def fn(prompt):
        segs = _segments(prompt)
        return {"segments": [{"id": k, "text": change(v)} for k, v in segs.items()],
                "contradictions": (notes or {}).get("contradictions", []),
                "questions": (notes or {}).get("questions", [])}
    return fn


# ── 1. blocks ──────────────────────────────────────────────────────────

def test_the_splitter_gives_the_document_back_byte_for_byte():
    blocks = dep.split_blocks(DOC)
    assert "".join(b.text for b in blocks) == DOC
    kinds = [b.kind for b in blocks if b.kind != dep.BLANK]
    assert kinds == ["heading", "prose", "fence", "table", "indented", "fence", "quote",
                     "heading", "prose", "html"]


def test_box_drawing_and_symbol_paragraphs_are_diagrams():
    assert dep._classify_paragraph(["ea-bot ──► gate\n"]) == "diagram"
    assert dep._classify_paragraph(["+---+---+\n", "| a | b |\n"]) == "diagram"
    assert dep._classify_paragraph(["A plain sentence.\n"]) == dep.PROSE


def test_protected_blocks_are_never_sent(tmp_path):
    model = FakeModel(echo())
    dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=1)
    sent = "\n".join(model.prompts)
    assert "python3 scripts/ea-doctor.py --share" not in sent
    assert "| one | two |" not in sent
    assert "an indented block" not in sent
    assert "a mock card" not in sent and "<summary>" not in sent
    assert "# Title" not in sent
    assert (tmp_path / "docs/x.md").read_text() == DOC


def test_long_sections_split_between_blocks_only():
    para = "A sentence that is long enough. " * 20 + "\n"
    text = "# H\n\n" + "\n".join([para] * 6)
    sec = dep.split_sections(text)[0]
    runs = dep.chunks(sec, limit=1500)
    assert len(runs) > 1
    assert "".join(b.text for r in runs for b in r) == text


# ── 2. the check ───────────────────────────────────────────────────────

ORIG = ("The doctor checks `EA_DIR` every 15 minutes. It never writes to "
        "[the private dir](docs/private.md) unless `--force` is set; see #123 and "
        "preprocessor/owner_trust.py.\n")


def test_a_faithful_rewrite_is_taken():
    new = ("Every 15 minutes, the doctor checks `EA_DIR`. It never writes to "
           "[that dir](docs/private.md) unless `--force` is set. See #123 and "
           "preprocessor/owner_trust.py.\n")
    assert dep.check_segment(ORIG, new) == []


@pytest.mark.parametrize("new,why", [
    (ORIG.replace("`EA_DIR`", "EA_DIR"), "lost code"),
    (ORIG.replace("(docs/private.md)", "(docs/other.md)"), "lost target"),
    (ORIG.replace("15", "fifteen"), "lost number"),
    (ORIG.replace(" #123", " the issue"), "lost issue"),
    (ORIG.replace("preprocessor/owner_trust.py", "the trust module"), "lost path"),
    (ORIG.replace("never writes", "writes"), "negation"),
    (ORIG.replace("unless", "if"), "limit word 'unless'"),
    (ORIG.replace("; see", ", for example 20 times; see"), "added number"),
    (ORIG.replace("; see", " " + chr(0x2014) + " see"), "em-dash"),
    ("", "empty"),
])
def test_a_rewrite_that_loses_something_is_refused(new, why):
    reasons = dep.check_segment(ORIG, new)
    assert any(why in r for r in reasons), reasons


def test_a_setting_name_and_a_flag_in_plain_text_must_survive():
    orig = "Set REMOTE_LLM_API_KEY and pass --share to the doctor.\n"
    assert any("ident" in r for r in dep.check_segment(orig, "Set the key and pass --share.\n"))
    assert any("flag" in r for r in dep.check_segment(orig, "Set REMOTE_LLM_API_KEY for the doctor.\n"))


def test_a_number_word_may_become_digits():
    assert dep.check_segment("It waits three weeks.\n", "It waits 3 weeks.\n") == []


def test_the_list_keeps_its_items():
    orig = "- one thing\n- another thing\n"
    assert any("list items" in r for r in dep.check_segment(orig, "- one thing and another thing\n"))


def test_rewrap_adds_no_space_after_a_link():
    assert dep.rewrap("See [the dir](docs/x.md); then `a b`.", 72) == "See [the dir](docs/x.md); then `a b`."


def test_rewrap_joins_a_code_span_that_crossed_a_line():
    text = ("The chat names `enable-graph-gate.sh\n--sign-in`. Then a long sentence follows "
            "with `another span` in it and more words to fill the line well past the width.")
    out = dep.rewrap(text, 60)
    assert max(len(ln) for ln in out.splitlines()) <= 60
    assert "`enable-graph-gate.sh --sign-in`" in out and "`another span`" in out


def test_a_cached_rewrite_is_fitted_again_and_cache_only_asks_nothing(tmp_path):
    model = FakeModel(echo(lambda s: s.replace("The doctor checks", "The check reads")))
    dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=1)
    cache = next((tmp_path / ".cache").iterdir())
    data = json.loads(cache.read_text())
    for c in data.values():
        c["texts"] = [t.replace("\n", " ") if "The check reads" in t else t for t in c["texts"]]
    cache.write_text(json.dumps(data))
    log = dep.edit_file("docs/x.md", DOC, None, tmp_path, pause=1)
    out = (tmp_path / "docs/x.md").read_text()
    assert "The check reads" in out and max(len(ln) for ln in out.split("```")[0].splitlines()) <= 72
    assert "not-asked" not in log["counts"]


def test_cache_only_keeps_what_the_cache_lacks(tmp_path):
    log = dep.edit_file("docs/x.md", DOC, None, tmp_path, pause=1)
    assert (tmp_path / "docs/x.md").read_text() == DOC
    assert log["counts"].get("not-asked") == 2


def test_rewrap_never_breaks_a_code_span_or_a_link():
    text = ("A long line with `a code span with spaces` and [a link with words](docs/x.md) "
            "that goes on well past the width of the page.")
    out = dep.rewrap(text, 40)
    assert "`a code span with spaces`" in out and "[a link with words](docs/x.md)" in out
    assert all(len(ln) <= 40 or " " not in ln.strip() for ln in out.splitlines()
               if "`" not in ln and "](" not in ln)


# ── 3. the pass ────────────────────────────────────────────────────────

def test_a_rewrite_is_wrapped_and_put_in_place(tmp_path):
    model = FakeModel(echo(lambda s: s.replace("The doctor checks", "Every check of the doctor reads")))
    log = dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=1)
    out = (tmp_path / "docs/x.md").read_text()
    assert "Every check of the doctor reads `EA_DIR`" in out
    assert "python3 scripts/ea-doctor.py --share" in out
    assert max(len(ln) for ln in out.split("```")[0].splitlines()) <= 72
    assert log["counts"].get("rewritten") == 2


def test_a_refused_segment_is_asked_again_then_kept(tmp_path):
    model = FakeModel(echo(lambda s: s.replace("15", "")))
    log = dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=1)
    out = (tmp_path / "docs/x.md").read_text()
    assert "every 15 minutes" in out
    assert any("Your last answer was refused" in p and "lost number '15'" in p for p in model.prompts)
    first = log["chunks"][0]
    assert first["status"] == "kept" and any("lost number" in r for r in first["reasons"])


def test_the_notes_file_holds_both_lists(tmp_path):
    model = FakeModel(echo(notes={"contradictions": ["Says 15 minutes; another page says 10."],
                                  "questions": ["What does the doctor do on failure?"]}))
    dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=1)
    notes = (tmp_path / "docs/x.md.notes.md").read_text()
    assert "## Title" in notes and "Says 15 minutes" in notes
    assert "A reader would still ask:" in notes and "on failure?" in notes


def test_a_second_run_reads_the_cache(tmp_path):
    first = FakeModel(echo())
    dep.edit_file("docs/x.md", DOC, first, tmp_path, pause=1)
    second = FakeModel(echo())
    dep.edit_file("docs/x.md", DOC, second, tmp_path, pause=1)
    assert first.calls == 2 and second.calls == 0


def test_the_call_budget_stops_asking(tmp_path):
    model = FakeModel(echo())
    log = dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=1, budget=[1])
    assert model.calls == 1
    assert [c["status"] for c in log["chunks"] if c["status"] != "copied"] == ["rewritten", "not-asked"]


def test_an_aborted_run_keeps_the_rest_and_says_so(tmp_path):
    class Down(FakeModel):
        def complete(self, messages, max_tokens):
            raise dep.PassAborted("the server kept failing (refused)")
    log = dep.edit_file("docs/x.md", DOC, Down(echo()), tmp_path, pause=1)
    assert "kept failing" in log["stopped"]
    assert (tmp_path / "docs/x.md").read_text() == DOC


def test_the_pause_is_kept_between_calls(tmp_path):
    model = FakeModel(echo())
    dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=0.2)
    assert model.slept and min(model.slept) >= dep.MIN_PAUSE_S


# ── 4. the model client ────────────────────────────────────────────────

class FakeRL:
    """The parts of remote_llm the client uses."""

    class RemoteLLMError(RuntimeError):
        pass

    SECRET_NAME = "REMOTE_LLM_API_KEY"

    def __init__(self, tmp, answers, episode=None):
        self.tmp = Path(tmp)
        self.answers = list(answers)
        self.posts = []
        self.episode = episode

    def _owner(self):
        return True

    def config(self):
        return {"endpoint": "https://llm.example.org/v1", "model": "configured-model", "max_parallel": 2}

    def api_key(self):
        return "k"

    def store_dir(self):
        return self.tmp

    def max_parallel(self, cfg):
        return 2

    def reload_state(self):
        return {}

    def live_episode(self, st, now):
        ep, self.episode = self.episode, None
        return ep

    def _down(self, ep, now):
        return False

    def error_form(self, err):
        return ("refused" if "refused" in err else "auth" if "401" in err else "other"), None

    def _client_fault(self, e):
        return "HTTP 400" in str(e)

    def _post(self, url, key, payload, timeout):
        self.posts.append((url, payload))
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


def _ok(model="configured-model"):
    return {"model": model, "choices": [{"message": {"content": '{"segments": []}'}}]}


def test_the_request_names_the_configured_model_only(tmp_path):
    rl = FakeRL(tmp_path, [_ok()])
    m = dep.LocalModel(sleep=lambda s: None, rl=rl)
    m.complete([{"role": "user", "content": "x"}], 1000)
    url, payload = rl.posts[0]
    assert url == "https://llm.example.org/v1/chat/completions"
    assert payload["model"] == "configured-model"
    assert payload["temperature"] == 0.0
    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert payload["response_format"]["type"] == "json_schema"
    assert "model" not in dep.LocalModel.__init__.__code__.co_varnames


def test_an_answer_from_another_model_stops_the_run(tmp_path):
    rl = FakeRL(tmp_path, [_ok("another-model")])
    m = dep.LocalModel(sleep=lambda s: None, rl=rl)
    with pytest.raises(dep.PassAborted):
        m.complete([{"role": "user", "content": "x"}], 1000)


def test_a_server_failure_backs_off_then_succeeds(tmp_path):
    slept = []
    rl = FakeRL(tmp_path, [FakeRL.RemoteLLMError("request failed: connection refused"), _ok()])
    m = dep.LocalModel(sleep=slept.append, rl=rl)
    m.complete([{"role": "user", "content": "x"}], 1000)
    assert slept == [dep.BACKOFF_S[0]] and len(rl.posts) == 2


def test_persistent_failures_stop_the_run(tmp_path):
    err = FakeRL.RemoteLLMError("request failed: connection refused")
    rl = FakeRL(tmp_path, [err] * (len(dep.BACKOFF_S) + 1))
    m = dep.LocalModel(sleep=lambda s: None, rl=rl)
    with pytest.raises(dep.PassAborted, match="kept failing"):
        m.complete([{"role": "user", "content": "x"}], 1000)
    assert len(rl.posts) == len(dep.BACKOFF_S) + 1


def test_a_refused_key_stops_at_once_and_a_bad_request_skips_the_chunk(tmp_path):
    rl = FakeRL(tmp_path, [FakeRL.RemoteLLMError("HTTP 401: no")])
    with pytest.raises(dep.PassAborted):
        dep.LocalModel(sleep=lambda s: None, rl=rl).complete([{"role": "user", "content": "x"}], 10)
    rl = FakeRL(tmp_path, [FakeRL.RemoteLLMError("HTTP 400: too long")])
    with pytest.raises(dep.ChunkFailed):
        dep.LocalModel(sleep=lambda s: None, rl=rl).complete([{"role": "user", "content": "x"}], 10)


def test_a_load_in_progress_is_waited_out(tmp_path):
    slept = []
    rl = FakeRL(tmp_path, [_ok()], episode={"since": 0, "until": 100})
    m = dep.LocalModel(sleep=slept.append, clock=lambda: 40.0, rl=rl)
    m.complete([{"role": "user", "content": "x"}], 1000)
    assert slept and slept[0] == 60


def test_slots_are_existing_lock_files_opened_read_only(tmp_path):
    rl = FakeRL(tmp_path, [_ok()])
    m = dep.LocalModel(sleep=lambda s: None, rl=rl)
    assert m._slot() is None                       # no lock files: none created
    assert list(tmp_path.iterdir()) == []
    (tmp_path / "endpoint-0.lock").write_text("")
    fd = m._slot()
    assert isinstance(fd, int)
    import os
    os.close(fd)


# ── 5. inputs ──────────────────────────────────────────────────────────

def _repo(tmp_path):
    """A scratch git checkout with one tracked doc and one untracked doc,
    or None where this host has no git (the Docker image)."""
    if not shutil.which("git"):
        return None
    repo = tmp_path / "repo"
    (repo / "docs").mkdir(parents=True)
    (repo / "docs" / "tracked.md").write_text("# T\n\nText.\n")
    (repo / "docs" / "loose.md").write_text("# L\n\nText.\n")
    (repo / "CLAUDE.md").write_text("core\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "docs/tracked.md", "CLAUDE.md"],
                   check=True, capture_output=True)
    return repo


def test_only_tracked_public_docs_are_sent(tmp_path):
    repo = _repo(tmp_path)
    if repo is None:
        print("  (no git on this host: the scratch checkout is not made; the next test covers it)")
        return
    assert dep.check_input(repo / "docs" / "tracked.md", root=repo) == "docs/tracked.md"
    for bad, why in ((repo / "docs" / "loose.md", "not tracked by git"),
                     (repo / "CLAUDE.md", "left out of the pass"),
                     (tmp_path / "x.md", "not in this checkout")):
        with pytest.raises(SystemExit, match=why):
            dep.check_input(bad, root=repo)


def test_the_operating_file_the_guide_and_code_are_refused_anywhere(tmp_path):
    for bad, why in ((ROOT / "CLAUDE.md", "left out of the pass"),
                     (ROOT / ".claude" / "CLAUDE.md", "left out of the pass"),
                     (ROOT / "scripts" / "dev" / "doc_edit_pass.py", "not a Markdown file"),
                     (tmp_path / "x.md", "not in this checkout")):
        with pytest.raises(SystemExit, match=why):
            dep.check_input(bad)


def test_a_tree_that_is_no_git_checkout_sends_nothing(tmp_path):
    tree = tmp_path / "tree"
    (tree / "docs").mkdir(parents=True)
    (tree / "docs" / "a.md").write_text("# A\n\nText.\n")
    with pytest.raises(SystemExit, match="not a git checkout, or git is missing"):
        dep.check_input(tree / "docs" / "a.md", root=tree)
    with patch.object(dep.subprocess, "run", side_effect=FileNotFoundError("git")):
        with pytest.raises(SystemExit, match="not a git checkout, or git is missing"):
            dep.check_input(tree / "docs" / "a.md", root=tree)


def test_this_checkout_sends_its_own_tracked_doc():
    if not (ROOT / ".git").exists() or not shutil.which("git"):
        print("  (no git checkout here, as in the Docker image: nothing to send)")
        return
    assert dep.check_input(ROOT / "CONTRIBUTING.md") == "CONTRIBUTING.md"


def test_the_output_folder_is_outside_the_checkout():
    with pytest.raises(SystemExit, match="outside the checkout"):
        dep.main(["run", "--out", str(ROOT / "out"), "CONTRIBUTING.md"])


def test_split_runs_without_a_model(capsys):
    assert dep.main(["split", str(ROOT / "CONTRIBUTING.md")]) == 0
    assert "runs=" in capsys.readouterr().out


def test_no_em_dash_in_the_tool():
    assert dep.EM_DASH not in (ROOT / "scripts" / "dev" / "doc_edit_pass.py").read_text()
    assert types  # the module is used by the fakes above


# ── 6. phrases a test pins ─────────────────────────────────────────────

def test_a_phrase_a_test_pins_survives_word_for_word_and_on_one_line(tmp_path):
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_x.py").write_text('def test_it():\n    assert "an absent `chat` block means Slack" in DOC\n')
    doc = ("# T\n\nThe defaults in the code: no profile means `assistant`, and an absent\n"
           "`chat` block means Slack, so an older install keeps Slack.\n")
    pinned = dep.pinned_phrases(doc, tests)
    assert pinned == ("an absent `chat` block means Slack",)
    reworded = ("No profile means `assistant`. An absent `chat` block means Slack, so an older "
                "install keeps Slack.\n")
    assert any("a test pins" in r for r in dep.check_segment(doc.split("\n\n")[1], reworded, pinned))
    kept = ("The code's defaults: no profile means `assistant`, and an absent `chat` block means "
            "Slack, so an older install keeps Slack.\n")
    out = dep.rewrap(kept, 40, pinned)
    assert any("an absent `chat` block means Slack" in ln for ln in out.splitlines())


def test_the_run_passes_the_pinned_phrases(tmp_path):
    model = FakeModel(echo(lambda s: s.replace("runs every 15 minutes", "runs each quarter hour, 15 minutes")))
    log = dep.edit_file("docs/x.md", DOC, model, tmp_path, pause=1, pinned=("runs every 15 minutes",))
    assert any("a test pins" in r for c in log["chunks"] for r in c["reasons"])
