"""tests/validate_config.py does not fail a fresh install for answers setup
asks later or for a feature setup left off (the doctor reads the same
script)."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def _run(profile: dict, reimbursement: dict) -> tuple[int, str]:
    with tempfile.TemporaryDirectory(prefix="ea-validate-") as td:
        cfg = Path(td) / "config"
        cfg.mkdir()
        (cfg / "ea-config.json").write_text(json.dumps({"chat": {"frontend": "web"}}))
        (Path(td) / ".env").write_text("")
        (cfg / "user-profile.json").write_text(json.dumps(profile))
        (cfg / "reimbursement-config.json").write_text(json.dumps(reimbursement))
        (cfg / "scheduling-preferences.json").write_text(json.dumps({"timezone": "UTC", "calendars": []}))
        (cfg / "autonomy-tiers.json").write_text(json.dumps({"task_tiers": {}}))
        env = {k: v for k, v in os.environ.items() if k != "CI"}
        env["EA_DIR"] = td
        r = subprocess.run([sys.executable, str(REPO / "tests" / "validate_config.py")],
                           capture_output=True, text=True, env=env, cwd=td)
        return r.returncode, r.stdout


ASKED = {"name": "Pat Doe", "email": "pat@uni.example", "role_description": "",
         "department": "", "slack_channel_name": "ea-pat"}
OFF = {"form_url": "", "submitter": {"first_name": "Your First Name", "email": "you@example.edu"}}


def test_later_answers_and_an_off_feature_pass():
    rc, out = _run(ASKED, OFF)
    assert rc == 0 and "FAIL" not in out, out


def test_a_placeholder_in_an_asked_key_still_fails():
    rc, out = _run({**ASKED, "name": "Your Name"}, OFF)
    assert rc != 0 and "'name' is still a placeholder" in out
    rc, out = _run({**ASKED, "role_description": "Your Name"}, OFF)
    assert rc != 0 and "'role_description' is still a placeholder" in out


def test_a_half_configured_reimbursement_file_still_fails():
    half = {"form_url": "https://forms.example/x",
            "submitter": {"first_name": "Your First Name", "email": "you@example.edu"}}
    rc, out = _run(ASKED, half)
    assert rc != 0 and "submitter.email" in out
