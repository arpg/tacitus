"""tests/repo_files.py lists the product's files and never a stray copy."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import repo_files  # noqa: E402


def _plant(root: Path) -> None:
    for rel in ("preprocessor/real.py", "scripts/tool.py", "tests/test_x.py",
                ".scratch/copy/preprocessor/old.py", ".claude/worktrees/w/preprocessor/old.py",
                "venv/lib/dep.py", "node_modules/pkg/dep.py"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")


def _names(root: Path) -> list[str]:
    return [p.relative_to(root).as_posix() for p in repo_files.product_python(root)]


def test_a_walk_lists_product_files_and_skips_dot_folders(tmp_path):
    _plant(tmp_path)
    assert _names(tmp_path) == ["preprocessor/real.py", "scripts/tool.py"]


def test_a_git_checkout_lists_the_same_and_no_stray_copy(tmp_path):
    _plant(tmp_path)
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True, stdin=subprocess.DEVNULL)
    assert _names(tmp_path) == ["preprocessor/real.py", "scripts/tool.py"]
    subprocess.run(["git", "-C", str(tmp_path), "add", "-f", ".scratch", ".claude"], check=True,
                   stdin=subprocess.DEVNULL)
    assert _names(tmp_path) == ["preprocessor/real.py", "scripts/tool.py"]


if __name__ == "__main__":
    import pytest
    raise SystemExit(pytest.main([__file__, "-q"]))
