"""Deterministic synthetic VN screenshots for the Gaming Mode simulator & CI.

Rendered on demand with Pillow + system Noto CJK fonts so PR CI covers multiple
visual-novel layout and OCR failure modes without committing copyrighted game art.
"""
from __future__ import annotations

from functools import lru_cache
import io
from pathlib import Path
import subprocess

WIDTH = 1280
HEIGHT = 800

SYNTHETIC_SCENES = [
    {
        "id": "dialogue-box",
        "name": "Synthetic · Dialogue box",
        "text": "今日は静かな夜ですね。",
    },
    {
        "id": "nameplate-hud",
        "name": "Synthetic · Nameplate + HUD",
        "text": "雨の音が聞こえる。",
        "speaker": "アリス",
        "hud": True,
    },
    {
        "id": "dakuten-outline",
        "name": "Synthetic · Dakuten & outline",
        "text": "風が吹けば、花びらが舞う。",
        "bright": True,
    },
]


def _find_ja_font_path(bold: bool = False) -> tuple[str, int]:
    """Locate a Japanese Noto CJK or TrueType font on Linux (SteamOS & Ubuntu)."""
    preferred_tokens = ("Bold", "Medium") if bold else ("Regular", "Medium")
    candidates: list[str] = []
    try:
        out = subprocess.check_output(
            ["fc-list", ":lang=ja", "file"],
            text=True,
            timeout=5,
        )
        for line in out.splitlines():
            p = line.split(":", 1)[0].strip()
            if p and Path(p).is_file():
                candidates.append(p)
    except (OSError, subprocess.SubprocessError):
        pass

    if not candidates:
        for base in (Path("/usr/share/fonts"), Path("/usr/local/share/fonts")):
            if base.is_dir():
                for ext in ("*.ttc", "*.otf", "*.ttf"):
                    candidates.extend(str(p) for p in base.rglob(ext) if "CJK" in p.name or "Noto" in p.name)

    def score(p: str) -> tuple[int, int, int, str]:
        name = Path(p).name
        is_sans = 0 if "Sans" in name else 1
        is_jp = 0 if ("JP" in name or "jp" in name) else 1
        weight = 0 if any(tok in name for tok in preferred_tokens) else 1
        return (is_jp, is_sans, weight, name)

    for path in sorted(set(candidates), key=score):
        # For NotoSansCJK-*.ttc, index 0 is JP on Arch/SteamOS and Ubuntu 24+/26+.
        return path, 0
    raise RuntimeError("No Japanese font found (install fonts-noto-cjk)")


@lru_cache(maxsize=8)
def _load_font(size: int, bold: bool = False):
    from PIL import ImageFont

    path, index = _find_ja_font_path(bold=bold)
    return ImageFont.truetype(path, size=size, index=index)


def _draw_background(draw, bright: bool) -> None:
    """Paint a textured gradient mimicking typical VN scenery."""
    for y in range(HEIGHT):
        t = y / (HEIGHT - 1)
        if bright:
            r = int(215 + 30 * (1 - t))
            g = int(195 + 35 * (1 - t))
            b = int(175 + 45 * t)
        else:
            r = int(28 + 38 * t)
            g = int(38 + 46 * t)
            b = int(68 + 40 * (1 - t))
        draw.line([(0, y), (WIDTH, y)], fill=(r, g, b))

    # Subtle diagonal scenery bands to keep the frame non-flat
    accent = (245, 225, 200) if bright else (72, 92, 130)
    for x in range(-200, WIDTH + 200, 140):
        draw.polygon([(x, 0), (x + 55, 0), (x - 120, HEIGHT), (x - 175, HEIGHT)], fill=accent)


def _render_scene(spec: dict) -> bytes:
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (WIDTH, HEIGHT), (16, 20, 28, 255))
    bg = ImageDraw.Draw(img)
    _draw_background(bg, bright=bool(spec.get("bright")))

    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Optional top-right HUD buttons (should be ignored by bottom dialogue crop)
    if spec.get("hud"):
        hud_font = _load_font(18, bold=True)
        labels = ("SAVE", "LOAD", "AUTO", "LOG")
        x = WIDTH - 360
        for lbl in labels:
            draw.rounded_rectangle([x, 22, x + 76, 54], radius=6, fill=(20, 24, 34, 210), outline=(220, 226, 240, 220), width=1)
            draw.text((x + 14, 28), lbl, font=hud_font, fill=(240, 244, 255, 255))
            x += 86

    # Dialogue box inside the bottom_30 region (y >= 560 on 1280x800)
    box_left, box_top, box_right, box_bottom = 64, 588, WIDTH - 64, HEIGHT - 28
    box_fill = (255, 250, 242, 115) if spec.get("bright") else (12, 16, 24, 210)
    box_outline = (255, 255, 255, 200) if spec.get("bright") else (196, 204, 220, 200)
    draw.rounded_rectangle([box_left, box_top, box_right, box_bottom], radius=12, fill=box_fill, outline=box_outline, width=2)

    # Optional speaker nameplate tab above the dialogue box
    if spec.get("speaker"):
        speaker_font = _load_font(24, bold=True)
        draw.rounded_rectangle([box_left + 16, box_top - 42, box_left + 170, box_top + 2], radius=8, fill=(24, 32, 48, 230), outline=box_outline, width=2)
        draw.text((box_left + 44, box_top - 34), spec["speaker"], font=speaker_font, fill=(255, 228, 150, 255))

    # Crisp Japanese dialogue text with outline
    text_font = _load_font(38, bold=bool(spec.get("bright")))
    stroke_w = 4 if spec.get("bright") else 2
    draw.text(
        (box_left + 44, box_top + 54),
        spec["text"],
        font=text_font,
        fill=(255, 255, 255, 255),
        stroke_width=stroke_w,
        stroke_fill=(18, 20, 28, 255),
    )

    combined = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    combined.save(buf, format="PNG")
    return buf.getvalue()


@lru_cache(maxsize=8)
def render_fixture_png(scene_id: str) -> bytes | None:
    """Return cached PNG bytes for a known synthetic fixture id, or None."""
    for spec in SYNTHETIC_SCENES:
        if spec["id"] == scene_id:
            return _render_scene(spec)
    return None
