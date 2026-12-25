"""The board's Unfiled tray shows the intake rule's guess for a row and files
the row there on one tap (the owner's link, source `owner`). Browser test over
the real handler and a made-up store."""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent / "preprocessor"))
from local_http import LocalHTTPServer  # noqa: E402
import project_dashboard as pd  # noqa: E402
import project_store as ps  # noqa: E402
from test_project_dashboard import _seed  # noqa: E402
from webui_browser import browser, wait_for  # noqa: E402,F401  (the fixture)


def test_a_guessed_row_shows_its_project_and_one_tap_files_it_there(d, browser, monkeypatch):
    from playwright.sync_api import expect
    monkeypatch.setattr(pd, "DASH_TOKEN", "")
    _seed(d)
    conn = ps._get_db()
    ps.link_ledger(conn, "solo", "led-1", actor="code:intake", source="intake")
    conn.commit()
    srv = LocalHTTPServer(("127.0.0.1", 0), pd.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ctx = browser.new_context()
    try:
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"http://127.0.0.1:{srv.server_address[1]}/")
        item = page.locator("#trayItems .item")
        expect(item).to_have_count(1)
        expect(item.locator(".guess")).to_have_text("guess: Solo File here")
        item.get_by_role("button", name="File here").click()
        expect(page.locator("#trayItems .item")).to_have_count(0)
        wait_for(lambda: ps.link_history(ps._get_db(), "led-1")["solo"]["source"], equals="owner")
        assert not errors, errors
    finally:
        ctx.close()
        srv.shutdown()
        srv.server_close()
