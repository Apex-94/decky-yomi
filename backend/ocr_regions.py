from backend.local_ai import boxes_to_ocr_crops


class OcrRegionsMixin:
    # ════════════════════════════════════════════════════════════
    #  OCR PROCESSING
    # ════════════════════════════════════════════════════════════

    def _detect_text_boxes_2d(self, img):
        """Find tight text-region crops in large/fullscreen captures using gradient connected components."""
        from collections import deque
        import numpy as np
        from PIL import Image, ImageFilter

        w, h = img.size
        arr = np.array(img.convert("L"), dtype=np.int16)
        gx = np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
        gy = np.abs(np.diff(arr, axis=0, prepend=arr[:1, :]))
        grad = np.maximum(gx, gy)
        mask = (grad > 18).astype(np.uint8) * 255

        # Smear horizontally more than vertically so words/lines form boxes without merging distant lines
        m_img = Image.fromarray(mask).filter(ImageFilter.MaxFilter(9))
        # Downsample 4x and bridge small horizontal gaps (~16px)
        dw, dh = max(1, w // 4), max(1, h // 4)
        small = np.array(m_img.resize((dw, dh), Image.NEAREST)) > 0
        # Horizontal 1D dilation of radius 2 on 4x grid (~16px total horizontal bridge)
        dilated = small.copy()
        for shift in (1, 2):
            dilated[:, shift:] |= small[:, :-shift]
            dilated[:, :-shift] |= small[:, shift:]

        vis = np.zeros_like(dilated, dtype=bool)
        boxes = []
        for y in range(dh):
            for x in range(dw):
                if dilated[y, x] and not vis[y, x]:
                    q = deque([(y, x)])
                    vis[y, x] = True
                    y0 = y1 = y
                    x0 = x1 = x
                    cnt = 0
                    while q:
                        cy, cx = q.popleft()
                        cnt += 1
                        if cy < y0:
                            y0 = cy
                        if cy > y1:
                            y1 = cy
                        if cx < x0:
                            x0 = cx
                        if cx > x1:
                            x1 = cx
                        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                            ny, nx = cy + dy, cx + dx
                            if 0 <= ny < dh and 0 <= nx < dw and dilated[ny, nx] and not vis[ny, nx]:
                                vis[ny, nx] = True
                                q.append((ny, nx))
                    bx0, by0, bx1, by1 = x0 * 4, y0 * 4, (x1 + 1) * 4, (y1 + 1) * 4
                    bw, bh = bx1 - bx0, by1 - by0
                    # Filter tiny decorative dots/noise and full-frame borders
                    if 36 <= bw <= w * 0.85 and 20 <= bh <= 180 and cnt >= 24:
                        boxes.append((bx0, by0, bx1, by1))

        # Sort top-to-bottom, left-to-right and cap to keep CPU OCR responsive
        boxes.sort(key=lambda b: (b[1] // 24, b[0]))
        crops = []
        pad = 8
        for bx0, by0, bx1, by1 in boxes[:8]:
            crop = img.crop((max(0, bx0 - pad), max(0, by0 - pad), min(w, bx1 + pad), min(h, by1 + pad)))
            cw, ch = crop.size
            if cw > ch * 3.8:
                chunk_w = max(240, int(ch * 3.5))
                step = max(120, int(chunk_w * 0.85))
                cx = 0
                while cx < cw:
                    cx1 = min(cw, cx + chunk_w)
                    crops.append(crop.crop((cx, 0, cx1, ch)))
                    if cx1 >= cw:
                        break
                    cx += step
            else:
                crops.append(crop)
        return crops

    def _split_ocr_regions(self, img):
        """Split wide, multi-line, or fullscreen captures into compact crops for manga-ocr (224x224 ViT)."""
        from PIL import Image, ImageFilter

        w, h = img.size
        if w <= 0 or h <= 0:
            return [img]
        # Compact single-region crops don't need splitting
        if w <= h * 3.8 and h <= 160:
            return [img]

        # Large / fullscreen captures (e.g. 1280x800): prefer AI detector (meiki.text.detect) when loaded
        if h > 360:
            if self._meiki_ocr_engine is not None and hasattr(self._meiki_ocr_engine, "run_detection"):
                try:
                    import numpy as np
                    rgb = np.array(img.convert("RGB"))
                    bgr = rgb[:, :, ::-1].copy()
                    boxes = self._meiki_ocr_engine.run_detection(bgr, conf_threshold=0.45) or []
                    ai_crops = boxes_to_ocr_crops(img, boxes)
                    if ai_crops:
                        return ai_crops
                except Exception:
                    pass
            try:
                crops_2d = self._detect_text_boxes_2d(img)
                if crops_2d:
                    return crops_2d
            except Exception:
                pass

        # Crisp-stroke horizontal line detection + column trimming + valley-snapped chunking
        try:
            import numpy as np

            arr = np.array(img.convert("L"), dtype=np.int16)
            gx = np.abs(np.diff(arr, axis=1, prepend=arr[:, :1]))
            gy = np.abs(np.diff(arr, axis=0, prepend=arr[:1, :]))
            grad = np.maximum(gx, gy)

            strokes = gx >= 38
            row_trans = np.abs(np.diff(strokes.astype(np.int8), axis=1, prepend=0)).sum(axis=1)
            bands = []
            in_band = False
            start_y = 0
            for y, val in enumerate(row_trans):
                if val >= 16 and not in_band:
                    in_band = True
                    start_y = y
                elif val < 16 and in_band:
                    in_band = False
                    bands.append((start_y, y))
            if in_band:
                bands.append((start_y, h))

            merged = []
            for s, e in bands:
                if merged and s - merged[-1][1] <= 2:
                    merged[-1] = (merged[-1][0], e)
                else:
                    merged.append((s, e))
            line_boxes = [(max(0, s - 5), min(h, e + 5)) for s, e in merged if (e - s) >= 12]

            if line_boxes and len(line_boxes) <= 6:
                regions = []
                for y0, y1 in line_boxes:
                    col_energy = (gx[y0:y1, :] >= 38).sum(axis=0)
                    win = np.convolve(col_energy > 0, np.ones(16, dtype=int), mode="same")
                    active = np.where((col_energy > 0) & (win >= 5))[0]
                    if len(active) == 0:
                        continue
                    x0 = max(0, int(active[0]) - 8)
                    x1 = min(w, int(active[-1]) + 8)
                    bw = x1 - x0
                    bh = y1 - y0
                    if bw <= 10 or bh <= 10:
                        continue
                    if bw <= bh * 3.8:
                        regions.append(img.crop((x0, y0, x1, y1)))
                        continue

                    chunk_w = max(220, int(bh * 3.5))
                    overlap = max(24, int(bh * 0.7))
                    cx = x0
                    while cx < x1:
                        target_end = min(x1, cx + chunk_w)
                        if target_end < x1:
                            s0 = max(cx + 80, target_end - 24)
                            s1 = min(x1, target_end + 16)
                            end_x = s0 + int(np.argmin(col_energy[s0:s1])) if s1 > s0 else target_end
                        else:
                            end_x = x1
                        regions.append(img.crop((cx, y0, end_x, y1)))
                        if end_x >= x1:
                            break
                        n0 = max(x0, end_x - overlap)
                        n1 = max(n0 + 1, end_x - 8)
                        next_x = n0 + int(np.argmin(col_energy[n0:n1])) if n1 > n0 else n0
                        cx = max(cx + 60, next_x)
                if regions:
                    return regions
        except Exception:
            pass

        # Fallback: Pillow edge-energy projection without numpy
        edges = img.convert("L").filter(ImageFilter.FIND_EDGES)
        row_energy = list(edges.resize((1, h), Image.BOX).getdata())
        peak = max(row_energy) if row_energy else 0
        thresh = max(4.0, peak * 0.18)

        bands = []
        in_band = False
        start_y = 0
        for y, val in enumerate(row_energy):
            if val >= thresh and not in_band:
                in_band = True
                start_y = y
            elif val < thresh and in_band:
                in_band = False
                bands.append((start_y, y))
        if in_band:
            bands.append((start_y, h))

        merged = []
        for s, e in bands:
            if merged and s - merged[-1][1] <= 8:
                merged[-1] = (merged[-1][0], e)
            else:
                merged.append((s, e))
        line_boxes = [
            (max(0, s - 8), min(h, e + 8))
            for s, e in merged
            if (e - s) >= 14
        ]
        if not line_boxes or len(line_boxes) > 6:
            line_boxes = [(0, h)]

        regions = []
        for y0, y1 in line_boxes:
            band_h = y1 - y0
            if w <= band_h * 3.8:
                regions.append(img.crop((0, y0, w, y1)))
                continue

            chunk_w = max(240, int(band_h * 3.5))
            step = max(120, int(chunk_w * 0.85))
            x = 0
            while x < w:
                x1 = min(w, x + chunk_w)
                regions.append(img.crop((x, y0, x1, y1)))
                if x1 >= w:
                    break
                x += step

        return regions or [img]

    @staticmethod
    def _merge_ocr_chunks(chunks: list) -> str:
        """Merge overlapping OCR chunk strings without duplicating boundary characters."""
        merged = ""
        for chunk in chunks:
            part = (chunk or "").strip()
            if not part:
                continue
            if not merged:
                merged = part
                continue
            overlap = 0
            max_k = min(len(merged), len(part), 6)
            for k in range(max_k, 0, -1):
                if merged.endswith(part[:k]):
                    overlap = k
                    break
            merged += part[overlap:]
        return merged

    @staticmethod
    def _has_japanese_chars(text: str) -> bool:
        """Return True if text contains hiragana, katakana, kanji, or CJK punctuation."""
        return any(
            "\u3040" <= ch <= "\u30ff"
            or "\u4e00" <= ch <= "\u9fff"
            or "\u3000" <= ch <= "\u303f"
            or ch in "！？"
            for ch in text
        )

    @classmethod
    def _filter_background_noise(cls, results: list) -> list:
        """Drop low-confidence, non-Japanese, and tiny background photo/sign detections."""
        if not results or len(results) < 2:
            return results

        parsed = []
        for item in results:
            text = (item.get("text") or "").strip()
            chars = item.get("chars") or []
            confs = [float(c["conf"]) for c in chars if "conf" in c]
            mean_conf = (sum(confs) / len(confs)) if confs else 1.0
            is_vert = bool(item.get("is_vertical", False))
            sizes = [
                (c["bbox"][2] - c["bbox"][0]) if is_vert else (c["bbox"][3] - c["bbox"][1])
                for c in chars
                if c.get("bbox")
            ]
            avg_size = (sum(sizes) / len(sizes)) if sizes else 0.0
            parsed.append({
                "item": item,
                "has_jp": cls._has_japanese_chars(text),
                "mean_conf": mean_conf,
                "size": avg_size,
            })

        jp_items = [p for p in parsed if p["has_jp"]]
        if not jp_items:
            return results

        hi_jp = [p for p in jp_items if p["mean_conf"] >= 0.72]
        dominant_size = max((p["size"] for p in hi_jp if p["size"] > 0), default=0.0)

        kept = []
        for p in parsed:
            if not p["has_jp"]:
                continue
            if hi_jp and p["mean_conf"] < 0.50:
                continue
            if dominant_size > 0 and p["size"] > 0 and p["size"] < dominant_size * 0.45:
                continue
            kept.append(p["item"])

        return kept or results

    @staticmethod
    def _is_kana_only(text: str) -> bool:
        """Return True if text has >=1 char and all non-punctuation chars are hiragana/katakana."""
        has_kana = False
        for ch in text:
            if ch in " \t\r\n、。.,!！?？・…「」『』()（）":
                continue
            if "\u3040" <= ch <= "\u30ff":
                has_kana = True
            else:
                return False
        return has_kana

    @classmethod
    def _filter_furigana_boxes(cls, results: list) -> list:
        """Drop small kana-only ruby furigana lines positioned adjacent to a larger base line."""
        if not results or len(results) < 2:
            return results

        parsed = []
        for idx, item in enumerate(results):
            text = (item.get("text") or "").strip()
            chars = item.get("chars") or []
            if not text or not chars:
                parsed.append(None)
                continue
            xs1 = [c["bbox"][0] for c in chars]
            ys1 = [c["bbox"][1] for c in chars]
            xs2 = [c["bbox"][2] for c in chars]
            ys2 = [c["bbox"][3] for c in chars]
            is_vert = bool(item.get("is_vertical", False))
            sizes = [(c["bbox"][2] - c["bbox"][0]) if is_vert else (c["bbox"][3] - c["bbox"][1]) for c in chars]
            avg_size = sum(sizes) / len(sizes) if sizes else 0.0
            parsed.append({
                "idx": idx,
                "text": text,
                "x1": min(xs1),
                "y1": min(ys1),
                "x2": max(xs2),
                "y2": max(ys2),
                "size": avg_size,
                "is_vert": is_vert,
                "kana_only": cls._is_kana_only(text),
            })

        filtered = []
        for idx, item in enumerate(results):
            meta = parsed[idx]
            if meta is None or not meta["kana_only"]:
                filtered.append(item)
                continue

            is_ruby = False
            for j, other in enumerate(parsed):
                if j == idx or other is None or other["is_vert"] != meta["is_vert"]:
                    continue
                if meta["size"] >= other["size"] * 0.58:
                    continue
                if not meta["is_vert"]:
                    # Horizontal text: furigana sits immediately above an overlapping base line
                    h_overlap = min(meta["x2"], other["x2"]) > max(meta["x1"], other["x1"])
                    v_adjacent = (other["y1"] - other["size"] * 0.7) <= meta["y1"] and meta["y2"] <= (other["y1"] + other["size"] * 0.35)
                    if h_overlap and v_adjacent:
                        is_ruby = True
                        break
                else:
                    # Vertical text: furigana sits immediately to the right of an overlapping base line
                    v_overlap = min(meta["y2"], other["y2"]) > max(meta["y1"], other["y1"])
                    h_adjacent = (other["x2"] - other["size"] * 0.35) <= meta["x1"] and meta["x2"] <= (other["x2"] + other["size"] * 0.7)
                    if v_overlap and h_adjacent:
                        is_ruby = True
                        break

            if not is_ruby:
                filtered.append(item)
        return filtered

    @staticmethod
    def _order_vertical_boxes(results):
        # Group nearby vertical columns sharing a text band. Leave other blocks
        # and horizontal UI labels in their original detector slots.
        columns = {}
        for i, item in enumerate(results):
            boxes = [c["bbox"] for c in item.get("chars", [])] if item.get("is_vertical") else []
            if boxes:
                columns[i] = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                              max(b[2] for b in boxes), max(b[3] for b in boxes))
        ordered = list(results)
        remaining = set(columns)
        while remaining:
            group = [remaining.pop()]
            for i in group:
                left, top, right, bottom = columns[i]
                for j in list(remaining):
                    other_left, other_top, other_right, other_bottom = columns[j]
                    gap = max(left - other_right, other_left - right, 0)
                    overlap = min(bottom, other_bottom) - max(top, other_top)
                    width = max(right - left, other_right - other_left)
                    height = min(bottom - top, other_bottom - other_top)
                    if gap <= 3 * width and overlap >= height / 2:
                        group.append(j)
                        remaining.remove(j)
            reading_order = sorted(group, key=lambda k: (-columns[k][0], columns[k][1], k))
            for slot, source in zip(sorted(group), reading_order):
                ordered[slot] = results[source]
        return ordered

    @staticmethod
    def _result_box_bounds(item: dict) -> list[int] | None:
        chars = item.get("chars") or []
        if not chars:
            return None
        return [
            min(c["bbox"][0] for c in chars),
            min(c["bbox"][1] for c in chars),
            max(c["bbox"][2] for c in chars),
            max(c["bbox"][3] for c in chars),
        ]
