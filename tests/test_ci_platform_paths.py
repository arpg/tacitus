"""The CI `changes` job decides from one list of platform paths whether a pull
request runs the macOS and Docker walls. This pins what the list matches."""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _pattern():
    if not WORKFLOW.exists():  # an installed tree carries no workflows
        pytest.skip("this copy of the repository has no CI workflow file")
    m = re.search(r"PLATFORM_PATHS: '([^']+)'", WORKFLOW.read_text())
    assert m, "ci.yml has no PLATFORM_PATHS"
    return re.compile(m.group(1))


@pytest.mark.parametrize("path", [
    "install.sh", "run-agent.sh", "Dockerfile", "compose.yaml", "compose.codex.yaml", "requirements.txt",
    "deploy/apply-host.sh", "deploy/docker/entrypoint.sh", "scripts/install/setup.sh",
    ".github/workflows/ci.yml", "preprocessor/mail_mediator.py", "preprocessor/sandbox_proof.py",
    "preprocessor/graph_gate.py", "preprocessor/native_accounts.py", "preprocessor/owner_trust.py",
    "docs/dev/vm-install-check-macos-26.md", "tests/install/smoke.sh",
    "tests/test_native_helper_live.py", "tests/native_helper_probe.swift",
    "scripts/native_app.py", "scripts/dev/mac_helper_record.py", "deploy/macos/tacitus-native/helper.json",
    "preprocessor/codex_confined.py", "preprocessor/codex_cli.py", "tests/test_codex_confined.py",
])
def test_a_platform_path_is_matched(path):
    assert _pattern().search(path), path


@pytest.mark.parametrize("path", [
    "docs/SETUP.md", "preprocessor/ledger.py", "tests/test_ledger.py", "CHANGELOG.md",
    "changelog.d/x.md", "botcore/botcore/chat/webui/app.js", "ea-chat-bot.py",
])
def test_an_ordinary_path_is_not(path):
    assert not _pattern().search(path), path


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
