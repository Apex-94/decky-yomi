"""Tiny synthetic-trained Dakuten Micro-CNN (32x32 kana crop -> none / dakuten / handakuten)."""
from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np


def _conv2d_relu(x: "np.ndarray", w: "np.ndarray", b: "np.ndarray") -> "np.ndarray":
    """Fast pure-NumPy 3x3 pad=1 Conv2d + ReLU for single (C, H, W) tensor."""
    import numpy as np
    c_out, c_in, kh, kw = w.shape
    padded = np.pad(x, ((0, 0), (1, 1), (1, 1)), mode="constant")
    # windows: (c_in, H, W, 3, 3) -> reshape to (c_in*9, H*W)
    win = np.lib.stride_tricks.sliding_window_view(padded, (kh, kw), axis=(1, 2))
    h, w_dim = x.shape[1], x.shape[2]
    col = win.transpose(0, 3, 4, 1, 2).reshape(c_in * kh * kw, h * w_dim)
    out = (w.reshape(c_out, -1) @ col) + b[:, None]
    out = out.reshape(c_out, h, w_dim)
    return np.maximum(out, 0.0)


def _maxpool2(x: "np.ndarray") -> "np.ndarray":
    c, h, w = x.shape
    h2, w2 = h // 2, w // 2
    return x[:, :h2 * 2, :w2 * 2].reshape(c, h2, 2, w2, 2).max(axis=(2, 4))


class DakutenMicroCNN:
    """Pure-NumPy / optional ONNXRuntime 3-class classifier for ゛/゜ on 32x32 kana crops."""

    CLASSES = ("none", "dakuten", "handakuten")

    def __init__(self, weights_path: str | Path = "", *, onnx_path: str | Path = ""):
        resolved = str(weights_path or onnx_path or "")
        self.onnx_path = resolved
        self.path = Path(resolved) if resolved else Path("")
        self._weights: dict[str, Any] | None = None
        self._ort = None
        if resolved and self.path.exists():
            if self.path.suffix == ".onnx":
                try:
                    import onnxruntime as ort
                    self._ort = ort.InferenceSession(str(self.path), providers=["CPUExecutionProvider"])
                except Exception:
                    self._ort = None
            else:
                try:
                    import numpy as np
                    data = np.load(self.path)
                    self._weights = {k: data[k].astype(np.float32) for k in data.files}
                except Exception:
                    self._weights = None

    @property
    def available(self) -> bool:
        return self._weights is not None or self._ort is not None

    @staticmethod
    def preprocess_crop(bgr_crop: "np.ndarray") -> "np.ndarray":
        """Normalize a character BGR/gray crop to (1, 32, 32) float32 with foreground polarity."""
        import cv2
        import numpy as np
        if bgr_crop.ndim == 3:
            gray = cv2.cvtColor(bgr_crop, cv2.COLOR_BGR2GRAY)
        else:
            gray = bgr_crop
        resized = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_CUBIC).astype(np.float32) / 255.0
        # Normalize polarity so text strokes are bright (> border mean)
        border = np.concatenate([resized[0, :], resized[-1, :], resized[:, 0], resized[:, -1]])
        if float(border.mean()) > float(resized.mean()):
            resized = 1.0 - resized
        mn, mx = float(resized.min()), float(resized.max())
        if mx - mn > 1e-4:
            resized = (resized - mn) / (mx - mn)
        return resized[None, :, :]

    def predict_probs(self, bgr_crop: "np.ndarray") -> tuple[float, float, float]:
        """Return (p_none, p_dakuten, p_handakuten) probabilities."""
        if not self.available or bgr_crop is None or bgr_crop.size == 0:
            return (1 / 3, 1 / 3, 1 / 3)
        import numpy as np
        x = self.preprocess_crop(bgr_crop)
        if self._ort is not None:
            inp_name = self._ort.get_inputs()[0].name
            logits = self._ort.run(None, {inp_name: x[None, :, :, :]})[0][0]
        else:
            w = self._weights
            h = _maxpool2(_conv2d_relu(x, w["c1_w"], w["c1_b"]))
            h = _maxpool2(_conv2d_relu(h, w["c2_w"], w["c2_b"]))
            h = _conv2d_relu(h, w["c3_w"], w["c3_b"])
            if h.shape[1] >= 4 and h.shape[2] >= 4 and w["fc_w"].shape[1] == h.shape[0] * 4:
                c, hh, ww = h.shape
                pooled = h[:, : (hh // 2) * 2, : (ww // 2) * 2].reshape(c, 2, hh // 2, 2, ww // 2).mean(axis=(2, 4)).reshape(-1)
            else:
                pooled = h.mean(axis=(1, 2))
            logits = (w["fc_w"] @ pooled) + w["fc_b"]
        m = float(np.max(logits))
        exps = np.exp(logits - m)
        probs = exps / float(np.sum(exps))
        return (float(probs[0]), float(probs[1]), float(probs[2]))

    def log_probs(self, bgr_crop: "np.ndarray") -> dict[str, float]:
        p0, p1, p2 = self.predict_probs(bgr_crop)
        eps = 1e-6
        return {
            "none": math.log10(max(eps, p0)),
            "dakuten": math.log10(max(eps, p1)),
            "handakuten": math.log10(max(eps, p2)),
        }

    def predict_log_probs(self, bgr_image: Any, bbox: list[int], pad: int = 3) -> dict[int, float] | None:
        """Return {0: log_p_none, 1: log_p_dakuten, 2: log_p_handakuten} for a single kana bbox."""
        if not self.available or bgr_image is None or not bbox or len(bbox) != 4:
            return None
        h, w = bgr_image.shape[:2]
        x1 = max(0, int(bbox[0]) - pad)
        y1 = max(0, int(bbox[1]) - pad)
        x2 = min(w, int(bbox[2]) + pad)
        y2 = min(h, int(bbox[3]) + pad)
        if x2 <= x1 or y2 <= y1:
            return None
        probs = self.predict_probs(bgr_image[y1:y2, x1:x2])
        return {i: math.log10(max(1e-6, float(probs[i]))) for i in range(3)}
