#!/usr/bin/env python3
"""A message's files, fetched and read as the resident.

No document parser runs where the mail token is (docs/security-model.md, "Mail
attachments"). A verb here runs in the caller's own process, the
resident's under mail mediation, and fetches each file through the
provider's own mediated reads: a listing, then `download-attachment` into
a folder of its own under READ_DROP in the EA state folder, which the
mediator stages and delivers like any download, and where the keep
levels refuse a kept message's files (mail_privacy.release_precheck). The
file is read here, and the folder goes whatever the outcome. The caller
names no output path.

    graph_actions.py scan-attachments --message-id <id>

The hints of a message's PDF attachments (submission addresses, deadlines,
required documents, portals): the first three PDFs of 2 MB or less, read
with pdf_utils as the owner-side scan reads them (scan_pdf_attachments).
The answer is the hints, or {"result": "no actionable info found in PDF
attachments"}; a refusal of the gate comes back as the mediator gave it
(exit 2, its message on stderr). Outlook; on Gmail, list-attachments,
download-attachment and doc_text.py (mail_routes.py).

`mail_actions.py read-attachment` fetches its one document the same way
(tool_call, drop_name, READ_DROP).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import owner_trust as _owner_trust  # noqa: E402

EA_DIR = _owner_trust.ea_dir()
READ_DROP = "attachment-reads"
DROP_MODE = 0o2770
CALL_TIMEOUT_S = 180
# The verbs graph_actions.py runs here, in the caller's process, before
# its mail client module loads (no forward to the mediator).
LOCAL_VERBS = ("scan-attachments",)
NOTHING = {"result": "no actionable info found in PDF attachments"}
# The mediator's exit status for a refused request (a gate, a path).
REFUSED_RC = 2
OWNER_REFUSAL = ("{verb} parses a sender's file, so it runs as the resident and never in an "
                 "owner process: save the file with download-attachment and read it with doc_text.py")


def tool_call(script: str, argv: list[str]):
    """One call of a provider CLI beside this file, in a child process:
    under mail mediation the child forwards it to the mediator as it
    forwards any of its reads. (exit code, its JSON or {"error": text})."""
    try:
        proc = subprocess.run([sys.executable, str(Path(__file__).resolve().parent / script), *argv],
                              capture_output=True, text=True, timeout=CALL_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return 3, {"error": f"{script} {argv[0]} gave no answer in {CALL_TIMEOUT_S} s"}
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if out:
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        # A delivery the mediator refused answers with the child's own JSON
        # and says why on stderr only.
        if data is not None and not (proc.returncode and err and isinstance(data, dict)
                                     and not data.get("error")):
            return proc.returncode, data
    msg = ""
    for chunk in (err, err.splitlines()[-1] if err else ""):
        try:
            e = json.loads(chunk)
        except ValueError:
            continue
        if isinstance(e, dict):
            msg = str(e.get("message") or e.get("error") or "")
            break
    return proc.returncode or 1, {"error": msg or (out or err)[-300:] or f"exit {proc.returncode}"}


def error_of(data, default: str) -> str:
    if isinstance(data, dict) and data.get("error"):
        return str(data["error"])[:300]
    return default


def drop_name(name: str) -> str:
    """The attachment's file name, safe as one path part; its suffix
    picks doc_text's reader."""
    p = Path(Path(str(name or "")).name)
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", p.stem).strip("-.")[:80] or "attachment"
    return stem + re.sub(r"[^A-Za-z0-9.]+", "", p.suffix)[:10].lower()


def drop_base(ea_dir: Path | None = None) -> Path:
    """READ_DROP in the EA state folder, named by its resolved path. The
    mediator delivers a download only below one of its roots, as the root
    is written or as its real path, and walks every component below it
    without following a link; a path through a link in the EA tree (the
    owner's ~/.ea is one, and so is macOS's /var) would pass the path
    check and be refused at delivery."""
    return Path(os.path.realpath((ea_dir or EA_DIR).expanduser())) / "state" / READ_DROP


@contextmanager
def drop_folder(ea_dir: Path | None = None):
    """A folder of this read's own under READ_DROP (2770), removed when
    the read ends, whatever the outcome. It gets its mode as it is made,
    and a failure to make it raises OSError with no folder left."""
    import resident_io
    drop = drop_base(ea_dir) / uuid.uuid4().hex
    try:
        # The mediator writes the file here as the owner, a member of the
        # group, so the folder is group-readable and group-writable: the
        # path check refuses a path it cannot look into, on every Python
        # (mail_mediation.path_place). Others get nothing.
        if not resident_io.make_dir(drop, DROP_MODE):
            raise OSError(f"could not make {drop.name} under {READ_DROP}")
        yield drop
    finally:
        shutil.rmtree(drop, ignore_errors=True)


def owner_process() -> bool:
    """True in an owner process, where no sender's file is parsed. An
    unknown answer counts as owner."""
    try:
        import owner_trust
        return owner_trust.is_owner_process()
    except Exception:
        return True


class Refused(Exception):
    """The gate refused a read: the whole verb ends with its message."""


# ── scan-attachments ──────────────────────────────────────────────────

def _graph_rows(rows) -> list[dict]:
    """get-attachments rows as the Graph attachments pdf_utils reads."""
    return [{"id": r.get("id") or "", "name": r.get("name"), "contentType": r.get("content_type") or "",
             "size": r.get("size") or 0}
            for r in rows if isinstance(r, dict) and (r.get("id") or r.get("name"))]


def scan(message_id: str, call=None) -> dict:
    """The verb's answer: the hints, NOTHING, or {"error"}. Raises Refused
    when the gate refuses the listing or a download."""
    import pdf_utils
    call = call or tool_call
    rc, data = call("graph_actions.py", ["get-attachments", "--message-id", message_id])
    if rc == REFUSED_RC:
        raise Refused(error_of(data, "the listing was refused"))
    if rc or not isinstance(data, list):
        return {"error": "Could not list the attachments: " + error_of(data, f"exit {rc}")}
    rows = _graph_rows(data)
    with drop_folder() as drop:
        n = [0]

        def fetch(att):
            n[0] += 1
            path = drop / f"{n[0]}-{drop_name(att.get('name') or 'attachment.pdf')}"
            pick = (["--attachment-id", att["id"]] if att.get("id")
                    else ["--name-pattern", att.get("name") or ""])
            rc, got = call("graph_actions.py", ["download-attachment", "--message-id", message_id,
                                                *pick, "--output", str(path)])
            if rc == REFUSED_RC:
                raise Refused(error_of(got, "the download was refused"))
            if rc or (isinstance(got, dict) and got.get("error")) or not path.is_file():
                return "not fetched: " + error_of(got, f"exit {rc}")
            try:
                return path.read_bytes()
            finally:
                path.unlink(missing_ok=True)
        hints = pdf_utils.scan_pdf_attachments(rows, fetch)
    return hints or dict(NOTHING)


def main(argv: list[str] | None = None, call=None) -> int:
    """graph_actions.py's LOCAL_VERBS, run here: exit 0 with the answer,
    1 with an error, 2 with the gate's refusal on stderr."""
    ap = argparse.ArgumentParser(prog="graph_actions.py", allow_abbrev=False)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("scan-attachments", allow_abbrev=False,
                       help="The hints of a message's PDF attachments, read as the resident")
    p.add_argument("--message-id", required=True)
    args = ap.parse_args(sys.argv[1:] if argv is None else argv)
    if owner_process():
        print(json.dumps({"error": OWNER_REFUSAL.format(verb=args.command)}))
        return 1
    try:
        out = scan(args.message_id, call=call)
    except Refused as e:
        # As the mediator answers a refused read.
        sys.stderr.write(json.dumps({"status": "error", "message": str(e)}))
        return REFUSED_RC
    print(json.dumps(out) if out == NOTHING else json.dumps(out, indent=2))
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main())
