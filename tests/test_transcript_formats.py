"""Meeting transcripts in the forms recorder apps write, read into one shape
(preprocessor/transcript_formats.py). Every sample is made up
(tests/fixtures/transcripts/)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "preprocessor"))

import transcript_formats as tf  # noqa: E402

FIX = REPO / "tests" / "fixtures" / "transcripts"


def _detect(name: str):
    return tf.detect(name, (FIX / name).read_bytes())


def test_zoom_cloud_vtt_reads_speakers_from_the_cue_text_and_merges_their_cues():
    tr, why = _detect("GMT20261204-210012_Recording.transcript.vtt")
    assert why == "" and tr.form == "webvtt"
    assert tr.speakers == ["Wren Fairbanks", "Tobin Marsh"]
    first = tr.turns[0]
    assert first.speaker == "Wren Fairbanks" and first.start == 1.14
    assert first.end == 9.01                     # two cues of one speaker are one turn
    assert "calibration schedule" in first.text and "Wren Fairbanks:" not in first.text
    assert round(tr.duration_s) == 2675


def test_vtt_voice_tags_name_the_speaker():
    text = ("WEBVTT\n\n00:00:00.000 --> 00:00:03.000\n<v Ana Ruiz>Hello there.</v>\n\n"
            "00:00:03.500 --> 00:00:06.000\n<v Ben Ode>Hi Ana.</v>\n\n"
            "00:00:06.500 --> 00:00:09.000\n<v Ana Ruiz>Shall we start?</v>\n\n"
            "00:00:09.500 --> 00:00:12.000\n<v Ben Ode>Yes, please go ahead.</v>\n")
    tr = tf.parse("x.vtt", text)
    assert tr.speakers == ["Ana Ruiz", "Ben Ode"] and tr.turns[1].text == "Hi Ana."


def test_zoom_saved_captions_keep_the_clock_and_give_offsets():
    tr, why = _detect("meeting_saved_closed_caption.txt")
    assert why == "" and tr.form == "bracket_header"
    assert tr.speakers == ["Wren Fairbanks", "Ilse Varga", "Tobin Marsh"]
    assert tr.clock_start == 14 * 3600 + 2 * 60 + 11
    assert tr.clock_end == 14 * 3600 + 41 * 60 + 52
    assert tr.turns[0].start == 0.0 and tr.turns[0].end == 19.0
    assert tr.turns[1].text == "The travel line is lower than we planned. We can move the difference to equipment."


def test_name_and_time_header_form_with_a_title_above_it():
    tr, why = _detect("web-transcript.txt")
    assert why == "" and tr.form == "name_time"
    assert tr.speakers == ["Wren Fairbanks", "Speaker 2"]
    assert tr.clock_start is None                # 00:00 is an offset, not a clock
    assert tr.turns[2].text == "Good. First item is the field trip. We leave on the fourteenth."
    assert tr.turns[-1].start == 31 * 60 + 40


def test_generic_speaker_n_markdown_form():
    tr, why = _detect("speaker-n.md")
    assert why == "" and tr.form == "inline"
    assert tr.speakers == ["Speaker 1", "Speaker 2", "Speaker 3"]
    assert tr.turns[2].text == "Good. Send it to me when it is ready. I will add the figures after that."
    assert tr.duration_s is None


def test_inline_lines_with_time_stamps():
    text = ("[00:00:05] Speaker 1: We start with the schedule.\n"
            "[00:00:12] Speaker 2: The schedule moved by a week.\n"
            "[00:01:02] Speaker 1: Then we tell the vendor today.\n"
            "[00:01:30] Speaker 2: I will write to them.\n")
    tr = tf.parse("call.txt", text)
    assert [t.start for t in tr.turns] == [5.0, 12.0, 62.0, 90.0]
    assert tr.turns[0].end == 12.0 and tr.turns[-1].end is None
    assert tf.content_refusal(tr) == ""


def test_json_segments_in_a_recorder_folder():
    tr, why = _detect("meta.json")
    assert why == "" and tr.form == "json_segments"
    assert tr.speakers == ["Speaker 1", "Speaker 2"]
    assert tr.turns[0].as_dict() == {"speaker": "Speaker 1", "start": 0.0, "end": 4.2,
                                     "text": "Shall we begin with the timeline?"}
    assert tr.duration_s == 1820.4


def test_json_segment_shapes_milliseconds_nested_lists_and_word_lists():
    doc = {"transcript": {"utterances": [
        {"start_ms": 0, "end_ms": 2500, "speaker": {"name": "Ana Ruiz"},
         "words": [{"text": "Hello"}, {"text": "there."}]},
        {"start_ms": 3000, "end_ms": 5000, "speaker": 1, "text": "Hi."},
        {"start_ms": 5500, "end_ms": 7000, "speaker": {"name": "Ana Ruiz"}, "text": "Ready?"},
        {"start": "00:00:07.5", "end": "00:00:09", "speaker": 1, "text": "Yes."},
    ]}}
    tr = tf.parse("x.json", json.dumps(doc))
    assert tr.speakers == ["Ana Ruiz", "Speaker 1"]
    assert tr.turns[0].text == "Hello there." and tr.turns[0].end == 2.5
    assert tr.turns[3].start == 7.5 and tr.turns[3].end == 9.0


def test_srt_with_no_names_counts_by_its_cues_and_span():
    tr, why = _detect("captions.srt")
    assert why == "" and tr.form == "srt" and tr.speakers == []
    assert len(tr.turns) == 6 and tr.duration_s > tf.MIN_UNNAMED_SPAN_S


def test_a_short_caption_file_with_no_names_is_not_a_meeting():
    text = "1\n00:00:00,000 --> 00:00:02,000\nHello.\n\n2\n00:00:02,500 --> 00:00:04,000\nBye.\n"
    tr = tf.parse("clip.srt", text)
    assert tf.content_refusal(tr) == "no named speakers"


def test_a_dictation_with_one_speaker_is_not_a_meeting():
    tr, why = _detect("dictation.json")
    assert tr is None and "one speaker" in why


def test_meeting_notes_are_not_a_transcript():
    tr, why = _detect("notes.md")
    assert tr is None and why == "no transcript form read it"


def test_a_chat_log_is_refused_by_its_name_and_by_its_content():
    tr, why = _detect("meeting_saved_chat.txt")
    assert tr is None and why == "a chat log by its name"
    tr, why = tf.detect("export.txt", (FIX / "meeting_saved_chat.txt").read_bytes())
    assert tr is None


def test_name_rules():
    assert tf.name_refusal("GMT20261204-210012_Recording.transcript.vtt", 900) == ""
    assert tf.name_refusal(".hidden.vtt", 900) == "hidden or temporary file"
    assert tf.name_refusal("~$notes.txt", 900) == "hidden or temporary file"
    assert tf.name_refusal("transcript.vtt.crdownload", 900) == "a download or a write in progress"
    assert tf.name_refusal("transcript.part", 900) == "a download or a write in progress"
    assert tf.name_refusal("recording.mp4", 900) == "not a transcript's extension"
    assert tf.name_refusal("chat.txt", 900) == "a chat log by its name"
    assert tf.name_refusal("chatter-summary.txt", 900) == ""
    assert tf.name_refusal("a.vtt", 10) == "too small"
    assert tf.name_refusal("a.vtt", tf.MAX_BYTES + 1) == "too large"


def test_bytes_that_are_not_text_are_refused():
    assert tf.decode(b"\x00\x01\x02binary") is None
    assert tf.decode("WEBVTT".encode("utf-16")) == "WEBVTT"
    assert tf.decode(b"\xef\xbb\xbfWEBVTT") == "WEBVTT"
    tr, why = tf.detect("x.txt", b"\x89PNG\r\n\x1a\n" + b"\x00" * 200)
    assert tr is None and why == "not text"


def test_name_like():
    for ok in ("Ana Ruiz", "Speaker 2", "SPEAKER_01", "speaker_0", "Ludwig van Beethoven",
               "Ana", "Guest 3", "Mei Lin"):
        assert tf.name_like(ok), ok
    for bad in ("Agenda", "Action items", "we start at", "http", "Note", "A sentence that "
                "runs on far too long to be anybody's name", "Next steps", "re"):
        assert not tf.name_like(bad), bad


def test_seconds():
    assert tf.seconds("01:02:03.5") == 3723.5
    assert tf.seconds("1:02:03,25") == 3723.25
    assert tf.seconds("02:03") == 123.0
    assert tf.seconds(4.5) == 4.5
    assert tf.seconds("12") == 12.0
    assert tf.seconds("1:75") is None and tf.seconds("soon") is None and tf.seconds(-1) is None


def test_a_parser_added_to_the_table_is_tried_first():
    def parse_pipes(text):
        out = []
        for ln in text.splitlines():
            parts = ln.split("|")
            if len(parts) == 3:
                out.append(tf.Turn(parts[1].strip(), tf.seconds(parts[0].strip()), None,
                                   parts[2].strip()))
        return tf.merge(out)
    saved = list(tf.PARSERS)
    try:
        tf.register(tf.Parser("pipes", (".txt",), parse_pipes))
        text = "0:01 | Ana Ruiz | Hello\n0:04 | Ben Ode | Hi\n0:07 | Ana Ruiz | Go on\n0:09 | Ben Ode | Sure\n"
        tr = tf.parse("rec.txt", text)
        assert tr.form == "pipes" and tr.speakers == ["Ana Ruiz", "Ben Ode"]
    finally:
        tf.PARSERS[:] = saved


def test_the_cli_reads_a_fixture():
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = tf.main(["detect", str(FIX / "speaker-n.md")])
    assert rc == 0 and json.loads(buf.getvalue())["transcript"] is True


def test_any_form_renders_as_webvtt_with_the_same_speakers_and_times():
    for name in ("meta.json", "speaker-n.md", "meeting_saved_closed_caption.txt", "web-transcript.txt"):
        tr, _ = _detect(name)
        back = tf.parse("x.vtt", tf.as_webvtt(tr))
        assert back.form == "webvtt" and back.speakers == tr.speakers, name
        assert [t.text for t in back.turns] == [t.text for t in tr.turns], name
        assert back.duration_s == tr.duration_s, name
    tr = tf.Transcript("inline", [tf.Turn("Ana <Ruiz>", None, None, "a --> b"),
                                  tf.Turn("Ben Ode", None, None, "ok")])
    text = tf.as_webvtt(tr)
    assert "<v Ana Ruiz>a -> b" in text and "00:00:00.000 --> 00:00:00.000" in text
