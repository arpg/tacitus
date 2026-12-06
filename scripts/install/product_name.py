#!/usr/bin/env python3
"""The product name the install path shows.

The name is the `product` key of the brand file: the file EA_BRAND_FILE
names, else config/brand.json in this checkout when it exists. The check
is preprocessor/brand.py's (`check_name`), the one the app and the bot
use: 1 to 24 letters, digits, spaces, hyphens, apostrophes or periods,
starting with a letter. Any other value, a missing file or a file that is
not JSON gives Tacitus. install.sh runs this file, with the python3 its
prerequisite check found, once the checkout is here.

    python3 scripts/install/product_name.py     # prints the name

Standard library only (brand.py imports owner_trust.py, which needs no
package): install.sh and setup.sh run it before the Python packages are
installed.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "preprocessor"))
import brand  # noqa: E402

DEFAULT = brand.DEFAULT.product


def valid(value) -> bool:
    return brand.check_name(value) is not None


def brand_file(env=None, repo: Path = REPO) -> Path | None:
    env = os.environ if env is None else env
    named = env.get("EA_BRAND_FILE") or ""
    if named:
        return Path(named)
    default = repo / "config" / "brand.json"
    return default if default.is_file() else None


def product_name(env=None, repo: Path = REPO) -> str:
    path = brand_file(env, repo)
    if path is None:
        return DEFAULT
    try:
        value = json.loads(path.read_text(encoding="utf-8")).get("product")
    except (OSError, ValueError, AttributeError):
        return DEFAULT
    return brand.check_name(value) or DEFAULT


if __name__ == "__main__":
    print(product_name())
    sys.exit(0)
