#!/usr/bin/env python3
"""The record of the ready-built Mac app, for GitHub and for a developer.

.github/workflows/mac-helper.yml builds Tacitus.app once for each source
(docs/macos-native-accounts.md, "The helper", "The build on GitHub").
`deploy/macos/tacitus-native/helper.json` names the build a release brings;
scripts/native_app.py reads it on a Mac and has its form.

    due                    in the workflow: is a build of this source missing?
    make APP_JSON SOURCE   in the workflow: the record of a build
    fetch RELEASE          on a developer's machine: write helper.json from a
                           mac-helper-... release, for a pull request
    check                  in CI: is the recorded app one that the workflow
                           built on GitHub from a commit of main?
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("native_app", ROOT / "scripts" / "native_app.py")
native_app = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(native_app)

WORKFLOW = f"{native_app.REPO}/.github/workflows/mac-helper.yml"


class Refused(Exception):
    pass


def git(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)


def source_at(commit: str) -> str:
    """git's id of the app's source folder at a commit: the same files give
    the same id at any commit."""
    r = git("rev-parse", "--verify", f"{commit}:{native_app.APP_SOURCE}")
    if r.returncode != 0:
        raise Refused(f"{commit} has no {native_app.APP_SOURCE}")
    return r.stdout.strip()


def due() -> dict:
    """The source at HEAD, the name of its release, and whether it still has
    to be built. A source is built once: another build of the same source by
    a newer compiler is another app to macOS, and a Mac that takes it asks
    its owner for every permission again."""
    source = source_at("HEAD")
    release = native_app.release_name(source)
    record = native_app.read_record(ROOT)
    build = not record or record["source"] != source
    if build:
        r = git("ls-remote", "--exit-code", "origin", f"refs/tags/{release}")
        if r.returncode not in (0, 2):
            raise Refused(f"git ls-remote did not answer: {r.stderr.strip()[-300:]}")
        build = r.returncode == 2
    return {"source": source, "release": release, "build": build}


def make(app_json: Path, source: str) -> dict:
    app = json.loads(Path(app_json).read_text())
    return native_app.parse_record(json.dumps({
        "release": native_app.release_name(source), "sha256": app["sha256"], "size": app["size"],
        "cdhash": app["code_hashes"], "source": source}))


def text(record: dict) -> str:
    return json.dumps(record, indent=1) + "\n"


def fetch(release: str) -> dict:
    """The record a release carries, when its own app is the one it names."""
    with tempfile.TemporaryDirectory() as tmp:
        doc, packed = Path(tmp) / "helper.json", Path(tmp) / native_app.ASSET
        native_app.fetch(release, doc, name="helper.json", limit=4096)
        record = native_app.parse_record(doc.read_text())
        if record["release"] != release:
            raise Refused(f"the record in {release} names {record['release']}")
        native_app.fetch(release, packed, limit=record["size"])
        native_app.check_file(packed, record)
    return record


def check(main: str = "origin/main") -> str:
    record = native_app.read_record(ROOT)
    if record is None:
        return "this tree has no record of the Mac app"
    with tempfile.TemporaryDirectory() as tmp:
        packed = Path(tmp) / native_app.ASSET
        native_app.fetch(record["release"], packed, limit=record["size"])
        native_app.check_file(packed, record)
        r = subprocess.run(["gh", "attestation", "verify", str(packed), "--repo", native_app.REPO,
                            "--signer-workflow", WORKFLOW, "--source-ref", "refs/heads/main",
                            "--deny-self-hosted-runners", "--format", "json"], capture_output=True, text=True)
    if r.returncode != 0:
        raise Refused(f"GitHub does not say that the workflow built this app: {r.stderr.strip()[-400:]}")
    commits = {found["verificationResult"]["signature"]["certificate"]["sourceRepositoryDigest"]
               for found in json.loads(r.stdout)}
    for commit in commits:
        if git("merge-base", "--is-ancestor", commit, main).returncode == 0 \
                and source_at(commit) == record["source"]:
            return f"{record['release']} was built by the workflow from {commit}, a commit of main"
    raise Refused(f"the app was built from {', '.join(sorted(commits)) or 'no commit'}, which is not a commit "
                  "of main with the source this record names")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("due")
    p = sub.add_parser("make")
    p.add_argument("app_json", type=Path)
    p.add_argument("source")
    sub.add_parser("fetch").add_argument("release")
    sub.add_parser("check")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "due":
            for key, value in due().items():
                print(f"{key}={str(value).lower()}")
        elif a.cmd == "make":
            print(text(make(a.app_json, a.source)), end="")
        elif a.cmd == "fetch":
            (ROOT / native_app.RECORD_PATH).write_text(text(fetch(a.release)))
            print(f"wrote {native_app.RECORD_PATH}")
        else:
            print(check())
    except (Refused, native_app.AppError, OSError, ValueError, KeyError) as e:
        print(f"mac_helper_record.py: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
