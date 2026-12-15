"""Diverted post-OCR workflow enhancements powered by YOLOX-Nano layout detections.

Legacy heuristics (filter_hud_and_ui_boxes, filter_menu_groups, split_nameplate,
suggest_name, select_dialogue_region, and DialogueROICache) stay intact; callers
route into these helpers only when Speaker Lite detections are enabled.
"""
from pathlib import Path

from backend.speaker_classifier import norm as _norm_name


def _box_containment(inner: tuple[float, ...] | list[float], outer: tuple[float, ...] | list[float]) -> float:
    ix1, iy1 = max(inner[0], outer[0]), max(inner[1], outer[1])
    ix2, iy2 = min(inner[2], outer[2]), min(inner[3], outer[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    area = max(1e-6, (inner[2] - inner[0]) * (inner[3] - inner[1]))
    return (iw * ih) / area


def _box_iou(a: tuple[float, ...] | list[float], b: tuple[float, ...] | list[float]) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter <= 0:
        return 0.0
    ua = max(0.0, (a[2] - a[0]) * (a[3] - a[1])) + max(0.0, (b[2] - b[0]) * (b[3] - b[1])) - inter
    return inter / max(1e-6, ua)


def shift_dets(dets: list, y_offset: int) -> list:
    """Translate subband YOLOX detections back into full-image coordinates."""
    if not dets or not y_offset:
        return list(dets or ())
    return [(cls_id, score, (b[0], b[1] + y_offset, b[2], b[3] + y_offset)) for cls_id, score, b in dets]


def is_pure_ui_detections(dets: list, *, ui_th: float = 0.45, dlg_th: float = 0.25) -> bool:
    """Return True when YOLOX sees choice/UI chrome with zero dialogue_text."""
    if not dets:
        return False
    has_ui = any(c == 2 and s >= ui_th for c, s, _ in dets)
    has_dlg = any(c == 1 and s >= dlg_th for c, s, _ in dets)
    return has_ui and not has_dlg


def filter_yolox_ui_rows(
    results: list,
    bounds,
    dets: list,
    *,
    ui_th: float = 0.45,
    dlg_th: float = 0.25,
) -> tuple[list, bool]:
    """Suppress MeikiOCR rows inside choice_or_ui chrome while protecting dialogue and long choices."""
    if not results or not dets:
        return list(results), False

    uis = [b for c, s, b in dets if c == 2 and s >= ui_th]
    dlgs = [b for c, s, b in dets if c == 1 and s >= dlg_th]
    pure_ui = bool(uis and not dlgs)
    if not uis:
        return list(results), False

    kept = []
    removed = []
    for row in results:
        rb = bounds(row)
        if not rb:
            kept.append(row)
            continue
        in_ui = any(_box_containment(rb, u) >= 0.35 or _box_iou(rb, u) >= 0.30 for u in uis)
        in_dlg = any(_box_containment(rb, d) >= 0.25 or _box_iou(rb, d) >= 0.20 for d in dlgs)
        if in_ui and not in_dlg:
            removed.append(row)
        else:
            kept.append(row)

    if kept:
        return kept, pure_ui
    if pure_ui and removed:
        # Preserve multi-word story choices (>10 chars) so manual captures can still read them,
        # while clearing compact button/status grids (SAVE/LOAD/SKIP/inventory items).
        max_len = max((len((r.get("text") or "").strip()) for r in removed), default=0)
        if max_len <= 10:
            return [], True
    return list(results), pure_ui


def strip_unsplit_speaker_row(
    results: list,
    bounds,
    speaker: str,
    candidate: str,
    candidate_box,
    dets: list,
) -> dict | None:
    """Separate a verified unsplit speaker header row[0] when dialogue_text stays protected."""
    if speaker or not candidate or not results or len(results) < 2:
        return None
    row0 = results[0]
    raw0 = (row0.get("text") or "").strip()
    if not raw0 or raw0.lstrip().startswith(("「", "『")):
        return None
    rb = bounds(row0)
    if not rb:
        return None

    dlgs = [b for c, s, b in (dets or ()) if c == 1 and s >= 0.30]
    if any(_box_containment(rb, db) >= 0.35 for db in dlgs):
        return None

    spks = [b for c, s, b in (dets or ()) if c == 0 and s >= 0.35]
    cand_boxes = ([tuple(candidate_box)] if candidate_box else []) + spks
    if not any(
        _box_iou(rb, b) >= 0.25 or _box_containment(rb, b) >= 0.45 or _box_containment(b, rb) >= 0.45
        for b in cand_boxes
    ):
        return None

    rt, cn = _norm_name(raw0), _norm_name(candidate)
    if not rt or not cn or not (rt == cn or cn in rt or (len(rt) >= 2 and rt in cn)):
        return None

    body = results[1:]
    if not body:
        return None
    return {
        "results": body,
        "speaker": candidate,
        "speaker_box": list(candidate_box) if candidate_box else list(rb),
        "speaker_original": raw0,
    }


def apply_yolox_post_ocr(
    results: list,
    bounds,
    *,
    speaker: str,
    candidate: str,
    candidate_box,
    dets: list,
    enable_hud_filter: bool = True,
    clean_unsplit_speaker: bool = True,
) -> dict:
    """Apply diverted YOLOX HUD filtering and unsplit-speaker cleanup without altering legacy paths."""
    pure_ui = False
    cur = list(results)
    if enable_hud_filter and dets:
        cur, pure_ui = filter_yolox_ui_rows(cur, bounds, dets)

    promoted = None
    if clean_unsplit_speaker:
        promoted = strip_unsplit_speaker_row(cur, bounds, speaker, candidate, candidate_box, dets)
        if promoted is not None:
            return {
                "results": promoted["results"],
                "speaker": promoted["speaker"],
                "speaker_box": promoted["speaker_box"],
                "speaker_original": promoted["speaker_original"],
                "speaker_candidate": "",
                "pure_ui": pure_ui,
            }
        # When MeikiOCR missed the nameplate row completely, promote a verified
        # candidate whose box is disjoint from dialogue_text and remaining rows.
        if not speaker and candidate and candidate_box and cur and not pure_ui:
            dlgs = [b for c, s, b in (dets or ()) if c == 1 and s >= 0.30]
            in_dlg = any(_box_containment(candidate_box, db) >= 0.35 for db in dlgs)
            row_boxes = [rb for row in cur if (rb := bounds(row))]
            overlaps_row = any(
                _box_iou(rb, candidate_box) >= 0.25
                or _box_containment(rb, candidate_box) >= 0.45
                or _box_containment(candidate_box, rb) >= 0.45
                for rb in row_boxes
            )
            if not in_dlg and not overlaps_row:
                return {
                    "results": cur,
                    "speaker": candidate,
                    "speaker_box": list(candidate_box),
                    "speaker_original": "",
                    "speaker_candidate": "",
                    "pure_ui": pure_ui,
                }

    return {
        "results": cur,
        "speaker": speaker,
        "speaker_box": None,
        "speaker_original": "",
        "speaker_candidate": candidate,
        "pure_ui": pure_ui,
    }


def should_skip_manga_fallback(
    image_path: str | Path,
    data_dir: str | Path,
    *,
    dets: list | None = None,
    crop_subband: bool = False,
    is_vertical: bool = False,
) -> bool:
    """Skip slow Manga-OCR escalation when YOLOX confirms pure UI chrome with no dialogue_text."""
    if is_vertical:
        return False
    if dets is not None:
        return is_pure_ui_detections(dets)
    try:
        import cv2
        from backend.speaker_yolox import detect_regions, detector_path

        bgr = cv2.imread(str(image_path))
        if bgr is None:
            return False
        h, w = bgr.shape[:2]
        if crop_subband and h >= 480 and w > 0 and h > 0.52 * w:
            bgr = bgr[round(h * 0.60):, :]
        fresh_dets = detect_regions(bgr, detector_path(data_dir), conf=0.20)
        return is_pure_ui_detections(fresh_dets)
    except (FileNotFoundError, OSError, RuntimeError, ValueError):
        return False
