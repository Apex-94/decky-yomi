"""Post-OCR Japanese dialogue filtering, dakuten recovery, and tiered reranking.

Implements the Steam Deck-safe post-OCR pipeline for Decky Yomi:
- Track 0 (E1/E2): HUD/UI noise filtering & per-game persistent Dialogue ROI cache
- Track 1 (E3): Deterministic MeCab span-merging & Viterbi path-cost dakuten fix
- Track 2 (E4): Pre-argmax top-K logit confusion gating
- Track 3 (E5): Optional compact KenLM + joint vision-LM reranking
- Track 4 (E6a/E6b): Native-pixel 2x Lanczos crop & optional ONNX Dakuten Micro-CNN
- Track 5 (E7a/E7b): Faint-line CLAHE enhancement & vertical-layout detection
- Track 7 (E9): Zero-hallucination two-tier Auto-Fix vs. Soft-Hint policy
"""
from __future__ import annotations

import math
import os
import re
from typing import Any, Callable, Optional

if __package__:
    from .ocr_dialogue import (
        UI_LABEL_STOPLIST,
        japanese_char_ratio,
        is_ui_hud_label,
        _box_bounds,
        filter_hud_and_ui_boxes,
        DialogueROICache,
    )
    from .ocr_dakuten import (
        CorrectionProposal,
        MeCabDakutenCorrector,
        DAKUTEN_VARIANTS,
        DIACRITIC_CLASS,
    )
    from .ocr_recognition import (
        _recognize_boxes,
        _distinct_detections,
        run_meiki_with_topk,
        recover_clipped_rows,
        _merge_row_evidence,
        extract_uncertain_dakuten_positions,
    )

    from .ngram_lm import DialogueNgramLM
    from .dakuten_cnn import DakutenMicroCNN as _BaseDakutenMicroCNN
else:  # Standalone scripts with backend/ on sys.path
    from ocr_dialogue import (
        UI_LABEL_STOPLIST,
        japanese_char_ratio,
        is_ui_hud_label,
        _box_bounds,
        filter_hud_and_ui_boxes,
        DialogueROICache,
    )
    from ocr_dakuten import (
        CorrectionProposal,
        MeCabDakutenCorrector,
        DAKUTEN_VARIANTS,
        DIACRITIC_CLASS,
    )
    from ocr_recognition import (
        _recognize_boxes,
        _distinct_detections,
        run_meiki_with_topk,
        recover_clipped_rows,
        _merge_row_evidence,
        extract_uncertain_dakuten_positions,
    )

    from ngram_lm import DialogueNgramLM
    from dakuten_cnn import DakutenMicroCNN as _BaseDakutenMicroCNN


# ─── Track 3 (Approach B + Novel #1 / E5): KenLM Joint Vision-LM Reranker ──


class KenLMJointReranker:
    """Compact KenLM / SQLite Stupid-Backoff LM + OCR logit + Micro-CNN reranker (Track 3 / E5)."""

    def __init__(
        self,
        model_path: str = "",
        tagger: Any = None,
        lm_scorer: Optional[Callable[[str], float]] = None,
        lambda_lm: float = 0.50,
        lambda_pix: float = 0.50,
        auto_threshold: float = 1.5,
        hint_threshold: float = 0.5,
        max_beam: int = 16,
    ):
        self.model_path = model_path
        self.tagger = tagger
        self._lm_scorer = lm_scorer
        self._ngram_lm: Optional[DialogueNgramLM] = None
        self.lambda_lm = lambda_lm
        self.lambda_pix = lambda_pix
        self.auto_threshold = auto_threshold
        self.hint_threshold = hint_threshold
        self.max_beam = max_beam

        if self._lm_scorer is None and model_path and os.path.exists(model_path):
            try:
                lm = DialogueNgramLM(model_path)
                if lm.available:
                    self._ngram_lm = lm
            except Exception:
                self._ngram_lm = None

    @property
    def available(self) -> bool:
        return self._lm_scorer is not None or (self._ngram_lm is not None and self._ngram_lm.available)

    def score_lm(self, text: str) -> float:
        if self._lm_scorer is not None:
            return float(self._lm_scorer(text))
        if self._ngram_lm is None:
            return 0.0
        toks = [w.surface for w in self.tagger(text) if w.surface] if self.tagger is not None else list(text)
        return float(self._ngram_lm.score_tokens(toks))

    def rerank(
        self,
        text: str,
        flagged_positions: list[dict[str, Any]],
        pixel_log_probs: Optional[dict[int, dict[int, float]]] = None,
    ) -> list[CorrectionProposal]:
        if not text or not flagged_positions or not self.available:
            return []

        # Limit beam growth by sorting flagged positions by narrowest visual margin first
        ordered = sorted(flagged_positions, key=lambda x: x["p1"] - x["alternatives"][0][1])[:4]
        base_lm = self.score_lm(text)
        proposals: list[CorrectionProposal] = []

        for pos in ordered:
            idx = pos["index"]
            if idx < 0 or idx >= len(text):
                continue
            orig_ch = text[idx]
            p1 = max(1e-6, float(pos["p1"]))
            pix_orig = 0.0
            if pixel_log_probs and idx in pixel_log_probs:
                pix_orig = pixel_log_probs[idx].get(DIACRITIC_CLASS.get(orig_ch, 0), 0.0)
            orig_total = math.log10(p1) + self.lambda_pix * pix_orig + self.lambda_lm * base_lm

            best_alt = None
            best_delta = 0.0
            for alt_ch, p2 in pos["alternatives"]:
                cand_text = text[:idx] + alt_ch + text[idx + 1:]
                cand_lm = self.score_lm(cand_text)
                pix_alt = 0.0
                if pixel_log_probs and idx in pixel_log_probs:
                    pix_alt = pixel_log_probs[idx].get(DIACRITIC_CLASS.get(alt_ch, 0), 0.0)
                cand_total = math.log10(max(1e-6, float(p2))) + self.lambda_pix * pix_alt + self.lambda_lm * cand_lm
                delta = cand_total - orig_total
                if delta > best_delta:
                    best_delta = delta
                    best_alt = alt_ch

            if best_alt is not None and best_delta >= self.hint_threshold:
                tier = "auto" if best_delta >= self.auto_threshold else "hint"
                proposals.append(CorrectionProposal(
                    start=idx,
                    end=idx + 1,
                    original=orig_ch,
                    replacement=best_alt,
                    tier=tier,
                    reason="kenlm_joint_rerank",
                    score_delta=round(best_delta, 3),
                ))
        return proposals


# ─── Track 4 (Novel #2 / E6a & E6b): Native-Pixel Dakuten Recovery ─────────


def upscale_native_crop_2x(bgr_image: Any, bbox: list[int], pad: int = 4) -> Any:
    """Extract a native-resolution crop, upscale 2x with Lanczos, and apply mild unsharp mask."""
    import cv2
    import numpy as np

    h, w = bgr_image.shape[:2]
    x1 = max(0, int(bbox[0]) - pad)
    y1 = max(0, int(bbox[1]) - pad)
    x2 = min(w, int(bbox[2]) + pad)
    y2 = min(h, int(bbox[3]) + pad)
    if x2 <= x1 or y2 <= y1:
        return bgr_image

    crop = bgr_image[y1:y2, x1:x2]
    up = cv2.resize(crop, (crop.shape[1] * 2, crop.shape[0] * 2), interpolation=cv2.INTER_LANCZOS4)
    blur = cv2.GaussianBlur(up, (0, 0), sigmaX=1.0)
    sharpened = cv2.addWeighted(up, 1.4, blur, -0.4, 0)
    return np.clip(sharpened, 0, 255).astype(np.uint8)


class DakutenMicroCNN:
    """Lightweight ONNX Runtime / NumPy wrapper for 32x32 3-class dakuten micro-CNN (Track 4 / E6b)."""

    def __init__(self, onnx_path: str = ""):
        self.onnx_path = onnx_path
        self._impl = _BaseDakutenMicroCNN(onnx_path) if (onnx_path and os.path.exists(onnx_path)) else None

    @property
    def available(self) -> bool:
        return self._impl is not None and self._impl.available

    def predict_log_probs(self, bgr_image: Any, bbox: list[int], pad: int = 3) -> Optional[dict[int, float]]:
        """Return {0: log_p_none, 1: log_p_dakuten, 2: log_p_handakuten} for a single kana bbox."""
        if not self.available or not bbox or len(bbox) != 4:
            return None
        h, w = bgr_image.shape[:2]
        x1 = max(0, int(bbox[0]) - pad)
        y1 = max(0, int(bbox[1]) - pad)
        x2 = min(w, int(bbox[2]) + pad)
        y2 = min(h, int(bbox[3]) + pad)
        if x2 <= x1 or y2 <= y1:
            return None
        probs = self._impl.predict_probs(bgr_image[y1:y2, x1:x2])
        return {i: math.log10(max(1e-6, float(probs[i]))) for i in range(3)}


def recover_dakuten_2x(
    meiki_engine: Any,
    bgr_image: Any,
    results: list[dict[str, Any]],
    margin_threshold: float = 0.70,
) -> list[dict[str, Any]]:
    """Re-read lines containing dakuten-uncertain chars using 2x Lanczos native crops (E6a)."""
    if not results or not hasattr(meiki_engine, "run_recognition"):
        return results
    updated = []
    for item in results:
        chars = item.get("chars") or []
        flagged = extract_uncertain_dakuten_positions(chars, margin_threshold=margin_threshold)
        if not flagged or item.get("is_vertical"):
            updated.append(item)
            continue
        bounds = _box_bounds(item)
        if not bounds:
            updated.append(item)
            continue
        up_crop = upscale_native_crop_2x(bgr_image, bounds, pad=4)
        try:
            reread = meiki_engine.run_recognition([up_crop]) or []
        except Exception:
            reread = []
        if not reread:
            updated.append(item)
            continue
        new_item = reread[0]
        new_text = new_item.get("text") or ""
        old_text = item.get("text") or ""
        new_chars = new_item.get("chars") or []
        if len(new_text) == len(old_text) and new_text != old_text:
            diffs = [i for i, (oc, nc) in enumerate(zip(old_text, new_text)) if oc != nc]
            valid_dakuten_only = diffs and all(
                new_text[i] in DAKUTEN_VARIANTS.get(old_text[i], ())
                for i in diffs
            )
            if valid_dakuten_only:
                old_sum = sum(float(chars[i].get("conf", 0.0)) for i in diffs if i < len(chars))
                new_sum = sum(float(new_chars[i].get("conf", 0.0)) for i in diffs if i < len(new_chars))
                if new_sum > old_sum:
                    merged_chars = []
                    for idx_c, oc_info in enumerate(chars):
                        nc_char = new_text[idx_c]
                        nc_conf = float(new_chars[idx_c].get("conf", oc_info.get("conf", 0.0))) if idx_c < len(new_chars) else float(oc_info.get("conf", 0.0))
                        merged_chars.append({**oc_info, "char": nc_char, "conf": nc_conf})
                    updated.append({**item, "text": new_text, "chars": merged_chars})
                    continue
        updated.append(item)
    return updated


# ─── Track 5 (Approach C + Novel #3 / E7a & E7b): Faint CLAHE & Vertical ───


def enhance_faint_line_clahe(bgr_image: Any, bbox: Optional[list[int]] = None, pad: int = 6) -> Any:
    """Apply luminance-channel CLAHE to boost faint/low-contrast VN dialogue lines."""
    import cv2

    if bbox and len(bbox) == 4:
        h, w = bgr_image.shape[:2]
        x1 = max(0, int(bbox[0]) - pad)
        y1 = max(0, int(bbox[1]) - pad)
        x2 = min(w, int(bbox[2]) + pad)
        y2 = min(h, int(bbox[3]) + pad)
        target = bgr_image[y1:y2, x1:x2] if (x2 > x1 and y2 > y1) else bgr_image
    else:
        target = bgr_image

    lab = cv2.cvtColor(target, cv2.COLOR_BGR2LAB)
    l_chan, a_chan, b_chan = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l_chan)
    merged = cv2.merge((l_enhanced, a_chan, b_chan))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2BGR)


def is_vertical_layout(results: list[dict], aspect_ratio_threshold: float = 1.8) -> bool:
    """Detect vertical dialogue frames from explicit flags or tall box aspect ratios."""
    if not results:
        return False
    vertical_count = 0
    horizontal_count = 0
    for item in results:
        if item.get("is_vertical"):
            vertical_count += 1
            continue
        bounds = _box_bounds(item)
        if not bounds:
            continue
        bw = max(1, bounds[2] - bounds[0])
        bh = max(1, bounds[3] - bounds[1])
        if (bh / bw) >= aspect_ratio_threshold and len((item.get("text") or "").strip()) >= 2:
            vertical_count += 1
        else:
            horizontal_count += 1
    return vertical_count >= 2 or (vertical_count >= 1 and horizontal_count == 0)


_SENTENCE_END_CHARS = frozenset("」』。！!？?")
_VALID_CLOSING_CHARS = frozenset("」』）)。！!？?…―ー")


def strip_trailing_cursor_artifact(
    results: list[dict[str, Any]],
    max_cursor_conf: float = 0.55,
) -> list[dict[str, Any]]:
    """Trim low-confidence single-char page-advance cursor icons after 」/』/。/!/？."""
    if not results:
        return results
    cleaned = []
    for item in results:
        txt = item.get("text") or ""
        chars = list(item.get("chars") or [])
        if len(txt) >= 2 and len(chars) == len(txt):
            last_ch = txt[-1]
            prev_ch = txt[-2]
            last_conf = float(chars[-1].get("conf", 1.0))
            if (
                prev_ch in _SENTENCE_END_CHARS
                and last_ch not in _VALID_CLOSING_CHARS
                and last_conf < max_cursor_conf
            ):
                cleaned.append({**item, "text": txt[:-1], "chars": chars[:-1]})
                continue
        cleaned.append(item)
    return cleaned


def join_ocr_lines_with_chars(results: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Join OCR boxes while guaranteeing len(text) == len(chars) and separating speaker nameplates."""
    parts: list[str] = []
    aligned_chars: list[dict[str, Any]] = []
    prev_meta: Optional[dict[str, Any]] = None

    for item in results:
        raw_txt = item.get("text") or ""
        raw_chars = list(item.get("chars") or [])
        if not raw_txt.strip():
            continue

        # Trim leading/trailing whitespace simultaneously from text and chars
        l_idx = 0
        while l_idx < len(raw_txt) and raw_txt[l_idx].isspace():
            l_idx += 1
        r_idx = len(raw_txt)
        while r_idx > l_idx and raw_txt[r_idx - 1].isspace():
            r_idx -= 1
        txt = raw_txt[l_idx:r_idx]
        if len(raw_chars) == len(raw_txt):
            box_chars = raw_chars[l_idx:r_idx]
        else:
            confs = [float(c["conf"]) for c in raw_chars if "conf" in c]
            fallback_conf = (sum(confs) / len(confs)) if confs else 1.0
            box_chars = [{"char": ch, "conf": fallback_conf} for ch in txt]

        bounds = _box_bounds(item)
        is_vert = bool(item.get("is_vertical", False))

        # Insert a space between a short speaker nameplate box above a non-bracketed dialogue box
        if prev_meta is not None and not is_vert and not prev_meta["is_vert"]:
            prev_txt = prev_meta["text"]
            prev_bounds = prev_meta["bounds"]
            looks_like_nameplate = (
                1 <= len(prev_txt) <= 10
                and prev_txt[0] not in "「『（("
                and prev_txt[-1] not in "。、！!？?」』…―"
                and txt[0] not in "「『（(【"
                and prev_bounds is not None
                and bounds is not None
                and prev_bounds[3] <= bounds[1] + max(6, (bounds[3] - bounds[1]) * 0.35)
                and len(parts) == 1
            )
            if looks_like_nameplate:
                parts.append(" ")
                aligned_chars.append({"char": " ", "conf": 1.0})

        parts.append(txt)
        aligned_chars.extend(box_chars)
        prev_meta = {"text": txt, "bounds": bounds, "is_vert": is_vert}

    return "".join(parts), aligned_chars


# ─── Track 7 (Novel #4 / E9): Unified Post-OCR Orchestrator ────────────────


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
