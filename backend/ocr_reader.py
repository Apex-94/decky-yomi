import os
import sys
import asyncio
import subprocess
from pathlib import Path
from typing import Optional
from backend.local_ai import select_dialogue_region
from backend.ocr_layout import (
    filter_menu_groups,
    filter_dialogue_extras,
    split_nameplate,
    recover_next_reply,
    vertical_split,
)
from backend.post_ocr import (
    DialogueROICache,
    enhance_faint_line_clahe,
    filter_hud_and_ui_boxes,
    is_vertical_layout,
    join_ocr_lines_with_chars,
    recover_dakuten_2x,
    recover_clipped_rows,
    run_meiki_with_topk,
    strip_trailing_cursor_artifact,
)
from backend.plugin_runtime import decky, traced


class OcrReaderMixin:
    def _run_meiki_detailed(self, image_path: str, with_layout=False) -> dict:
        """Run MeikiOCR synchronously and return text + confidence/box metrics."""
        import numpy as np
        from PIL import Image

        with Image.open(image_path) as im:
            rgb = np.array(im.convert("RGB"))
        img_h, img_w = rgb.shape[:2]
        bgr = rgb[:, :, ::-1].copy()

        results = run_meiki_with_topk(self._meiki_ocr_engine, bgr)
        results = self._filter_background_noise(results)
        if self.config.get("enable_hud_filter", True):
            results = filter_hud_and_ui_boxes(results, img_w=img_w, img_h=img_h)
        if self.config.get("enable_native_2x_dakuten", False):
            results = recover_dakuten_2x(self._meiki_ocr_engine, bgr, results)

        # In auto-detect mode on fullscreen captures, focus on the clustered dialogue region
        if self.config.get("ocr_mode") == "auto" and len(results) > 1:
            box_entries = []
            for idx, item in enumerate(results):
                bounds = self._result_box_bounds(item)
                if bounds:
                    box_entries.append((idx, {"bbox": bounds}))
            if box_entries:
                region = select_dialogue_region([b for _, b in box_entries], img_w, img_h)
                if region:
                    rx1 = img_w * (region["x"] / 100.0)
                    ry1 = img_h * (region["y"] / 100.0)
                    rx2 = img_w * ((region["x"] + region["w"]) / 100.0)
                    ry2 = img_h * ((region["y"] + region["h"]) / 100.0)
                    kept = [
                        results[idx] for idx, box in box_entries
                        if ((box["bbox"][0] + box["bbox"][2]) * 0.5 >= rx1
                            and (box["bbox"][0] + box["bbox"][2]) * 0.5 <= rx2
                            and (box["bbox"][1] + box["bbox"][3]) * 0.5 >= ry1
                            and (box["bbox"][1] + box["bbox"][3]) * 0.5 <= ry2)
                    ]
                    if kept:
                        results = kept

        results = self._filter_furigana_boxes(results)
        results = self._order_vertical_boxes(results)
        speaker = ""
        if with_layout and self.config.get("ocr_mode") == "auto":
            results = recover_next_reply(
                results, self._result_box_bounds, bgr,
                lambda row: run_meiki_with_topk(self._meiki_ocr_engine, row),
            )
            results = filter_menu_groups(results, self._result_box_bounds, img_h)
            if self.config.get("enable_hud_filter", True):
                results = filter_dialogue_extras(results, self._result_box_bounds, img_h)
            results = recover_clipped_rows(
                self._meiki_ocr_engine, bgr, results, self.config.get("enable_mecab_dakuten_fix", True)
            )
            speaker, results = split_nameplate(results, self._result_box_bounds, img_h)
        results = strip_trailing_cursor_artifact(results)
        joined_text, all_chars = join_ocr_lines_with_chars(results)
        confs = [float(ch["conf"]) for ch in all_chars if "conf" in ch and ch.get("char") != " "]
        mean_conf = (sum(confs) / len(confs)) if confs else 1.0
        min_conf = min(confs) if confs else 1.0
        return {
            "text": joined_text,
            "speaker": speaker,
            "mean_conf": round(mean_conf, 3),
            "min_conf": round(min_conf, 3),
            "box_count": len(results),
            "chars": all_chars,
            "is_vertical": is_vertical_layout(results),
            "results": results,
            "img_w": img_w,
            "img_h": img_h,
        }

    def _run_meiki_sync(self, image_path: str) -> str:
        """Run MeikiOCR synchronously on an image file and return joined text."""
        return self._run_meiki_detailed(image_path)["text"]

    def _run_meiki_clahe_retry(self, image_path: str, with_layout=False) -> Optional[dict]:
        """Retry MeikiOCR on a CLAHE luminance-enhanced copy for faint/low-contrast lines."""
        import tempfile
        import numpy as np
        from PIL import Image
        try:
            with Image.open(image_path) as im:
                rgb = np.array(im.convert("RGB"))
            bgr = rgb[:, :, ::-1].copy()
            enhanced_bgr = enhance_faint_line_clahe(bgr)
            enhanced_rgb = enhanced_bgr[:, :, ::-1]
            fd, tmp_path = tempfile.mkstemp(suffix=".png", prefix="decky_yomi_clahe_")
            os.close(fd)
            try:
                Image.fromarray(enhanced_rgb).save(tmp_path)
                return self._run_meiki_detailed(tmp_path, with_layout)
            finally:
                self._cleanup_file(tmp_path)
        except Exception as e:
            decky.logger.warning(f"CLAHE retry skipped: {e}")
            return None

    def _get_roi_cache(self) -> DialogueROICache:
        cache = getattr(self, "_roi_cache", None)
        if cache is None:
            cache = DialogueROICache(Path(self.data_dir, "roi_cache.json"))
            self._roi_cache = cache
        return cache

    async def get_cached_game_roi(self, app_id: str) -> Optional[dict]:
        return self._get_roi_cache().get_roi(app_id)

    async def reset_game_roi(self, app_id: str) -> dict:
        return {"reset": self._get_roi_cache().reset_roi(app_id)}

    def _should_log_ocr_text(self) -> bool:
        """Return True only when OCR text preview logging is explicitly opted in."""
        return bool(self.config.get("log_ocr_text", False)) or os.environ.get("DECKY_YOMI_LOG_OCR_TEXT") == "1"

    def _log_ocr_result(self, prefix: str, text: str, regions: int | None = None):
        """Log OCR character count by default; include text snippet only when opted in."""
        meta = f"{len(text)} chars" if regions is None else f"{len(text)} chars, {regions} regions"
        if self._should_log_ocr_text():
            decky.logger.info(f"{prefix} ({meta}): {text[:80]}")
        else:
            decky.logger.info(f"{prefix} ({meta})")

    def _run_manga_ocr_sync(self, image_path: str, engine=None) -> tuple[str, int]:
        from PIL import Image, ImageEnhance
        active_engine = engine or self._manga_ocr_engine
        self._mark_manga_used()
        with Image.open(image_path) as raw_img:
            img = raw_img.convert("RGB")
        regions = self._split_ocr_regions(img)
        if self.config.get("ocr_preprocess", True):
            enhanced_regions = []
            for r in regions:
                try:
                    enhanced_regions.append(ImageEnhance.Contrast(r).enhance(1.3))
                except Exception:
                    enhanced_regions.append(r)
            regions = enhanced_regions
        if len(regions) == 1:
            text = active_engine(regions[0])
        else:
            chunks = []
            for sub_img in regions:
                chunk_text = active_engine(sub_img)
                cleaned = (chunk_text or "").strip()
                if cleaned and not all(c in "・．.。、,，!！?？ー-―… " for c in cleaned):
                    chunks.append(cleaned)
            sep = " " if img.size[1] > 360 else ""
            text = sep.join(chunks) if sep else self._merge_ocr_chunks(chunks)
        return text, len(regions)

    def _run_manga_on_boxes(self, image_path: str, boxes: list[dict], engine=None) -> tuple[str, int]:
        """Run manga-ocr only on tight cropped boxes (avoids full-screen background noise)."""
        from PIL import Image, ImageEnhance
        active_engine = engine or self._manga_ocr_engine
        self._mark_manga_used()
        with Image.open(image_path) as raw_img:
            img = raw_img.convert("RGB")
        w, h = img.size
        chunks = []
        used = 0
        for item in boxes:
            bounds = self._result_box_bounds(item) or item.get("bbox")
            if not bounds or len(bounds) != 4:
                continue
            # The detector can see edge glyphs missed by the first recognizer.
            detected = item.get("detected_bbox")
            if item.get("is_vertical") and detected:
                bounds[1] = min(bounds[1], detected[1])
                bounds[3] = max(bounds[3], detected[3])
            x1 = max(0, int(bounds[0]) - 6)
            y1 = max(0, int(bounds[1]) - 6)
            x2 = min(w, int(bounds[2]) + 6)
            y2 = min(h, int(bounds[3]) + 6)
            if x2 <= x1 or y2 <= y1:
                continue
            # Keep reliable columns and horizontal text in mixed layouts.
            scores = [c["conf"] for c in item.get("chars", []) if "conf" in c]
            original = item.get("text", "")
            if (original and "�" not in original and scores
                    and sum(scores) / len(scores) >= 0.85):
                chunks.append(original)
                continue
            cut = vertical_split(item, bounds[1], bounds[3])
            spans = [(y1, cut), (cut, y2)] if cut else [(y1, y2)]
            parts = []
            for start, end in spans:
                crop = img.crop((x1, start, x2, end))
                if self.config.get("ocr_preprocess", True):
                    crop = ImageEnhance.Contrast(crop).enhance(1.3)
                chunk = (active_engine(crop) or "").strip()
                used += 1
                if chunk and not all(c in "・．.。、,，!！?？ー-―… " for c in chunk):
                    parts.append(chunk)
            chunks.append("".join(parts) if len(parts) == len(spans) else original)
        return "".join(chunks), used

    @traced
    async def run_ocr(self, image_path: str) -> str:
        """Run Japanese OCR on an image. Returns recognized text."""
        if getattr(sys, "frozen", False):
            return await self._worker_call("run_ocr", image_path)
        text, _ = await self._read_frame(image_path)
        return text

    async def _read_frame(self, image_path: str, with_layout=False):
        """Keep character scores and boxes paired with the selected OCR result."""
        if self._meiki_ocr_engine is None and self._manga_ocr_engine is None and not self._manga_ocr_deferred:
            return "ERROR: OCR engine not loaded", {}

        preferred = self.config.get("ocr_engine", "meikiocr")
        loop = asyncio.get_event_loop()

        if preferred == "meikiocr" and self._meiki_ocr_engine is not None:
            try:
                details = await loop.run_in_executor(None, self._run_meiki_detailed, image_path, with_layout)
                text = details["text"]

                # Track 5 (E7a): CLAHE contrast boost for faint/low-confidence lines before escalating
                if (
                    self.config.get("enable_faint_clahe", True)
                    and details["box_count"] > 0
                    and details["mean_conf"] < 0.75
                ):
                    clahe_details = await loop.run_in_executor(None, self._run_meiki_clahe_retry, image_path, with_layout)
                    if clahe_details and clahe_details["text"] and clahe_details["mean_conf"] > details["mean_conf"] + 0.03:
                        details = clahe_details
                        text = details["text"]

                vertical_escalate = (
                    self.config.get("enable_lazy_vertical_manga_ocr", True)
                    and details.get("is_vertical", False)
                    and details["mean_conf"] < 0.85
                )
                has_replacement = "\ufffd" in text
                low_conf = details["box_count"] > 0 and (not text or details["mean_conf"] < 0.55)
                if (low_conf or vertical_escalate or has_replacement) and self.config.get("auto_ocr_fallback", True):
                    fallback_engine = await loop.run_in_executor(None, self._load_manga_ocr_sync)
                    if fallback_engine is not None:
                        v_boxes = [r for r in (details.get("results") or []) if r.get("is_vertical")]
                        if vertical_escalate and v_boxes:
                            fb_text, fb_regions = await loop.run_in_executor(
                                None, self._run_manga_on_boxes, image_path, details["results"], fallback_engine
                            )
                        else:
                            fb_text, fb_regions = await loop.run_in_executor(
                                None, self._run_manga_ocr_sync, image_path, fallback_engine
                            )
                        if fb_text and fb_text.strip():
                            decky.logger.info(
                                f"Low MeikiOCR confidence ({details['mean_conf']}); escalated to manga-ocr ({fb_regions} regions)"
                            )
                            text = fb_text
                            details = {"speaker": details.get("speaker", "")}
                if self.config.get("auto_copy_clipboard", False) and text:
                    try:
                        subprocess.run(["wl-copy", text], check=False)
                    except Exception:
                        pass
                self._log_ocr_result("MeikiOCR result", text)
                return text, details
            except Exception as e:
                decky.logger.warning(f"MeikiOCR failed ({e}); falling back to manga-ocr")
                if self._manga_ocr_engine is None:
                    await loop.run_in_executor(None, self._load_manga_ocr_sync)
                if self._manga_ocr_engine is None:
                    return f"ERROR: OCR failed: {str(e)}", {}

        if self._manga_ocr_engine is None:
            await loop.run_in_executor(None, self._load_manga_ocr_sync)
        if self._manga_ocr_engine is None:
            return "ERROR: OCR engine not loaded", {}

        try:
            text, region_count = await loop.run_in_executor(None, self._run_manga_ocr_sync, image_path)

            # Automatically copy recognized sentence to clipboard if enabled
            if self.config.get("auto_copy_clipboard", False) and text:
                try:
                    subprocess.run(["wl-copy", text], check=False)
                except Exception:
                    pass

            self._log_ocr_result("OCR result", text, regions=region_count)
            return text, {}
        except Exception as e:
            decky.logger.error(f"OCR failed: {e}")
            return f"ERROR: OCR failed: {str(e)}", {}

    @traced
    async def detect_dialogue_region(self, image_path: str = "") -> dict:
        """Detect the active dialogue bounding box using meiki.text.detect."""
        cleanup_path = ""
        target_path = image_path
        if not target_path:
            target_path = await self.capture_screen(region=None)
            if isinstance(target_path, str) and target_path.startswith("ERROR"):
                return {"success": False, "error": target_path}
            cleanup_path = target_path
        try:
            if getattr(sys, "frozen", False):
                return await self._worker_call("detect_dialogue_region", target_path)
            if self._meiki_ocr_engine is None or not hasattr(self._meiki_ocr_engine, "run_detection"):
                return {"success": False, "error": "MeikiOCR text detector not loaded"}

            def _detect():
                import numpy as np
                from PIL import Image
                with Image.open(target_path) as im:
                    rgb = np.array(im.convert("RGB"))
                h, w = rgb.shape[:2]
                bgr = rgb[:, :, ::-1].copy()
                boxes = self._meiki_ocr_engine.run_detection(bgr, conf_threshold=0.45) or []
                region = select_dialogue_region(boxes, w, h)
                return {"success": region is not None, "region": region, "box_count": len(boxes)}

            res = await asyncio.get_event_loop().run_in_executor(None, _detect)
            if not res.get("success"):
                res["error"] = "No dialogue text boxes detected on screen"
            return res
        finally:
            self._cleanup_file(cleanup_path)
