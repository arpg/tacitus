"""scripts/dev/bump_image_pins.py and the monthly workflow that runs it.

The vendors' answers are made up; nothing here reaches the network.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import re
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
DOCKERFILE = "\n".join(["FROM base"] + [
    f"ARG {p}_VERSION={v}\nARG {p}_SHA256_X64={'0' * 64}\nARG {p}_SHA256_ARM64={'1' * 64}"
    for p, v in (("CLAUDE_CODE", "2.1.9"), ("CODEX", "0.9.0"), ("SUPERCRONIC", "v0.2.9"))] + ["RUN true", ""])


def _npm(tag, top, versions, withdrawn=()):
    return {"dist-tags": {tag: top}, "time": versions,
            "versions": {v: {"deprecated": "do not use"} if v in withdrawn else {} for v in versions}}


def _release(tag, when, x64="", arm64="", **more):
    return {"tag_name": tag, "published_at": when, "draft": False, "prerelease": False, **more,
            "assets": [{"name": x64, "digest": f"sha256:{X64}"}, {"name": arm64, "digest": f"sha256:{ARM64}"}]}


def _answers():
    cron = _release("v0.2.10", OLD, "supercronic-linux-amd64", "supercronic-linux-arm64")
    return {
        "https://registry.npmjs.org/@anthropic-ai/claude-code": _npm("stable", "2.1.10", {"2.1.9": OLD, "2.1.10": OLD}),
        "https://downloads.claude.ai/claude-code-releases/2.1.10/manifest.json":
            {"platforms": {"linux-x64": {"checksum": X64}, "linux-arm64": {"checksum": ARM64}}},
        "https://registry.npmjs.org/@openai/codex":
            _npm("latest", "0.10.0", {"0.9.0": OLD, "0.10.0": OLD, "0.10.0-linux-x64": OLD, "0.11.0-alpha.1": OLD}),
        f"{pins.GITHUB}openai/codex/releases/tags/rust-v0.10.0":
            _release("rust-v0.10.0", OLD, "codex-npm-linux-x64-0.10.0.tgz", "codex-npm-linux-arm64-0.10.0.tgz"),
        f"{pins.GITHUB}aptible/supercronic/releases": [_release("v0.3.0", OLD, prerelease=True), cron],
        f"{pins.GITHUB}aptible/supercronic/releases/tags/v0.2.10": cron,
    }


def _digest(url):
    return ARM64 if "arm64" in url else X64


def _bump(answers, digest=_digest):
    return pins.bump(DOCKERFILE, NOW, get=answers.__getitem__, digest=digest)


def test_newer_versions_change_their_version_and_sum_lines_only():
    text, lines = _bump(_answers())
    assert text == (DOCKERFILE.replace("0" * 64, X64).replace("1" * 64, ARM64)
                    .replace("=2.1.9\n", "=2.1.10\n").replace("=0.9.0\n", "=0.10.0\n").replace("=v0.2.9\n", "=v0.2.10\n"))
    assert [line.split(", out since 2030-05-01")[0] for line in lines] == [
        "- Claude Code 2.1.9 to 2.1.10", "- Codex 0.9.0 to 0.10.0", "- supercronic v0.2.9 to v0.2.10"]


def test_a_version_too_new_withdrawn_not_current_or_behind_is_left_alone():
    answers = _answers()
    claude, codex = "https://registry.npmjs.org/@anthropic-ai/claude-code", "https://registry.npmjs.org/@openai/codex"
    # 2.1.10 came out ten days ago, 2.1.11 is withdrawn, 2.1.12 is past the vendor's stable one.
    answers[claude] = _npm("stable", "2.1.11", {"2.1.9": OLD, "2.1.10": NEW, "2.1.11": OLD, "2.1.12": OLD}, ("2.1.11",))
    answers[codex] = _npm("latest", "0.8.0", {"0.8.0": OLD})
    answers[f"{pins.GITHUB}aptible/supercronic/releases"] = [_release("v0.2.10", NEW), _release("v0.2.9", OLD)]
    assert _bump(answers) == (DOCKERFILE, [])


@pytest.mark.parametrize("stated", ["", "a" * 63, "A" * 64, "a" * 64 + "\nRUN true"])
def test_a_sum_that_is_not_64_hex_digits_is_refused(stated):
    answers = _answers()
    manifest = "https://downloads.claude.ai/claude-code-releases/2.1.10/manifest.json"
    answers[manifest]["platforms"]["linux-arm64"]["checksum"] = stated
    with pytest.raises(pins.Refused, match="Claude Code.*ARM64 is not a SHA-256"):
        _bump(answers, digest=lambda url: stated if "arm64" in url else X64)


def test_a_download_with_another_sum_or_no_answer_is_refused():
    with pytest.raises(pins.Refused, match="Codex.*ARM64 does not have the vendor's checksum"):
        _bump(_answers(), digest=lambda url: "c" * 64 if "codex" in url and "arm64" in url else _digest(url))
    for missing in _answers():
        with pytest.raises(pins.Refused):
            _bump({k: v for k, v in _answers().items() if k != missing})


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


def test_the_workflow_starts_ci_before_the_pull_request_and_merges_nothing():
    if not WORKFLOW.exists():  # an installed tree and the container's copy carry no workflows
        pytest.skip("this copy of the repository has no workflow files")
    yaml = pytest.importorskip("yaml")
    text = WORKFLOW.read_text()
    wf = yaml.safe_load(text)
    job = wf["jobs"]["propose"]
    assert wf["permissions"] == {} and job["if"] == "github.ref == 'refs/heads/main'"
    assert job["permissions"] == {"contents": "write", "pull-requests": "write", "actions": "write"}
    assert "secrets." not in text and "gh pr merge" not in text
    for step in job["steps"]:
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}$", step["uses"])
    last = job["steps"][-1]
    assert last["if"] == "steps.look.outputs.newer == 'true'"
    assert last["run"].index("gh workflow run ci.yml") < last["run"].index("gh pr create")
