"""POST /api/intake on the web app's stub server, with no browser: the
route the app calls for a file dropped with no conversation chosen (the
bot's own route is tested in test_web_frontend.py). The stub answers it as
the bot does: a new conversation in the EA channel, then one receipt per
file in it (filed, a question, or a plain line for a file it cannot read).
Every file here is made up."""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from webui_stub_server import BASE, MAIN, serve, stop  # noqa: E402


def multipart(fields) -> tuple[bytes, str]:
    boundary = "stub-b0undary"
    out = b""
    for name, val in fields:
        if isinstance(val, tuple):
            fname, ctype, data = val
            out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; "
                    f"filename=\"{fname}\"\r\nContent-Type: {ctype}\r\n\r\n").encode() + data
        else:
            out += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{val}".encode()
        out += b"\r\n"
    return out + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


@pytest.fixture
def stub():
    server, s = serve()
    yield server, s
    stop(server, s)


def post(server, fields) -> tuple[int, dict]:
    body, ctype = multipart(fields)
    req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{BASE}/api/intake",
                                 data=body, method="POST", headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def receipts(s, thread_key: str, n: int) -> list[dict]:
    """The bot's rows in the conversation, once there are `n` of them."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        rows = [m for m in s.thread(MAIN, thread_key) if m["author"] == "bot"]
        if len(rows) >= n:
            return rows
        time.sleep(0.02)
    raise AssertionError(f"fewer than {n} receipts in {thread_key}")


def test_a_drop_starts_a_conversation_in_the_ea_channel_with_a_receipt_per_file(stub):
    server, s = stub
    status, row = post(server, [("text", "fyi"), ("nonce", "n1"),
                                ("file", ("memo.txt", "text/plain", b"made-up memo")),
                                ("file", ("ask-me.txt", "text/plain", b"made-up")),
                                ("file", ("blob.bin", "application/octet-stream", b"\x00made-up"))])
    assert status == 200 and row["channel"] == MAIN and row["kind"] == "file"
    assert row["text"] == "fyi" and row["file"]["name"] == "memo.txt"
    assert s.intakes == [{"text": "fyi", "nonce": "n1", "files": [
        ("memo.txt", b"made-up memo"), ("ask-me.txt", b"made-up"), ("blob.bin", b"\x00made-up")]}]
    filed, asked, plain = receipts(s, row["thread_key"], 3)
    assert filed["card"]["kind"] == "file_filed" and filed["card"]["undo"] is True
    assert [a["id"] for a in filed["card"]["actions"]] == ["filedrop_wrong"]
    assert asked["card"]["kind"] == "file_ask"
    assert [a["label"] for a in asked["card"]["actions"]] == ["Harbor survey", "Lab move", "No project"]
    assert asked["card"]["select"]["id"] == "filedrop_pick_menu"
    assert plain["kind"] == "message" and "could not read *blob.bin*" in plain["text"]


def test_the_route_takes_the_upload_limits_and_no_thread_key(stub):
    server, s = stub
    assert post(server, [("text", "no file")])[0] == 400
    assert post(server, [("file", (f"{n}.txt", "text/plain", b"x")) for n in range(11)])[0] == 400
    status, out = post(server, [("thread_key", "t1"), ("file", ("x.txt", "text/plain", b"x"))])
    assert status == 400 and "no thread_key" in out["error"]
    assert s.intakes == []
