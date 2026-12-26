"""Deterministic synthetic VN screenshots for the Gaming Mode simulator & CI.

Composites crisp Japanese dialogue boxes, nameplates, HUD strips, multi-line text,
and serif gradient scrims over original, text-free 1280x800 background art under
simulator/assets/ (falling back to a procedural gradient if an asset is absent).
"""
from __future__ import annotations

from functools import lru_cache
import io
from pathlib import Path
import subprocess

WIDTH = 1280
HEIGHT = 800
ASSETS_DIR = Path(__file__).resolve().parent / "assets"

SYNTHETIC_SCENES = [
    {
        "id": "dialogue-box",
        "name": "Synthetic · Dialogue box",
        "bg": "rooftop-twilight.jpg",
        "lines": ["今日は静かな夜ですね。"],
        "style": "dark-box",
    },
    {
        "id": "nameplate-hud",
        "name": "Synthetic · Nameplate + HUD",
        "bg": "rainy-cafe.jpg",
        "lines": ["雨の音が聞こえる。"],
        "speaker": "アリス",
        "hud": True,
        "style": "dark-box",
    },
    {
        "id": "dakuten-outline",
        "name": "Synthetic · Dakuten & outline",
        "bg": "sakura-day.jpg",
        "lines": ["風が吹けば、花びらが舞う。"],
        "bright": True,
        "style": "light-box",
    },
    {
        "id": "multiline-wrap",
        "name": "Synthetic · Multi-line wrap",
        "bg": "sunset-classroom.jpg",
        "lines": ["明日の放課後、図書館で", "一緒に勉強しませんか？"],
        "speaker": "ハルト",
        "hud": True,
        "style": "dark-box",
    },
    {
        "id": "serif-scrim",
        "name": "Synthetic · Serif & gradient scrim",
        "bg": "moonlit-shrine.jpg",
        "lines": ["ぱっと灯りがともる、", "不思議な夜だった。"],
        "serif": True,
        "style": "scrim",
    },
]


def _find_ja_font_path(bold: bool = False, serif: bool = False) -> tuple[str, int]:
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
        family_match = (0 if "Serif" in name else 1) if serif else (0 if "Sans" in name else 1)
        is_jp = 0 if ("JP" in name or "jp" in name) else 1
        weight = 0 if any(tok in name for tok in preferred_tokens) else 1
        return (is_jp, family_match, weight, name)

    for path in sorted(set(candidates), key=score):
        # For NotoSansCJK/NotoSerifCJK .ttc collections, index 0 is JP on SteamOS and Ubuntu.
        return path, 0
    raise RuntimeError("No Japanese font found (install fonts-noto-cjk)")


@lru_cache(maxsize=16)
def _load_font(size: int, bold: bool = False, serif: bool = False):
    from PIL import ImageFont

    path, index = _find_ja_font_path(bold=bold, serif=serif)
    return ImageFont.truetype(path, size=size, index=index)


def _draw_procedural_background(draw, bright: bool) -> None:
    """Fallback gradient background when an asset image is missing."""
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
    accent = (245, 225, 200) if bright else (72, 92, 130)
    for x in range(-200, WIDTH + 200, 140):
        draw.polygon([(x, 0), (x + 55, 0), (x - 120, HEIGHT), (x - 175, HEIGHT)], fill=accent)


def _load_background(spec: dict):
    from PIL import Image, ImageDraw, ImageOps

    bg_name = spec.get("bg")
    if bg_name:
        bg_path = ASSETS_DIR / bg_name
        if bg_path.is_file():
            img = Image.open(bg_path).convert("RGBA")
            if img.size != (WIDTH, HEIGHT):
                img = ImageOps.fit(img, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS)
            return img
    img = Image.new("RGBA", (WIDTH, HEIGHT), (16, 20, 28, 255))
    _draw_procedural_background(ImageDraw.Draw(img), bright=bool(spec.get("bright")))
    return img


def _render_scene(spec: dict) -> bytes:
    from PIL import Image, ImageDraw

    img = _load_background(spec)
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Optional top-right HUD buttons (should be excluded by bottom dialogue crop)
    if spec.get("hud"):
        hud_font = _load_font(18, bold=True)
        x = WIDTH - 360
        for lbl in ("SAVE", "LOAD", "AUTO", "LOG"):
            draw.rounded_rectangle(
                [x, 22, x + 76, 54],
                radius=6,
                fill=(18, 22, 32, 205),
                outline=(220, 226, 240, 215),
                width=1,
            )
            draw.text((x + 14, 28), lbl, font=hud_font, fill=(242, 246, 255, 255))
            x += 86

    box_left, box_top, box_right, box_bottom = 64, 588, WIDTH - 64, HEIGHT - 28
    style = spec.get("style", "dark-box")

    if style == "scrim":
        # Borderless bottom gradient scrim mimicking modern cinematic VNs
        scrim_start = 520
        for y in range(scrim_start, HEIGHT):
            t = (y - scrim_start) / (HEIGHT - scrim_start)
            alpha = int(205 * (t ** 1.15))
            draw.line([(0, y), (WIDTH, y)], fill=(8, 12, 24, alpha))
    else:
        is_light = style == "light-box"
        box_fill = (255, 250, 242, 130) if is_light else (12, 16, 24, 205)
        box_outline = (255, 255, 255, 220) if is_light else (196, 206, 224, 205)
        draw.rounded_rectangle(
            [box_left, box_top, box_right, box_bottom],
            radius=12,
            fill=box_fill,
            outline=box_outline,
            width=2,
        )

    # Optional speaker nameplate tab above the dialogue box
    if spec.get("speaker") and style != "scrim":
        speaker_font = _load_font(23, bold=True)
        box_outline = (196, 206, 224, 205)
        draw.rounded_rectangle(
            [box_left + 16, box_top - 42, box_left + 170, box_top + 2],
            radius=8,
            fill=(20, 26, 40, 228),
            outline=box_outline,
            width=2,
        )
        draw.text((box_left + 44, box_top - 34), spec["speaker"], font=speaker_font, fill=(255, 228, 150, 255))

    lines = spec["lines"]
    is_serif = bool(spec.get("serif"))
    is_bright = bool(spec.get("bright"))
    text_font = _load_font(36 if len(lines) > 1 else 38, bold=is_bright, serif=is_serif)
    stroke_w = 3 if is_bright else 2
    text_fill = (252, 248, 238, 255) if is_serif else (255, 255, 255, 255)
    start_y = box_top + (34 if len(lines) > 1 else 54)
    line_step = 56

    for idx, line in enumerate(lines):
        y = start_y + idx * line_step
        draw.text(
            (box_left + 44, y),
            line,
            font=text_font,
            fill=text_fill,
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
