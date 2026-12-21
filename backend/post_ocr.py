"""Post-OCR Japanese dialogue filtering, dakuten recovery, and tiered reranking."""
from __future__ import annotations

import re
from typing import Any, Callable, Optional

try:
    from backend.dakuten_cnn import DakutenMicroCNN
    from backend.ocr_dakuten import (
        CorrectionProposal,
        DAKUTEN_VARIANTS,
        DIACRITIC_CLASS,
        KenLMJointReranker,
        MeCabDakutenCorrector,
        enhance_faint_line_clahe,
        extract_uncertain_dakuten_positions,
        recover_dakuten_2x,
        upscale_native_crop_2x,
    )
    from backend.ocr_filters import (
        UI_LABEL_STOPLIST,
        box_bounds as _box_bounds,
        filter_hud_and_ui_boxes,
        is_ui_hud_label,
        is_vertical_layout,
        japanese_char_ratio,
        join_ocr_lines_with_chars,
        strip_trailing_cursor_artifact,
    )
    from backend.ocr_recognition import (
        _distinct_detections,
        _merge_row_evidence,
        recover_clipped_rows,
        run_meiki_with_topk,
    )
    from backend.roi_cache import DialogueROICache
except ImportError:
    from dakuten_cnn import DakutenMicroCNN
    from ocr_dakuten import (
        CorrectionProposal,
        DAKUTEN_VARIANTS,
        DIACRITIC_CLASS,
        KenLMJointReranker,
        MeCabDakutenCorrector,
        enhance_faint_line_clahe,
        extract_uncertain_dakuten_positions,
        recover_dakuten_2x,
        upscale_native_crop_2x,
    )
    from ocr_filters import (
        UI_LABEL_STOPLIST,
        box_bounds as _box_bounds,
        filter_hud_and_ui_boxes,
        is_ui_hud_label,
        is_vertical_layout,
        japanese_char_ratio,
        join_ocr_lines_with_chars,
        strip_trailing_cursor_artifact,
    )
    from ocr_recognition import (
        _distinct_detections,
        _merge_row_evidence,
        recover_clipped_rows,
        run_meiki_with_topk,
    )
    from roi_cache import DialogueROICache

__all__ = [
    "CorrectionProposal",
    "DAKUTEN_VARIANTS",
    "DIACRITIC_CLASS",
    "DakutenMicroCNN",
    "DialogueROICache",
    "KenLMJointReranker",
    "MeCabDakutenCorrector",
    "UI_LABEL_STOPLIST",
    "apply_post_ocr_corrections",
    "enhance_faint_line_clahe",
    "extract_uncertain_dakuten_positions",
    "filter_hud_and_ui_boxes",
    "is_ui_hud_label",
    "is_vertical_layout",
    "japanese_char_ratio",
    "join_ocr_lines_with_chars",
    "recover_clipped_rows",
    "recover_dakuten_2x",
    "run_meiki_with_topk",
    "strip_trailing_cursor_artifact",
    "upscale_native_crop_2x",
]

_PARTICLE_KA_NAI_RE = re.compile(r"([\u4e00-\u9fff々]{1,4})か(無い|ない|ある|いる|でき|出来)")


def apply_post_ocr_corrections(
    text: str,
    tagger: Any = None,
    chars: Optional[list[dict[str, Any]]] = None,
    bgr_image: Any = None,
    dictionary_exists: Optional[Callable[[str], bool]] = None,
    kenlm_reranker: Optional[KenLMJointReranker] = None,
    dakuten_cnn: Optional[DakutenMicroCNN] = None,
    enable_mecab_fix: bool = True,
    enable_soft_hints: bool = True,
) -> dict[str, Any]:
    """Run tiered post-OCR correction returning corrected text, applied fixes, and soft hints."""
    if not text:
        return {"text": "", "raw_text": "", "applied_fixes": [], "soft_hints": []}

    proposals: list[CorrectionProposal] = []

    if enable_mecab_fix and tagger is not None:
        corrector = MeCabDakutenCorrector(tagger=tagger, dictionary_exists=dictionary_exists)
        proposals.extend(corrector.propose(text))

    if kenlm_reranker is not None and kenlm_reranker.available:
        flagged = extract_uncertain_dakuten_positions(chars) if chars else []
        flagged_indices = {f["index"] for f in flagged}
        # Also inspect structural Noun + か + 無い/ある/いる slots in declarative sentences
        if "？" not in text and "?" not in text:
            for match in _PARTICLE_KA_NAI_RE.finditer(text):
                ka_pos = match.start(1) + len(match.group(1))
                if ka_pos not in flagged_indices and ka_pos < len(text) and text[ka_pos] == "か":
                    c_info = chars[ka_pos] if (chars and ka_pos < len(chars)) else {}
                    conf = float(c_info.get("conf", 0.80))
                    flagged.append({
                        "index": ka_pos,
                        "char": "か",
                        "alternatives": [("が", max(0.15, 1.0 - conf))],
                        "p1": conf,
                        "bbox": c_info.get("bbox"),
                        "source": "particle_ka_nai",
                    })
                    flagged_indices.add(ka_pos)
        pix_scores: dict[int, dict[int, float]] = {}
        if bgr_image is not None and dakuten_cnn is not None and dakuten_cnn.available:
            for item in flagged:
                if item.get("bbox"):
                    lp = dakuten_cnn.predict_log_probs(bgr_image, item["bbox"])
                    if lp is not None:
                        pix_scores[item["index"]] = lp
        proposals.extend(kenlm_reranker.rerank(text, flagged, pixel_log_probs=pix_scores))

    # Deduplicate overlapping proposals (keep highest score_delta)
    proposals.sort(key=lambda p: (p.start, -p.score_delta))
    non_overlapping: list[CorrectionProposal] = []
    last_end = -1
    for p in proposals:
        if p.start >= last_end:
            non_overlapping.append(p)
            last_end = p.end

    # Apply Tier-1 ("auto") edits; surface Tier-2 ("hint") edits without mutating text
    out_chars = list(text)
    applied_fixes = []
    soft_hints = []
    # Apply right-to-left so character offsets stay valid
    for p in reversed(non_overlapping):
        if p.tier == "auto":
            out_chars[p.start:p.end] = list(p.replacement)
            applied_fixes.append(p.to_dict())
        elif enable_soft_hints and p.tier == "hint":
            soft_hints.append(p.to_dict())

    applied_fixes.reverse()
    soft_hints.reverse()

    return {
        "text": "".join(out_chars),
        "raw_text": text,
        "applied_fixes": applied_fixes,
        "soft_hints": soft_hints,
    }
