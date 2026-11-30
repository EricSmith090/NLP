"""Bring the colouring of reviewed sentences up to date with new evidence, changing only what it changes.

``textdiff`` / ``align`` (``orchestrator.recompute_text_diff``) never recolour a
sentence that carries a review decision or a reviewer edit. When the evidence
grows afterwards -- a reading table added to ``dictionary.extra_reading_tables``
or a rule added to the book's ``text_diff_suggest_rules`` -- such sentences
keep their old colouring. This tool updates them minimally:

1. Extra reading tables: the sentence is coloured twice with ``spec_text_diff``
   (same rules and name blocks as the review app), once without and once with
   the extra tables. When the only difference is that some red elements are
   gone, and each of them is in the stored ``text_diff`` exactly (same
   positions and text), those elements are dropped ("clean"). When the extra
   tables change the alignment of the sentence instead ("complex"), it is
   reported and left alone: a full recolouring would also undo the reviewer's
   own yellows (``review.edit.recompute_row_diff`` keeps a yellow only where
   the recompute puts one).
2. Suggestion rules: ``textdiff.apply_suggest_rules`` on the stored red
   elements; a match becomes a pending suggestion (warn, suggest, suggest_by
   "similar", reviewed 0) that the reviewer accepts or rejects in the review
   app on the print crop. Besides the book's ``text_diff_suggest_rules``, a 〓
   whose Kim Hán Nôm code is in ``alignment.pua_suggest_map`` (books with
   ``text_diff_pua_suggest``) gets that code's char, where it reads the facing
   syllable (``orchestrator.load_placeholder_suggestions``).

Everything else in the stored ``text_diff`` is kept. Writes like the review
app: the CSV and its review-metadata sidecar (``review.edit.atomic_save_csv``,
``.bak-review`` kept) and one ``text_diff`` patch per changed sentence. No
decision is written: a changed sentence's decision no longer matches its
content, so the reviewer decides it again in the app.

Dry run by default; ``--write`` refuses if the CSV, its sidecar, the patches or
the decisions changed while it ran, then reads everything back as the app does.
Stop the review app first.

    python tools/refresh_reviewed_text_diff.py --book T1_SuaLoiQuyen
    python tools/refresh_reviewed_text_diff.py --book T1_SuaLoiQuyen --write
    python tools/refresh_reviewed_text_diff.py --book T1_CamPhong_Tap1 --suggestions-only

``--suggestions-only``: step 2 alone (no red element is dropped for the extra
reading tables), e.g. for a book whose reviewer has not opted into them.
"""

from __future__ import annotations

import argparse
import copy
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hannom.align import read_alignment_csv  # noqa: E402
from hannom.config import load_config  # noqa: E402
from hannom.review.edit import atomic_save_csv  # noqa: E402
from hannom.review.patches import append_patch, apply_patches_checked, make_patch, read_patches  # noqa: E402
from hannom.review_decisions import apply_decisions, decision_path, parse_decisions  # noqa: E402
from hannom.review_metadata import load_rows_with_metadata, sidecar_path  # noqa: E402
from hannom.textdiff import (  # noqa: E402
    apply_suggest_rules, red_penalty, scoreable_nom_chars, spec_text_diff, validate_text_diff,
)


def element_key(e) -> tuple:
    return (e.type, tuple(tuple(p) for p in e.nom_pos), e.nom_sub_text,
            tuple(tuple(p) for p in e.vi_pos), e.vi_sub_text)


def refresh_elements(stored, without, with_extra, suggest_rules=(), placeholder_suggest=None, reads=None):
    """(new elements, removed elements, suggestions added, status) for one sentence.

    ``stored``: its current text_diff; ``without`` / ``with_extra``: spec_text_diff
    elements without / with the extra reading tables. status: "same" (the
    tables change nothing here), "clean" (red elements dropped) or "complex"
    (the tables change more than that: nothing dropped)."""
    stored = list(stored or [])
    k0 = {element_key(e) for e in without or []}
    k1 = {element_key(e) for e in with_extra or []}
    gone, added = k0 - k1, k1 - k0
    removed: list = []
    new = stored
    status = "same"
    if gone or added:
        stored_keys = {element_key(e) for e in stored}
        if not added and all(g[0] == "error" for g in gone) and gone <= stored_keys:
            status = "clean"
            removed = [e for e in stored if element_key(e) in gone]
            new = [e for e in stored if element_key(e) not in gone]
        else:
            status = "complex"
    n_suggest = 0
    if suggest_rules or placeholder_suggest:
        new, n_suggest = apply_suggest_rules(new, suggest_rules, placeholder_suggest=placeholder_suggest, reads=reads)
    return list(new), removed, n_suggest, status


def contexts(project, book, rows) -> tuple[dict, dict]:
    """spec_text_diff keyword arguments without / with the extra reading tables, as the review app builds them."""
    from hannom.dictionary.book_lexicon import BookLexicon
    from hannom.dictionary.index import build_dictionary_index
    from hannom.orchestrator import load_readings_cache
    from hannom.textdiff import (
        name_blocks_from_config, name_spellings_from_config, suggest_rules_from_config, warn_rules_from_config,
    )

    cfg = project.alignment_config
    common = {
        "lexicon": BookLexicon(project.data_dir / "dictionary" / "book_lexicons" / f"{book.book_id}.json"),
        "dictionary": build_dictionary_index(project.root, project.dictionary_config or {}, book_id=book.book_id),
        "warn_rules": warn_rules_from_config(cfg),
        "suggest_rules": suggest_rules_from_config(cfg, book.book_id),
        "name_blocks": name_blocks_from_config(cfg, book.book_id),
    }
    out = []
    for extra in (False, True):
        ctx = dict(common, readings_cache=load_readings_cache(project, extra_tables=extra))
        ctx["name_spellings"] = name_spellings_from_config(
            cfg, book.book_id, ((r.ch_txt, r.vi_txt) for r in rows),
            lexicon=ctx["lexicon"], dictionary=ctx["dictionary"], readings_cache=ctx["readings_cache"])
        out.append(ctx)
    return out[0], out[1]


def app_view(csv_path: Path, patch_path: Path, dec_path: Path):
    """Rows as the review app shows them: CSV + sidecar, checked patches, decisions."""
    rows, _ = load_rows_with_metadata(csv_path)
    rows, rejected = apply_patches_checked(rows, read_patches(patch_path))
    decisions, failures, issues = parse_decisions(dec_path)
    rows, active, _audit = apply_decisions(rows, decisions, issues, failures=failures)
    return rows, rejected, active


def score(rows) -> tuple[int, int]:
    red = scored = 0
    for r in rows:
        if r.text_diff is not None:
            red += red_penalty(r.text_diff)
            scored += scoreable_nom_chars(r.ch_txt, r.text_diff)
    return red, scored


def pct(red: int, scored: int) -> str:
    return f"{100 * (1 - red / scored):.2f}% ({red}/{scored})" if scored else "n/a"


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="configs/project.yaml")
    ap.add_argument("--book", required=True)
    ap.add_argument("--reviewer", default="Claude (AI)", help="name on the text_diff patches")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--suggestions-only", action="store_true",
                    help="only add suggestions; drop no red element for the extra reading tables")
    args = ap.parse_args()
    project = load_config(ROOT / args.config)
    book = project.book(args.book)
    data = project.data_dir
    csv_path = data / "align" / book.book_id / f"{book.book_name}.csv"
    patch_path = data / "review" / f"{book.book_id}.patches.jsonl"
    dec_path = decision_path(data, book.book_id)
    watched = [p for p in (csv_path, sidecar_path(csv_path), patch_path, dec_path) if p.exists()]
    stamps = {p: p.stat().st_mtime_ns for p in watched}

    raw = read_alignment_csv(csv_path)
    meta, _ = load_rows_with_metadata(csv_path)
    for r, m in zip(raw, meta):  # keep flags/confidence from the sidecar, as the app does
        r.flags, r.confidence = list(m.flags), m.confidence
    view, rejected_before, active_before = app_view(csv_path, patch_path, dec_path)
    view_by_sid = {r.sentence_id: r for r in view}
    decided_before = {r.sentence_id for r in view if getattr(r, "review_status", None) is not None}
    without, with_extra = contexts(project, book, raw)
    from hannom.orchestrator import load_placeholder_suggestions
    from hannom.textdiff import reading_matcher

    ph_by_row = load_placeholder_suggestions(project, book, raw)
    reads = reading_matcher(lexicon=with_extra["lexicon"], dictionary=with_extra["dictionary"],
                            readings_cache=with_extra["readings_cache"])
    sources = [s for s in (with_extra["readings_cache"].sources if with_extra["readings_cache"] else [])
               if s not in (without["readings_cache"].sources if without["readings_cache"] else [])]
    print(f"{book.book_id}: {len(raw)} sentences, {len(decided_before)} decided; extra tables: {sources or 'none'}; "
          f"suggestion rules: {len(with_extra['suggest_rules'])}; "
          f"〓 with a mapped Kim Hán Nôm code: {sum(len(v) for v in ph_by_row.values())}")

    red0, sc0 = score(view)
    patches, changed, problems, complex_rows = [], {}, [], []
    removed_pairs: Counter = Counter()
    suggested_pairs: Counter = Counter()
    n_suggest_total = 0
    for i, row in enumerate(raw):
        if row.text_diff is None or not row.ch_txt or not row.vi_txt:
            continue
        shown = view_by_sid.get(row.sentence_id)
        if (shown is None or shown.ch_txt != row.ch_txt or shown.vi_txt != row.vi_txt
                or shown.text_diff_json() != row.text_diff_json()):
            problems.append(f"{row.sentence_id}: the CSV differs from what the app shows (pending patch)")
            continue
        if args.suggestions_only:
            d0 = d1 = []
        else:
            d0 = spec_text_diff(row.ch_txt, row.vi_txt, **without).elements
            d1 = spec_text_diff(row.ch_txt, row.vi_txt, **with_extra).elements
        new, removed, n_sug, status = refresh_elements(row.text_diff, d0, d1, with_extra["suggest_rules"],
                                                       ph_by_row.get(row.sentence_id), reads)
        if status == "complex":
            complex_rows.append(row.sentence_id)
        before_json = row.text_diff_json()
        snapshot = copy.deepcopy(row)
        row.text_diff = new
        after_json = row.text_diff_json()
        if after_json == before_json:
            continue
        issues = validate_text_diff(row.ch_txt, row.vi_txt, new)
        if issues:
            problems.append(f"{row.sentence_id}: new text_diff invalid: {issues[:2]}")
            row.text_diff = snapshot.text_diff
            continue
        parts = []
        if removed:
            parts.append("bỏ đỏ " + ", ".join(f"{e.nom_sub_text}↔{e.vi_sub_text}" for e in removed)
                         + f" ({' + '.join(sources)} có âm này)")
        if n_sug:
            sug = [e for e in new if e.suggest and element_key(e) not in {element_key(x) for x in snapshot.text_diff}]
            parts.append("gợi ý " + ", ".join(f"{e.nom_sub_text}→{e.suggest}↔{e.vi_sub_text}" for e in sug)
                         + " (text_diff_suggest_rules / pua_suggest_map, chờ duyệt trên ảnh)")
            for e in sug:
                suggested_pairs[(e.nom_sub_text, e.suggest, e.vi_sub_text.lower())] += 1
        patches.append(make_patch(snapshot, book_id=book.book_id, field="text_diff", after=after_json,
                                  reviewer=args.reviewer, reason="; ".join(parts)))
        changed[row.sentence_id] = after_json
        for e in removed:
            removed_pairs[(e.nom_sub_text, e.vi_sub_text.lower())] += 1
        n_suggest_total += n_sug

    red1, sc1 = score(raw)
    print(f"sentences changed: {len(changed)} (decided before: {len(set(changed) & decided_before)}); "
          f"red elements dropped: {sum(removed_pairs.values())}; suggestions added: {n_suggest_total}")
    print("dropped:", ", ".join(f"{n}↔{v}×{c}" for (n, v), c in removed_pairs.most_common()) or "-")
    print("suggested:", ", ".join(f"{n}→{s}↔{v}×{c}" for (n, s, v), c in suggested_pairs.most_common()) or "-")
    print(f"left alone (extra tables change the alignment there): {len(complex_rows)}")
    for sid in complex_rows:
        print("   ", sid)
    print(f"score now {pct(red0, sc0)} -> after this {pct(red1, sc1)} (pending suggestions count as yellow until resolved)")
    for msg in problems:
        print("PROBLEM", msg)
    if not args.write:
        print("dry run: nothing written (add --write)")
        return 1 if problems else 0
    if problems:
        print("refusing to write while there are problems")
        return 1
    if not changed:
        print("nothing to write")
        return 0
    if any(p.stat().st_mtime_ns != t for p, t in stamps.items()):
        print("the CSV, its sidecar, the patches or the decisions changed on disk while this ran; nothing written")
        return 1
    atomic_save_csv(csv_path, raw)
    for patch in patches:
        append_patch(patch_path, patch)

    # Read back exactly as the review app does.
    view2, rejected_after, active_after = app_view(csv_path, patch_path, dec_path)
    by_sid2 = {r.sentence_id: r for r in view2}
    wrong = [sid for sid, js in changed.items() if by_sid2.get(sid) is None or by_sid2[sid].text_diff_json() != js]
    decided_after = {r.sentence_id for r in view2 if getattr(r, "review_status", None) is not None}
    expected_decided = decided_before - set(changed)
    red2, sc2 = score(view2)
    # A rejected patch may drop out (its effect is already stored and the new
    # patch chains onto it, so it counts as superseded); none may be added.
    def rkey(x):
        p = getattr(x, "patch", x)
        return (getattr(p, "sentence_id", ""), getattr(p, "field", ""), str(getattr(p, "timestamp", "")))
    new_rejected = {rkey(x) for x in rejected_after} - {rkey(x) for x in rejected_before}
    ok = not wrong and not new_rejected and decided_after == expected_decided and len(view2) == len(view)
    print(f"written: CSV + sidecar, {len(patches)} patches -> {patch_path}")
    print(f"read-back: changed sentences as intended {len(changed) - len(wrong)}/{len(changed)}; "
          f"rejected patches {len(rejected_before)} -> {len(rejected_after)}; "
          f"decided {len(decided_before)} -> {len(decided_after)} (expected {len(expected_decided)}); "
          f"score {pct(red2, sc2)}")
    print(f"sentences to decide again in the app: {len(decided_before & set(changed))}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
