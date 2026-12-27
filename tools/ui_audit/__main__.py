"""Allow running via `python3 -m tools.ui_audit ...`."""
import sys
from .cli import main

if __name__ == "__main__":
    sys.exit(main())
