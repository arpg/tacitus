"""scripts/dev/bump_image_pins.py and the monthly workflow that runs it.

The vendors' answers are made up; nothing here reaches the network.
"""
from __future__ import annotations

import datetime as dt
import http.client
import importlib.util
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "image-pins.yml"
spec = importlib.util.spec_from_file_location("bump_image_pins", ROOT / "scripts" / "dev" / "bump_image_pins.py")
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)

NOW = dt.datetime(2030, 5, 20, tzinfo=dt.timezone.utc)
OLD, NEW = "2030-05-01T10:00:00.123Z", "2030-05-10T10:00:00Z"
X64, ARM64 = "a" * 64, "b" * 64
CLAUDE_NPM, CODEX_NPM = "https://registry.npmjs.org/@anthropic-ai/claude-code", "https://registry.npmjs.org/@openai/codex"
STABLE = "https://downloads.claude.ai/claude-code/apt/stable/dists/stable/main/binary-amd64/Packages"
MANIFEST = "https://downloads.claude.ai/claude-code-releases/2.1.10/manifest.json"
CRON = f"{pins.GITHUB}aptible/supercronic/releases"
DOCKERFILE = "\n".join(["FROM base"] + [
    f"ARG {p}_VERSION={v}\nARG {p}_SHA256_X64={'0' * 64}\nARG {p}_SHA256_ARM64={'1' * 64}"
    for p, v in (("CLAUDE_CODE", "2.1.9"), ("CODEX", "0.9.0"), ("SUPERCRONIC", "v0.2.9"))] + ["RUN true", ""])


def _npm(tag, top, versions, withdrawn=()):
    return {"dist-tags": {tag: top}, "time": versions,
            "versions": {v: {"deprecated": "do not use"} if v in withdrawn else {} for v in versions}}


def _release(tag, when, x64="", arm64="", **more):
    return {"tag_name": tag, "published_at": when, "draft": False, "prerelease": False, **more,
            "assets": [{"name": x64, "digest": f"sha256:{X64}", "updated_at": when},
                       {"name": arm64, "digest": f"sha256:{ARM64}", "updated_at": when}]}


def _packages(*versions):
    return "\n".join(f"Package: claude-code\nVersion: {v}-1\nArchitecture: amd64\n" for v in versions)


def _answers():
    cron = _release("v0.2.10", OLD, "supercronic-linux-amd64", "supercronic-linux-arm64")
    return {
        CLAUDE_NPM: _npm("stable", "2.1.10", {"2.1.9": OLD, "2.1.10": OLD}),
        STABLE: _packages("2.1.9", "2.1.10"),
        MANIFEST:
            {"version": "2.1.10", "platforms": {"linux-x64": {"checksum": X64}, "linux-arm64": {"checksum": ARM64}}},
        CODEX_NPM:
            _npm("latest", "0.10.0", {"0.9.0": OLD, "0.10.0": OLD, "0.10.0-linux-x64": OLD, "0.11.0-alpha.1": OLD}),
        f"{pins.GITHUB}openai/codex/releases/tags/rust-v0.10.0":
            _release("rust-v0.10.0", OLD, "codex-npm-linux-x64-0.10.0.tgz", "codex-npm-linux-arm64-0.10.0.tgz"),
        CRON: [_release("v0.4.0", OLD, draft=True), _release("v0.3.0", OLD, prerelease=True),
               _release("v0.2.11; true", OLD), _release("v0.2.11\nRUN true", OLD), cron],
        f"{CRON}/tags/v0.2.10": cron,
    }


def _digest(url):
    return ARM64 if "arm64" in url else X64


def _bump(answers, digest=_digest):
    def get(url, signed=False):
        assert signed == url.endswith("/manifest.json"), "the manifest, and only it, has a signature to check"
        return answers[url] if isinstance(answers[url], str) else json.dumps(answers[url])
    return pins.bump(DOCKERFILE, NOW, get=get, digest=digest)


def test_newer_versions_change_their_version_and_sum_lines_only():
    text, lines = _bump(_answers())
    assert text == (DOCKERFILE.replace("0" * 64, X64).replace("1" * 64, ARM64)
                    .replace("=2.1.9\n", "=2.1.10\n").replace("=0.9.0\n", "=0.10.0\n").replace("=v0.2.9\n", "=v0.2.10\n"))
    assert [line.split(", out since 2030-05-01")[0] for line in lines] == [
        "- Claude Code 2.1.9 to 2.1.10", "- Codex 0.9.0 to 0.10.0", "- supercronic v0.2.9 to v0.2.10"]


def test_a_version_too_new_withdrawn_not_current_or_behind_is_left_alone():
    answers = _answers()
    # 2.1.10 came out ten days ago, 2.1.11 is withdrawn, 2.1.12 is past the vendor's stable one.
    answers[CLAUDE_NPM] = _npm("stable", "2.1.11", {"2.1.9": OLD, "2.1.10": NEW, "2.1.11": OLD, "2.1.12": OLD}, ("2.1.11",))
    answers[STABLE] = _packages("2.1.9", "2.1.10", "2.1.11", "2.1.12")
    answers[CODEX_NPM] = _npm("latest", "0.8.0", {"0.8.0": OLD})
    answers[CRON] = [_release("v0.2.10", NEW), _release("v0.2.9", OLD)]
    assert _bump(answers) == (DOCKERFILE, [])


def test_a_claude_code_version_that_was_never_stable_is_passed_over():
    answers = _answers()
    answers[CLAUDE_NPM] = _npm("stable", "2.1.12", {v: OLD for v in ("2.1.9", "2.1.10", "2.1.11")} | {"2.1.12": NEW})
    answers[STABLE] = _packages("2.1.9", "2.1.10", "2.1.12")
    assert _bump(answers)[1][0].startswith("- Claude Code 2.1.9 to 2.1.10,")
    answers[STABLE] = "<html>not a package list</html>"
    with pytest.raises(pins.Refused, match="Claude Code.*list of stable versions"):
        _bump(answers)


@pytest.mark.parametrize("name", ["supercronic-linux-amd64", "supercronic-linux-arm64"])
def test_a_new_file_in_an_old_release_is_refused(name):
    answers = _answers()
    file = next(a for a in answers[f"{CRON}/tags/v0.2.10"]["assets"] if a["name"] == name)
    file["updated_at"] = "2030-05-19T23:00:00Z"
    with pytest.raises(pins.Refused, match=f"supercronic.*{name} changed on 2030-05-19"):
        _bump(answers)


@pytest.mark.parametrize("stated", ["", "a" * 63, "A" * 64, "a" * 64 + "\nRUN true"])
def test_a_sum_that_is_not_64_hex_digits_is_refused(stated):
    answers = _answers()
    answers[MANIFEST]["platforms"]["linux-arm64"]["checksum"] = stated
    with pytest.raises(pins.Refused, match="Claude Code.*ARM64 is not a SHA-256"):
        _bump(answers, digest=lambda url: stated if "arm64" in url else X64)


def test_a_download_with_another_sum_or_no_answer_is_refused():
    with pytest.raises(pins.Refused, match="Codex.*ARM64 does not have the vendor's checksum"):
        _bump(_answers(), digest=lambda url: "c" * 64 if "codex" in url and "arm64" in url else _digest(url))
    for missing in _answers():
        with pytest.raises(pins.Refused):
            _bump({k: v for k, v in _answers().items() if k != missing})
    answers = _answers()
    answers[MANIFEST]["version"] = "2.1.8"
    with pytest.raises(pins.Refused, match="the manifest is for 2.1.8"):
        _bump(answers)


def test_an_answer_that_is_cut_off_is_refused():
    def cut(url, signed=False):
        raise http.client.IncompleteRead(b"{", 99)
    with pytest.raises(pins.Refused, match="Claude Code: IncompleteRead"):
        pins.bump(DOCKERFILE, NOW, get=cut)


# A key made for this test, its signature on "made up" and its revocation.
KEY_ID = "93A17F824CFB22E420DC13CE631D27DF21844D0A"
KEY = b"""\
-----BEGIN PGP PUBLIC KEY BLOCK-----

mDMEazEkkRYJKwYBBAHaRw8BAQdA2C5vYnXyQYzgpAR7cEVc2LgrfpP0rZXkcooz
ZKI8X8m0DUEgbWFkZS11cCBrZXmIkAQTFgoAOBYhBJOhf4JM+yLkINwTzmMdJ98h
hE0KBQJrMSSRAhsDBQsJCAcCBhUKCQgLAgQWAgMBAh4BAheAAAoJEGMdJ98hhE0K
E4cBANUKAu4OhU3/sTwDHhIBsJQlWa/DLDe/k41eTp13GKMeAQD//fdgLD/eaqtG
dJm6lwN9IGWRMTHAr5whTTJn9vXYCA==
=I9fa
-----END PGP PUBLIC KEY BLOCK-----
"""
SIGNATURE = b"""\
-----BEGIN PGP SIGNATURE-----

iHUEABYKAB0WIQSToX+CTPsi5CDcE85jHSffIYRNCgUCazEkkQAKCRBjHSffIYRN
CmbPAQD47TEHRnrXJQbTncgvHD/AsLJghoP5CRr1yiANXiinMwEAvuEmrWQcmRM8
Vs+ILkGvO2+7EcGMpXVblB1X2k6ocgQ=
=W74I
-----END PGP SIGNATURE-----
"""
REVOCATION = b"""\
-----BEGIN PGP PUBLIC KEY BLOCK-----
Comment: This is a revocation certificate

iHcEIBYKACAWIQSToX+CTPsi5CDcE85jHSffIYRNCgUCazEkkQIdAAAKCRBjHSff
IYRNCvY3APd8i11V6AMKLoWo3B4hK6COQbzujA7HqC0znlYwjSxJAQDM/66/KYpZ
U6Xc+e98YNoGkiKa01frRtLpFE8MJCPaCQ==
=zdIZ
-----END PGP PUBLIC KEY BLOCK-----
"""


@pytest.mark.skipif(not shutil.which("gpg"), reason="needs gpg")
def test_the_manifest_needs_the_signature_of_the_vendors_key(monkeypatch):
    pins.check_signature(b"made up", SIGNATURE, KEY, KEY_ID)
    for body, sig, key, fingerprint in ((b"made up.", SIGNATURE, KEY, KEY_ID), (b"made up", b"", KEY, KEY_ID),
                                        (b"made up", SIGNATURE, KEY + REVOCATION, KEY_ID),
                                        (b"made up", SIGNATURE, KEY, pins.CLAUDE_KEY)):
        with pytest.raises(pins.Refused, match="does not have the vendor's signature"):
            pins.check_signature(body, sig, key, fingerprint)

    class Answer(bytes):
        __enter__, __exit__, read = (lambda self: self), (lambda self, *_: None), (lambda self: bytes(self))
    asked = {MANIFEST: b"made up", MANIFEST + ".sig": SIGNATURE, "https://downloads.claude.ai/keys/claude-code.asc": KEY}
    monkeypatch.setattr(pins, "_open", lambda url: Answer(asked[url]))
    assert pins.get_text(MANIFEST) == "made up"
    with pytest.raises(pins.Refused):  # the signature is good, and the key is not the vendor's
        pins.get_text(MANIFEST, signed=True)


def test_a_refusal_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(pins, "DOCKERFILE", tmp_path / "Dockerfile")
    pins.DOCKERFILE.write_text(DOCKERFILE)

    def refuse(text, now):
        raise pins.Refused("Codex: no answer")
    monkeypatch.setattr(pins, "bump", refuse)
    assert pins.main(["--write"]) == 1 and pins.DOCKERFILE.read_text() == DOCKERFILE
    out = capsys.readouterr()
    assert out.out == "" and "nothing is changed. Codex: no answer" in out.err
    monkeypatch.setattr(pins, "bump", lambda text, now: ("newer\n", ["- one"]))
    assert pins.main([]) == 0 and pins.DOCKERFILE.read_text() == DOCKERFILE
    assert pins.main(["--write"]) == 0 and pins.DOCKERFILE.read_text() == "newer\n"


def test_the_token_goes_to_github_alone_and_not_past_a_redirect(monkeypatch):
    asked = []
    monkeypatch.setattr(pins.urllib.request, "urlopen", lambda req, timeout: asked.append(req))
    monkeypatch.setenv("GH_TOKEN", "made-up")
    pins._open(pins.GITHUB + "openai/codex/releases")
    pins._open("https://registry.npmjs.org/@openai/codex")
    pins._open("https://github.com/aptible/supercronic/releases/download/v1.0.0/supercronic-linux-amd64")
    assert [r.unredirected_hdrs.get("Authorization") for r in asked] == ["Bearer made-up", None, None]
    assert not any(r.has_header("Authorization") for r in asked[1:]) and "Authorization" not in asked[0].headers


def test_the_files_checked_are_the_files_the_dockerfile_downloads():
    text = (ROOT / "Dockerfile").read_text()
    for _, prefix, _, _, url, words, _ in pins.PROGRAMS:
        p = "${platform}" if "${platform}" in text.split(f"${prefix}_SHA256_X64", 1)[1].split("sha256sum", 1)[0] else "${arch}"
        assert f'"{url.format(v="${" + prefix + "_VERSION}", p=p)}"' in text
        for arch, word in words.items():
            if p == "${platform}":
                assert f'platform={word}; sum="${prefix}_SHA256_{arch}"' in text
            else:
                assert f'{word}) sum="${prefix}_SHA256_{arch}"' in text
            text = pins.set_arg(text, f"{prefix}_SHA256_{arch}", X64)
        pins.set_arg(text, f"{prefix}_VERSION", "1.0.0")


def _workflow():
    if not WORKFLOW.exists():  # an installed tree and the container's copy carry no workflows
        pytest.skip("this copy of the repository has no workflow files")
    return pytest.importorskip("yaml").safe_load(WORKFLOW.read_text())


def test_the_workflow_has_no_secret_and_merges_nothing():
    wf, text = _workflow(), WORKFLOW.read_text()
    job = wf["jobs"]["propose"]
    assert wf["permissions"] == {} and job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {"contents": "write", "pull-requests": "write", "actions": "write"}
    assert "secrets." not in text and "gh pr merge" not in text
    for step in job["steps"]:
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}$", step["uses"])


GH = """#!/usr/bin/env python3
import json, pathlib, subprocess, sys
args, here = sys.argv[1:], pathlib.Path(__file__).parent
flag = lambda name: args[args.index(name) + 1]
call = {"args": args}
if args[:2] == ["pr", "list"]:
    rows = [r for r in json.loads((here / "prs.json").read_text())
            if r["head"] == flag("--head") and flag("--state") in ("all", r["state"])]
    subprocess.run(["jq", "-c", flag("--jq")], input=json.dumps(rows), text=True, check=True)
elif args[:2] == ["workflow", "run"]:
    call["pushed"] = subprocess.run(["git", "ls-remote", "origin", "refs/heads/" + flag("--ref")],
                                    capture_output=True, text=True).stdout.split()[:1]
elif args[:2] == ["pr", "create"]:
    call["body"] = pathlib.Path(flag("--body-file")).read_text()
with open(here / "calls", "a") as f:
    f.write(json.dumps(call) + "\\n")
"""
# Stands in for the script: it changes a second file too, which must stay out of the commit.
SCRIPT = """import os, pathlib, sys
if os.environ["NEWER"] == "refused":
    sys.exit(1)
if os.environ["NEWER"] == "yes":
    print("- made-up 1 to 2")
    pathlib.Path("README").write_text("changed")
    if "--write" in sys.argv:
        pathlib.Path("Dockerfile").write_text("new pins")
"""


@pytest.fixture
def monthly_run(tmp_path):
    """Runs the workflow's own steps in a scratch repository with a stand-in for gh."""
    steps = _workflow()["jobs"]["propose"]["steps"]
    if not shutil.which("jq"):
        pytest.skip("needs jq")
    origin, work, bin_dir = tmp_path / "origin.git", tmp_path / "work", tmp_path / "bin"
    env = {**os.environ, "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}", "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_CONFIG_GLOBAL": "/dev/null", "RUNNER_TEMP": str(tmp_path), "GITHUB_SERVER_URL": "https://github.invalid",
           "GITHUB_REPOSITORY": "made/up"}

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], cwd=work, env=env,
                              check=True, capture_output=True, text=True).stdout.strip()
    for d in (origin, work / "scripts" / "dev", bin_dir):
        d.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, env=env)
    (bin_dir / "gh").write_text(GH)
    (bin_dir / "gh").chmod(0o755)
    (work / "scripts" / "dev" / "bump_image_pins.py").write_text(SCRIPT)
    (work / "Dockerfile").write_text("old pins")
    (work / "README").write_text("as it was")
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "main")
    git("remote", "add", "origin", str(origin))
    # The branch of an earlier pull request is still there, with a commit of its own.
    git("commit", "-q", "--allow-empty", "-m", "an earlier proposal")
    git("push", "-q", "origin", "HEAD~1:refs/heads/main", "HEAD:refs/heads/image-pins")
    git("reset", "-q", "--hard", "HEAD~1")
    main, earlier = git("rev-parse", "HEAD"), git("ls-remote", "origin", "image-pins").split()[0]

    def run(prs, newer):
        (bin_dir / "prs.json").write_text(json.dumps(prs))
        outputs, codes = {}, []
        for step in steps:
            wanted = {None: True, "steps.last.outputs.open == '0'": outputs.get("last", {}).get("open") == "0",
                      "steps.look.outputs.newer == 'true'": outputs.get("look", {}).get("newer") == "true"}[step.get("if")]
            if "run" not in step or not wanted or any(codes):
                continue
            out = tmp_path / f"output-{step.get('id')}"
            out.write_text("")
            done = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=work, capture_output=True, text=True,
                                  env={**env, **step["env"], "GITHUB_OUTPUT": str(out), "NEWER": newer})
            codes.append(done.returncode)
            outputs[step.get("id")] = dict(line.split("=", 1) for line in out.read_text().splitlines())
        log = bin_dir / "calls"
        git("fetch", "-q", "origin")
        assert git("rev-parse", "origin/main") == main, "nothing goes to main"
        return codes, [json.loads(line) for line in log.read_text().splitlines()], git, earlier
    return run


@pytest.mark.parametrize("prs", [[], [{"head": "image-pins", "state": "closed", "isCrossRepository": False},
                                      {"head": "image-pins", "state": "open", "isCrossRepository": True}]],
                         ids=["none-yet", "one-closed-and-one-from-a-fork"])
def test_newer_versions_open_one_pull_request_with_ci_on_its_branch(monthly_run, prs):
    codes, calls, git, _ = monthly_run(prs, "yes")
    assert codes == [0, 0, 0]
    assert [c["args"][:2] for c in calls] == [["pr", "list"], ["auth", "setup-git"], ["workflow", "run"], ["pr", "create"]]
    ci, opened = calls[2], calls[3]
    assert ci["args"][2:] == ["ci.yml", "--ref", "image-pins"]
    assert ci["pushed"] == [git("rev-parse", "origin/image-pins")], "CI starts on the commit that is proposed"
    assert opened["args"][2:6] == ["--base", "main", "--head", "image-pins"] and "- made-up 1 to 2" in opened["body"]
    assert "**Approve workflows to run**" in opened["body"], "GitHub refuses the merge until a person presses it"
    assert "until the checks that this starts have finished" in opened["body"], "the full CI leaves a green `ci` before that"
    assert "see that the full CI has passed" in opened["body"]
    assert "after 30 days: then close this" in opened["body"], "the monthly run opens no other while it is open"
    assert git("log", "--format=%an", "origin/main..origin/image-pins") == "github-actions[bot]"
    assert git("diff", "--name-only", "origin/main", "origin/image-pins") == "Dockerfile"
    assert git("show", "origin/image-pins:Dockerfile") == "new pins"


@pytest.mark.parametrize("state, newer, codes", [("open", "yes", [0]), ("closed", "no", [0, 0]), ("closed", "refused", [0, 1])])
def test_an_open_pull_request_nothing_newer_or_a_refusal_changes_nothing(monthly_run, state, newer, codes):
    ran, calls, git, earlier = monthly_run([{"head": "image-pins", "state": state, "isCrossRepository": False}], newer)
    assert ran == codes and [c["args"][:2] for c in calls] == [["pr", "list"]]
    assert git("rev-parse", "origin/image-pins") == earlier
