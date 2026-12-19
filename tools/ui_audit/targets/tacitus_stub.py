"""Thin subprocess adapter for the Tacitus web chat stub server.

Strictly orthogonal: spawns tests/webui_stub_server.py in a child process and
reads the bound URL from stdout. Zero Python imports from botcore or tests.
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from ..config_loader import TargetInfo
from .base import TargetAdapter

URL_RE = re.compile(r"https?://\S+")

# Optional init script to start past the one-time welcome banner (matches normal returning user).
DISMISS_WELCOME = "try { localStorage.setItem('tacitus-welcome-seen', '1'); } catch (e) {}"


class CommandTarget(TargetAdapter):
    """Generic subprocess target adapter for any local dev/stub server command."""

    name = "command"

    def __init__(
        self,
        command: list[str],
        *,
        name: str = "command",
        cwd: Path | None = None,
        ready_timeout_s: float = 20.0,
        init_scripts: list[str] | None = None,
        settle_selector: str | None = None,
    ) -> None:
        self.command = list(command)
        self.name = name
        self.cwd = cwd
        self.ready_timeout_s = ready_timeout_s
        self.init_scripts = list(init_scripts or [])
        self.settle_selector = settle_selector

    @contextmanager
    def start(self) -> Iterator[TargetInfo]:
        proc = subprocess.Popen(
            self.command,
            cwd=str(self.cwd) if self.cwd else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        url: str | None = None
        deadline = time.monotonic() + self.ready_timeout_s
        assert proc.stdout is not None
        try:
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    err = proc.stderr.read() if proc.stderr else ""
                    raise RuntimeError(
                        f"Target server exited early (code {proc.returncode}): {err.strip()}"
                    )
                line = proc.stdout.readline()
                if not line:
                    time.sleep(0.05)
                    continue
                m = URL_RE.search(line)
                if m:
                    url = m.group(0).rstrip(".,)")
                    break
            if not url:
                raise TimeoutError(
                    f"Target server did not print a ready URL within {self.ready_timeout_s}s"
                )
            yield TargetInfo(
                name=self.name,
                url=url,
                init_scripts=self.init_scripts,
                settle_selector=self.settle_selector,
                metadata={"command": self.command},
            )
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def tacitus_stub_target(
    repo_root: Path | None = None,
    *,
    dismiss_welcome: bool = True,
) -> CommandTarget:
    """Return a subprocess CommandTarget pointing at tests/webui_stub_server.py."""
    root = repo_root or Path(__file__).resolve().parents[3]
    stub_script = root / "tests" / "webui_stub_server.py"
    if not stub_script.is_file():
        raise FileNotFoundError(f"Stub server script not found at {stub_script}")
    return CommandTarget(
        [sys.executable, str(stub_script), "--port", "0"],
        name="tacitus_stub",
        cwd=root,
        init_scripts=[DISMISS_WELCOME] if dismiss_welcome else [],
        # Optional readiness hint; settle.py falls back cleanly if the attribute is ever removed.
        settle_selector='html[data-calls="0"]',
    )
