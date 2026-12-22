"""Home names a request by the line its card title gives the subject on:
the one-row "looks done" cards all start "This looks done.", so the task
on the next line is what tells them apart."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "botcore"))
from botcore.chat import action_requests as ar  # noqa: E402

ONE = (":white_check_mark: *This looks done.* Tap Done, or Not done to keep it.\n"
       "\ue000Needs response: Plan the lab visit\ue001 (\ue000you replied on 12/17\ue001)")
MANY = ":white_check_mark: *3 items look done.* Tap Done for all of them, or go one by one."


def test_a_one_row_card_is_named_by_its_task():
    got = ar.block({"card": {"kind": "close", "title": ONE, "fields": []}, "text": ""})
    assert got["action"] == "Looks done"
    assert got["what"].startswith("Needs response: Plan the lab visit")


def test_a_one_line_title_and_a_subject_field_are_kept():
    got = ar.block({"card": {"kind": "close", "title": MANY, "fields": []}, "text": ""})
    assert got["what"].startswith("3 items look done.")
    got = ar.block({"card": {"kind": "send", "title": "Confirm send\nsecond line",
                             "fields": [{"label": "Subject", "value": "Visit"}]}, "text": ""})
    assert got["what"] == "Visit"


def test_other_kinds_keep_the_first_line_of_a_title_of_several():
    reply = (":inbox_tray: *Send the budget table*\n"
             "From A Person, 3 days ago.\nNo draft yet.")
    got = ar.block({"card": {"kind": "replies", "title": reply, "fields": []}, "text": ""})
    assert (got["action"], got["what"]) == ("Reply owed", "Send the budget table")
    done = (":white_check_mark: *Done:* Plan the lab visit\n"
            "Items like this are done about nine times in ten, so it is off your list.")
    got = ar.block({"card": {"kind": "closed", "title": done}, "text": ""})
    assert (got["action"], got["what"]) == ("Done for you", "Done: Plan the lab visit")
