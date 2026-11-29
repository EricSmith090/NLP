"""〓 suggestions by Kim Hán Nôm private-use code (alignment.pua_suggest_map)."""

from __future__ import annotations

from types import SimpleNamespace

from hannom.clean import clean_page_lines
from hannom.dictionary.readings import Readings
from hannom.models import AlignmentRow, DiffElement
from hannom.placeholders import shift_positions, stream_origins, suggestions_by_row
from hannom.review.edit import recompute_row_diff
from hannom.t1_map import Pair
from hannom.textdiff import (
    apply_suggest_rules, pua_suggest_from_config, reading_matcher, spec_text_diff, suggest_rules_from_config,
    validate_text_diff,
)

RAW = {"alignment": {
    "pua_suggest_map": {
        "U+F047C": {"suggest": "𦉼", "note": "là"},
        "U+F03D9": {"suggest": "𫀅"},
        "U+4E00": {"suggest": "天"},        # not a private-use code
        "U+F0001": {"suggest": "〓"},       # the placeholder itself
        "U+F0002": {"suggest": "\U000F0003"},  # a private-use char
        "U+F0004": {"suggest": "天地"},     # two chars
    },
    "per_book": {"On": {"text_diff_pua_suggest": True}, "Off": {}},
}}
READINGS = Readings({"char": {"𦉼": ["là"], "𫀅": ["xem", "coi"], "主": ["chúa"], "碎": ["tôi"]}})


def test_map_is_per_book_and_only_valid_entries_pass():
    assert pua_suggest_from_config(RAW, "On") == {"U+F047C": "𦉼", "U+F03D9": "𫀅"}
    assert pua_suggest_from_config(RAW, "Off") == {}
    assert pua_suggest_from_config(RAW, None) == {}


def test_placeholder_becomes_suggestion_only_where_the_char_reads_the_syllable():
    reads = reading_matcher(readings_cache=READINGS)
    el = DiffElement(((1, 2),), "〓", ((5, 7),), "là", "error")
    out, n = apply_suggest_rules([el], (), placeholder_suggest={1: "𦉼"}, reads=reads)
    assert n == 1 and (out[0].type, out[0].suggest, out[0].suggest_by, out[0].reviewed) == ("warn", "𦉼", "similar", 0)
    other = DiffElement(((1, 2),), "〓", ((5, 7),), "ra", "error")  # the code's char does not read "ra"
    out, n = apply_suggest_rules([other], (), placeholder_suggest={1: "𦉼"}, reads=reads)
    assert n == 0 and out == [other]
    out, n = apply_suggest_rules([el], (), placeholder_suggest={0: "𦉼"}, reads=reads)  # another 〓 of the row
    assert n == 0 and out == [el]


def test_code_wins_over_a_syllable_rule_for_placeholder():
    rules = suggest_rules_from_config(
        {"alignment": {"per_book": {"B": {"text_diff_suggest_rules": [{"ocr": "〓", "suggest": "羅", "qn": "là"}]}}}},
        "B")
    el = DiffElement(((0, 1),), "〓", ((0, 2),), "là", "error")
    out, _ = apply_suggest_rules([el], rules, placeholder_suggest={0: "𦉼"}, reads=lambda c, s: True)
    assert out[0].suggest == "𦉼"
    out, _ = apply_suggest_rules([el], rules)  # no code known: the syllable rule as before
    assert out[0].suggest == "羅"


def test_run_is_split_and_spec_text_diff_suggests_by_position():
    ch, vi = "主〓〓碎", "Chúa xem là tôi"
    res = spec_text_diff(ch, vi, readings_cache=READINGS, placeholder_suggest={1: "𫀅", 2: "𦉼"})
    sug = [(e.nom_pos, e.suggest, e.vi_sub_text) for e in res.elements if e.suggest]
    assert sug == [(((1, 2),), "𫀅", "xem"), (((2, 3),), "𦉼", "là")]
    assert validate_text_diff(ch, vi, res.elements) == []
    plain = spec_text_diff(ch, vi, readings_cache=READINGS)  # without the map 〓 stays red
    assert not any(e.suggest for e in plain.elements) and any(e.type == "error" for e in plain.elements)


def test_rows_get_the_char_of_their_own_code():
    p1 = clean_page_lines("B", 2, "B.002.jpg", "nom", ["主\U000F047C\U000F03D9\U000F0999"])
    pairs = [Pair(ch=("B.002.jpg",), vi=("B.001.jpg",))]
    origins = stream_origins(pairs, {"B.002.jpg": p1})
    rows = [SimpleNamespace(sentence_id="B.002.1", img_id="B.002.jpg", ch_txt="主〓"),
            SimpleNamespace(sentence_id="B.002.2", img_id="B.002.jpg", ch_txt="〓〓")]
    out, problems = suggestions_by_row(rows, origins, {"U+F047C": "𦉼", "U+F03D9": "𫀅"})
    assert problems == [] and out == {"B.002.1": {1: "𦉼"}, "B.002.2": {0: "𫀅"}}  # U+F0999: not mapped
    bad, problems = suggestions_by_row(rows[:1], origins, {"U+F047C": "𦉼"})  # 1 〓 in CSV, 3 in the stream
    assert bad == {} and problems


def test_positions_follow_an_edit_and_drop_a_replaced_placeholder():
    assert shift_positions("主〓碎〓", "天主〓碎〓", {1: "a", 3: "b"}) == {2: "a", 4: "b"}
    assert shift_positions("主〓碎〓", "主𦉼碎〓", {1: "a", 3: "b"}) == {3: "b"}
    assert shift_positions("主〓", "主〓", {1: "a", 0: "x"}) == {1: "a"}


def test_review_app_recompute_keeps_the_suggestion_after_an_edit():
    row = AlignmentRow(img_id="B.002.jpg", sentence_id="B.002.1", ch_txt="天主〓碎", vi_txt="trời Chúa là tôi")
    snapshot = {"B.002.1": ("主〓碎", {1: "𦉼"})}  # computed before 天 was typed in
    recompute_row_diff(row, readings_cache=READINGS, placeholder_suggest_rows=snapshot)
    assert [(e.nom_pos, e.suggest) for e in row.text_diff if e.suggest] == [(((2, 3),), "𦉼")]


def test_refresh_tool_adds_code_suggestions_to_a_decided_sentence_and_nothing_else():
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "refresh_tool", Path(__file__).resolve().parents[1] / "tools" / "refresh_reviewed_text_diff.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    stored = [DiffElement(((1, 2),), "〓", ((5, 7),), "là", "error"),
              DiffElement(((3, 4),), "〓", ((11, 14),), "gió", "error")]
    new, removed, n, status = tool.refresh_elements(
        stored, [], [], (), {1: "𦉼", 3: "𦉼"}, reading_matcher(readings_cache=READINGS))
    assert (n, removed, status) == (1, [], "same")
    assert [(e.type, e.suggest) for e in new] == [("warn", "𦉼"), ("error", None)]
