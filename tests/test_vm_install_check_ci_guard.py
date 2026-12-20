"""The --ci guard of scripts/dev/vm_install_check.py, as a pure function.

`ci_refusal(env)` reads an environment mapping and returns the reason --ci
must not run, or ''. These tests hand it explicit mappings and read the
answer. They never call `main` and never build a runner, so nothing here
can start an install on the machine that runs the tests: the accept path
end to end is proven by the CI jobs themselves, on a hosted runner.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("vm_install_check", ROOT / "scripts" / "dev" / "vm_install_check.py")
vic = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = vic   # dataclasses look their module up
spec.loader.exec_module(vic)

HOSTED = {"GITHUB_ACTIONS": "true", "RUNNER_ENVIRONMENT": "github-hosted", "GITHUB_WORKSPACE": "/home/runner/work/x/x"}


def test_a_hosted_runner_with_a_workspace_is_accepted():
    assert vic.ci_refusal(dict(HOSTED)) == ""


@pytest.mark.parametrize("change", [
    {"RUNNER_ENVIRONMENT": "self-hosted"},   # a person's own machine registered as a runner
    {"RUNNER_ENVIRONMENT": ""},
    {"RUNNER_ENVIRONMENT": "GitHub-Hosted"},  # the value is matched exactly
    {"GITHUB_ACTIONS": "false"},
    {"GITHUB_ACTIONS": "1"},
    {"GITHUB_ACTIONS": ""},
    {"GITHUB_WORKSPACE": ""},
])
def test_anything_short_of_a_hosted_runner_is_refused(change):
    env = {**HOSTED, **change}
    assert vic.ci_refusal(env) != "", change


@pytest.mark.parametrize("missing", sorted(HOSTED))
def test_each_signal_is_required(missing):
    env = {k: v for k, v in HOSTED.items() if k != missing}
    assert vic.ci_refusal(env) != "", missing


def test_an_empty_environment_is_refused_with_a_reason_a_person_can_act_on():
    why = vic.ci_refusal({})
    assert "GitHub-hosted runner" in why


def test_the_guard_reads_the_mapping_it_is_given_and_not_the_process_environment(monkeypatch):
    for key, value in HOSTED.items():
        monkeypatch.setenv(key, value)
    assert vic.ci_refusal({}) != ""            # a hosted-looking process, an empty mapping: refused
    for key in HOSTED:
        monkeypatch.delenv(key, raising=False)
    assert vic.ci_refusal(dict(HOSTED)) == ""  # a plain process, a hosted mapping: accepted


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
