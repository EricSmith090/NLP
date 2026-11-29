"""Apply prepared review corrections (text edits + yellow marks) the way the review app saves them.

A proposals file lists, per sentence, corrections checked against the page
images: replacements in vi_txt / ch_txt, red elements to turn yellow (names,
following the reviewer's convention), and a note. Every edit goes through
hannom.review.edit.apply_row_edit (Label.txt and CSV change together),
recompute_row_diff and a ReviewPatch with the given reviewer and the note as
reason, exactly like "Lưu sửa" / "→ Vàng" in the app. No review DECISION is
written: the reviewer still accepts each sentence in the app.

Proposals (JSON list), one object per sentence:
    {"sid": ".409.4", "hash": "76b74e4f233c",          # row_content_hash prefix when prepared
     "vi": [["A-le-san-ri", "A-lê-san-ri"], ["làm vật", "làm vậy"]],
     "ch": [["泣", "䏠"]],                              # each old text must occur exactly once
     "warn": [["姚", "Dêu"]],                           # red element (nom_sub_text, vi_sub_text) -> yellow
     "status": "match" | "difference" | "unresolved",   # suggestion for the reviewer
     "note": "QN p46 in: ..."}

Dry run by default (prints each sentence's colours after the change);
``--write`` saves (refuses if Label.txt or the CSV changed while it ran) and
writes a checklist next to the proposals. Stop the review app first.

    python tools/apply_review_proposals.py --book T1_DanDangNhanDuc_Phan1 --proposals <file.json>
    python tools/apply_review_proposals.py --book T1_DanDangNhanDuc_Phan1 --proposals <file.json> --write

``--decide`` (after the reviewer has gone through the proposals in the app
and agrees): records the proposed decision of every still-undecided sentence
under the reviewer's name (--decided-by, default HANNOM_REVIEWER from .env, else the Windows user), exactly
as the app's buttons do; decided sentences are left alone.

    python tools/apply_review_proposals.py --book T1_DanDangNhanDuc_Phan1 --decide
    python tools/apply_review_proposals.py --book T1_DanDangNhanDuc_Phan1 --decide --write
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from drop_frame_boxes import diff_context  # noqa: E402
from hannom.align import read_alignment_csv  # noqa: E402
from hannom.config import load_config  # noqa: E402
from hannom.labels import read_label_txt  # noqa: E402
from hannom.review.edit import (  # noqa: E402
    EditError, apply_row_edit, atomic_save_csv, atomic_save_labels, default_reviewer, mark_as_warn, normalize_cell,
    recompute_row_diff,
)
from hannom.review.patches import append_patch, make_patch, row_content_hash  # noqa: E402
from hannom.review_decisions import decision_path, parse_decisions  # noqa: E402
from hannom.review_metadata import load_rows_with_metadata  # noqa: E402
from hannom.t1_map import load_image_map  # noqa: E402


def replace_once(text: str, pairs: list, what: str) -> str:
    for old, new in pairs:
        n = text.count(old)
        if n != 1:
            raise EditError(f"{what}: {old!r} occurs {n} times (need exactly 1)")
        text = text.replace(old, new)
    return text


def colours(row) -> str:
    out = []
    for e in row.text_diff or []:
        mark = "ĐỎ" if e.type == "error" else ("vàng" + (f"→{e.suggest}" if e.suggest else ""))
        out.append(f"{mark} {e.nom_sub_text}↔{e.vi_sub_text}")
    return "; ".join(out) or "toàn đen"


STATUS = {"match": "accepted_match", "difference": "accepted_difference", "unresolved": "unresolved"}


def record_decisions(project, book, decided_by: str, write: bool) -> int:
    """``--decide``: the reviewer has looked at the proposals and accepts them.
    Each undecided sentence with a proposal gets the decision the review app
    writes for its button, bound to the sentence as the app shows it now
    (CSV + patches + decisions), under the reviewer's name; the reason
    records that the decision follows Claude's proposal."""
    from hannom.review.patches import apply_patches_checked, read_patches
    from hannom.review_decisions import append_decision, apply_decisions, make_decision, verdict_problem

    data = project.data_dir
    csv_path = data / "align" / book.book_id / f"{book.book_name}.csv"
    patch_path = data / "review" / f"{book.book_id}.patches.jsonl"
    dec_path = decision_path(data, book.book_id)
    notes_path = proposals_path(data, book.book_id)
    if not notes_path.exists():
        print(f"no proposals applied for {book.book_id} ({notes_path})")
        return 1
    notes = json.loads(notes_path.read_text(encoding="utf-8"))
    stamps = {p: p.stat().st_mtime_ns for p in (csv_path, patch_path, dec_path) if p.exists()}

    rows, _ = load_rows_with_metadata(csv_path)
    rows, _rejected = apply_patches_checked(rows, read_patches(patch_path))
    decisions, failures, issues = parse_decisions(dec_path)
    if any(f.sentence_id is None for f in failures):
        print("the decision log has a log-wide integrity failure; fix it first:", issues[:3])
        return 1
    rows, issues, _audit = apply_decisions(rows, decisions, issues, failures=failures)

    new, counts, skipped = [], {}, []
    for row in rows:
        prop = notes.get(row.sentence_id)
        if not prop:
            continue
        sid = row.sentence_id.rsplit(")", 1)[-1]
        if getattr(row, "review_status", None):
            skipped.append(f"{sid}: already decided ({row.review_status})"); continue
        status = STATUS.get(prop.get("status"))
        if status is None:
            skipped.append(f"{sid}: no decision in the proposal"); continue
        problem = verdict_problem(status, row.text_diff)
        if problem:  # the gate's rule; the app refuses the same decisions
            skipped.append(f"{sid}: proposed {status} but the sentence does not allow it now ({problem})"); continue
        new.append(make_decision(
            book_id=book.book_id, sentence_id=row.sentence_id, status=status, reviewer=decided_by,
            reason="đề xuất của Claude (AI), người review đã xem lại và đồng ý",
            ch_txt=row.ch_txt, vi_txt=row.vi_txt, text_diff_json=row.text_diff_json(),
        ))
        counts[status] = counts.get(status, 0) + 1
    for msg in skipped:
        print("SKIPPED", msg)
    print(f"{len(new)} decisions to record as {decided_by!r}: {counts}; {len(skipped)} skipped")
    if not write:
        print("dry run: nothing written (add --write)")
        return 0
    if any(p.stat().st_mtime_ns != t for p, t in stamps.items()):
        print("the CSV, patches or decisions changed on disk while this ran; nothing written")
        return 1
    for d in new:
        append_decision(dec_path, d)
    # read back exactly as the app does: every new decision must verify
    rows, _ = load_rows_with_metadata(csv_path)
    rows, _rejected = apply_patches_checked(rows, read_patches(patch_path))
    decisions, failures, issues = parse_decisions(dec_path)
    rows, issues, _audit = apply_decisions(rows, decisions, issues, failures=failures)
    ids = {d.sentence_id for d in new}
    ok = sum(1 for r in rows if r.sentence_id in ids and getattr(r, "review_status", None))
    print(f"written {len(new)} decisions to {dec_path}; verified on read-back: {ok}/{len(new)}; issues: {issues[:3]}")
    return 0 if ok == len(new) else 1


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    from hannom.orchestrator import load_environment

    load_environment(ROOT)  # HANNOM_REVIEWER for --decided-by
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="configs/project.yaml")
    ap.add_argument("--book", required=True)
    ap.add_argument("--proposals", help="proposals JSON (text edits); not needed with --decide")
    ap.add_argument("--reviewer", default="Claude (AI)", help="name on the text-edit patches")
    ap.add_argument("--decide", action="store_true",
                    help="record the proposed decisions of the applied proposals (after the reviewer has checked them)")
    ap.add_argument("--decided-by", default=default_reviewer(),
                    help="reviewer name on the decisions (default: HANNOM_REVIEWER from .env, else the OS user)")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    project = load_config(ROOT / args.config)
    book = project.book(args.book)
    if args.decide:
        if not args.decided_by.strip():
            ap.error("--decided-by is empty")
        return record_decisions(project, book, args.decided_by.strip(), args.write)
    if not args.proposals:
        ap.error("--proposals is required")
    data = project.data_dir
    csv_path = data / "align" / book.book_id / f"{book.book_name}.csv"
    label_dir = data / "labels" / book.book_id
    patch_path = data / "review" / f"{book.book_id}.patches.jsonl"
    stamps = {p: p.stat().st_mtime_ns for p in (csv_path, label_dir / "ch" / "Label.txt", label_dir / "vi" / "Label.txt")}
    proposals = json.loads(Path(args.proposals).read_text(encoding="utf-8"))

    raw = read_alignment_csv(csv_path)
    meta, _ = load_rows_with_metadata(csv_path)
    for r, m in zip(raw, meta):  # keep flags/confidence from the sidecar, as the app does
        r.flags, r.confidence = list(m.flags), m.confidence
    ch_labels = read_label_txt(label_dir / "ch" / "Label.txt")
    vi_labels = read_label_txt(label_dir / "vi" / "Label.txt")
    pairs = load_image_map(data / "layout" / book.book_id / "image_map.json")
    ctx = diff_context(project, book, raw)
    decided = {d.sentence_id for d in parse_decisions(decision_path(data, book.book_id))[0]}

    by_sid = {r.sentence_id.rsplit(")", 1)[-1]: i for i, r in enumerate(raw)}
    patches, problems, skipped, report = [], [], [], []
    ch_changed = vi_changed = False
    for p in proposals:
        sid = p["sid"]
        idx = by_sid.get(sid)
        if idx is None:
            problems.append(f"{sid}: no such sentence"); continue
        row = raw[idx]
        # The reviewer's own work wins: rows decided or edited since the
        # proposals were prepared are left exactly as they are.
        if row.sentence_id in decided:
            skipped.append(f"{sid}: already has a review decision"); continue
        if not row_content_hash(row.img_id, row.ch_txt, row.vi_txt).startswith(p["hash"]):
            skipped.append(f"{sid}: content changed since the proposal was prepared"); continue
        note = p.get("note", "")
        try:
            new_ch = normalize_cell(replace_once(row.ch_txt, p.get("ch", []), "ch"), "ch_txt") if p.get("ch") else None
            new_vi = normalize_cell(replace_once(row.vi_txt, p.get("vi", []), "vi"), "vi_txt") if p.get("vi") else None
            if new_ch is not None or new_vi is not None:
                new_chl, new_vil, new_rows = apply_row_edit(pairs, ch_labels, vi_labels, raw, idx, new_ch, new_vi)
                for field, new_val, old_val in (("ch_txt", new_ch, row.ch_txt), ("vi_txt", new_vi, row.vi_txt)):
                    if new_val is not None and new_val != old_val:
                        patches.append(make_patch(row, book_id=book.book_id, field=field, after=new_val,
                                                  reviewer=args.reviewer, reason=f"Claude: {note}"))
                recompute_row_diff(new_rows[idx], **ctx)
                raw = new_rows
                ch_changed |= new_ch is not None
                vi_changed |= new_vi is not None
                ch_labels, vi_labels = new_chl, new_vil
            row = raw[idx]
            for nom, vi in p.get("warn", []):
                k = next((k for k, e in enumerate(row.text_diff or [])
                          if e.type == "error" and e.nom_sub_text == nom and e.vi_sub_text == vi), None)
                if k is None:
                    problems.append(f"{sid}: no red element {nom}↔{vi} to turn yellow"); continue
                snap = copy.deepcopy(row)
                mark_as_warn(row, k)
                patches.append(make_patch(snap, book_id=book.book_id, field="text_diff", after=row.text_diff_json(),
                                          reviewer=args.reviewer, reason=f"Claude: tên riêng {nom}↔{vi} → vàng"))
        except EditError as exc:
            problems.append(f"{sid}: {exc}"); continue
        report.append((sid, p.get("status", ""), colours(row), note, row.sentence_id))

    for sid, status, cols, note, _full in report:
        print(f"{sid:>9} [{status}] {cols}" + (f"  — {note}" if note else ""))
    for msg in skipped:
        print("SKIPPED", msg)
    for msg in problems:
        print("PROBLEM", msg)
    print(f"{len(report)} sentences, {len(patches)} patches, {len(skipped)} skipped, {len(problems)} problems")
    if not args.write:
        print("dry run: nothing written (add --write)")
        return 1 if problems else 0
    if problems:
        print("refusing to write while there are problems")
        return 1
    if any(p.stat().st_mtime_ns != t for p, t in stamps.items()):
        print("Label.txt or the CSV changed on disk while this ran; nothing written")
        return 1
    if ch_changed:
        atomic_save_labels(ch_labels, label_dir / "ch" / "Label.txt", "ch")
    if vi_changed:
        atomic_save_labels(vi_labels, label_dir / "vi" / "Label.txt", "vi")
    atomic_save_csv(csv_path, raw)
    for patch in patches:
        append_patch(patch_path, patch)
    # Shown by the review app next to the sentence (hannom.review.app): the
    # suggested decision and what was checked; the reviewer decides.
    notes_path = proposals_path(data, book.book_id)
    notes = json.loads(notes_path.read_text(encoding="utf-8")) if notes_path.exists() else {}
    for sid, status, cols, note, full in report:
        notes[full] = {"status": status, "note": note, "colours": cols, "by": args.reviewer}
    notes_path.write_text(json.dumps(notes, ensure_ascii=False, indent=1), encoding="utf-8")
    checklist = Path(args.proposals).with_suffix(".checklist.md")
    lines = ["| câu | đề xuất | màu sau khi sửa | ghi chú |", "|---|---|---|---|"]
    lines += [f"| {sid} | {status} | {cols} | {note} |" for sid, status, cols, note, _f in report]
    checklist.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"written: {len(patches)} patches; notes for the review app {notes_path}; checklist {checklist}")
    return 0


def proposals_path(data_dir: Path, book_id: str) -> Path:
    return Path(data_dir) / "review" / f"{book_id}.claude_proposals.json"


if __name__ == "__main__":
    raise SystemExit(main())
