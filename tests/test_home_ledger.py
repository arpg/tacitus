"""The All open items fold of Today (docs/webchat.md, Home): every open row, once,
in its group, each opening its item."""
import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "preprocessor"))
import home_fixtures as F  # noqa: E402
import home_items as I  # noqa: E402
import home_screen as H  # noqa: E402


def _src():
    src = F.sources()
    src.rows["task-later"] = {"id": "task-later", "type": "task", "status": "open", "description": "Order the poster tubes",
                              "snooze_until": (F.fixture_day() + timedelta(days=3)).isoformat()}
    src.rows["wait-1"] = {"id": "wait-1", "type": "waiting", "status": "open", "description": "The signed form",
                          "from_name": "Lee Example", "conversation_id": "conv-x1"}
    src.rows["plug-1"] = {"id": "plug-1", "type": "task", "status": "open", "description": "A plugin's", "source": "plugin:x"}
    src.rows["kept-1"] = {"id": "kept-1", "type": "task", "status": "open", "description": "Secret words",
                          "from_name": "Pat Hidden", "keep_level": "local"}
    return src


def test_the_ledger_lists_every_open_row_once_in_its_group():
    src = _src()
    src.rows["deadline-w1"].update(priority="high")
    src.rows["task-s2"].update(priority="low")
    src.rows["wait-1"].update(priority="low")
    book = H.build(src)["ledger"]
    by = {x["ref"].split(":", 1)[1]: x for x in book}
    assert set(by) == set(src.rows) - {"plug-1"} and len(book) == len(by)
    assert list(dict.fromkeys(x["group"] for x in book)) == [
        "High priority", "Low priority", "No priority yet", "Waiting on others", "Put off"]
    assert (by["deadline-w1"]["level"], by["deadline-w1"]["late"]) == ("high", False)
    assert by["deadline-w1"]["when"] and by["task-later"]["when"].startswith("back ")
    assert by["response-r1"]["title"] == "Seminar date"
    assert "Secret" not in str(by["kept-1"])


def test_a_row_only_the_ledger_lists_opens_as_an_item():
    src = _src()
    for ref in [x["ref"] for x in H.build(src)["ledger"]]:
        assert I.item(src, ref)["ref"] == ref
    assert I.item(src, "item:plug-1") is None


def test_a_sibling_row_of_one_thread_keeps_its_own_item():
    src = _src()
    src.rows["task-sib"] = {"id": "task-sib", "type": "task", "status": "open", "description": "Book the room",
                            "conversation_id": "conv-r1"}
    assert "item:task-sib" in [x["ref"] for x in H.build(src)["ledger"]]
