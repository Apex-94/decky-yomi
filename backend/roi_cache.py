"""Per-game persistent Dialogue ROI learner and cache."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

try:
    from backend.ocr_filters import box_bounds, is_ui_hud_label, japanese_char_ratio
except ImportError:
    from ocr_filters import box_bounds, is_ui_hud_label, japanese_char_ratio


class DialogueROICache:
    """Per-Steam-app_id persistent Dialogue ROI learner and cache."""

    def __init__(self, cache_path: str | Path, min_observations: int = 2):
        self.cache_path = Path(cache_path)
        self.min_observations = max(1, int(min_observations))
        self._data: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            loaded = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._data = loaded
        except (OSError, json.JSONDecodeError):
            self._data = {}

    def _save(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def get_roi(self, app_id: str) -> Optional[dict[str, float]]:
        entry = self._data.get(str(app_id))
        if not entry or not entry.get("locked"):
            return None
        return entry.get("roi")

    def reset_automatic_roi(self, app_id: str) -> bool:
        if self._data.get(str(app_id), {}).get("manual"):
            return False
        return self.reset_roi(app_id)

    def reset_roi(self, app_id: str) -> bool:
        key = str(app_id)
        if key in self._data:
            del self._data[key]
            self._save()
            return True
        return False

    def set_manual_roi(self, app_id: str, roi: dict[str, float]) -> dict[str, float]:
        key = str(app_id)
        self._data[key] = {"roi": dict(roi), "locked": True, "manual": True, "observations": self.min_observations}
        self._save()
        return dict(roi)

    def update_from_capture(
        self,
        app_id: str,
        results: list[dict],
        img_w: int,
        img_h: int,
        pad_pct: float = 3.0,
    ) -> Optional[dict[str, float]]:
        """Update dynamic vs. static box statistics and auto-lock dialogue ROI."""
        if not app_id or img_w <= 0 or img_h <= 0:
            return None
        key = str(app_id)
        entry = self._data.get(key) or {"observations": 0, "prev_signatures": [], "dynamic_boxes": [], "locked": False}
        if entry.get("manual"):
            return entry.get("roi")

        prev_sigs = set(entry.get("prev_signatures") or [])
        curr_sigs = []
        changing_boxes = []

        for item in results:
            txt = (item.get("text") or "").strip()
            bounds = box_bounds(item)
            if not txt or not bounds or is_ui_hud_label(txt) or japanese_char_ratio(txt) < 0.25:
                continue
            # Quantize coordinates to 2% grid so identical static HUD labels match across frames
            sig = f"{round(bounds[0] * 50 / img_w)}:{round(bounds[1] * 50 / img_h)}:{txt}"
            curr_sigs.append(sig)
            if prev_sigs and sig not in prev_sigs:
                changing_boxes.append(bounds)

        entry["prev_signatures"] = curr_sigs
        entry["observations"] = int(entry.get("observations", 0)) + 1

        if changing_boxes:
            entry.setdefault("dynamic_boxes", []).extend(changing_boxes)
            entry["dynamic_boxes"] = entry["dynamic_boxes"][-24:]

        if entry["observations"] >= self.min_observations and entry.get("dynamic_boxes"):
            boxes = entry["dynamic_boxes"]
            x1 = max(0.0, (min(b[0] for b in boxes) / img_w) * 100.0 - pad_pct)
            y1 = max(0.0, (min(b[1] for b in boxes) / img_h) * 100.0 - pad_pct)
            x2 = min(100.0, (max(b[2] for b in boxes) / img_w) * 100.0 + pad_pct)
            y2 = min(100.0, (max(b[3] for b in boxes) / img_h) * 100.0 + pad_pct)
            entry["roi"] = {
                "x": round(x1, 2),
                "y": round(y1, 2),
                "w": round(max(1.0, x2 - x1), 2),
                "h": round(max(1.0, y2 - y1), 2),
                "unit": "percent",
            }
            entry["locked"] = True

        self._data[key] = entry
        self._save()
        return entry.get("roi") if entry.get("locked") else None
