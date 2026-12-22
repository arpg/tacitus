#!/usr/bin/env python3
"""mediator_ping: one harmless request through the mail mediator, as the
resident, and whether it was answered.

The request names no tool the mediator runs (`mediator ping`), so the
mediator refuses it and runs nothing: the answer shows the mediator reads
its queue with the resident's access (a sudo child), judges the request and
writes the answer, which is what it does for every mediated verb. On macOS
deploy/macos/install-services.sh runs it after it moves the mediator into
its sandbox (it falls back when no answer comes), and the doctor runs it
for the mediator's hardening line.

    python3 preprocessor/mediator_ping.py [--timeout S]   exit 0 when answered

Run as the owner. It writes one request file in the resident's queue, with
the resident's access, and removes it again when no answer comes.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

TIMEOUT_S = 20
REQUEST = {"tool": "mediator", "verb": "ping", "argv": []}

# Run as the resident with `python3 -I -c`. argv[1]: {"queue", "timeout"}.
PROGRAM = r'''
import json, os, sys, time, uuid
spec = json.loads(sys.argv[1])
queue = spec["queue"]
rid = "%d-ping-%s" % (int(time.time() * 1000), uuid.uuid4().hex[:12])
tmp = os.path.join(queue, ".req-%s.tmp" % rid)
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
with os.fdopen(fd, "w") as f:
    json.dump(dict(spec["request"], ts=time.time(), run_id=""), f)
os.chmod(tmp, 0o640)
os.replace(tmp, os.path.join(queue, "req-%s.json" % rid))
resp = os.path.join(queue, "resp-%s.json" % rid)
deadline = time.time() + float(spec["timeout"])
while time.time() < deadline:
    try:
        fd = os.open(resp, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as f:
            d = json.load(f)
    except (OSError, ValueError):
        time.sleep(0.2)
        continue
    os.unlink(resp)
    print(json.dumps({"answered": True, "rc": int(d.get("rc", 0))}))
    sys.exit(0)
try:
    os.unlink(os.path.join(queue, "req-%s.json" % rid))
except FileNotFoundError:
    pass
print(json.dumps({"answered": False}))
'''


def ping(timeout: float = TIMEOUT_S, runner=None) -> tuple[bool, str]:
    """(answered, what happened in one line)."""
    import mail_mediation as mm
    import resident_io as rio
    spec = {"queue": os.path.realpath(mm.QUEUE), "timeout": timeout, "request": REQUEST}
    argv = [rio._resident_python(), "-I", "-c", PROGRAM, json.dumps(spec, separators=(",", ":"))]
    if runner is None:
        if not rio._policy_allows(argv):
            return False, "the sudo policy does not let you run the request as the resident"
        runner = lambda a: subprocess.run([rio._sudo(), "-n", "-u", rio.RESIDENT_USER] + a,  # noqa: E731
                                          capture_output=True, text=True, timeout=timeout + 15, cwd="/")
    try:
        p = runner(argv)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"the request did not run ({type(e).__name__})"
    try:
        d = json.loads((p.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, f"the request gave no answer it could read (exit {p.returncode})"
    if d.get("answered"):
        return True, f"the mediator answered a request within {int(timeout)} s"
    return False, f"the mediator did not answer a request within {int(timeout)} s"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="one request through the mail mediator, as the resident")
    ap.add_argument("--timeout", type=float, default=TIMEOUT_S)
    a = ap.parse_args(argv)
    ok, line = ping(a.timeout)
    print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
