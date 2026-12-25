"""The docs name the chat lanes and the turn clocks the code has."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _clock(name: str) -> str:
    src = (ROOT / "preprocessor" / "chatbot" / "turns.py").read_text()
    return re.search(rf"^{name} = (\d+)$", src, re.M).group(1)


def test_the_architecture_names_the_turn_clocks_of_the_code():
    doc = (ROOT / "docs" / "ARCHITECTURE.md").read_text()
    section = doc[doc.index("### 3b. Per-thread sessions"):doc.index("### 3c. ")]
    named = set(re.findall(r"(\d+) s\b", section))
    assert named == {_clock(n) for n in ("STALL_SECONDS", "TIMEOUT_SECONDS", "ROOM_TIMEOUT_SECONDS")}


def test_the_harness_page_names_the_default_lane_of_the_code():
    config = (ROOT / "preprocessor" / "ea_config.py").read_text()
    assert re.search(r'"chat_sessions": "per-topic"', config)
    doc = (ROOT / "docs" / "llm-harness.md").read_text()
    assert "(primary)" not in doc and "(fallback)" not in doc and "per-thread fallback" not in doc
    rows = {ln.split("|")[1].strip(" *"): ln for ln in doc.splitlines() if ln.startswith("| **")}
    assert "Default (`chat_sessions: per-topic`)" in rows["Per-thread session"]
    assert "The option `chat_sessions: resident`" in rows["Resident pane"]
