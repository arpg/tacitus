"""Moved to botcore.chat.urgency; this name is the same module object.

Importing it here installs the preference store as the source of the
horizons' settings (preferences.setting), so Home, work cases, the local
briefing and Action requests read the same values in one process."""
import sys
from pathlib import Path

_ROOT = str(Path(__file__).resolve().parents[1] / "botcore")
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from botcore.chat import urgency as _m  # noqa: E402


def _from_store(key, default):
    try:
        import preferences
    except ModuleNotFoundError:  # imported as preprocessor.urgency
        from preprocessor import preferences
    return preferences.setting(key, default).value


_m.use(_from_store)
sys.modules[__name__] = _m
