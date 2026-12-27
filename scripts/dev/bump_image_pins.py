#!/usr/bin/env python3
"""bump_image_pins: newer Claude Code, Codex and supercronic for the Docker image.

    python3 scripts/dev/bump_image_pins.py            # say what is newer; changes nothing
    python3 scripts/dev/bump_image_pins.py --write    # and put it in the Dockerfile

For each program it takes the newest full version that has been out for two
weeks. A version its vendor withdrew, or has not made the current one yet, is
left alone, and so is a pin that is ahead. For Claude Code the version is also
in the vendor's list of stable versions, which passes over releases with major
regressions. The checksums come from the vendor:

    Claude Code   the release manifest at downloads.claude.ai, with the
                  vendor's signature checked (this needs gpg)
    Codex         the digests of the npm packages in the vendor's GitHub release
    supercronic   the digests of the programs in the vendor's GitHub release

Then it downloads each file that the Dockerfile downloads, for both
processors, and compares. When an answer is missing, a sum differs or a file
in a GitHub release is newer than two weeks, it says so, exits 1 and writes
nothing.

It prints one Markdown line for each program that moves, and nothing when all
are current. .github/workflows/image-pins.yml runs it once a month and opens a
pull request (docs/docker.md, "Upgrade").
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

DOCKERFILE = Path(__file__).resolve().parent.parent.parent / "Dockerfile"
MIN_AGE = dt.timedelta(days=14)
GITHUB = "https://api.github.com/repos/"
CLAUDE = "https://downloads.claude.ai/"
# The key that signs Claude Code's manifests (https://code.claude.com/docs/en/setup).
CLAUDE_KEY = "31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE"


class Refused(Exception):
    """A vendor's answer that cannot be used; the message is for a person."""


def _open(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "tacitus-image-pins"})
    token = os.environ.get("GH_TOKEN")
    if token and url.startswith(GITHUB):
        # Unredirected: the token goes to api.github.com and nowhere else.
        req.add_unredirected_header("Authorization", f"Bearer {token}")
    return urllib.request.urlopen(req, timeout=120)


def get_text(url: str, signed: bool = False) -> str:
    """What the address answers; `signed` checks Claude Code's signature on it."""
    with _open(url) as r:
        body = r.read()
    if signed:
        with _open(url + ".sig") as sig, _open(CLAUDE + "keys/claude-code.asc") as key:
            check_signature(body, sig.read(), key.read())
    return body.decode()


def check_signature(body: bytes, sig: bytes, key: bytes, fingerprint: str = CLAUDE_KEY) -> None:
    with tempfile.TemporaryDirectory() as home:
        for name, data in (("body", body), ("sig", sig), ("key", key)):
            Path(home, name).write_bytes(data)
        gpg = ["gpg", "--homedir", home, "--batch", "--no-autostart"]
        subprocess.run([*gpg, "--import", f"{home}/key"], capture_output=True)
        ran = subprocess.run([*gpg, "--status-fd", "1", "--verify", f"{home}/sig", f"{home}/body"],
                             capture_output=True, text=True)
    # For a revoked key gpg answers VALIDSIG and exit 0 too, but no GOODSIG.
    if not (re.search(r"^\[GNUPG:\] GOODSIG ", ran.stdout, re.M)
            and re.search(rf"^\[GNUPG:\] VALIDSIG .* {fingerprint}$", ran.stdout, re.M)):
        raise Refused("the manifest does not have the vendor's signature")


def sha256_of(url: str) -> str:
    h = hashlib.sha256()
    with _open(url) as r:
        while block := r.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def number(version: str) -> tuple:
    return tuple(int(n) for n in version.lstrip("v").split("."))


def moment(stamp: str) -> dt.datetime:
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def npm_versions(get, package: str, tag: str) -> dict:
    """{version: when it came out}, up to the version the vendor's tag names."""
    doc = json.loads(get(f"https://registry.npmjs.org/{package}"))
    top = number(doc["dist-tags"][tag])
    return {v: doc["time"][v] for v, about in doc["versions"].items()
            if re.fullmatch(r"\d+\.\d+\.\d+", v) and not about.get("deprecated") and number(v) <= top}


def claude_versions(get) -> dict:
    """The versions that are in the vendor's list of stable ones too."""
    index = get(CLAUDE + "claude-code/apt/stable/dists/stable/main/binary-amd64/Packages")
    stable = set(re.findall(r"^Version: (\S+)-1$", index, re.M))
    if not stable:
        raise Refused("the vendor's list of stable versions names none")
    return {v: out for v, out in npm_versions(get, "@anthropic-ai/claude-code", "stable").items() if v in stable}


def claude_sums(get, v: str, now: dt.datetime) -> dict:
    doc = json.loads(get(f"{CLAUDE}claude-code-releases/{v}/manifest.json", signed=True))
    if doc["version"] != v:
        raise Refused(f"the manifest is for {doc['version']}, not {v}")
    return {arch: doc["platforms"][p]["checksum"] for arch, p in (("X64", "linux-x64"), ("ARM64", "linux-arm64"))}


def github_versions(get, repo: str) -> dict:
    return {r["tag_name"]: r["published_at"] for r in json.loads(get(f"{GITHUB}{repo}/releases"))
            if re.fullmatch(r"v\d+\.\d+\.\d+", r["tag_name"]) and not (r["draft"] or r["prerelease"])}


def github_sums(get, repo: str, tag: str, now: dt.datetime, x64: str, arm64: str) -> dict:
    files = {a["name"]: a for a in json.loads(get(f"{GITHUB}{repo}/releases/tags/{tag}"))["assets"]}
    for name in (x64, arm64):
        # A file can be replaced under an old release, and its digest changes with it.
        if now - moment(files[name]["updated_at"]) < MIN_AGE:
            raise Refused(f"{name} changed on {files[name]['updated_at']}, less than two weeks ago")
    return {arch: (files[name]["digest"] or "").removeprefix("sha256:")
            for arch, name in (("X64", x64), ("ARM64", arm64))}


# The name, the start of its ARG names, its versions, its sums, the file the
# Dockerfile downloads with each processor's word in it, and what changed.
PROGRAMS = (
    ("Claude Code", "CLAUDE_CODE",
     claude_versions,
     claude_sums,
     CLAUDE + "claude-code-releases/{v}/{p}/claude", {"X64": "linux-x64", "ARM64": "linux-arm64"},
     "https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md"),
    ("Codex", "CODEX",
     lambda get: npm_versions(get, "@openai/codex", "latest"),
     lambda get, v, now: github_sums(get, "openai/codex", f"rust-v{v}", now,
                                f"codex-npm-linux-x64-{v}.tgz", f"codex-npm-linux-arm64-{v}.tgz"),
     "https://registry.npmjs.org/@openai/codex/-/codex-{v}-{p}.tgz", {"X64": "linux-x64", "ARM64": "linux-arm64"},
     "https://github.com/openai/codex/releases/tag/rust-v{v}"),
    ("supercronic", "SUPERCRONIC",
     lambda get: github_versions(get, "aptible/supercronic"),
     lambda get, v, now: github_sums(get, "aptible/supercronic", v, now,
                                     "supercronic-linux-amd64", "supercronic-linux-arm64"),
     "https://github.com/aptible/supercronic/releases/download/{v}/supercronic-linux-{p}",
     {"X64": "amd64", "ARM64": "arm64"},
     "https://github.com/aptible/supercronic/releases/tag/{v}"),
)


def set_arg(text: str, name: str, value: str) -> str:
    text, n = re.subn(rf"^ARG {name}=.*$", f"ARG {name}={value}", text, flags=re.M)
    if n != 1:
        raise Refused(f"the Dockerfile has {n} lines for {name}, not one")
    return text


def bump(text: str, now: dt.datetime, get=get_text, digest=sha256_of) -> tuple[str, list]:
    """The Dockerfile's text with the newer pins, and a line for each one."""
    lines = []
    for name, prefix, versions, sums, url, words, notes in PROGRAMS:
        try:
            pinned = re.search(rf"^ARG {prefix}_VERSION=(\S+)$", text, re.M).group(1)
            out = {v: moment(stamp) for v, stamp in versions(get).items()}
            version = max((v for v, when in out.items() if now - when >= MIN_AGE), key=number, default=pinned)
            if number(version) <= number(pinned):
                continue
            text = set_arg(text, f"{prefix}_VERSION", version)
            for arch, stated in sums(get, version, now).items():
                if not re.fullmatch(r"[0-9a-f]{64}", stated):
                    raise Refused(f"the vendor's checksum for {arch} is not a SHA-256: {stated!r}")
                if digest(url.format(v=version, p=words[arch])) != stated:
                    raise Refused(f"the download for {arch} does not have the vendor's checksum")
                text = set_arg(text, f"{prefix}_SHA256_{arch}", stated)
        except (Refused, OSError, http.client.HTTPException, ValueError, LookupError, AttributeError, TypeError) as e:
            raise Refused(f"{name}: {type(e).__name__}: {e}") from e
        lines.append(f"- {name} {pinned} to {version}, out since {out[version]:%Y-%m-%d}"
                     f" ([what changed]({notes.format(v=version)}))")
    return text, lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="write the newer pins into the Dockerfile")
    args = ap.parse_args(argv)
    try:
        text, lines = bump(DOCKERFILE.read_text(), dt.datetime.now(dt.timezone.utc))
    except Refused as e:
        print(f"nothing is changed. {e}", file=sys.stderr)
        return 1
    if lines:
        print("\n".join(lines))
        if args.write:
            DOCKERFILE.write_text(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
