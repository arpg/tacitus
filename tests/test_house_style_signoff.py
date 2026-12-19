"""A body that signs off itself, before the signature that starts with the
same closing, sent "All the best, <name>" twice (seen 2026-10-23 on a
Gmail reply). house_style drops the body's own trailing closing."""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "preprocessor"))
import house_style as hs  # noqa: E402

SIG = "All the best,<br>\n<br>\nPat<br>\n<br>\n--<br>\nPat Example, Ph.D.<br>\nProfessor<br>"


def _styled(body, content_type="Text"):
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "config").mkdir()
        (Path(d) / "config" / "signature.html").write_text(SIG)
        old = os.environ.get("EA_DIR")
        os.environ["EA_DIR"] = d
        try:
            return hs.apply_house_style(body, content_type)[0]
        finally:
            if old is None:
                os.environ.pop("EA_DIR", None)
            else:
                os.environ["EA_DIR"] = old


def test_the_edit_box_holds_only_the_words_above_the_signature():
    # A draft read back as text: words, closing, signature, quoted mail.
    draft = ("Hello Sam,\n\nThanks for writing.\n\nAll the best,\nPat\n--\n"
             "Pat Example, Ph.D.\nProfessor\nFrom:\nSam <sam@example.org>\n"
             "Sent:\nMonday\nAll the best,\nPat\n--\nPat Example, Ph.D.")
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "config").mkdir()
        (Path(d) / "config" / "signature.html").write_text(SIG)
        old = os.environ.get("EA_DIR")
        os.environ["EA_DIR"] = d
        try:
            text = hs.editable_text(draft)
        finally:
            if old is None:
                os.environ.pop("EA_DIR", None)
            else:
                os.environ["EA_DIR"] = old
    assert text == "Hello Sam,\n\nThanks for writing."
    # Saving that text gets exactly one signature.
    assert _styled(text).count("Pat Example") == 1


def test_the_signature_name_is_its_closings_last_word():
    assert hs._signature_name(SIG) == "Pat"


def test_a_text_body_that_signs_off_gets_one_closing():
    for tail in ("All the best,\n\nPat", "Best,\nPat", "Thanks,\nPat\n", "Pat"):
        out = _styled("Hi Kendra,\n\nPlease add them.\n\n" + tail)
        assert out.count("All the best") == 1 and out.count("Pat<br>") == 1, tail
        assert "Please add them." in out and "Best,<br>\nPat" not in out.split("All the best")[0]


def test_an_html_body_that_signs_off_keeps_its_markup():
    body = "<p>Please add them.</p><p>All the best,<br><br>Pat</p>"
    out = _styled(body, "HTML")
    assert out.count("All the best") == 1 and "<p>Please add them.</p><p>" in out


def test_content_and_a_name_inside_a_sentence_stay():
    for body in ("Thank you!\n\nPat", "Please ask Pat", "I met with Pat,\nand it went well."):
        out = _styled(body)
        assert ("Thank you!" in out) if body.startswith("Thank") else (body.split("\n")[0].replace(",", "") in out.replace(",", "")), body
    assert "Please ask Pat<br><br>All the best" in _styled("Please ask Pat")


def test_a_body_without_a_closing_is_unchanged():
    assert _styled("Sounds good.").startswith('<div style="') and "Sounds good.<br><br>All the best" in _styled("Sounds good.")


def test_no_signature_file_leaves_the_body_as_it_is():
    with tempfile.TemporaryDirectory() as d:
        old = os.environ.get("EA_DIR")
        os.environ["EA_DIR"] = d
        try:
            assert hs.apply_house_style("Hi Sam,\n\nYes.", "Text") == ("Hi Sam,\n\nYes.", "Text")
        finally:
            if old is None:
                os.environ.pop("EA_DIR", None)
            else:
                os.environ["EA_DIR"] = old


def test_a_trailing_newline_adds_no_third_break_before_the_signature():
    assert "<br><br><br>" not in _styled("Sounds good.\n")


def test_a_styled_draft_reads_back_in_the_edit_box_as_written():
    import graph_actions as ga
    text = "Hi Robin,\nThank you!\nTalk soon."
    old = os.environ.get("EA_DIR")
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "config").mkdir()
        (Path(d) / "config" / "signature.html").write_text(SIG)
        os.environ["EA_DIR"] = d
        try:
            html = hs.apply_house_style(text, "Text")[0]
            assert hs.editable_text(ga._body_to_text(html, "html")) == text
        finally:
            if old is None:
                os.environ.pop("EA_DIR", None)
            else:
                os.environ["EA_DIR"] = old


def test_setup_saves_a_pasted_signature_and_house_style_uses_it():
    old = os.environ.get("EA_DIR")
    with tempfile.TemporaryDirectory() as d:
        os.environ["EA_DIR"] = d
        try:
            p = hs.write_signature("Best,\nKit\n--\nKit Doe & Co.\n")
            assert p.read_text() == "Best,<br>\nKit<br>\n--<br>\nKit Doe &amp; Co.\n"
            out = hs.apply_house_style("Yes.\nBest,\nKit", "Text")[0]
            assert out.count("Best,") == 1 and "Kit Doe &amp; Co." in out
            assert hs.write_signature("  \n") is None and not p.exists()
            assert hs.apply_house_style("Yes.", "Text") == ("Yes.", "Text")
        finally:
            if old is None:
                os.environ.pop("EA_DIR", None)
            else:
                os.environ["EA_DIR"] = old


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"  {len(tests)} passed, 0 failed")
