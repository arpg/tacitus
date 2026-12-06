"""The product name on the install path: scripts/install/product_name.py,
the doctor's header line and the setup headings. A brand file names the
product; a bad value, a missing file or none gives Tacitus. Every name
here is made up.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "install"))
import product_name as P  # noqa: E402

DOCTOR = REPO / "scripts" / "ea-doctor.py"


@pytest.mark.parametrize("value,ok", [
    ("Acme Desk", True), ("A", True), ("O'Brien Desk", True), ("Desk-2.0", True), ("A" * 24, True),
    ("A" * 25, False), ("9 Lives", False), (" Acme", False), ("", False), ("Acme;", False),
    ("Acme\x1b[31m", False), ("Acme\nDesk", False), ("Ácme", True), ("Acme\u202e", False),
    (7, False), (None, False),
])
def test_a_name_is_short_plain_and_starts_with_a_letter(value, ok):
    assert P.valid(value) is ok


def test_the_brand_file_and_its_fallbacks(tmp_path):
    repo = tmp_path / "checkout"
    (repo / "config").mkdir(parents=True)
    assert P.product_name({}, repo) == "Tacitus", "no file: Tacitus"
    (repo / "config" / "brand.json").write_text(json.dumps({"product": "Lab Desk"}))
    assert P.product_name({}, repo) == "Lab Desk"
    named = tmp_path / "brand.json"
    named.write_text(json.dumps({"product": "Acme Desk"}))
    assert P.product_name({"EA_BRAND_FILE": str(named)}, repo) == "Acme Desk", "the named file wins"
    for bad in ('{"product": "9 Lives"}', "[]", "not json", '{"product": ["Acme"]}'):
        named.write_text(bad)
        assert P.product_name({"EA_BRAND_FILE": str(named)}, repo) == "Tacitus", bad
    named.write_bytes(b"\xff\xfe")
    assert P.product_name({"EA_BRAND_FILE": str(named)}, repo) == "Tacitus"
    assert P.product_name({"EA_BRAND_FILE": str(tmp_path / "gone.json")}, repo) == "Tacitus"


def _env(**extra) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "EA_BRAND_FILE"}
    env.update(extra)
    return env


def test_the_doctor_prints_one_header_line_before_its_rows(tmp_path):
    r = subprocess.run([sys.executable, str(DOCTOR), "--ci"], capture_output=True, text=True,
                       env=_env(), timeout=120)
    lines = r.stdout.splitlines()
    assert lines[0] == "Tacitus health check"
    assert lines[1].startswith("[") and lines[1].count("health check") == 0
    assert r.stdout.count("health check") == 1
    brand = tmp_path / "brand.json"
    brand.write_text(json.dumps({"product": "Acme Desk"}))
    r = subprocess.run([sys.executable, str(DOCTOR), "--ci"], capture_output=True, text=True,
                       env=_env(EA_BRAND_FILE=str(brand)), timeout=120)
    assert r.stdout.splitlines()[0] == "Acme Desk health check, powered by Tacitus"
    r = subprocess.run([sys.executable, str(DOCTOR), "--ci", "--json"], capture_output=True,
                       text=True, env=_env(EA_BRAND_FILE=str(brand)), timeout=120)
    doc = json.loads(r.stdout)
    assert "health check" not in r.stdout and doc["results"], "the JSON the setup page reads is unchanged"


def test_the_setup_headings_name_the_product(tmp_path):
    setup = (REPO / "scripts" / "install" / "setup.sh").read_text()
    assert "EA System Setup" not in setup and '=== ${PRODUCT:-Tacitus} setup ===' in setup
    assert 'scripts/install/product_name.py" 2>/dev/null)" || PRODUCT=""' in setup
    init = (REPO / "scripts" / "install" / "user_init.py").read_text()
    assert "EA System" not in init
    brand = tmp_path / "brand.json"
    brand.write_text(json.dumps({"product": "Acme Desk"}))
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "install" / "user_init.py"), "--help"],
                       capture_output=True, text=True, env=_env(EA_BRAND_FILE=str(brand)), timeout=60)
    assert r.returncode == 0 and "Acme Desk user initialization" in r.stdout
    r = subprocess.run([sys.executable, str(REPO / "scripts" / "install" / "product_name.py")],
                       capture_output=True, text=True, env=_env(EA_BRAND_FILE=str(brand)), timeout=60)
    assert r.stdout.strip() == "Acme Desk"
