#!/usr/bin/env python3
"""The chat lane's prompts name the harness's real denial text and the
command shape the allowlist accepts.

The lanes run `claude -p --permission-mode dontAsk`, so a Bash call whose
command line matches no allowlist pattern (a `cd` prefix, a relative
script name, two commands joined with `;`) is refused with the CLI's
don't-ask message. A prompt that keys its retry rule on a phrase the CLI
no longer emits leaves the model reading one refusal as a lane-wide
permission failure, and the turn ends with nothing done. These checks keep
the rule on the phrase the CLI prints and in every lane's tools block, not
only the scheduling branch.

Usage:
    python3 tests/test_lane_denial_rule.py
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
import bot_source  # noqa: E402  (the bot's source, its parts included)

DENIAL = ("Permission to use Bash has been denied because Claude Code is "
          "running in don't ask mode")


def _section(text: str, start: str, end: str) -> str:
    i = text.index(start)
    j = text.index(end, i)
    return text[i:j]


def _flat(text: str) -> str:
    """The prompt wraps at 72 columns; compare with one space per break."""
    return " ".join(text.split())


def test_tools_block_carries_the_shape_rule_for_every_lane():
    block = bot_source.block('return f"""Tools available:', "\ndef resolve_bot_user_id")
    head = block[: block.index("- Read/Write/Edit files")]
    assert "COMMAND SHAPE" in head, "the shape rule leads the tools block"
    assert DENIAL in _flat(head), "the rule names the CLI's own denial text"
    assert "never a lane outage" in head
    # The old scheduling-only copy is gone: one rule, every lane.
    assert "ABSOLUTE PATHS ONLY" not in block


def test_slim_reply_prompt_retries_on_the_real_denial_text():
    text = bot_source.text()
    paths = _section(text, "PATHS:\nAll ea-system scripts", "EFFICIENCY RULE")
    assert DENIAL in _flat(paths)
    assert "requires approval" not in paths, "the CLI no longer prints this phrase"
    assert "run it again" in _flat(paths)


# The sentence ends the same in every CLI the lanes ran on. Older bundles
# hold it as one template (`Permission to use ${e} has been denied ...`);
# newer ones build the start apart from the end, so the end stands alone
# next to the words "Permission to use" elsewhere in the same file.
DENIAL_TAIL = "has been denied because Claude Code is running in don't ask mode"
DENIAL_HEAD = "Permission to use "


def _prints_the_denial(blob: bytes) -> bool:
    """True when `blob` (a CLI bundle) holds the denial: the whole template,
    or the sentence's end together with its start. The end alone, or the
    start alone, is not enough: both halves must survive, so a reworded
    sentence or a removed denial still fails."""
    whole = DENIAL.replace("Bash", "${e}").encode()
    if whole in blob:
        return True
    return DENIAL_TAIL.encode() in blob and DENIAL_HEAD.encode() in blob


def test_the_denial_check_accepts_both_wordings_and_nothing_else():
    assert _prints_the_denial(b"x `" + DENIAL.replace("Bash", "${e}").encode() + b"` y")
    split = (b'let a="Permission to use "+n;let b=`' + DENIAL_TAIL.encode() + b'`;')
    assert _prints_the_denial(split)
    assert not _prints_the_denial(b"Permission to use Bash requires approval")
    assert not _prints_the_denial(b"has been denied because the lane is in dontAsk mode "
                                  b"Permission to use ")
    assert not _prints_the_denial(DENIAL_TAIL.encode())


def test_installed_cli_still_prints_that_denial():
    """When the CLI is on this host, its bundle contains the phrase the
    prompts key on; a CLI update that rewords it fails here first. The
    message names the version it read."""
    exe = shutil.which("claude")
    if not exe:
        print("  (skipped: no claude on PATH)")
        return
    real = Path(exe).resolve()
    candidates = [real] + sorted(real.parent.glob("*"))
    for path in candidates:
        if path.is_file():
            try:
                if _prints_the_denial(path.read_bytes()):
                    return
            except OSError:
                continue
    raise AssertionError(f"{real} (Claude Code {_version(real)}): the CLI no longer "
                         f"prints {DENIAL!r}")


def _version(exe: Path) -> str:
    try:
        import subprocess
        out = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=20)
        return out.stdout.strip().split()[0] if out.stdout.strip() else "unknown version"
    except Exception:
        return "unknown version"


def test_tools_block_renders_with_every_placeholder_stubbed():
    """The block is an f-string: a literal brace in its prose (a JSON example)
    becomes a format spec and raises on every chat turn, which py_compile
    does not catch. Render it with each placeholder stubbed."""
    import ast
    text = bot_source.text()
    start = text.index('return f"""Tools available:') + len("return ")
    end = text.index('"""', start + 4) + 3
    tree = ast.parse(text[start:end], mode="eval")
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    out = eval(compile(tree, "<tools-block>", "eval"), {n: "x" for n in names})
    assert out.startswith("Tools available")


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
    print(f"{len(tests) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
