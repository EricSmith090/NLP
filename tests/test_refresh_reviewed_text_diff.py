"""tools/refresh_reviewed_text_diff.py: only what the new evidence changes, never a reviewer's yellow."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from refresh_reviewed_text_diff import refresh_elements  # noqa: E402
from hannom.models import DiffElement  # noqa: E402
from hannom.textdiff import tone_key  # noqa: E402

# ch "除極敢夭搓", vi "chừa chẳng dám Êu-sê"
RED = DiffElement(((1, 2),), "極", ((5, 10),), "chẳng", "error")
NAME = DiffElement(((3, 5),), "夭搓", ((15, 21),), "Êu-sê", "warn", reviewed=1)


def test_red_gone_with_the_extra_table_is_dropped_and_the_rest_kept():
    new, removed, n_sug, status = refresh_elements([RED, NAME], without=[RED], with_extra=[])
    assert status == "clean"
    assert removed == [RED]
    assert new == [NAME]  # the reviewer's yellow is untouched
    assert n_sug == 0


def test_alignment_change_is_left_alone():
    moved = DiffElement(((2, 3),), "敢", ((11, 14),), "dám", "error")
    new, removed, _n, status = refresh_elements([RED, NAME], without=[RED], with_extra=[moved])
    assert status == "complex"
    assert removed == [] and new == [RED, NAME]


def test_red_not_stored_as_computed_is_left_alone():
    stored_other = DiffElement(((1, 3),), "極敢", ((5, 14),), "chẳng dám", "error")
    new, removed, _n, status = refresh_elements([stored_other], without=[RED], with_extra=[])
    assert status == "complex"
    assert new == [stored_other] and removed == []


def test_tables_changing_nothing():
    new, removed, n_sug, status = refresh_elements([RED], without=[RED], with_extra=[RED])
    assert (new, removed, n_sug, status) == ([RED], [], 0, "same")


def test_suggestion_rule_turns_the_stored_red_into_a_pending_suggestion():
    # ch "可箕拱浪", vi "Đứa kia cũng rằng:"
    kha = DiffElement(((0, 1),), "可", ((0, 3),), "Đứa", "error")
    rules = (("可", tone_key("đứa"), "矴"),)
    new, removed, n_sug, status = refresh_elements([kha], without=[kha], with_extra=[kha], suggest_rules=rules)
    assert status == "same" and removed == [] and n_sug == 1
    assert new == [DiffElement(((0, 1),), "可", ((0, 3),), "Đứa", "warn", reviewed=0, suggest="矴",
                               suggest_by="similar")]
