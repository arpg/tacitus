#!/usr/bin/env python3
"""Install signed Tacitus releases: fetch, verify, stage, swap, restart, check.

The design is docs/updates.md. In short: every green push to main is a
release tag vX.Y.Z signed in CI with an SSH key whose public half is
.release-key.pub, pinned on each install in the owner-private update.json
(never read from a release); this script, run hourly as the owner,
installs the newest signed release on main and on the install's channel
into /opt/ea-system.releases/<tag>,
switches the link /opt/ea-system points through, restarts the services
whose in-memory code changed once nothing is running, and switches back
when they do not come up healthy.

    update.py status [--json]            what is installed and what the channel offers
    update.py check [--json]             fetch the tags, verify, say whether an update is due
    update.py apply [--tag vX.Y.Z] [--dry-run]
    update.py run [--jitter SECONDS]     the timer's entry: apply on the channel, quiet when current
    update.py restart                    restart the services, once idle
    update.py verify                     the health gate on what runs now
    update.py rollback                   switch back to the previous release
    update.py channel                    the effective channel (the root step reads it)
    update.py layout --owner NAME [--seed DIR]          root, once: the release layout,
                                         and the release key pinned in update.json
    update.py next-version [--head SHA] [--main REF] [--github-repo OWNER/NAME]
                                         CI: the next tag, or nothing
    update.py allowed-signers --key FILE                CI and cut-tag.sh
    update.py verify-tag --repo DIR --tag vX.Y.Z [--key FILE]
    update.py relay [--dry-run]          the relay host's updater (root)

Standard library and git only, and pip for one step: a release that needs
a Python package the interpreter lacks gets it from the release's signed
pinned list, installed into the release's own folder before the switch
(scripts/pinned_packages.py, docs/updates.md "New packages"). It never
runs as the EA user; `layout` and `relay` run as root, everything else as
the owner.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import random
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
TREE = HERE.parent
sys.path.insert(0, str(TREE / "preprocessor"))
import update_status as us  # noqa: E402

REPO_URL = "https://github.com/arpg/tacitus.git"
PRINCIPAL = "tacitus-release"
KEY_FILE = ".release-key.pub"
# The one key type a release key may be; git must say it verified one.
KEY_TYPE = "ssh-ed25519"
STABLE_REF = "refs/tags/channels/stable"
# main of the configured repository, fetched beside the tags: a release is
# a signed tag on a commit in its history (on_main).
MAIN_REF = "refs/remotes/origin/main"
FETCH_REFSPECS = ("+refs/tags/v*:refs/tags/v*", "+refs/tags/channels/*:refs/tags/channels/*",
                  f"+refs/heads/main:{MAIN_REF}")
# The trust root, pinned outside every release tree: `release_key` in the
# owner-private update.json (the key lines, or the path of a file that
# holds them), and the relay's copy in its state directory.
PIN_KEY = "release_key"
RELAY_PIN_FILE = "release-key.pub"
# Every update restarts both services. Each resolves its own path when it
# starts (Path(__file__).resolve()), so it keeps reading the release it
# started from: skills and CLAUDE.md included, not only the code it holds
# in memory. A restart moves it to the new release, and only then is the
# old one safe to delete.
ROLES = ("bot", "mediator")
# The owner's long-running user units. Both run preprocessor/ from the live
# tree (deploy/enable-tool-gateway.sh, deploy/enable-dashboard.sh), so they
# too keep the release they started from until they restart. Neither is
# part of the health gate: a failed restart is one warning. A Mac has the
# gateway alone (deploy/macos/tool-gateway.sh).
USER_UNITS = ("ea-tool-gateway", "ea-dashboard")
IDLE_WAIT_S = 600
IDLE_POLL_S = 5
GATE_S = 60
GATE_POLL_S = 3
# The service must hold one main process this long, with every marker seen.
GATE_STABLE_S = 10
KEEP_RELEASES = 3
# Health markers in the bot's log (ea-chat-bot.py, botcore/botcore/chat/).
START_RE = re.compile(r"EA chat bot starting")
FRONTEND_RE = re.compile(r"Bot user ID: \S|web chat serving on ")
WEB_RE = re.compile(r"web chat serving on ")
BAD_RE = re.compile(r"Traceback \(most recent call last\)|chat frontend refused to start|"
                    r"chat frontend did not start|\bCRITICAL\b")
# Lanes the bot runs for the owner that a restart would cut short; the
# deploy hook counts the same ones.
IDLE_LANES = ("resident", "deferred")
RELAY_BASE = Path("/opt/tacitus-relay")
RELAY_STATE = Path("/var/lib/tacitus-relay")
RELAY_CHANNEL_FILE = Path("/etc/tacitus-relay/update-channel")
RELAY_HEALTH = "http://127.0.0.1:8471/healthz"
# The Python packages a release may bring (docs/updates.md, "New
# packages"): its signed pinned list, and `packages` in the owner-private
# update.json, "install" (the default) or "off".
PINNED_FILE = "requirements-pinned.txt"
PACKAGE_SETTINGS = ("install", "off")
# The assistant account's folder of a release (install_resident) gets this
# long, apart from the owner's budget: the two, the idle wait and the
# health gate stay inside the timer unit's TimeoutStartSec.
RESIDENT_BUDGET_S = 300


class UpdateError(Exception):
    pass


class VerifyError(UpdateError):
    pass


def say(msg: str) -> None:
    print(f"[update] {msg}", flush=True)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── git ──────────────────────────────────────────────────────────────

def _git_env() -> dict:
    """This environment without git's repository variables (a hook or a
    caller's GIT_DIR would point every command at another repository), with
    no terminal prompt and messages in English."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C", LANG="C")
    return env


def git(repo: Path, *args: str, check: bool = True, timeout: float = 120,
        stdout=subprocess.PIPE) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", "-C", str(repo), *args], stdout=stdout, stderr=subprocess.PIPE,
                       text=True, timeout=timeout, env=_git_env())
    if check and r.returncode != 0:
        raise UpdateError(f"git {args[0]} failed: {(r.stderr or '').strip()[:300]}")
    return r


def git_out(repo: Path, *args: str) -> str:
    return git(repo, *args).stdout.strip()


def release_tags(repo: Path, merged: str | None = None) -> list[str]:
    """The vX.Y.Z tags, newest first (optionally only those merged into
    `merged`)."""
    args = ["tag", "--list", "v*"] + (["--merged", merged] if merged else [])
    tags = [t for t in git_out(repo, *args).splitlines() if us.version_key(t)]
    return sorted(tags, key=us.version_key, reverse=True)


def fetch_tags(cache: Path, url: str) -> None:
    """The release tags, the channel pointers and main (as MAIN_REF) into
    the owner's bare cache. Forced, so a moved channels/ tag follows;
    pruned, so a deleted release is not offered."""
    if not (cache / "HEAD").exists():
        cache.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", str(cache)], check=True,
                       env=_git_env(), capture_output=True)
    git(cache, "fetch", "--quiet", "--force", "--prune", "--no-tags", url, *FETCH_REFSPECS,
        timeout=600)


# ── signatures ───────────────────────────────────────────────────────

def release_keys(key_text: str) -> list[tuple[str, str]]:
    """The (type, base64) pairs of a .release-key.pub text: one key per line,
    comments and blank lines skipped. Every key is ssh-ed25519; any other
    line is refused."""
    out = []
    for raw in key_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2 or not re.fullmatch(r"(ssh|ecdsa|sk)-[a-z0-9@.-]+", parts[0]) \
                or not re.fullmatch(r"[A-Za-z0-9+/]{40,}={0,3}", parts[1]):
            raise VerifyError(f"{KEY_FILE}: not an SSH public key line: {line[:40]}")
        if parts[0] != KEY_TYPE:
            raise VerifyError(f"{KEY_FILE}: a {parts[0]} key; a release key is {KEY_TYPE}")
        out.append((parts[0], parts[1]))
    if not out:
        raise VerifyError(f"{KEY_FILE} holds no key")
    return out


def allowed_signers(key_text: str) -> str:
    """An allowed-signers file from .release-key.pub: each key line becomes
    `tacitus-release namespaces="git" ssh-ed25519 <key>`."""
    return "".join(f'{PRINCIPAL} namespaces="git" {kind} {b64}\n'
                   for kind, b64 in release_keys(key_text))


def write_signers_text(key_text: str, dest: Path) -> Path:
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(allowed_signers(key_text))
    os.replace(tmp, dest)
    return dest


def write_signers(key_file: Path, dest: Path) -> Path:
    try:
        text = key_file.read_text()
    except OSError:
        raise VerifyError(f"no {KEY_FILE} at {key_file}: nothing can be verified")
    return write_signers_text(text, dest)


def verify_tag(repo: Path, tag: str, signers: Path) -> str:
    """The full commit `tag` names, once it proves to be a release signed
    by a key in `signers`: an annotated tag whose own name is `tag`, with
    an SSH signature that git verifies for the release principal with an
    ED25519 key."""
    if not us.version_key(tag):
        raise VerifyError(f"{tag} is not a release tag name (vX.Y.Z)")
    ref = f"refs/tags/{tag}"
    kind = git(repo, "cat-file", "-t", ref, check=False).stdout.strip()
    if kind != "tag":
        raise VerifyError(f"{tag} is not an annotated tag ({kind or 'missing'})")
    body = git_out(repo, "cat-file", "tag", ref)
    header, _, rest = body.partition("\n\n")
    fields = dict(line.split(" ", 1) for line in header.splitlines() if " " in line)
    if fields.get("tag") != tag:
        raise VerifyError(f"{tag} holds the tag object of {fields.get('tag')!r}")
    if fields.get("type") != "commit":
        raise VerifyError(f"{tag} does not name a commit")
    if "-----BEGIN SSH SIGNATURE-----" not in rest or "-----BEGIN PGP" in rest:
        raise VerifyError(f"{tag} carries no SSH signature")
    r = git(repo, "-c", f"gpg.ssh.allowedSignersFile={signers}", "-c", "gpg.ssh.program=ssh-keygen",
            "verify-tag", ref, check=False)
    said = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or f'Good "git" signature for {PRINCIPAL}' not in said:
        raise VerifyError(f"{tag}: signature not from the release key "
                          f"({said.strip().splitlines()[-1][:120] if said.strip() else 'no output'})")
    if f'Good "git" signature for {PRINCIPAL} with ED25519 key' not in said:
        raise VerifyError(f"{tag}: not signed with an ED25519 key")
    return git_out(repo, "rev-parse", f"{ref}^{{commit}}")


class KeyChangeError(VerifyError):
    """A signed release whose .release-key.pub names a key the pinned trust
    root does not hold."""

    def __init__(self, tag: str, msg: str):
        super().__init__(msg)
        self.tag = tag


def on_main(repo: Path, commit: str, main: str = MAIN_REF) -> bool:
    """True when `commit` is in the history of `main` (the configured
    repository's main, fetched as MAIN_REF)."""
    if git(repo, "rev-parse", "-q", "--verify", f"{main}^{{commit}}", check=False).returncode != 0:
        return False
    return git(repo, "merge-base", "--is-ancestor", commit, main, check=False).returncode == 0


def tree_keys(repo: Path, commit: str) -> set[tuple[str, str]] | None:
    """The keys in `commit`'s .release-key.pub; None when it has none or
    the file is not a key list."""
    r = git(repo, "show", f"{commit}:{KEY_FILE}", check=False)
    if r.returncode != 0:
        return None
    try:
        return set(release_keys(r.stdout))
    except VerifyError:
        return None


def verify_release(repo: Path, tag: str, signers: Path, *, main: str | None = MAIN_REF,
                   keys: set | None = None) -> str:
    """verify_tag, and the tagged commit is in main's history (with `main`
    set), and, with `keys` (the pinned trust root), the release's own
    .release-key.pub names no key outside it. The commit, else
    VerifyError (KeyChangeError for the last)."""
    commit = verify_tag(repo, tag, signers)
    if main and not on_main(repo, commit, main):
        raise VerifyError(f"{tag} names {commit[:12]}, which is not in the history of main")
    if keys is not None:
        theirs = tree_keys(repo, commit)
        if theirs is None or not theirs <= keys:
            raise KeyChangeError(tag, f"{tag} changes {KEY_FILE}; it installs once the owner puts "
                                      f"the new key in update.json (docs/updates.md, Supply chain)")
    return commit


def channel_candidates(repo: Path, channel: str) -> list[str]:
    """The tags a channel offers, newest first. latest: every vX.Y.Z tag.
    stable: the vX.Y.Z tags at the commit channels/stable points to (the
    pointer is not signed; it only chooses among signed releases)."""
    if channel == "latest":
        return release_tags(repo)
    if channel == "stable":
        r = git(repo, "rev-parse", "-q", "--verify", f"{STABLE_REF}^{{commit}}", check=False)
        if r.returncode != 0:
            return []
        at = git_out(repo, "tag", "--points-at", r.stdout.strip(), "--list", "v*").splitlines()
        return sorted([t for t in at if us.version_key(t)], key=us.version_key, reverse=True)
    return []


def pick(repo: Path, channel: str, signers: Path, installed: str = "",
         held: str = "", *, main: str | None = MAIN_REF, keys: set | None = None,
         refused: list | None = None) -> tuple[str, str, list[str]] | None:
    """(tag, commit, notes) for the newest signed release on the channel
    that is newer than `installed` and is not `held`, else None. A tag that
    fails verify_release is skipped with a note (and its error appended to
    `refused`), never installed."""
    notes: list[str] = []
    floor = us.version_key(installed)
    for tag in channel_candidates(repo, channel):
        if floor is not None and us.version_key(tag) <= floor:
            break
        if tag == held:
            notes.append(f"{tag} is held back")
            continue
        try:
            return tag, verify_release(repo, tag, signers, main=main, keys=keys), notes
        except VerifyError as e:
            notes.append(str(e))
            if refused is not None:
                refused.append(e)
    return None


def newest_signed(repo: Path, channel: str, signers: Path, *, main: str | None = MAIN_REF,
                  keys: set | None = None) -> str:
    for tag in channel_candidates(repo, channel):
        try:
            verify_release(repo, tag, signers, main=main, keys=keys)
            return tag
        except VerifyError:
            continue
    return ""


# ── the trust root ───────────────────────────────────────────────────

def _read_key_file(path: Path, uid: int) -> str:
    """The key file a pin names: a regular file reached with no link at its
    last name, owned by `uid` or root and writable by no one else."""
    try:
        fd = os.open(str(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError as e:
        raise VerifyError(f"update.json names {path} as the release key: {e.strerror}")
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (uid, 0) or st.st_mode & 0o022 \
                or st.st_size > 65536:
            raise VerifyError(f"update.json names {path} as the release key, which is not a file "
                              "of this user or root that no one else can write")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            return fh.read().decode("utf-8", "replace")
    finally:
        os.close(fd)


def _pin_doc(private: Path, uid: int) -> dict:
    """update.json as the owner `uid` keeps it: {} when there is none, the
    object when it passes the owner checks; VerifyError when one is there
    and refused, since the pin in it cannot be read."""
    path = private / "update.json"
    if not (path.exists() or path.is_symlink()):
        return {}
    doc = us.read_owner_json(path, uid=uid)
    if doc is None:
        raise VerifyError(f"{path} is refused (not a JSON object of the owner that no one else "
                          "can write): the release key it pins cannot be read")
    return doc


def pinned_key(private: Path, uid: int | None = None) -> str | None:
    """The trust root update.json pins under `release_key`: key lines (a
    string or a list of strings) or the absolute path of a file that holds
    them. None when it pins none; VerifyError when the pin is unusable."""
    uid = os.geteuid() if uid is None else uid
    val = (_pin_doc(private, uid) or {}).get(PIN_KEY)
    if val in (None, "", []):
        return None
    if isinstance(val, list) and all(isinstance(v, str) for v in val):
        text = "\n".join(val)
    elif isinstance(val, str) and val.strip().startswith("/"):
        text = _read_key_file(Path(val.strip()), uid)
    elif isinstance(val, str):
        text = val
    else:
        raise VerifyError(f"update.json: {PIN_KEY} is neither key lines nor a file path")
    release_keys(text)
    return text


def pin_key(private: Path, key_text: str, *, uid: int | None = None, gid: int | None = None) -> bool:
    """Write the keys of `key_text` into update.json as `release_key` when
    it pins none, keeping the file's other settings; True when written.
    Never replaces a pin. `uid`/`gid` (root's layout step) own the file and
    a private directory made for it."""
    uid = os.geteuid() if uid is None else uid
    doc = _pin_doc(private, uid)
    if doc.get(PIN_KEY) not in (None, "", []):
        return False
    keys = release_keys(key_text)
    doc = dict(doc, **{PIN_KEY: [f"{kind} {b64}" for kind, b64 in keys]})
    root = os.geteuid() == 0
    if not private.is_dir():
        private.mkdir(mode=0o700, parents=True)
        if root:
            dfd = os.open(str(private), os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0))
            try:
                os.fchown(dfd, uid, -1 if gid is None else gid)
            finally:
                os.close(dfd)
    fd, tmp = tempfile.mkstemp(dir=str(private), prefix=".update.json.")
    try:
        # Mode and owner on the descriptor, so no name in the owner's
        # directory is followed while root holds it.
        os.fchmod(fd, 0o600)
        if root:
            os.fchown(fd, uid, -1 if gid is None else gid)
        with os.fdopen(fd, "w") as fh:
            json.dump(doc, fh, indent=1, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, private / "update.json")
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return True


def trust_root(paths: "Paths") -> str:
    """The key text releases verify against: the pin in update.json. An
    install that pins none yet (one made before the pin) pins the
    installed release's .release-key.pub now, once; after that no release
    changes it."""
    text = pinned_key(paths.private)
    if text is not None:
        return text
    key_file = paths.live / KEY_FILE
    try:
        text = key_file.read_text()
    except OSError:
        raise VerifyError(f"no {KEY_FILE} at {key_file} and no {PIN_KEY} in update.json: "
                          "nothing can be verified")
    if pin_key(paths.private, text):
        say(f"pinned the release key of {key_file} in {paths.private / 'update.json'} (first use)")
    return text


# ── versions for CI ──────────────────────────────────────────────────

# A marker stands alone: `#major` or `#minor` as a whole token between
# spaces or line ends, or a footer line `release: major` (`minor`). Text
# that only mentions one (`#minor,`, a quoted `#major`, "release:
# minor|major") raises nothing.
BUMP_MAJOR_RE = re.compile(r"(?<!\S)#major(?!\S)|^release:[ \t]*major[ \t]*$", re.I | re.M)
BUMP_MINOR_RE = re.compile(r"(?<!\S)#minor(?!\S)|^release:[ \t]*minor[ \t]*$", re.I | re.M)


def bump(version: str, messages: str) -> str:
    major, minor, patch = us.version_key(version) or (0, 1, 0)
    if BUMP_MAJOR_RE.search(messages):
        return f"v{major + 1}.0.0"
    if BUMP_MINOR_RE.search(messages):
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


def release_message(repo: Path, head_sha: str, github_repo: str | None = None,
                    fetch=None) -> str:
    """The text the bump markers are read from: the released commit's own
    message and, with `github_repo`, the body of the one pull request that
    commit merged or squashed (through the API; a body that does not come
    counts as empty). Never an older commit's message, so a marker that a
    past message only mentions cannot raise the version."""
    text = git_out(repo, "log", "-1", "--format=%B", head_sha)
    rn = _notes_module() if github_repo else None
    pr = rn.change_of(head_sha, text)["pr"] if rn else None
    if pr is not None:
        try:
            text += "\n\n" + (fetch or rn.fetch_pr_body)(github_repo, pr)
        except Exception as e:
            print(f"[update] next-version: the body of #{pr} did not come ({str(e)[:120]}); "
                  "the commit message alone decides", file=sys.stderr)
    return text


def next_version(repo: Path, head: str = "HEAD", main: str = "HEAD",
                 github_repo: str | None = None, fetch=None) -> str:
    """The tag the release job puts on `head`, or "" when a release already
    contains it (a re-run, or a newer push that finished first). The last
    release is the newest vX.Y.Z tag in `main`'s history; the released
    commit's message, and its pull request's body with `github_repo`, may
    raise the minor or the major number (release_message)."""
    head_sha = git_out(repo, "rev-parse", f"{head}^{{commit}}")
    tags = release_tags(repo, merged=main)
    if not tags:
        return "v0.1.0"
    last = tags[0]
    last_sha = git_out(repo, "rev-parse", f"refs/tags/{last}^{{commit}}")
    if git(repo, "merge-base", "--is-ancestor", head_sha, last_sha, check=False).returncode == 0:
        return ""
    nxt = bump(last, release_message(repo, head_sha, github_repo, fetch))
    if git(repo, "rev-parse", "-q", "--verify", f"refs/tags/{nxt}", check=False).returncode == 0:
        raise UpdateError(f"{nxt} already exists outside {main}'s history; tag by hand")
    return nxt


# ── paths ────────────────────────────────────────────────────────────

class Paths:
    def __init__(self, live: Path | None = None, releases: Path | None = None,
                 private: Path | None = None, ea: Path | None = None,
                 lanes: Path | None | bool = None, repo_url: str | None = None):
        self.live = Path(live) if live else us.live_dir()
        self.releases = Path(releases) if releases else us.releases_dir(self.live)
        self.private = Path(private) if private else us.private_dir()
        self.ea = Path(ea) if ea else us.ea_dir()
        if lanes is None:
            lanes = _eabot_tree()
        self.lanes = Path(lanes) if lanes else None
        self.repo_url = repo_url or self._repo_url()

    def _repo_url(self) -> str:
        doc = us.read_owner_json(self.private / "update.json") or {}
        url = doc.get("repo")
        return url if isinstance(url, str) and url else REPO_URL

    @property
    def dir(self) -> Path:
        return us.update_dir(self.private)

    @property
    def cache(self) -> Path:
        return self.dir / "tacitus.git"

    @property
    def signers(self) -> Path:
        return self.dir / "allowed_signers"

    @property
    def lock(self) -> Path:
        return self.dir / "update.lock"

    @property
    def inflight(self) -> Path:
        return self.private / "bot-inflight.json"

    @property
    def pending(self) -> Path:
        return self.private / "deploy-pending.json"

    @property
    def shared_status(self) -> Path:
        return self.ea / "state" / "update-status.json"


def _eabot_tree() -> Path | None:
    try:
        import pwd
        home = Path(pwd.getpwnam("ea-bot").pw_dir)
    except (ImportError, KeyError):
        return None
    try:
        home = Path(os.path.realpath(home))
    except OSError:
        pass
    return home / "ea-system"


# ── status ───────────────────────────────────────────────────────────

def write_private_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(doc, fh, indent=1, sort_keys=True)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save_status(paths: Paths, doc: dict) -> None:
    """The owner's copy, then the copy the EA reads (written as the EA user
    through resident_io in an owner process; skipped when that fails)."""
    doc = dict(doc, schema=1, written_at=now_iso())
    write_private_json(us.status_file(paths.private), doc)
    try:
        import resident_io
        if paths.shared_status.parent.is_dir():
            resident_io.replace_text(paths.shared_status, json.dumps(doc, indent=1, sort_keys=True) + "\n")
    except Exception as e:
        say(f"could not write {paths.shared_status}: {e}")


def base_status(paths: Paths) -> dict:
    st = us.load_status(paths.private)
    channel, source = us.effective_channel(paths.live, paths.private, paths.ea)
    inst = us.installed(paths.live)
    st.update(channel=channel, channel_source=source, mode=us.tree_kind(paths.live),
              installed=inst["version"], installed_commit=inst["commit"])
    return st


# ── release notes ────────────────────────────────────────────────────

# What the status file keeps of the notes: the changes listed per release
# (the count says how many there were), and the notes of the releases
# installed before, which the briefing reads back to its last post.
NOTES_CHANGES_MAX = 100
NOTES_STEPS_MAX = 20
NOTES_HISTORY = 10


def _notes_module():
    """scripts/release_notes.py beside this file, or None. Loaded by path,
    since `relay` runs this script with -I, which keeps its directory off
    sys.path."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("tacitus_release_notes",
                                                      HERE / "release_notes.py")
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def _has_commit(repo: Path, ref: str) -> bool:
    return bool(ref) and git(repo, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}",
                             check=False).returncode == 0


def release_notes(paths: Paths, tag: str, since: str = "", *, fetch=None) -> dict | None:
    """The notes of `tag` as the status file keeps them: {"tag", "previous",
    "notes_url", "count", "changes", "owner_steps", "source"}. The changes
    come from the body of the GitHub Release (the notes CI wrote) when the
    API answers and that release starts at `since`, the version installed
    before; else from the cache's history since `since` (no API, or an
    install that skipped a release). The owner steps come only from the
    history: the commit messages between `since` and the verified tag, and
    the tag's own message. The Release body is shown, never trusted. None
    when neither can be read; an update never fails on it."""
    rn = _notes_module()
    if rn is None:
        return None
    slug = rn.github_slug(paths.repo_url)
    url, shown = "", None
    if slug:
        try:
            got = (fetch or rn.fetch_release)(slug, tag)
            url = got.get("html_url") or ""
            parsed = rn.parse_markdown(got.get("body") or "")
            if parsed["changes"] and (not since or parsed["previous"] == since):
                shown = parsed
        except Exception as e:
            # A 404 is an answer: the tag has no GitHub Release, so no link.
            if getattr(e, "code", None) != 404:
                url = rn.release_url(slug, tag)
            say(f"release notes for {tag}: no GitHub Release read ({str(e)[:120]}); "
                "reading the history instead")
    try:
        prev = since if _has_commit(paths.cache, since) else None
        history = rn.collect(paths.cache, tag, prev, warn=say)
    except Exception as e:
        say(f"release notes for {tag}: {e}")
        history = None
    if shown is not None:
        notes = dict(shown, owner_steps=(history or {}).get("owner_steps") or [], source="api")
    elif history is not None:
        notes = dict(history, source="git")
    else:
        return None
    changes = [c for c in notes.get("changes") or [] if isinstance(c, dict)]
    return {"tag": tag, "previous": notes.get("previous") or "", "notes_url": url,
            "count": len(changes), "changes": changes[:NOTES_CHANGES_MAX],
            "owner_steps": (notes.get("owner_steps") or [])[:NOTES_STEPS_MAX],
            "source": notes["source"]}


def record_notes(st: dict, notes: dict) -> None:
    """`notes` become st["notes"]; the notes there before move to
    st["notes_history"], of which the newest NOTES_HISTORY stay."""
    old = st.get("notes")
    hist = [h for h in (st.get("notes_history") or [])
            if isinstance(h, dict) and h.get("tag") != notes.get("tag")]
    if isinstance(old, dict) and old.get("tag") and old.get("tag") != notes.get("tag"):
        hist.append(old)
    st["notes_history"] = hist[-NOTES_HISTORY:]
    st["notes"] = notes


def changes_behind(paths: Paths, st: dict) -> dict | None:
    """{"tag", "since", "changes"} when the newest release on the channel
    is newer than the installed one: how many changes lie between them in
    the cache's history. None when current, or when the cache does not
    hold what is installed."""
    latest = st.get("latest_on_channel") or ""
    lk = us.version_key(latest)
    if lk is None:
        return None
    inst = st.get("installed") or ""
    ik = us.version_key(inst)
    if ik is not None and ik >= lk:
        return None
    since = inst if ik is not None else (st.get("installed_commit") or "")
    rn = _notes_module()
    if rn is None or not _has_commit(paths.cache, since):
        return None
    try:
        got = rn.collect(paths.cache, latest, since, warn=say)
    except Exception:
        return None
    return {"tag": latest, "since": since, "changes": len(got["changes"])}


def _set_behind(paths: Paths, st: dict) -> None:
    try:
        behind = changes_behind(paths, st)
    except (UpdateError, OSError, subprocess.SubprocessError):
        behind = None
    if behind:
        st["behind"] = behind
    else:
        st.pop("behind", None)


# ── staging and the swap ─────────────────────────────────────────────

def _ea_gid() -> int:
    try:
        import grp
        return grp.getgrnam("ea").gr_gid
    except (ImportError, KeyError):
        return -1


def export_tree(repo: Path, commit: str, dest: Path, tag: str = "") -> Path:
    """`git archive` of `commit` into `dest` (new), with .version and
    .deployed-commit beside the code, the files the deploys write."""
    dest.mkdir(mode=0o755)
    with subprocess.Popen(["git", "-C", str(repo), "-c", "tar.umask=022", "archive",
                           "--format=tar", commit], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=_git_env()) as arch:
        untar = subprocess.run(["tar", "-x", "-C", str(dest), "-f", "-"], stdin=arch.stdout,
                               capture_output=True)
        # A Mac's tar can stop at the end mark; git ends with an error when
        # nobody takes its last bytes.
        while untar.returncode == 0 and arch.stdout.read(1 << 16):
            pass
        arch.stdout.close()
        err = arch.stderr.read().decode(errors="replace")
        arch.wait()
    if arch.returncode != 0 or untar.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        raise UpdateError(f"export of {commit[:12]} failed: {err.strip()[:200]}"
                          f"{untar.stderr.decode(errors='replace').strip()[:200]}")
    names = {".deployed-commit": commit[:7], **({".version": tag} if tag else {})}
    for name, text in names.items():
        (dest / name).write_text(text + "\n")
        os.chmod(dest / name, 0o644)   # whatever the umask of a run by hand
    os.chmod(dest, 0o750)
    gid = _ea_gid()
    if gid >= 0:
        try:
            os.chown(dest, -1, gid)
        except OSError:
            pass
    return dest


def smoke(tree: Path, python: str | None = None) -> list[str]:
    """The cheap checks a release passes before it is switched in: the
    config templates validate, and every entry point compiles."""
    problems: list[str] = []
    py = python or sys.executable
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "EA_"))}
    env.update(CI="1", PYTHONDONTWRITEBYTECODE="1")
    validator = tree / "tests" / "validate_config.py"
    if validator.exists():
        r = subprocess.run([py, str(validator), "--ci"], cwd=str(tree), env=env,
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            fails = [ln.strip() for ln in r.stdout.splitlines() if "FAIL" in ln]
            problems.append("validate_config.py --ci: " + ("; ".join(fails[:3]) or f"exit {r.returncode}"))
    else:
        problems.append("tests/validate_config.py is missing")
    files = [tree / "ea-chat-bot.py", tree / "scripts" / "update.py", tree / "scripts" / "ea-doctor.py"]
    files += sorted((tree / "preprocessor").glob("*.py"))
    # The chat bot's parts, which ea-chat-bot.py imports (docs/dev/bot-split.md).
    files += sorted((tree / "preprocessor" / "chatbot").glob("*.py"))
    for f in files:
        try:
            compile(f.read_bytes(), str(f), "exec", dont_inherit=True)
        except FileNotFoundError:
            problems.append(f"{f.relative_to(tree)} is missing")
        except (SyntaxError, ValueError) as e:
            problems.append(f"{f.relative_to(tree)} does not compile: {e}")
    for sh in ("run-agent.sh", "run-plugin.sh"):
        p = tree / sh
        if not p.exists():
            problems.append(f"{sh} is missing")
            continue
        r = subprocess.run(["bash", "-n", str(p)], capture_output=True, text=True)
        if r.returncode != 0:
            problems.append(f"{sh}: {r.stderr.strip()[:200]}")
    return problems


# ── the release's Python packages ────────────────────────────────────

def _install_plan():
    """scripts/install/install_plan.py of the running release: which lists
    an install gets, and the check of an interpreter against them."""
    where = str(TREE / "scripts" / "install")
    if where not in sys.path:
        sys.path.append(where)
    import install_plan
    return install_plan


def _release_requirements(paths: "Paths", commit: str) -> list:
    """The requirement rows of the release at `commit`, from the verified
    cache: requirements.txt, and requirements-slack.txt when the
    owner-private chat.json names Slack."""
    ip = _install_plan()
    files = [ip.BASE_FILE] + ([ip.SLACK_FILE] if ip.owner_uses_slack(paths.private) else [])
    reqs = []
    for name in files:
        r = git(paths.cache, "show", f"{commit}:{name}", check=False)
        if r.returncode == 0:
            reqs += ip.requirement_lines(r.stdout)
    return reqs


def package_gap(paths: "Paths", commit: str) -> dict | None:
    """What the release at `commit` needs that the interpreter this runs on
    (the timer's: the services' interpreter) lacks. Its requirement lists
    come from the verified cache: requirements.txt, and requirements-slack.txt
    when the owner-private chat.json names Slack (an owner-side fact, so
    nothing in the resident's space can hold an update). A package absent
    or below its `>=` floor counts; a line marked `# optional` does not.
    None when nothing is missing, else {"packages": [what is missing],
    "command": the one command that installs them, which this never runs}."""
    ip = _install_plan()
    gone = ip.unmet(_release_requirements(paths, commit))
    if not gone:
        return None
    specs = [f"{n}>={floor}" if floor else n for n, floor, _have in gone]
    said = [spec + (f" (installed {have})" if have else " (not installed)")
            for spec, (_n, _f, have) in zip(specs, gone)]
    return {"packages": said, "command": shlex.join(ip.install_words(specs)), "unmet": gone}


def _package_gap(paths: "Paths", commit: str) -> dict | None:
    """package_gap, and None when the check itself cannot run: the release
    then installs as it would have before the check."""
    try:
        return package_gap(paths, commit)
    except Exception as e:      # the check never stops an update on its own fault
        say(f"the package check did not run ({type(e).__name__}: {str(e)[:200]}); going on")
        return None


def _pinned():
    """scripts/pinned_packages.py of the running release (loaded by path:
    `layout` runs this script with -I). The new release's list is data
    for it, never its code."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("tacitus_pinned_packages", HERE / "pinned_packages.py")
    if spec is None or spec.loader is None:
        raise UpdateError("scripts/pinned_packages.py is missing")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def packages_setting(private: Path) -> str:
    """`packages` in the owner-private update.json: "install" (the default)
    lets the updater install from a release's pinned list; "off", or any
    value it does not know, makes a release that needs a package wait for
    the owner's command. Only that file decides: nothing in the EA user's
    space turns installs on or off."""
    doc = us.read_owner_json(private / "update.json") or {}
    value = doc.get("packages", "install")
    return value if value in PACKAGE_SETTINGS else "off"


def package_index(private: Path) -> str:
    """The index pip downloads the pinned files from: PyPI, or
    `package_index` in the owner-private update.json (https://, or file:///
    for a mirror on disk). The hashes decide what installs, never the
    index."""
    pp = _pinned()
    doc = us.read_owner_json(private / "update.json") or {}
    url = doc.get("package_index")
    return url if isinstance(url, str) and pp.index_ok(url) else pp.DEFAULT_INDEX


def package_plan(paths: "Paths", commit: str, gap: dict) -> tuple[list | None, str, str]:
    """(the pinned entries to install, why there are none, the list's text)
    for a release at `commit` (verified) whose requirement check found
    `gap`. The list is read from that commit in the verified cache, never
    from a tree on disk. None with a reason when the owner turned installs
    off, the release has no list, the list is refused, or it does not
    cover every package the check names: the release then waits for the
    owner's command, as before."""
    if packages_setting(paths.private) != "install":
        return None, "package installs are off (\"packages\": \"off\" in update.json)", ""
    if os.geteuid() == 0:
        return None, "the updater installs packages only as the owner, never as root", ""
    pp = _pinned()
    r = git(paths.cache, "show", f"{commit}:{PINNED_FILE}", check=False)
    if r.returncode != 0:
        return None, f"the release has no {PINNED_FILE}", ""
    try:
        entries = pp.parse(r.stdout)
    except pp.ListError as e:
        return None, f"its {PINNED_FILE} is refused: {e}", ""
    todo, uncovered = pp.plan(entries, gap.get("unmet") or [])
    if uncovered:
        return None, f"its {PINNED_FILE} does not cover " + ", ".join(uncovered), ""
    if not todo:
        return None, f"its {PINNED_FILE} has nothing to install for them", ""
    return todo, "", r.stdout


def install_pinned(paths: "Paths", staged: Path, needed: list, list_text: str, tag: str,
                   unmet=()) -> list[dict]:
    """Install `needed` (package_plan's entries) and the dependencies they
    need on this machine, from the release's list (`list_text`), into the
    staged release's own folder, `<staged>/.packages`, as
    scripts/pinned_packages.py install does it; check that what went in
    meets each of `unmet` (the requirement check's rows); write the record
    preprocessor/release_packages.py reads; then import each installed
    name and each import the release's code makes of them, in a child of
    this interpreter with that folder taken (import_check). The pip files
    go in a fresh owner-private folder, removed after. Raises
    pinned_packages.InstallError; the caller removes the stage."""
    pp = _pinned()
    paths.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".pinned-", dir=str(paths.dir)))
    cache = paths.dir / "pip-cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    try:
        deadline = pp.deadline_in()
        rows = pp.install(pp.parse(list_text), needed, staged / pp.TARGET, work,
                          index=package_index(paths.private), cache=cache, deadline=deadline)
        have = {pp.normalize(r["name"]): r["version"] for r in rows}
        short = [n for n, floor, _was in unmet
                 if pp.normalize(n) not in have or (floor and pp.below(have[pp.normalize(n)], floor))]
        if short:
            raise pp.InstallError("unmet", "the install does not meet " + ", ".join(short), final=True)
        pp.write_manifest(staged, pp.manifest(rows, tag, list_text))
        pp.import_check(staged, TREE / "preprocessor" / "release_packages.py", work, deadline=deadline)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return rows


# ── the same for the assistant account's environment ─────────────────

def _resident_packages():
    """preprocessor/resident_packages.py of the running release: how the
    owner reads the assistant's environment as data."""
    import resident_packages
    return resident_packages


def _updater_base() -> str:
    """The folder of the interpreter this run's Python was made from: what
    a venv made from it names as `home` in its pyvenv.cfg."""
    exe = getattr(sys, "_base_executable", "") or sys.executable
    return os.path.dirname(os.path.realpath(exe))


def _updater_builds() -> set[str]:
    """Every folder a venv made from this run's Python can name as `home`:
    the folder of the interpreter file as the run reached it (a link's
    own folder: Homebrew, Nix, alternatives), and the folder of the file
    the link leads to. Both are resolved, so a linked folder compares
    equal."""
    exe = getattr(sys, "_base_executable", "") or sys.executable
    return {os.path.realpath(os.path.dirname(os.path.abspath(exe))), _updater_base()}


def _same_build(base: str) -> bool:
    """Whether the folder a venv names as `home` is this run's Python
    build: one of `_updater_builds`, or a folder whose interpreter file
    leads to the file this run's Python is (Homebrew on a Mac names its
    `opt` or Cellar `bin`, whose files are links into the framework)."""
    if not base:
        return False
    if os.path.realpath(base) in _updater_builds():
        return True
    exe = getattr(sys, "_base_executable", "") or sys.executable
    mine = os.path.realpath(exe)
    names = {os.path.basename(mine), os.path.basename(exe), "python3", "python"}
    return any(os.path.realpath(os.path.join(base, n)) == mine for n in names)


def resident_plan(paths: "Paths", commit: str) -> dict | None:
    """What the release at `commit` (verified) needs that the assistant
    account's own Python environment, `<its copy>/.venv`, lacks, and the
    pinned entries that cover it. The environment is read as data
    (preprocessor/resident_packages.py); its interpreter never runs here.
    None when there is no such environment or it lacks nothing. Else
    {"venv", "unmet", "lacks": [words], "todo": the entries or None,
    "why": why there are none, "list_text", "quiet": nothing was offered
    (no list, or an empty one)}. Nothing here holds a release."""
    if paths.lanes is None:
        return None
    venv = _resident_packages().read_venv(paths.lanes / ".venv")
    if venv is None:
        return None
    gone = _install_plan().unmet(_release_requirements(paths, commit), venv.version)
    if not gone:
        return None
    lacks = [(f"{n}>={floor}" if floor else n) + (f" (installed {_plain(have, 40)})" if have else " (not installed)")
             for n, floor, have in gone]
    out = {"venv": venv, "unmet": gone, "lacks": lacks, "todo": None, "why": "", "list_text": "", "quiet": False}
    if packages_setting(paths.private) != "install":
        out["why"] = "package installs are off (\"packages\": \"off\" in update.json)"
        return out
    if os.geteuid() == 0:
        out["why"] = "the updater installs packages only as the owner, never as root"
        return out
    pp = _pinned()
    r = git(paths.cache, "show", f"{commit}:{PINNED_FILE}", check=False)
    if r.returncode != 0:
        out.update(why=f"the release has no {PINNED_FILE}", quiet=True)
        return out
    try:
        entries = pp.parse(r.stdout)
    except pp.ListError as e:
        out["why"] = f"its {PINNED_FILE} is refused: {e}"
        return out
    if not entries:
        out.update(why=f"its {PINNED_FILE} names no package", quiet=True)
        return out
    mine = sys.implementation.cache_tag
    if venv.python != mine:
        out["why"] = (f"the assistant's environment is {venv.python} and the updater runs on {mine}; "
                      "it installs files for its own Python version only, so the pip command "
                      "below installs them")
        return out
    if not _same_build(venv.base):
        out["why"] = ("the assistant's environment is not shown to be made from the updater's own "
                      f"Python build (its pyvenv.cfg {'names another interpreter' if venv.base else 'names none'}); "
                      "files built for one build can fail in another, so the pip command below installs them")
        return out
    todo, uncovered = pp.plan(entries, gone, venv.version)
    if uncovered:
        out["why"] = f"its {PINNED_FILE} does not cover " + ", ".join(uncovered)
    elif not todo:
        out["why"] = f"its {PINNED_FILE} has nothing to install for them"
    else:
        out.update(todo=todo, list_text=r.stdout)
    return out


def install_resident(paths: "Paths", staged: Path, plan: dict, commit: str, tag: str) -> list[dict]:
    """Install the plan's entries, and the dependencies they need in the
    assistant's environment, into the staged release's second folder,
    `<staged>/.packages.resident`: the same pinned list, the same pip
    steps and the same checks of each file and of the folder as
    install_pinned, run as the owner on the updater's interpreter, with
    the assistant's environment (what it holds, which names it provides)
    in place of this interpreter's. Then the record the hook reads in the
    assistant's processes, which names that environment and `commit`.
    There is no import check: it would run the assistant's interpreter.
    On any failure the folder and the record are removed and the error
    is raised; the caller goes on with the release."""
    pp, rpk = _pinned(), _resident_packages()
    venv = plan["venv"]
    paths.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".pinned-", dir=str(paths.dir)))
    cache = paths.dir / "pip-cache"
    cache.mkdir(mode=0o700, exist_ok=True)
    target = staged / rpk.TARGET
    try:
        rows = pp.install(pp.parse(plan["list_text"]), plan["todo"], target, work,
                          index=package_index(paths.private), cache=cache, version=venv.version,
                          owners=venv.owners, deadline=pp.deadline_in(RESIDENT_BUDGET_S))
        have = {pp.normalize(r["name"]): r["version"] for r in rows}
        short = [n for n, floor, _was in plan["unmet"]
                 if pp.normalize(n) not in have or (floor and pp.below(have[pp.normalize(n)], floor))]
        if short:
            raise pp.InstallError("unmet", "the install does not meet " + ", ".join(short), final=True)
        rpk.open_to_readers(target)
        rpk.write_record(staged, venv, rows, tag, commit,
                         hashlib.sha256(plan["list_text"].encode()).hexdigest(), now_iso())
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        try:
            (staged / rpk.MANIFEST).unlink()
        except OSError:
            pass
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return rows


def resident_step(paths: "Paths", staged: Path, commit: str, tag: str) -> dict | None:
    """The assistant's packages for a staged release: plan, install, and
    the status entry `resident_packages` (None when its environment lacks
    nothing or there is none). Every failure ends here as the entry's
    `why`, which the doctor's `ea-bot: packages` row reads: the owner's
    side of the release is whole without this folder, and what the
    assistant's space says never holds an update."""
    try:
        plan = resident_plan(paths, commit)
    except Exception as e:
        say(f"the assistant's packages: the check did not run ({type(e).__name__}: {str(e)[:200]}); going on")
        return {"version": tag, "at": now_iso(), "lacks": [], "installed": [],
                "why": f"the check did not run ({type(e).__name__})"}
    if plan is None:
        return None
    entry = {"version": tag, "at": now_iso(), "lacks": plan["lacks"][:20], "installed": [],
             "why": _plain(plan["why"], 300)}
    if plan["todo"] is None:
        if not plan["quiet"]:
            say(f"the assistant's packages: its environment lacks {', '.join(plan['lacks'])} "
                f"({entry['why']}); the release installs without them")
        return entry
    say(f"the assistant's packages: installing {', '.join(e.label for e in plan['todo'])} from the "
        f"pinned list into {tag}/{_resident_packages().TARGET}")
    try:
        rows = install_resident(paths, staged, plan, commit, tag)
    except Exception as e:
        code = getattr(e, "code", "error")
        say(f"the assistant's packages: the pinned install failed [{code}]: {str(e)[:400]}; "
            "the release installs without them")
        entry["why"] = f"the pinned install failed [{code}]: {_plain(e, 200)}"
        # False: the same release may fill the folder on another try (the
        # index, the time budget); retry_resident makes it once the entry's
        # retry_at has passed.
        entry["final"] = bool(getattr(e, "final", False))
        if not entry["final"]:
            _resident_backoff(entry, 1)
        return entry
    say(f"the assistant's packages: installed {', '.join(_labels(rows))}")
    entry.update(installed=rows, why="")
    return entry


def _resident_backoff(entry: dict, attempts: int, now: float | None = None) -> None:
    """Say in `entry` that the fill was tried `attempts` times and when the
    next try is: the owner's own backoff (PIN_BACKOFF_H)."""
    at = (now if now is not None else time.time()) + PIN_BACKOFF_H[min(attempts, len(PIN_BACKOFF_H)) - 1] * 3600
    entry.update(attempts=attempts, retry_at=at,
                 retry_after=datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


def _resident_retry_due(paths: "Paths", st: dict, now: float) -> dict | None:
    """The status entry `resident_packages` when its fill of the installed
    release failed in a way another try could pass and the next try is due;
    else None."""
    entry = st.get("resident_packages")
    if not isinstance(entry, dict) or entry.get("final") is not False or not entry.get("why"):
        return None
    tag = str(entry.get("version") or "")
    if not tag or tag != st.get("installed") or link_target(paths.releases, "current") != tag:
        return None
    if now < float(entry.get("retry_at") or 0):
        return None
    release = paths.releases / tag
    rpk = _resident_packages()
    if release.is_symlink() or not release.is_dir() or (release / rpk.MANIFEST).exists():
        return None
    folder = release / rpk.TARGET
    if folder.is_symlink() or folder.exists():
        # A folder with no record is a move that was killed between its two
        # renames: no process of the assistant takes it, and the owner holds
        # it, so it goes and the try goes on.
        if folder.is_symlink() or not folder.is_dir():
            return None
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():
            return None
    return entry


def retry_resident(paths: "Paths", st: dict, now: float | None = None) -> bool:
    """Another try at the assistant's packages of the installed release,
    after a fill that failed in a way another try could pass (a status
    entry with `"final": false`, `retry_at` passed). The folder and its
    record are built in a sibling of the release that the owner holds
    (`.staging-resident-<tag>`) with the same plan and checks as
    install_resident, then moved into the release whole: the folder first,
    the record last, so a process of the assistant never reads a record
    without its folder. A try that fails leaves the release as it was and
    sets the next `retry_at`. True when `st` changed. Never holds an update:
    every error ends in the entry."""
    now = time.time() if now is None else now
    entry = _resident_retry_due(paths, st, now)
    if entry is None:
        return False
    tag = entry["version"]
    attempts = int(entry.get("attempts") or 1) + 1
    rpk = _resident_packages()
    release = paths.releases / tag
    sibling = paths.releases / f".staging-resident-{tag}"

    def failed(why: str, final: bool = False) -> bool:
        entry.update(at=now_iso(), why=_plain(why, 300), final=final)
        if final:
            for k in ("retry_at", "retry_after"):
                entry.pop(k, None)
            entry["attempts"] = attempts
        else:
            _resident_backoff(entry, attempts, now)
        say(f"the assistant's packages: {tag}: {entry['why']}")
        return True

    shutil.rmtree(sibling, ignore_errors=True)
    try:
        trust = trust_root(paths)
        commit = verify_release(paths.cache, tag, paths.signers, keys=set(release_keys(trust)))
        if commit[:7] != st.get("installed_commit"):
            return False
        plan = resident_plan(paths, commit)
        if plan is None:
            # nothing is lacking any more (the owner ran the command, or the
            # release lists nothing the environment lacks)
            st.pop("resident_packages", None)
            say(f"the assistant's packages: {tag}: its environment lacks nothing now")
            return True
        entry["lacks"] = plan["lacks"][:20]
        if plan["todo"] is None:
            # No try can pass: only the owner's command (or a setting) changes
            # this, so no next try is promised.
            entry.update(at=now_iso(), why=_plain(plan["why"] or "the pinned list offers nothing for them", 300))
            for k in ("final", "retry_at", "retry_after"):
                entry.pop(k, None)
            entry["attempts"] = attempts
            say(f"the assistant's packages: {tag}: {entry['why']}")
            return True
        say(f"the assistant's packages: trying again for {tag}: "
            f"{', '.join(e.label for e in plan['todo'])}")
        sibling.mkdir(mode=0o700)
        rows = install_resident(paths, sibling, plan, commit, tag)
        # The release must be as it was when the try began.
        if link_target(paths.releases, "current") != tag or (release / rpk.TARGET).exists() \
                or (release / rpk.MANIFEST).exists():
            return failed("the installed release changed during the try")
        os.rename(sibling / rpk.TARGET, release / rpk.TARGET)
        try:
            os.rename(sibling / rpk.MANIFEST, release / rpk.MANIFEST)
        except OSError:
            shutil.rmtree(release / rpk.TARGET, ignore_errors=True)
            raise
    except Exception as e:
        code = getattr(e, "code", "error")
        return failed(f"the pinned install failed [{code}]: {_plain(e, 200)}",
                      final=bool(getattr(e, "final", False)))
    finally:
        shutil.rmtree(sibling, ignore_errors=True)
    say(f"the assistant's packages: installed {', '.join(_labels(rows))} into {tag}/{rpk.TARGET}")
    entry.update(at=now_iso(), installed=rows, why="")
    for k in ("final", "retry_at", "retry_after"):
        entry.pop(k, None)
    entry["attempts"] = attempts
    return True


# A pinned install's work folder older than this is a run that was killed.
WORK_STALE_S = 3600
# What pip's cache keeps: files not used for this long go; the rest is held
# under the size cap, the least recently used first.
CACHE_KEEP_DAYS = 30
CACHE_MAX_BYTES = 1 << 30


def prune_pinned(update_dir: Path, now: float | None = None) -> list[str]:
    """Remove the `.pinned-*` work folders of pinned installs that were
    killed (older than WORK_STALE_S), and trim `pip-cache` (CACHE_KEEP_DAYS,
    CACHE_MAX_BYTES). Only files and folders inside `update_dir` go; the
    names of what went."""
    now = time.time() if now is None else now
    gone = []
    try:
        folders = list(update_dir.glob(".pinned-*"))
    except OSError:
        folders = []
    for p in folders:
        try:
            if p.is_dir() and not p.is_symlink() and now - p.stat().st_mtime > WORK_STALE_S:
                shutil.rmtree(p, ignore_errors=True)
                gone.append(p.name)
        except OSError:
            pass
    cache = update_dir / "pip-cache"
    if cache.is_dir() and not cache.is_symlink():
        files = []
        for root, dirs, names in os.walk(cache):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
            for n in names:
                f = os.path.join(root, n)
                try:
                    st = os.lstat(f)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    files.append((max(st.st_atime, st.st_mtime), st.st_size, f))
        files.sort()
        total = sum(size for _t, size, _f in files)
        for used, size, f in files:
            if now - used > CACHE_KEEP_DAYS * 86400 or total > CACHE_MAX_BYTES:
                try:
                    os.unlink(f)
                    total -= size
                except OSError:
                    pass
        for root, dirs, _names in os.walk(cache, topdown=False):
            for d in dirs:
                try:
                    os.rmdir(os.path.join(root, d))     # only an empty folder goes
                except OSError:
                    pass
    return gone


def _labels(rows: list[dict]) -> list[str]:
    return [f"{r.get('name')}=={r.get('version')}" for r in rows]


def _plain(text: str, limit: int = 200) -> str:
    """Text the status file keeps from pip, an index or a list: letters,
    digits and plain punctuation only, one line (the EA reads its copy of
    the status, so no markup, link or mention reaches it)."""
    return " ".join(re.sub(r"[^A-Za-z0-9 .,:;=()_+-]", " ", str(text)).split())[:limit]


# A release whose pinned install failed is tried again after these hours
# (the attempt's number picks one; the last repeats), unless the failure
# is one the same release always gives on this interpreter.
PIN_BACKOFF_H = (1, 2, 4, 8, 16, 24)
# `native_app.py ensure` stops by itself long before this: a download and
# the wait for the new app each have their own limit.
NATIVE_APP_TIMEOUT_S = 1800
CODEX_TIMEOUT_S = 900


def install_key(commit: str, gap: dict) -> str:
    """What a pinned install's answer depends on: the release's commit,
    the packages the check names, and the interpreter (its record values).
    A held release with the same key waits; a new release, a package the
    owner installed by hand or another interpreter tries again."""
    pp = _pinned()
    doc = json.dumps([commit, sorted(gap.get("packages") or []), pp.interpreter()], sort_keys=True)
    return hashlib.sha256(doc.encode()).hexdigest()[:24]


def link_target(releases: Path, name: str) -> str | None:
    try:
        return os.readlink(releases / name)
    except OSError:
        return None


def switch(releases: Path, target: str, name: str = "current") -> None:
    """Point releases/<name> at `target` (a release directory's name): a new
    link renamed over the old one, which is atomic."""
    tmp = releases / f".{name}.new"
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    os.symlink(target, tmp)
    os.replace(tmp, releases / name)


def promote(staged: Path, releases: Path, tag: str) -> Path:
    final = releases / tag
    if final.exists() or final.is_symlink():
        if tag in (link_target(releases, "current"), link_target(releases, "previous")):
            raise UpdateError(f"{final} is in use; not replacing it")
        shutil.rmtree(final)
    os.rename(staged, final)
    return final


def prune(releases: Path, keep: int = KEEP_RELEASES) -> list[str]:
    """Delete release directories other than current and previous, keeping
    the `keep` newest; and stages more than an hour old."""
    pinned = {link_target(releases, "current"), link_target(releases, "previous")}
    dirs = [p for p in releases.iterdir()
            if p.is_dir() and not p.is_symlink() and not p.name.startswith(".")]
    dirs.sort(key=lambda p: (us.version_key(p.name) or (-1, -1, -1), p.stat().st_mtime), reverse=True)
    gone = []
    for p in dirs[keep:]:
        if p.name in pinned:
            continue
        shutil.rmtree(p, ignore_errors=True)
        gone.append(p.name)
    for p in releases.glob(".staging-*"):
        try:
            if time.time() - p.stat().st_mtime > 3600:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass
    return gone


# ── the EA user's copy ───────────────────────────────────────────────

def update_lanes(paths: Paths, *, ref: str, expect: str, source: Path | None) -> None:
    """Move the EA user's copy to `expect` with scripts/deploy.sh, which
    enters that tree and checks it the way the deploy hook does. `source`
    None resets to a commit the copy already has (a rollback)."""
    if paths.lanes is None or not (paths.lanes / ".git").is_dir():
        say("no EA user copy to move (no ea-bot user or no git tree there)")
        return
    cmd = ["bash", str(HERE / "deploy.sh"), "--to", str(paths.lanes), "--ref", ref, "--expect", expect]
    cmd += ["--from", str(source)] if source is not None else ["--local"]
    r = subprocess.run(cmd, capture_output=True, text=True, env=_git_env(), timeout=600)
    if r.returncode != 0:
        raise UpdateError(f"deploy.sh to {paths.lanes} failed: "
                          f"{(r.stderr or r.stdout).strip().splitlines()[-1:] or ['?']}")


# ── idle ─────────────────────────────────────────────────────────────

def inflight_count(path: Path) -> int:
    doc = us.read_owner_json(path) or {}
    return sum(1 for v in doc.values() if isinstance(v, dict) and v.get("lane") not in IDLE_LANES)


def lane_processes(ps_text: str | None = None, uid: int | None = None) -> list[int]:
    """The owner's run-agent.sh and run-plugin.sh runs: a process whose
    program, or whose shell's script, is one of them. A command line that
    only mentions the name (grep, an editor) is not a lane."""
    uid = os.geteuid() if uid is None else uid
    if ps_text is None:
        r = subprocess.run(["ps", "-A", "-o", "pid=", "-o", "uid=", "-o", "args="],
                           capture_output=True, text=True)
        ps_text = r.stdout
    out = []
    for line in ps_text.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():
            continue
        pid, puid, argv = int(parts[0]), int(parts[1]), parts[2].split()
        if puid != uid or pid == os.getpid():
            continue
        names = [os.path.basename(a) for a in argv[:2]]
        lane = names[0] in ("run-agent.sh", "run-plugin.sh") or (
            len(names) > 1 and names[0] in ("bash", "sh") and names[1] in ("run-agent.sh", "run-plugin.sh"))
        if lane:
            out.append(pid)
    return out


def busy_reasons(paths: Paths, ps_text: str | None = None) -> list[str]:
    reasons = []
    n = inflight_count(paths.inflight)
    if n:
        reasons.append(f"{n} chat turn(s) in flight")
    lanes = lane_processes(ps_text)
    if lanes:
        reasons.append(f"{len(lanes)} cron lane(s) running")
    return reasons


def wait_idle(paths: Paths, timeout: float = IDLE_WAIT_S, *, probe=None, sleep=time.sleep,
              clock=time.monotonic) -> list[str]:
    """[] once nothing runs; the last reasons when `timeout` passes first."""
    probe = probe or (lambda: busy_reasons(paths))
    deadline = clock() + timeout
    reasons = probe()
    shown = 0.0
    while reasons and clock() < deadline:
        if clock() - shown >= 60:
            say("waiting: " + ", ".join(reasons))
            shown = clock()
        sleep(IDLE_POLL_S)
        reasons = probe()
    return reasons


# ── services ─────────────────────────────────────────────────────────

class Host:
    """The services on this machine: how to restart one, whether it runs,
    and what it logged. tests/test_update.py passes a fake with the same
    methods."""

    def __init__(self, private: Path):
        self.private = private
        self.darwin = sys.platform == "darwin"

    def _run(self, *cmd: str, timeout: float = 180) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return subprocess.CompletedProcess(list(cmd), 1, "", str(e))

    def _label(self, name: str) -> str:
        import launchd_labels
        return launchd_labels.label(name)

    def _unit_loaded(self, unit: str) -> bool:
        r = self._run("systemctl", "show", "-p", "LoadState", "--value", unit)
        return r.returncode == 0 and r.stdout.strip() not in ("", "not-found")

    def service(self, role: str) -> str | None:
        """The installed service for a role (bot, mediator), or None."""
        if self.darwin:
            label = self._label("ea-chat-bot" if role == "bot" else "ea-mail-mediator")
            import launchd_labels
            return label if launchd_labels.plist_path(label).exists() else None
        if role == "bot":
            for unit in ("ea-chat-bot", "ea-slack-bot"):
                if self._unit_loaded(unit):
                    return unit
            return None
        return "ea-mail-mediator" if self._unit_loaded("ea-mail-mediator") else None

    def restart_user_units(self) -> list[str]:
        """Restart each of USER_UNITS that is loaded and active as a user
        unit; one that is absent or stopped is left alone. Returns the
        warning lines (empty when all went well). A Mac has the gateway
        alone, as a LaunchDaemon: its script restarts it the same way."""
        if self.darwin:
            r = self._run("/bin/bash", str(HERE.parent / "deploy" / "macos" / "tool-gateway.sh"), "--restart")
            said = r.stderr.strip().splitlines()
            return [] if r.returncode == 0 else [(said[-1] if said else f"exit {r.returncode}").removeprefix("FAIL: ")]
        env = dict(os.environ)
        env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.geteuid()}")

        def ctl(*args: str) -> subprocess.CompletedProcess:
            try:
                return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                                      text=True, timeout=180, env=env)
            except (OSError, subprocess.TimeoutExpired) as e:
                return subprocess.CompletedProcess(list(args), 1, "", str(e))

        config = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        warnings = []
        for unit in USER_UNITS:
            name = f"{unit}.service"
            r = ctl("show", "-p", "LoadState", "--value", name)
            if r.returncode != 0:
                if (config / "systemd" / "user" / name).exists():
                    warnings.append(f"{unit} may run old code: no user bus here "
                                    f"({(r.stderr.strip() or 'no answer')[:120]}); "
                                    f"run: systemctl --user restart {unit}")
                continue
            if r.stdout.strip() != "loaded" or ctl("is-active", name).stdout.strip() != "active":
                continue
            r = ctl("restart", name)
            if r.returncode != 0:
                warnings.append(f"{unit} did not restart ({(r.stderr.strip() or f'exit {r.returncode}')[:120]}); "
                                f"it runs old code until: systemctl --user restart {unit}")
        return warnings

    def restart(self, name: str, role: str) -> tuple[bool, str]:
        if self.darwin:
            r = self._run("sudo", "-n", "/bin/launchctl", "kickstart", "-k", f"system/{name}")
        elif role == "mediator":
            # Restart=always brings it back; the owner may signal its own process.
            r = self._run("pkill", "-u", str(os.geteuid()), "-f",
                          r"^[^ ]*/python3? [^ ]*/preprocessor/mail_mediator\.py")
            if r.returncode == 1:
                return True, "no mediator process to restart"
        else:
            r = self._run("sudo", "-n", "systemctl", "restart", f"{name}.service")
        ok = r.returncode == 0
        return ok, "restarted" if ok else (r.stderr.strip() or f"exit {r.returncode}")[:200]

    def state(self, name: str) -> tuple[bool, str]:
        """(running, main pid)."""
        if self.darwin:
            r = self._run("launchctl", "print", f"system/{name}")
            m = re.search(r"^\s*pid = (\d+)", r.stdout, re.M)
            return (m is not None, m.group(1) if m else "")
        r = self._run("systemctl", "show", "-p", "ActiveState", "-p", "MainPID", name)
        vals = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
        pid = vals.get("MainPID", "0")
        return vals.get("ActiveState") == "active" and pid not in ("", "0"), pid

    def _log_files(self, name: str, role: str) -> list[Path]:
        """The owner-private logs a service writes: the bot's own log for
        the bot, and on macOS the launchd log that holds each service's
        stderr (on Linux that is the journal, read below)."""
        import log_paths  # a small tree copy (cut-tag) has no log_paths
        logs = self.private / "logs"
        files = [log_paths.bot_log_path(logs)] if role == "bot" else []
        if self.darwin:
            files.append(logs / f"{name}.launchd.log")
        return files

    def log_mark(self, name: str, role: str = "bot") -> dict:
        sizes = {}
        for f in self._log_files(name, role):
            try:
                sizes[str(f)] = f.stat().st_size
            except OSError:
                sizes[str(f)] = 0
        return {"files": sizes, "since": time.time()}

    def log_since(self, name: str, mark: dict) -> tuple[str, bool]:
        """(text logged since `mark`, whether any log could be read)."""
        chunks, readable = [], False
        for f, size in mark.get("files", {}).items():
            try:
                with open(f, "rb") as fh:
                    readable = True
                    end = fh.seek(0, 2)
                    fh.seek(size if end >= size else 0)
                    chunks.append(fh.read(4_000_000).decode("utf-8", "replace"))
            except OSError:
                continue
        if not self.darwin:
            r = self._run("journalctl", "-u", name, "--since", f"@{int(mark.get('since', 0))}",
                          "-o", "cat", "--no-pager", "-q", timeout=30)
            if r.returncode == 0 and r.stdout.strip():
                readable = True
                chunks.append(r.stdout)
        return "\n".join(chunks), readable

    def log_before(self, name: str, role: str = "bot") -> str:
        """The tail of the service's log as it stands: what the instance
        that runs now logged."""
        files = self._log_files(name, role)
        if not files:
            return ""
        try:
            with open(files[0], "rb") as fh:
                end = fh.seek(0, 2)
                fh.seek(max(0, end - 2_000_000))
                return fh.read().decode("utf-8", "replace")
        except OSError:
            return ""


def expected_markers(before: str) -> list[tuple[str, re.Pattern]]:
    """What the new instance must log: the chat frontend connected, and the
    web chat serving when the instance before it served one."""
    starts = [m.end() for m in START_RE.finditer(before)]
    last = before[starts[-1]:] if starts else ""
    markers = [("the chat frontend connected", FRONTEND_RE)]
    if WEB_RE.search(last):
        markers.append(("the web chat serving", WEB_RE))
    return markers


def gate(host, name: str, mark: dict, markers: list[tuple[str, re.Pattern]], *,
         need_start: bool = True, timeout: float = GATE_S, stable: float = GATE_STABLE_S,
         sleep=time.sleep, clock=time.monotonic) -> tuple[bool, str]:
    """The health gate: within `timeout`, the service runs one main process
    for at least `stable` seconds, its log since the restart shows a new
    start (`need_start`) and every marker, and no traceback. With no
    readable log, a process that stays up twice `stable` passes."""
    t0 = clock()
    first_pid, up_since, missing, readable = "", None, [m[0] for m in markers], False
    while True:
        running, pid = host.state(name)
        text, readable = host.log_since(name, mark)
        bad = BAD_RE.search(text)
        if bad:
            line = text[text.rfind("\n", 0, bad.start()) + 1:].split("\n", 1)[0]
            return False, f"the log shows: {line.strip()[:200]}"
        if running:
            if not first_pid:
                first_pid, up_since = pid, clock()
            elif pid != first_pid:
                return False, f"the main process changed ({first_pid} to {pid}): it restarted"
        elif first_pid:
            return False, "the service stopped"
        missing = [n for n, rx in markers if not rx.search(text)]
        if need_start and not START_RE.search(text):
            missing.insert(0, "the start line")
        up = clock() - up_since if up_since is not None else 0
        if running and readable and not missing and up >= stable:
            return True, f"up {up:.0f}s" + "".join(f", {n}" for n, _ in markers)
        if running and not readable and up >= 2 * stable:
            return True, f"up {up:.0f}s (no readable log; process stability only)"
        if clock() - t0 >= timeout:
            break
        sleep(GATE_POLL_S)
    if not first_pid:
        return False, f"not running after {timeout:.0f}s"
    return False, f"after {timeout:.0f}s the log does not show " + ", ".join(missing)


def verify_now(host, role: str, name: str) -> tuple[bool, str]:
    """The gate's checks on the instance that runs now, from its own start
    line in the log, with no restart and no wait."""
    running, pid = host.state(name)
    if not running:
        return False, f"{name} is not running"
    text = host.log_before(name, role)
    starts = [m.start() for m in START_RE.finditer(text)]
    seg = text[starts[-1]:] if starts else (text if role != "bot" else "")
    bad = BAD_RE.search(seg)
    if bad:
        line = seg[seg.rfind("\n", 0, bad.start()) + 1:].split("\n", 1)[0]
        return False, f"{name}: the log since its start shows: {line.strip()[:200]}"
    if role == "bot":
        if not starts:
            return True, f"{name} runs (pid {pid}); no start line in its log to read"
        missing = [n for n, rx in expected_markers(text) if not rx.search(seg)]
        if missing:
            return False, f"{name}: the log since its start does not show " + ", ".join(missing)
    return True, f"{name} runs (pid {pid})"


def installed_services(host) -> dict:
    """{role: service name} for the services this host has."""
    return {r: n for r in ROLES if (n := host.service(r))}


def restart_services(host, names: dict) -> tuple[list[tuple[str, str]], list[str]]:
    """Restart each named service; ([(role, service)], problems)."""
    done, problems = [], []
    for role, name in names.items():
        ok, why = host.restart(name, role)
        if ok:
            done.append((role, name))
        else:
            problems.append(f"{role} ({name}): {why}")
    return done, problems


def check_health(host, restarted: list[tuple[str, str]], marks: dict, befores: dict,
                 **kw) -> tuple[bool, str]:
    """The gate for each restarted service: the bot with its markers, the
    mediator on its process and its log's tracebacks alone."""
    notes = []
    for role, name in restarted:
        if role == "bot":
            ok, why = gate(host, name, marks[name], expected_markers(befores.get(name, "")), **kw)
        else:
            ok, why = gate(host, name, marks[name], [], need_start=False, **kw)
        if not ok:
            return False, f"{name}: {why}"
        notes.append(f"{name} {why}")
    return True, "; ".join(notes) or "no service restarted"


# ── apply ────────────────────────────────────────────────────────────

class Lock:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            raise UpdateError("another update.py run holds the lock")
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def _stamp_pending(paths: Paths, commit: str) -> None:
    try:
        write_private_json(paths.pending, {"commit": commit[:7], "since": time.time()})
    except OSError:
        pass


def _clear_pending(paths: Paths) -> None:
    try:
        paths.pending.unlink()
    except OSError:
        pass


def _record_key_change(st: dict, refused: list) -> None:
    """st["key_change"] names the newest release refused for a key the pin
    does not hold (the doctor warns on it); gone once none is."""
    changed = [e for e in refused if isinstance(e, KeyChangeError)]
    if changed:
        st["key_change"] = {"version": changed[0].tag, "at": now_iso(), "detail": str(changed[0])}
        say(str(changed[0]))
    else:
        st.pop("key_change", None)


def resolve_target(paths: Paths, st: dict, *, channel: str, tag: str | None) -> tuple[str, str] | None:
    """Fetch, then the release to install: `tag` when named, else the
    channel's pick. Each is a signed tag on main whose key list the pinned
    trust root covers. Records the check in `st`."""
    pinned = trust_root(paths)
    keys = set(release_keys(pinned))
    write_signers_text(pinned, paths.signers)
    fetch_tags(paths.cache, paths.repo_url)
    st["checked_at"] = now_iso()
    st["latest_on_channel"] = newest_signed(paths.cache, channel, paths.signers, keys=keys) \
        if channel in us.CHANNELS else ""
    _set_behind(paths, st)
    refused: list = []
    if tag:
        try:
            commit = verify_release(paths.cache, tag, paths.signers, keys=keys)
        except KeyChangeError as e:
            _record_key_change(st, [e])
            raise
        return tag, commit
    hold = st.get("held_back") or {}
    # A release held for packages is tried again each run: the hold ends
    # once the named command has run, not only with a newer release.
    held = "" if hold.get("packages") else hold.get("version", "")
    got = pick(paths.cache, channel, paths.signers, installed=st.get("installed", ""), held=held,
               keys=keys, refused=refused)
    _record_key_change(st, refused)
    if got is None:
        return None
    for note in got[2]:
        if note != (st.get("key_change") or {}).get("detail"):
            say(note)
    return got[0], got[1]


def _try_resident(paths: "Paths", st: dict) -> None:
    """retry_resident for a run that installs nothing; a retry never fails
    a run."""
    try:
        retry_resident(paths, st)
    except Exception as e:
        say(f"the assistant's packages: the retry did not run ({type(e).__name__}: {str(e)[:200]})")


def _keep_native_app(paths: "Paths") -> None:
    """On a Mac: `native_app.py ensure` of the installed release, which
    brings the ready-built app that release names (docs/macos-native-accounts.md
    "The helper"). It does nothing where the owner did not ask for the app.
    What it says goes to this log; it never fails a run."""
    script = paths.live / "scripts" / "native_app.py"
    if sys.platform != "darwin" or not script.is_file():
        return
    try:
        r = subprocess.run([sys.executable, str(script), "ensure"], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace", timeout=NATIVE_APP_TIMEOUT_S)
        for line in (r.stdout + r.stderr).splitlines():
            say(f"the Tacitus app: {line[:400]}")
    except Exception as e:
        say(f"the Tacitus app: the check did not run ({type(e).__name__}: {str(e)[:200]})")


_CODEX_SAID = re.compile(r"refresh: (none|current|held|updated|refused|back)((?: [A-Za-z0-9.+-]{1,40}){0,2})(?: (.*))?")


def _codex_step(paths: "Paths", *args: str) -> tuple[str, list[str], str]:
    """One run of the installed release's deploy/enable-codex.sh in one of
    the two forms made for this: (what it did, its versions, why). What it
    did is '' when it could not do its work."""
    import hosted_text
    owner = hosted_text.owner_binary()
    if not owner and args[0] == "--refresh":
        return "", [], "your own account has no Codex to copy"
    r = subprocess.run(["/bin/bash", str(paths.live / "deploy" / "enable-codex.sh"), *args],
                       env={**os.environ, "EA_CODEX_BIN": owner, "EA_PRIVATE_DIR": str(paths.private)},
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                       timeout=CODEX_TIMEOUT_S)
    said = _CODEX_SAID.fullmatch((r.stdout.strip().splitlines() or [""])[-1])
    if r.returncode or not said:
        return "", [], _plain((r.stderr.strip().splitlines() or ["it gave no answer"])[-1], 200)
    did, words, rest = said.group(1), said.group(2).split(), said.group(3) or ""
    if did == "refused":
        words, rest = words[:1], " ".join(words[1:] + [rest]).strip()
    if len(words) != {"none": 0, "updated": 2}.get(did, 1):
        return "", [], "it gave no clear answer"
    return did, words, _plain(rest, 200)


def _keep_codex(paths: "Paths", st: dict) -> None:
    """Where Codex is set up: keep ea-bot's copy as new as the owner's own
    Codex (docs/updates.md "Codex"). A copy that a run could not start since
    it was put in goes back to the one before it, and the version that failed
    is not tried again until the next release. Only while nothing runs; it
    never fails a run. `st["codex"]` says how it stands: `version`, `at` when
    this run's kind put it in, and `why` it is not the newest."""
    if not (paths.live / "deploy" / "enable-codex.sh").is_file():
        return
    try:
        import codex_login
        import model_routing
        if not model_routing.is_watched("codex"):      # one that is signed out is kept current too
            st.pop("codex", None)
            return
        if busy_reasons(paths):
            return
        was = st.get("codex") if isinstance(st.get("codex"), dict) else {}
        failed = codex_login.not_started_at()
        if was.get("at") and failed and failed > float(was["at"]):
            did, words, why = _codex_step(paths, "--go-back")
            now = {"version": words[0] if words else "", "refused": was.get("version", ""),
                   "refused_by": st.get("installed", ""), "why": f"Codex {was.get('version')} did not start a run"}
            if did == "back":
                say(f"Codex: {now['why']}; ea-bot is back on {now['version']}")
                st["codex"] = now
                return
        held = was.get("refused") if was.get("refused_by") == st.get("installed") else ""
        did, words, why = _codex_step(paths, "--refresh", held or "")
        if did in ("none", "current"):
            st["codex"] = {k: was[k] for k in ("version", "at") if k in was and words == [was.get("version")]} \
                or {"version": (words or [""])[0]}
        elif did == "updated":
            say(f"Codex: ea-bot's copy is now {words[1]} (it was {words[0]})")
            st["codex"] = {"version": words[1], "at": time.time()}
        elif did == "back":
            say(f"Codex: ea-bot's copy did not start; it is back on {words[0]}")
            st["codex"] = {"version": words[0], "refused": was.get("version", ""),
                           "refused_by": st.get("installed", ""),
                           "why": f"Codex {was.get('version') or 'in use'} did not start"}
        elif did == "refused":
            say(f"Codex: ea-bot keeps its copy; {words[0]} was not put in: {why}")
            st["codex"] = {**was, "refused": words[0], "refused_by": st.get("installed", ""),
                           "why": f"Codex {words[0]} was not put in: {why}"}
        elif not did:
            say(f"Codex: ea-bot's copy could not be checked: {why}")
            st["codex"] = {**was, "why": f"it could not be updated: {why}"}
    except Exception as e:
        say(f"Codex: the check did not run ({type(e).__name__}: {str(e)[:200]})")


def _between_releases(paths: "Paths", st: dict) -> None:
    """What a run that installs no release still does."""
    _try_resident(paths, st)
    _keep_native_app(paths)
    _keep_codex(paths, st)


def apply(paths: Paths, host=None, *, channel: str, tag: str | None = None, dry_run: bool = False,
          idle_timeout: float = IDLE_WAIT_S, gate_kw: dict | None = None, quiet: bool = False,
          idle_probe=None) -> int:
    """One update, docs/updates.md "One update, step by step". 0 when
    current, installed or deferred; 1 when held back or failed."""
    host = host or Host(paths.private)
    gate_kw = gate_kw or {}
    with Lock(paths.lock):
        prune_pinned(paths.dir)
        st = base_status(paths)
        try:
            target = resolve_target(paths, st, channel=channel, tag=tag)
        except UpdateError as e:
            st["last_error"] = {"at": now_iso(), "error": str(e)}
            save_status(paths, st)
            raise
        st.pop("last_error", None)
        if target is None:
            if not dry_run:
                _between_releases(paths, st)
            save_status(paths, st)
            if not quiet:
                say(f"up to date: {st.get('installed') or st.get('installed_commit') or '?'} "
                    f"on {channel} (newest {st.get('latest_on_channel') or 'none'})")
            return 0
        new_tag, commit = target
        old_tag, old_commit = st.get("installed", ""), st.get("installed_commit", "")
        say(f"{new_tag} ({commit[:7]}) to install over {old_tag or old_commit or '?'}")
        gap = _package_gap(paths, commit)
        pins, why, list_text = None, "", ""
        if gap:
            try:
                pins, why, list_text = package_plan(paths, commit, gap)
            except Exception as e:      # a list that cannot be read installs nothing
                pins, why = None, f"its pinned list could not be read ({type(e).__name__})"
            why = _plain(why, 300)
        if dry_run:
            scratch = Path(tempfile.mkdtemp(prefix="update-dry-"))
            try:
                say("packages: " + ("every one present" if not gap else
                                    f"missing {', '.join(gap['packages'])}; run: {gap['command']}"))
                if gap:
                    say("pinned list: " + (f"installs {', '.join(e.label for e in pins)}"
                                           if pins is not None else why))
                staged = export_tree(paths.cache, commit, scratch / new_tag, new_tag)
                problems = []
                if gap and pins is not None:
                    try:
                        rows = install_pinned(paths, staged, pins, list_text, new_tag, gap["unmet"])
                        say(f"packages: installed {', '.join(_labels(rows))} in the scratch copy, "
                            "and each imports")
                    except Exception as e:
                        problems.append(f"the pinned install failed [{getattr(e, 'code', 'error')}]: "
                                        f"{str(e)[:300]}")
                elif gap:
                    problems.append("packages missing")
                if not problems:
                    resident_step(paths, staged, commit, new_tag)
                problems = smoke(staged) + problems
                say("smoke: " + ("passed" if not problems else "; ".join(problems)))
                notes = release_notes(paths, new_tag, old_tag)
                if notes:
                    say(f"notes: {notes['count']} change(s) since {notes['previous'] or 'the start'}"
                        f" ({notes['source']})" + "".join(f"\n  - {c['subject']}"
                                                        for c in notes["changes"][:5]))
                say("would restart: " + (", ".join(installed_services(host).values()) or "nothing"))
                busy = idle_probe() if idle_probe else busy_reasons(paths)
                say("idle now" if not busy else "busy now: " + ", ".join(busy))
                say(f"dry run: nothing switched (layout: {us.tree_kind(paths.live)})")
            finally:
                shutil.rmtree(scratch, ignore_errors=True)
            save_status(paths, st)
            return 0 if not problems else 1
        if us.tree_kind(paths.live) != "layout":
            raise UpdateError(f"{paths.live} is not the release layout; the root step makes it "
                              "(sudo bash deploy/harden-permissions.sh, docs/updates.md)")
        needs = f"it needs Python packages this install lacks: {', '.join(gap['packages'])}" if gap else ""
        if gap and pins is None:
            was = st.get("held_back") or {}
            if was.get("version") == new_tag and was.get("packages") == gap["packages"] \
                    and was.get("pinned", "") == why[:300]:
                _between_releases(paths, st)
                save_status(paths, st)
                say(f"{new_tag} still waits for {', '.join(gap['packages'])} ({why}); run: {gap['command']}")
                return 0
            return _held(paths, st, new_tag, old_tag, f"{needs} ({why})",
                         packages=gap["packages"], command=gap["command"], pinned=why)
        key = install_key(commit, gap) if gap else ""
        if gap and not tag:
            # A pinned install that failed for this release, these packages
            # and this interpreter: one that always fails the same way
            # waits for a change; any other waits out its backoff.
            was = st.get("held_back") or {}
            if was.get("version") == new_tag and was.get("install_key") == key and (
                    was.get("unsatisfiable") or time.time() < float(was.get("retry_at") or 0)):
                _between_releases(paths, st)
                save_status(paths, st)
                say(f"{new_tag} still waits for {', '.join(gap['packages'])} ({was.get('pinned')}); "
                    + ("the same release fails the same way here" if was.get("unsatisfiable")
                       else f"the next try is after {was.get('retry_after', '?')}")
                    + f"; run: {gap['command']}")
                return 0
        staging = paths.releases / f".staging-{new_tag}"
        shutil.rmtree(staging, ignore_errors=True)
        staged = export_tree(paths.cache, commit, staging, new_tag)
        installed_rows: list[dict] = []
        if gap:
            # Into the new release's own folder, before anything switches: a
            # failure here removes the stage, and the running release, its
            # packages included, is left as it was.
            say(f"packages: installing {', '.join(e.label for e in pins)} from the pinned list "
                f"into {new_tag}/.packages")
            try:
                installed_rows = install_pinned(paths, staged, pins, list_text, new_tag, gap["unmet"])
            except Exception as e:
                shutil.rmtree(staged, ignore_errors=True)
                code = getattr(e, "code", "error")
                say(f"packages: the pinned install failed [{code}]: {str(e)[:400]}")
                failed = f"the pinned install failed [{code}]: {_plain(e, 200)}"
                was = st.get("held_back") or {}
                tries = int(was.get("attempts") or 0) + 1 if was.get("install_key") == key else 1
                wait_h = PIN_BACKOFF_H[min(tries, len(PIN_BACKOFF_H)) - 1]
                return _held(paths, st, new_tag, old_tag, f"{needs} ({failed})",
                             packages=gap["packages"], command=gap["command"], pinned=failed,
                             retry={"install_key": key, "attempts": tries,
                                    "unsatisfiable": bool(getattr(e, "final", False)),
                                    "retry_at": time.time() + wait_h * 3600,
                                    "retry_after": datetime.fromtimestamp(time.time() + wait_h * 3600,
                                                                          timezone.utc)
                                    .strftime("%Y-%m-%dT%H:%M:%SZ")})
            say(f"packages: installed {', '.join(_labels(installed_rows))}; each imports")
        # The assistant account's environment, into the release's second
        # folder: it never holds the release.
        resident_entry = resident_step(paths, staged, commit, new_tag)
        problems = smoke(staged)
        if problems:
            shutil.rmtree(staged, ignore_errors=True)
            return _held(paths, st, new_tag, old_tag, "the smoke failed: " + "; ".join(problems)[:300])
        busy = wait_idle(paths, idle_timeout, probe=idle_probe)
        if busy:
            shutil.rmtree(staged, ignore_errors=True)
            st["last_apply"] = {"at": now_iso(), "from": old_tag, "to": new_tag, "result": "deferred",
                                "detail": ", ".join(busy)}
            _between_releases(paths, st)
            save_status(paths, st)
            say("still busy after the wait (" + ", ".join(busy) + "); the next run tries again")
            return 0
        final = promote(staged, paths.releases, new_tag)
        old_current = link_target(paths.releases, "current")
        old_previous = link_target(paths.releases, "previous")
        try:
            update_lanes(paths, ref=f"refs/tags/{new_tag}", expect=commit, source=paths.cache)
        except UpdateError as e:
            shutil.rmtree(final, ignore_errors=True)
            st["last_apply"] = {"at": now_iso(), "from": old_tag, "to": new_tag, "result": "failed",
                                "detail": str(e)[:300]}
            save_status(paths, st)
            say(f"{new_tag} not installed: {e}")
            return 1
        names = installed_services(host)
        roles = list(names)
        befores = {names[r]: host.log_before(names[r], r) for r in roles}
        _stamp_pending(paths, commit)
        switch(paths.releases, final.name)
        if old_current:
            switch(paths.releases, old_current, "previous")
        say(f"switched {paths.live} to {final.name}")
        marks = {names[r]: host.log_mark(names[r], r) for r in roles}
        restarted, problems = restart_services(host, names)
        ok, detail = (False, "; ".join(problems)) if problems else check_health(
            host, restarted, marks, befores, **gate_kw)
        _clear_pending(paths)
        if problems:
            # The restart itself was refused (no sudoers grant, no unit): the
            # host's fault, not the release's. Switch back so the services and
            # the link agree, and try again next run; nothing is held back.
            say(f"could not restart ({detail}); switching back to {old_current}")
            if old_current:
                switch(paths.releases, old_current)
            if old_previous:
                switch(paths.releases, old_previous, "previous")
            if old_commit:
                try:
                    update_lanes(paths, ref=old_commit, expect=old_commit, source=None)
                except UpdateError as e:
                    say(f"the EA user's copy stays at {new_tag}: {e}")
            restart_services(host, dict(restarted))
            st["last_apply"] = {"at": now_iso(), "from": old_tag, "to": new_tag, "result": "failed",
                                "detail": f"could not restart: {detail}"[:400]}
            save_status(paths, st)
            return 1
        if ok:
            say(f"{new_tag} is healthy: {detail}")
            for line in host.restart_user_units():
                say(f"warning: {line}")
                detail += f"; warning: {line}"
            st.update(installed=new_tag, installed_commit=commit[:7], previous=old_tag or old_current or "")
            st["last_apply"] = {"at": now_iso(), "from": old_tag, "to": new_tag, "result": "ok",
                                "detail": detail}
            if installed_rows:
                st["last_apply"]["packages"] = _labels(installed_rows)
                st["packages"] = {"version": new_tag, "at": now_iso(), "installed": installed_rows}
            else:
                st.pop("packages", None)
            if resident_entry:
                st["resident_packages"] = resident_entry
            else:
                st.pop("resident_packages", None)
            if (st.get("held_back") or {}).get("version") and \
                    us.version_key(st["held_back"]["version"]) and \
                    us.version_key(st["held_back"]["version"]) <= us.version_key(new_tag):
                st.pop("held_back", None)
            try:
                notes = release_notes(paths, new_tag, old_tag)
            except Exception as e:      # the notes never undo an update
                notes = None
                say(f"release notes for {new_tag}: {e}")
            if notes:
                record_notes(st, notes)
                say(f"{new_tag}: {notes['count']} change(s) since "
                    f"{notes['previous'] or 'the start'} ({notes['source']})")
            _set_behind(paths, st)
            prune(paths.releases)
            prune_pinned(paths.dir)
            save_status(paths, st)
            _keep_native_app(paths)
            _keep_codex(paths, st)
            save_status(paths, st)
            return 0
        say(f"{new_tag} failed the health gate ({detail}); switching back")
        if old_current:
            switch(paths.releases, old_current)
        if old_previous:
            switch(paths.releases, old_previous, "previous")
        if old_commit:
            try:
                update_lanes(paths, ref=old_commit, expect=old_commit, source=None)
            except UpdateError as e:
                say(f"the EA user's copy stays at {new_tag}: {e}")
        marks = {names[r]: host.log_mark(names[r], r) for r in roles}
        back, problems2 = restart_services(host, names)
        ok2, detail2 = check_health(host, back, marks, befores, **gate_kw) if not problems2 \
            else (False, "; ".join(problems2))
        say(f"{old_tag or old_current}: " + ("healthy again" if ok2 else f"STILL UNHEALTHY: {detail2}"))
        return _held(paths, st, new_tag, old_tag, f"failed the health gate: {detail}",
                     after=("healthy" if ok2 else f"unhealthy: {detail2}"))


def _held(paths: Paths, st: dict, tag: str, old: str, reason: str, after: str = "",
          packages: list[str] | None = None, command: str = "", pinned: str = "",
          retry: dict | None = None) -> int:
    """Record `tag` as held back. A hold for `packages` names the command
    that installs them and why the pinned list did not (`pinned`), and the
    next run tries the release again; after a failed pinned install,
    `retry` says when (install_key, attempts, unsatisfiable, retry_at)."""
    st["held_back"] = {"version": tag, "at": now_iso(), "reason": reason[:600]}
    if packages:
        st["held_back"].update(packages=packages[:20], command=command[:2000], pinned=pinned[:300],
                               **(retry or {}))
    st["last_apply"] = {"at": now_iso(), "from": old, "to": tag, "result": "rolled-back" if after else "held",
                        "detail": (reason + (f"; {old or 'the old release'} {after}" if after else ""))[:400]}
    save_status(paths, st)
    say(f"{tag} held back: {reason}" + (f"; run: {command}" if command else ""))
    return 1


def rollback(paths: Paths, host=None, gate_kw: dict | None = None) -> int:
    host = host or Host(paths.private)
    with Lock(paths.lock):
        cur, prev = link_target(paths.releases, "current"), link_target(paths.releases, "previous")
        if not prev or not (paths.releases / prev).is_dir():
            raise UpdateError("no previous release to switch back to")
        st = base_status(paths)
        prev_commit = (paths.releases / prev / ".deployed-commit").read_text().strip() \
            if (paths.releases / prev / ".deployed-commit").exists() else ""
        if prev_commit:
            update_lanes(paths, ref=prev_commit, expect=prev_commit, source=None)
        switch(paths.releases, prev)
        switch(paths.releases, cur, "previous")
        names = installed_services(host)
        befores = {n: host.log_before(n, r) for r, n in names.items()}
        marks = {n: host.log_mark(n, r) for r, n in names.items()}
        restarted, problems = restart_services(host, names)
        ok, detail = check_health(host, restarted, marks, befores, **(gate_kw or {})) if not problems \
            else (False, "; ".join(problems))
        if ok:
            for line in host.restart_user_units():
                say(f"warning: {line}")
                detail += f"; warning: {line}"
        st = base_status(paths)
        if us.version_key(cur or ""):
            st["held_back"] = {"version": cur, "at": now_iso(), "reason": "rolled back by hand"}
        st["last_apply"] = {"at": now_iso(), "from": cur, "to": prev, "result": "manual rollback",
                            "detail": detail}
        save_status(paths, st)
        say(f"switched back to {prev}: {detail}")
        return 0 if ok else 1


# ── the root step ────────────────────────────────────────────────────

def _chown_tree(top: Path, uid: int, gid: int) -> None:
    for dirpath, dirs, files in os.walk(top, followlinks=False):
        for n in dirs + files:
            os.chown(os.path.join(dirpath, n), uid, gid, follow_symlinks=False)
    os.chown(top, uid, gid, follow_symlinks=False)


def _close_tree(top: Path) -> None:
    """Take group and other write from every file and folder under `top`,
    itself too: a release is its owner's alone to change. Root runs this in
    a tree the owner holds, so no link is followed on the way."""
    def close(fd: int) -> None:
        mode = stat.S_IMODE(os.fstat(fd).st_mode)
        if mode & 0o022:
            os.fchmod(fd, mode & ~0o022)
    for _path, _dirs, files, at in os.fwalk(top, follow_symlinks=False):
        close(at)
        for n in files:
            st = os.stat(n, dir_fd=at, follow_symlinks=False)
            if stat.S_ISREG(st.st_mode) and st.st_mode & 0o022:
                fd = os.open(n, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=at)
                try:
                    close(fd)
                finally:
                    os.close(fd)


def _label_for(tree: Path) -> str:
    inst = us.installed(tree)
    if inst["version"]:
        return inst["version"]
    if re.fullmatch(r"[0-9a-f]{4,40}", inst["commit"] or ""):
        return f"commit-{inst['commit'][:12]}"
    return "migrated-" + datetime.now().strftime("%Y%m%d%H%M%S")


def _pin_from_release(release: Path, private: Path, uid: int, gid: int) -> str:
    """Pin the trust root from the first installed release's
    .release-key.pub when update.json pins none yet; a note for the
    layout's message."""
    try:
        text = (release / KEY_FILE).read_text()
    except OSError:
        return f"; no {KEY_FILE} in {release.name}, so no release key is pinned yet"
    try:
        if pin_key(private, text, uid=uid, gid=gid):
            return f"; release key pinned in {private / 'update.json'}"
    except (VerifyError, OSError) as e:
        return f"; release key not pinned: {e}"
    return ""


def layout(live: Path, owner: str, seed: Path | None = None, releases: Path | None = None,
           private: Path | None = None) -> str:
    """Root, once: /opt/ea-system becomes a root-owned link to
    <releases>/current, the owner's link to a release directory. A plain
    tree moves in as the first release; with no tree, `seed` (an export)
    does. The release key of the first release is pinned in the owner's
    update.json (`private`, default EA_PRIVATE_DIR, else .ea-private in the
    owner's home) unless that already pins one. Idempotent: on the layout
    it only sets the owner and modes, and pins a key when none is."""
    import pwd
    releases = releases or us.releases_dir(live)
    pw = pwd.getpwnam(owner)
    if private is None:
        # Spelled here, not asked of owner_trust: this is the directory of
        # `owner`, another account than the one that runs this step (root),
        # and the updater imports nothing of a tree it has not checked.
        env_priv = os.environ.get("EA_PRIVATE_DIR")
        private = Path(env_priv) if env_priv else Path(pw.pw_dir) / ".ea-private"
    gid = _ea_gid()
    gid = gid if gid >= 0 else pw.pw_gid
    am_root = os.geteuid() == 0
    if releases.is_symlink() or (releases.exists() and not releases.is_dir()):
        raise UpdateError(f"{releases} exists and is not a directory")
    releases.mkdir(mode=0o750, exist_ok=True)
    if am_root:
        os.chown(releases, pw.pw_uid, gid)
    os.chmod(releases, 0o2750)
    link = f"{releases.name}/current"
    if live.is_symlink():
        if os.readlink(live) != link:
            raise UpdateError(f"{live} links to {os.readlink(live)!r}, not {link!r}; fix it by hand")
        cur = link_target(releases, "current")
        if not cur or not (releases / cur).is_dir():
            raise UpdateError(f"{releases}/current names no release")
        _close_tree(releases / cur)
        return (f"{live} is already the release layout (current: {cur})"
                + _pin_from_release(releases / cur, private, pw.pw_uid, pw.pw_gid))
    if live.exists() and not live.is_dir():
        raise UpdateError(f"{live} is neither a directory nor the layout's link")
    src = live if live.is_dir() else seed
    if src is None or not Path(src).is_dir():
        raise UpdateError(f"no {live} and no --seed to make the first release from")
    label = _label_for(Path(src))
    dest = releases / label
    n = 1
    while dest.exists():
        dest = releases / f"{label}-{n}"
        n += 1
    shutil.move(str(src), str(dest))
    if am_root:
        _chown_tree(dest, pw.pw_uid, gid)
    _close_tree(dest)
    os.chmod(dest, 0o750)
    switch(releases, dest.name)
    if am_root:
        os.chown(releases / "current", pw.pw_uid, gid, follow_symlinks=False)
    tmp = live.with_name(f".{live.name}.new")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    os.symlink(link, tmp)
    os.replace(tmp, live)
    return f"{live} -> {link} -> {dest.name}" + _pin_from_release(dest, private, pw.pw_uid,
                                                                    pw.pw_gid)


# ── the relay host ───────────────────────────────────────────────────

def relay_channel(path: Path = RELAY_CHANNEL_FILE) -> str:
    try:
        word = (path.read_text().split() or ["latest"])[0]
    except OSError:
        return "latest"
    return word if word in ("latest", "stable", "off") else "latest"


def relay_healthy(url: str = RELAY_HEALTH, tries: int = 15) -> bool:
    import urllib.request
    for _ in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(1)
    return False


def relay_trust_root(src: Path, state: Path) -> str:
    """The relay's pinned release key: state/release-key.pub, outside the
    clone a release replaces. The first run copies the clone's
    .release-key.pub there; after that no release changes it, and a new
    key is the operator's to copy in."""
    pin = state / RELAY_PIN_FILE
    if pin.exists() or pin.is_symlink():
        return _read_key_file(pin, os.geteuid())
    try:
        text = (src / KEY_FILE).read_text()
    except OSError:
        raise VerifyError(f"no {KEY_FILE} at {src / KEY_FILE} and no {pin}: nothing can be verified")
    release_keys(text)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = pin.with_name(pin.name + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, 0o644)
    os.replace(tmp, pin)
    say(f"pinned the release key of {src / KEY_FILE} in {pin} (first use)")
    return text


def relay(base: Path = RELAY_BASE, state: Path = RELAY_STATE, *, dry_run: bool = False,
          channel: str | None = None, repo_url: str = REPO_URL, healthy=relay_healthy,
          runner=subprocess.run) -> int:
    """The relay host's updater: the newest signed release on the channel
    and on main, whose key list the pinned trust root covers, installed by
    that release's own relay/install.sh --tag."""
    src = base / "src"
    channel = channel or relay_channel()
    if channel == "off":
        say("relay updates are off (/etc/tacitus-relay/update-channel)")
        return 0
    if "--tag)" not in _read(src / "relay" / "install.sh"):
        say("relay/install.sh takes no --tag yet; nothing installed")
        return 0
    cache, signers = state / "tacitus.git", state / "allowed_signers"
    status_path = state / "status.json"
    try:
        st = json.loads(status_path.read_text())
    except (OSError, ValueError):
        st = {}
    pinned = relay_trust_root(src, state)
    write_signers_text(pinned, signers)
    fetch_tags(cache, repo_url)
    head = git_out(src, "rev-parse", "HEAD")
    at = [t for t in git_out(cache, "tag", "--points-at", head, "--list", "v*").splitlines()
          if us.version_key(t)]
    installed = max(at, key=us.version_key) if at else ""
    held = (st.get("held_back") or {}).get("version", "")
    refused: list = []
    got = pick(cache, channel, signers, installed=installed, held=held,
               keys=set(release_keys(pinned)), refused=refused)
    _record_key_change(st, refused)
    st.update(channel=channel, installed=installed, installed_commit=head[:7], checked_at=now_iso())
    if got is None or got[1] == head:
        say(f"relay up to date at {installed or head[:7]} on {channel}")
        _write_json(status_path, st)
        return 0
    tag, commit, _ = got
    say(f"relay: {tag} to install over {installed or head[:7]}")
    if dry_run:
        return 0
    scratch = Path(tempfile.mkdtemp(prefix="relay-update-"))
    try:
        tree = export_tree(cache, commit, scratch / tag, tag)
        r = runner(_relay_install(tree, tag, commit), cwd=str(tree))
        now_head = git(src, "rev-parse", "HEAD", check=False).stdout.strip()
        if r.returncode == 0 and now_head == commit and healthy():
            st.update(installed=tag, installed_commit=commit[:7])
            st["last_apply"] = {"at": now_iso(), "from": installed, "to": tag, "result": "ok"}
            _write_json(status_path, st)
            say(f"relay at {tag}")
            return 0
        why = (f"install.sh exited {r.returncode}" if r.returncode else
               "the clone is not at the tag" if now_head != commit else "/healthz did not answer")
        say(f"relay: {tag} failed ({why}); switching back")
        if installed:
            old = export_tree(cache, git_out(cache, "rev-parse", f"refs/tags/{installed}^{{commit}}"),
                              scratch / installed, installed)
            runner(_relay_install(old, installed, git_out(cache, "rev-parse", f"refs/tags/{installed}^{{commit}}")),
                   cwd=str(old))
        st["held_back"] = {"version": tag, "at": now_iso(), "reason": why}
        st["last_apply"] = {"at": now_iso(), "from": installed, "to": tag, "result": "rolled-back",
                            "detail": why}
        _write_json(status_path, st)
        return 1
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _relay_install(tree: Path, tag: str, commit: str) -> list[str]:
    """A release's own relay/install.sh --tag, with the commit this updater
    verified (`--expect-commit`) when that install.sh takes it, so the
    script refuses a tag that names another commit by the time it fetches."""
    script = tree / "relay" / "install.sh"
    expect = ["--expect-commit", commit] if "--expect-commit)" in _read(script) else []
    return ["bash", str(script), *expect, "--tag", tag]


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _write_json(path: Path, doc: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(dict(doc, written_at=now_iso()), indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


# ── commands ─────────────────────────────────────────────────────────

def _print_status(st: dict, as_json: bool) -> None:
    if as_json:
        print(json.dumps(st, indent=1, sort_keys=True))
        return
    print(f"mode:       {st.get('mode')}")
    print(f"channel:    {st.get('channel')} ({st.get('channel_source')})")
    print(f"installed:  {st.get('installed') or '-'} ({st.get('installed_commit') or '?'})")
    behind = st.get("behind") or {}
    print(f"newest:     {st.get('latest_on_channel') or '-'}"
          + (f" (checked {st['checked_at']})" if st.get("checked_at") else "")
          + (f", {behind['changes']} change(s) behind"
             if behind.get("changes") and behind.get("tag") == st.get("latest_on_channel") else ""))
    notes = st.get("notes") or {}
    if notes.get("tag") and notes["tag"] == st.get("installed"):
        print(f"changes:    {notes.get('count', 0)} in {notes['tag']} since "
              f"{notes.get('previous') or 'the start'}"
              + (f" ({notes['notes_url']})" if notes.get("notes_url") else ""))
        for c in (notes.get("changes") or [])[:3]:
            print(f"            - {c.get('subject')}")
        for s in notes.get("owner_steps") or []:
            print(f"owner step: {s.get('step')}")
    last = st.get("last_apply") or {}
    if last:
        print(f"last apply: {last.get('at')} {last.get('from') or '?'} -> {last.get('to')}: "
              f"{last.get('result')}" + (f" ({last['detail']})" if last.get("detail") else ""))
    pk = st.get("packages") or {}
    if pk.get("version") and pk["version"] == st.get("installed"):
        print(f"packages:   {', '.join(_labels(pk.get('installed') or []))} (installed with "
              f"{pk['version']} from its pinned list)")
    rp = st.get("resident_packages") or {}
    if rp.get("why") and rp.get("version") == st.get("installed"):
        print(f"assistant's packages: not installed ({rp['why']})"
              + (f"; the next try is after {rp['retry_after']}" if rp.get("retry_after") and rp.get("final") is False
                 else "; not tried again for this release" if rp.get("final") else ""))
    cx = st.get("codex") or {}
    if cx.get("version") or cx.get("why"):
        print(f"Codex:      {cx.get('version') or '?'}" + (f" ({cx['why']})" if cx.get("why") else ""))
    held = st.get("held_back") or {}
    if held:
        print(f"held back:  {held.get('version')} ({held.get('reason')})")
        if held.get("command"):
            print(f"owner step: {held['command']}")
    if st.get("last_error"):
        print(f"last error: {st['last_error'].get('at')} {st['last_error'].get('error')}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="install signed Tacitus releases (docs/updates.md)")
    ap.add_argument("--live", help="the code tree the services run (default /opt/ea-system)")
    ap.add_argument("--releases", help="the release directory (default <live>.releases)")
    ap.add_argument("--private", help="the owner-private directory (default EA_PRIVATE_DIR)")
    ap.add_argument("--ea-dir", help="the EA tree (default EA_DIR, else ~/.ea)")
    ap.add_argument("--lanes", help="the EA user's copy (default <ea-bot home>/ea-system)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("status")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("check")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("apply")
    p.add_argument("--tag")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--wait", type=float, default=IDLE_WAIT_S, help="seconds to wait for idle")
    p = sub.add_parser("run")
    p.add_argument("--jitter", type=float, default=0, help="wait up to this many seconds first")
    sub.add_parser("restart")
    sub.add_parser("verify")
    sub.add_parser("rollback")
    sub.add_parser("channel")
    p = sub.add_parser("layout")
    p.add_argument("--owner", required=True)
    p.add_argument("--seed")
    p = sub.add_parser("next-version")
    p.add_argument("--repo", default=".")
    p.add_argument("--head", default="HEAD")
    p.add_argument("--main", default="HEAD")
    p.add_argument("--github-repo", help="OWNER/NAME: also read the markers in the body of the "
                                         "pull request the released commit merged (CI)")
    p = sub.add_parser("allowed-signers")
    p.add_argument("--key", default=str(TREE / KEY_FILE))
    p = sub.add_parser("verify-tag")
    p.add_argument("--repo", default=".")
    p.add_argument("--tag", required=True)
    p.add_argument("--key", default=str(TREE / KEY_FILE))
    p = sub.add_parser("relay")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--channel", choices=("latest", "stable", "off"))
    a = ap.parse_args(argv)

    try:
        if a.cmd == "next-version":
            out = next_version(Path(a.repo), a.head, a.main, a.github_repo)
            if out:
                print(out)
            return 0
        if a.cmd == "allowed-signers":
            sys.stdout.write(allowed_signers(Path(a.key).read_text()))
            return 0
        if a.cmd == "verify-tag":
            with tempfile.TemporaryDirectory() as td:
                signers = write_signers(Path(a.key), Path(td) / "allowed_signers")
                print(verify_tag(Path(a.repo), a.tag, signers))
            return 0
        if a.cmd == "relay":
            return relay(dry_run=a.dry_run, channel=a.channel)
        paths = Paths(a.live, a.releases, a.private, a.ea_dir,
                      lanes=(a.lanes if a.lanes else None))
        if a.cmd == "layout":
            say(layout(paths.live, a.owner, Path(a.seed) if a.seed else None, paths.releases,
                       Path(a.private) if a.private else None))
            return 0
        channel, source = us.effective_channel(paths.live, paths.private, paths.ea)
        kind = us.tree_kind(paths.live)
        if a.cmd == "channel":
            print(channel)
            return 0
        if a.cmd == "status":
            _print_status(base_status(paths), a.json)
            return 0
        if a.cmd == "check":
            st = base_status(paths)
            if channel == "off":
                _print_status(st, a.json)
                return 0
            with Lock(paths.lock):
                try:
                    target = resolve_target(paths, st, channel=channel, tag=None)
                except UpdateError as e:
                    st["last_error"] = {"at": now_iso(), "error": str(e)}
                    save_status(paths, st)
                    raise
                st.pop("last_error", None)
                save_status(paths, st)
            st["update_due"] = target[0] if target else ""
            if not st.get("latest_on_channel"):
                print(f"[update] warning: no release on {channel} is a tag signed by the pinned "
                      "key on a commit in main's history; nothing can install "
                      "(docs/updates.md, Supply chain)", file=sys.stderr, flush=True)
            if a.json:
                _print_status(st, True)
            else:
                say(f"{target[0]} is due on {channel}" if target else
                    f"up to date on {channel} (newest {st.get('latest_on_channel') or 'none'})")
            return 0
        if a.cmd == "run":
            if kind == "container":
                say("the code is in the image; docs/docker.md 'Upgrade' updates it")
                return 0
            if channel == "off":
                save_status(paths, base_status(paths))
                return 0
            if kind != "layout":
                st = base_status(paths)
                st["last_error"] = {"at": now_iso(), "error": "channel on, but no release layout "
                                    "(sudo bash deploy/harden-permissions.sh)"}
                save_status(paths, st)
                say(st["last_error"]["error"])
                return 0
            if a.jitter > 0:
                time.sleep(random.uniform(0, a.jitter))
            return apply(paths, channel=channel, quiet=True)
        if a.cmd == "apply":
            if kind == "container" and not a.dry_run:
                raise UpdateError("the code is in the image: git fetch --tags && git checkout "
                                  "<tag> && docker compose build && docker compose up -d")
            if channel == "off" and not a.tag:
                say(f"updates are off ({source}); name a release with --tag to install one")
                return 0
            return apply(paths, channel=channel if channel != "off" else "latest", tag=a.tag,
                         dry_run=a.dry_run, idle_timeout=a.wait)
        if a.cmd == "rollback":
            return rollback(paths)
        host = Host(paths.private)
        names = installed_services(host)
        roles = list(names)
        if a.cmd == "restart":
            busy = wait_idle(paths)
            if busy:
                raise UpdateError("still busy: " + ", ".join(busy))
            befores = {names[r]: host.log_before(names[r], r) for r in roles}
            marks = {names[r]: host.log_mark(names[r], r) for r in roles}
            restarted, problems = restart_services(host, names)
            if problems:
                raise UpdateError("; ".join(problems))
            ok, detail = check_health(host, restarted, marks, befores)
            if ok:
                for line in host.restart_user_units():
                    say(f"warning: {line}")
        else:   # verify: the gate's checks on what runs now
            results = [verify_now(host, r, names[r]) for r in roles]
            ok = all(r[0] for r in results)
            detail = "; ".join(r[1] for r in results) or "no service installed"
        say(("healthy: " if ok else "UNHEALTHY: ") + detail)
        return 0 if ok else 1
    except (UpdateError, OSError, subprocess.SubprocessError) as e:
        say(f"error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
