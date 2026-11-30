"""dictionary.extra_reading_tables: instructor QuocNgu_SinoNom tables added to the readings at load time."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hannom.dictionary.readings import Readings, load_quocngu_sinonom_table
from hannom.orchestrator import load_readings_cache


def _write_table(path, lines):
    path.write_text('﻿"QuocNgu","SinoNom"\n' + "\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_table_keeps_single_chars_normalises_and_splits(tmp_path):
    table = load_quocngu_sinonom_table(_write_table(tmp_path / "t.csv", [
        '"chẳng","極"',
        '"Gia Luân","嗧"',      # casefolded, split into syllables like the cache
        '"x","ab"',            # a word head: skipped
        '"đứa","矴︀"',     # variation selector dropped
        '"","可"',             # empty reading: skipped
    ]))
    assert table == {"極": {"chẳng"}, "嗧": {"gia", "luân"}, "矴": {"đứa"}}


def test_table_with_other_columns_is_refused(tmp_path):
    path = tmp_path / "t.csv"
    path.write_text("char,syllable\n極,chẳng\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_quocngu_sinonom_table(path)


def test_with_table_adds_readings_and_source():
    base = Readings({"char": {"極": ["cực"]}, "word": {"極": ["chẳng"], "拯": ["chẳng"]}, "sources": ["a.jsonl"]})
    merged = base.with_table({"極": {"chẳng"}, "矴": {"đứa"}}, "t.csv")
    assert merged.of("極") == {"cực", "chẳng"}
    assert merged.of("矴") == {"đứa"}
    assert merged.word.get("極") is None  # now char evidence, not duplicated as word evidence
    assert merged.of("拯") == {"chẳng"}
    assert merged.sources == ["a.jsonl", "t.csv"]
    assert base.of("矴") == frozenset()  # the original is not modified


def _project(tmp_path, tables):
    entries = tmp_path / "entries"
    entries.mkdir()
    cfg = {"dictionary": {"entries_dir": "entries", "extra_reading_tables": tables}}
    return SimpleNamespace(root=tmp_path, data_dir=tmp_path / "data", dictionary_config=cfg)


def test_load_readings_cache_adds_configured_table(tmp_path):
    _write_table(tmp_path / "t.csv", ['"chẳng","極"'])
    project = _project(tmp_path, ["t.csv"])
    assert load_readings_cache(project).of("極") == {"chẳng"}
    assert load_readings_cache(project, extra_tables=False).of("極") == frozenset()


def test_missing_table_is_a_warning_not_a_silent_gap(tmp_path):
    project = _project(tmp_path, ["missing.csv"])
    with pytest.warns(UserWarning, match="extra reading table missing"):
        readings = load_readings_cache(project)
    assert readings is not None and readings.of("極") == frozenset()
