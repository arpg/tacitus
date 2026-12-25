"""How the ready-built Mac app is released and recorded, without a release:
scripts/dev/mac_helper_record.py, and the steps of
.github/workflows/mac-helper.yml run here with a stand-in for `gh` and a
local repository for GitHub."""
import hashlib
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "mac-helper.yml"
TOOL = "scripts/dev/mac_helper_record.py"
SOURCE_FILE = "deploy/macos/tacitus-native/app/main.swift"
_spec = importlib.util.spec_from_file_location("mac_helper_record", ROOT / TOOL)
rec = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rec)

ZIP = b"made-up app"
CODE = {"arm64": "1" * 40, "x86_64": "2" * 40}
APP_JSON = {"file": "Tacitus.app.zip", "version": "1", "sha256": hashlib.sha256(ZIP).hexdigest(),
            "size": len(ZIP), "code_hashes": CODE}


def git(cwd, *args):
    r = subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=cwd,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A checkout of main with the app's source, and its origin."""
    origin, here = tmp_path / "origin.git", tmp_path / "here"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(here))
    git(here, "checkout", "-q", "-b", "main")
    for rel in ("scripts/native_app.py", TOOL):
        (here / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, here / rel)
    push(here, SOURCE_FILE, "print(1)\n")
    monkeypatch.setattr(rec, "ROOT", here)
    return here


def push(here, rel, text):
    path = here / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(here, "add", "-A")
    git(here, "commit", "-qm", "change")
    git(here, "push", "-q", "origin", "main")
    return git(here, "rev-parse", "HEAD")


def app_json(tmp_path, **changes):
    path = tmp_path / "app.json"
    path.write_text(json.dumps({**APP_JSON, **changes}))
    return path


# ── a source is built once ───────────────────────────────────────────

def test_a_source_is_due_until_its_release_or_its_record_is_there(repo, tmp_path):
    first = rec.due()
    assert first["build"] is True and first["release"] == f"mac-helper-{first['source'][:12]}"
    push(repo, "README.md", "made-up\n")
    assert rec.due() == first                      # another commit, the same source
    git(repo, "push", "-q", "origin", f"HEAD:refs/tags/{first['release']}")
    assert rec.due()["build"] is False
    push(repo, SOURCE_FILE, "print(2)\n")
    second = rec.due()
    assert second["build"] is True and second["source"] != first["source"]
    record = rec.make(app_json(tmp_path), second["source"])
    push(repo, rec.native_app.RECORD_PATH, rec.text(record))
    assert rec.due()["build"] is False             # recorded: a lost release is not built anew


def test_no_answer_from_github_is_not_a_missing_release(repo):
    git(repo, "remote", "set-url", "origin", str(repo / "nowhere"))
    with pytest.raises(rec.Refused, match="did not answer"):
        rec.due()


def test_the_record_of_a_build_has_the_form_the_mac_reads(repo, tmp_path):
    source = rec.source_at("HEAD")
    record = rec.make(app_json(tmp_path), source)
    assert record == {"release": rec.native_app.release_name(source), "sha256": APP_JSON["sha256"],
                      "size": len(ZIP), "cdhash": CODE, "source": source}
    assert rec.native_app.parse_record(rec.text(record)) == record
    with pytest.raises(ValueError):
        rec.make(app_json(tmp_path, size=0), source)


# ── the record against what GitHub has ───────────────────────────────

@pytest.fixture
def github(repo, tmp_path, monkeypatch):
    """The release of the source at HEAD, and an attestation for its app."""
    record = rec.make(app_json(tmp_path), rec.source_at("HEAD"))
    g = SimpleNamespace(files={"Tacitus.app.zip": ZIP, "helper.json": rec.text(record).encode()},
                        commit=git(repo, "rev-parse", "HEAD"), rc=0, asked=[], record=record)

    def fetch(release, dest, *, name="Tacitus.app.zip", limit=0):
        assert release == record["release"]
        dest.write_bytes(g.files[name])
    monkeypatch.setattr(rec.native_app, "fetch", fetch)
    real = subprocess.run

    def run(cmd, **kw):
        if cmd[0] != "gh":
            return real(cmd, **kw)
        g.asked.append(cmd)
        found = [{"verificationResult": {"signature": {"certificate": {"sourceRepositoryDigest": g.commit}}}}]
        return subprocess.CompletedProcess(cmd, g.rc, json.dumps(found), "no attestation")
    monkeypatch.setattr(rec.subprocess, "run", run)
    return g


def test_the_recorded_app_is_checked_against_its_attestation(repo, github):
    assert "no record" in rec.check()
    push(repo, rec.native_app.RECORD_PATH, rec.text(github.record))
    assert github.commit in rec.check()
    cmd = github.asked[0]
    assert cmd[:3] == ["gh", "attestation", "verify"] and "--deny-self-hosted-runners" in cmd
    for flag, value in (("--repo", "arpg/tacitus"), ("--source-ref", "refs/heads/main"),
                        ("--signer-workflow", "arpg/tacitus/.github/workflows/mac-helper.yml")):
        assert cmd[cmd.index(flag) + 1] == value
    github.rc = 1
    with pytest.raises(rec.Refused, match="does not say"):
        rec.check()


def test_an_app_from_another_commit_or_with_other_bytes_is_refused(repo, github):
    push(repo, rec.native_app.RECORD_PATH, rec.text(github.record))
    built_from = github.commit
    github.commit = push(repo, SOURCE_FILE, "print(2)\n")     # of main, with another source
    with pytest.raises(rec.Refused, match="not a commit of main"):
        rec.check()
    git(repo, "checkout", "-q", "-b", "side", built_from)
    (repo / "README.md").write_text("made-up\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "the same source, not of main")
    github.commit = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "main")
    with pytest.raises(rec.Refused, match="not a commit of main"):
        rec.check()
    github.commit, github.files["Tacitus.app.zip"] = built_from, ZIP[::-1]
    with pytest.raises(rec.native_app.AppError, match="sha256"):
        rec.check()


def test_fetch_writes_the_record_of_a_release(repo, github, capsys):
    assert rec.main(["fetch", github.record["release"]]) == 0
    assert (repo / rec.native_app.RECORD_PATH).read_text() == rec.text(github.record)
    github.files["Tacitus.app.zip"] = b"x"
    assert rec.main(["fetch", github.record["release"]]) == 1
    assert "not the app" in capsys.readouterr().err


# ── the workflow ─────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def flow():
    yaml = pytest.importorskip("yaml")
    if not WORKFLOW.exists():
        pytest.skip("this copy of the repository has no workflow files")
    return yaml.safe_load(WORKFLOW.read_text())


def _step(flow, job, name):
    return next(s for s in flow["jobs"][job]["steps"] if s.get("name", "").startswith(name))


def test_the_workflow_has_no_secret_and_pins_each_action(flow):
    text = WORKFLOW.read_text()
    assert "secrets." not in text and flow["permissions"] == {}
    for used in re.findall(r"uses: (\S+)", text):
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", used), used
    jobs = flow["jobs"]
    assert {n for n, j in jobs.items() if "write" in j["permissions"].values()} == {"publish"}
    assert not any("checkout" in s.get("uses", "") for s in jobs["publish"]["steps"])
    assert not any("pip install" in s.get("run", "") for s in jobs["build"]["steps"])
    assert flow[True]["push"]["branches"] == ["main"] and "main" in jobs["build"]["if"]


def test_nothing_is_built_or_released_when_the_source_has_its_release(flow):
    jobs = flow["jobs"]
    for name, job in jobs.items():
        for step in job["steps"]:
            if "build-app.sh" in step.get("run", ""):
                assert name == "build" and step["if"] == "steps.due.outputs.build == 'true'"
            if "gh release" in step.get("run", "") or "attest" in step.get("uses", ""):
                assert name == "publish" and step["if"] == "steps.ready.outputs.publish == 'true'"
    for name in ("try", "publish"):
        assert jobs[name]["if"] == "needs.build.outputs.build == 'true'"
    assert set(jobs["publish"]["needs"]) == {"build", "try"}


@pytest.mark.skipif(sys.platform != "linux" or not shutil.which("jq"),
                    reason="the job that publishes runs on Linux, with its sha256sum and jq")
def test_the_steps_build_check_and_publish_the_recorded_app(flow, repo, tmp_path, capsys):
    """Each `run` step in its order, as GitHub starts it."""
    push(repo, "deploy/macos/tacitus-native/app/build-app.sh",
         f"mkdir -p \"$1\"\nprintf '{ZIP.decode()}' > \"$1/Tacitus.app.zip\"\n"
         f"echo '{json.dumps(APP_JSON)}' > \"$1/app.json\"\n")
    work, temp, tools = tmp_path / "publish", tmp_path / "temp", tmp_path / "bin"
    for d in (work, temp, tools):
        d.mkdir()
    (tools / "gh").write_text(f"#!/bin/bash\nprintf '%s\\n' \"$@\" > '{tmp_path}/gh-args'\n")
    (tools / "gh").chmod(0o755)
    # `origin` stands in for https://github.com/arpg/tacitus.
    github = {"GITHUB_SERVER_URL": str(tmp_path), "GITHUB_REPOSITORY": "origin.git", "RUNNER_TEMP": str(temp),
              "GITHUB_SHA": git(repo, "rev-parse", "HEAD"), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
              "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path)}

    def run(step, cwd, **env):
        out = tmp_path / "out"
        out.write_text("")
        r = subprocess.run(["bash", "-e", "-c", step["run"]], cwd=cwd, capture_output=True, text=True,
                           env={**github, "GITHUB_OUTPUT": str(out), **env})
        print(r.stdout + r.stderr)
        return r.returncode, dict(line.split("=", 1) for line in out.read_text().splitlines())
    rc, due = run(_step(flow, "build", "Is a build"), repo)
    assert rc == 0 and due["build"] == "true"
    rc, built = run(_step(flow, "build", "Build the app"), repo, SOURCE=due["source"])
    record = json.loads(built["record"])
    assert rc == 0 and record["source"] == due["source"] and record["sha256"] == APP_JSON["sha256"]

    shutil.copytree(temp / "app", work / "app")
    names = {"RELEASE": due["release"], "RECORD": built["record"]}
    ready, make = _step(flow, "publish", "The app is"), _step(flow, "publish", "Make the release")
    assert run(ready, work, **names) == (0, {"publish": "true"})
    assert (work / "app" / "helper.json").read_text() == rec.text(record)
    rc, _ = run(make, work, GH_TOKEN="made-up", **names)
    said = (tmp_path / "gh-args").read_text().splitlines()
    assert rc == 0 and said[:3] == ["release", "create", due["release"]]
    assert said[said.index("--target") + 1] == github["GITHUB_SHA"]
    assert "--prerelease" in said and "--latest=false" in said
    assert said[-2:] == ["app/Tacitus.app.zip", "app/helper.json"]
    assert record["sha256"] in (tmp_path / "summary").read_text()

    # GitHub refuses the release: the job fails, says how to start again, and names no next step.
    (tmp_path / "summary").unlink()
    was = (tools / "gh").read_text()
    (tools / "gh").write_text("#!/bin/bash\nexit 1\n")
    capsys.readouterr()
    assert run(make, work, GH_TOKEN="made-up", **names) == (1, {})
    assert "::error::" in (told := capsys.readouterr().out) and "gh workflow run mac-helper.yml --ref main" in told
    assert not (tmp_path / "summary").exists()
    (tools / "gh").write_text(was)

    # The release is there: a second run releases nothing.
    git(repo, "push", "-q", "origin", f"HEAD:refs/tags/{due['release']}")
    assert run(ready, work, **names) == (0, {})
    assert run(_step(flow, "build", "Is a build"), repo)[1]["build"] == "false"
    # GitHub does not answer, or the app is another one: the job fails.
    assert run(ready, work, **names, GITHUB_REPOSITORY="nowhere.git") == (1, {})
    (work / "app" / "Tacitus.app.zip").write_bytes(ZIP[::-1])
    assert run(ready, work, **names) == (1, {})


def test_the_apps_tag_is_never_the_version_of_a_checkout(tmp_path):
    """The commands that name a checkout's version, on a commit after the app's tag."""
    git(tmp_path, "init", "-q")
    for tag in ("v1.2.3", "mac-helper-aaaabbbbcccc"):
        git(tmp_path, "commit", "-q", "--allow-empty", "-m", "change")
        git(tmp_path, "tag", "-a", tag, "-m", tag)
    files = [p for p in (ROOT / "install.sh", *(ROOT / ".github" / "ISSUE_TEMPLATE").glob("*.yml")) if p.exists()]
    seen = 0
    for path in files:
        for args in re.findall(r"""\bgit -C (?:"\$SRC"|<your checkout>) (describe [^`)]*?)(?:`| 2>)""", path.read_text()):
            seen += 1
            assert git(tmp_path, *shlex.split(args)).startswith("v1.2.3-"), path
    assert seen == (3 if len(files) > 1 else 1)


def test_the_ci_check_runs_when_the_record_changes():
    path = ROOT / ".github" / "workflows" / "ci.yml"
    yaml = pytest.importorskip("yaml")
    if not path.exists():
        pytest.skip("this copy of the repository has no workflow files")
    jobs = yaml.safe_load(path.read_text())["jobs"]
    job = jobs["mac-helper-record"]
    assert "needs.changes.outputs.helper == 'true'" in job["if"] and "mac-helper-record" in jobs["ci"]["needs"]
    assert rec.native_app.RECORD_PATH in jobs["changes"]["steps"][1]["run"]
    assert "mac_helper_record.py check" in job["steps"][-1]["run"]
    assert job["permissions"] == {"contents": "read", "attestations": "read"}


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
