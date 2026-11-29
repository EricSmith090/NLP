"""tools/apply_review_proposals.py: exact, single-occurrence replacements only."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from apply_review_proposals import proposals_path, replace_once  # noqa: E402
from hannom.review.edit import EditError  # noqa: E402


def test_replace_once_applies_each_pair_in_order():
    assert replace_once("Lay ơn Chúa tôi, tôi là", [["Lay ơn", "Lạy ơn"], ["tôi, tôi là", "tôi là"]], "vi") \
        == "Lạy ơn Chúa tôi là"


@pytest.mark.parametrize("text", ["吔另奴吔", "碎㐌"])
def test_replace_once_refuses_missing_or_repeated_text(text):
    with pytest.raises(EditError):
        replace_once(text, [["吔", "吧"]], "ch")


def test_proposal_notes_live_next_to_the_review_logs(tmp_path):
    assert proposals_path(tmp_path, "B") == tmp_path / "review" / "B.claude_proposals.json"
