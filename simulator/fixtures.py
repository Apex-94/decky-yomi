"""Deterministic synthetic VN screenshots for the Gaming Mode simulator & CI.

Composites crisp Japanese dialogue boxes, nameplates, HUD strips, multi-line wraps,
key-hint bars, inline brackets, dual-language lines, mixed digits/symbols, and serif
gradient scrims over 5 original, text-free 1280x800 background illustrations under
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
    {
        "id": "bracket-speaker",
        "name": "Synthetic · Inline speaker & scrollbar",
        "bg": "sunset-classroom.jpg",
        "flip": True,
        "lines": ["古河「だんごが大好きなんです。", "　　　だから、毎日食べるんです」"],
        "scrollbar": True,
        "style": "dark-box",
    },
    {
        "id": "keyhints-katakana",
        "name": "Synthetic · Key hints & katakana",
        "bg": "rooftop-twilight.jpg",
        "flip": True,
        "lines": ["オレのシゴトは、あの古い駅を", "静かに見守るコトなのさ。"],
        "keyhints": True,
        "chevron": True,
        "style": "full-strip",
    },
    {
        "id": "bilingual-sub",
        "name": "Synthetic · Bilingual EN + JA",
        "bg": "rainy-cafe.jpg",
        "flip": True,
        "en_sub": "Good morning. Did you sleep well?",
        "lines": ["「おはよう。よく眠れたか？」"],
        "style": "scrim",
    },
    {
        "id": "digits-symbol",
        "name": "Synthetic · Digits, kana & symbols",
        "bg": "sakura-day.jpg",
        "flip": True,
        "lines": ["「こないだ2人で覚えた言葉を言ったら、", "当たり棒をあげるそーうです♪」"],
        "style": "full-strip",
    },
    {
        "id": "lenticular-speaker",
        "name": "Synthetic · 【Speaker】 brackets",
        "bg": "moonlit-shrine.jpg",
        "flip": True,
        "lines": ["【レナ】", "「はい！ わたし、頑張ります！」"],
        "hud": True,
        "style": "scrim",
    },
    {
        "id": "nvl-backlog",
        "name": "Synthetic · NVL faded backlog",
        "bg": "rooftop-twilight.jpg",
        "backlog": [
            "「鳥につつかれる？　なにそれ、小さい悩み。",
            "……でもまあ、青い鳥は確かに珍しいわね」",
        ],
        "lines": ["あの青い鳥の鳴き声を、", "人語でどう表現したものだろうか？"],
        "serif": True,
        "style": "nvl",
    },
    {
        "id": "vertical-tategaki",
        "name": "Synthetic · Vertical (tategaki)",
        "bg": "moonlit-shrine.jpg",
        "lines": ["「貴方は一騎打で敗北を知らない。", "　そのまま地獄へ行かせてはやれぬ」"],
        "speaker": "隊長",
        "serif": True,
        "style": "vertical",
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
            r, g, b = int(215 + 30 * (1 - t)), int(195 + 35 * (1 - t)), int(175 + 45 * t)
        else:
            r, g, b = int(28 + 38 * t), int(38 + 46 * t), int(68 + 40 * (1 - t))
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
            if spec.get("flip"):
                img = ImageOps.mirror(img)
            return img
    img = Image.new("RGBA", (WIDTH, HEIGHT), (16, 20, 28, 255))
    _draw_procedural_background(ImageDraw.Draw(img), bright=bool(spec.get("bright")))
    return img


def _render_vertical(draw, spec: dict) -> None:
    """Draw a right-to-left vertical (tategaki) column box in the center."""
    box_left, box_top, box_right, box_bottom = 530, 32, 750, HEIGHT - 32
    draw.rounded_rectangle(
        [box_left, box_top, box_right, box_bottom],
        radius=8,
        fill=(14, 14, 18, 215),
        outline=(210, 180, 120, 225),
        width=2,
    )
    font = _load_font(30, serif=bool(spec.get("serif")))
    speaker = spec.get("speaker")
    if speaker:
        col_x = box_right - 52
        y = box_top + 36
        for ch in speaker:
            draw.text((col_x, y), ch, font=font, fill=(255, 226, 150, 255), stroke_width=1, stroke_fill=(0, 0, 0, 255))
            y += 38
    start_x = box_right - (112 if speaker else 60)
    for col_idx, line in enumerate(spec["lines"]):
        col_x = start_x - col_idx * 48
        y = box_top + 36
        for ch in line:
            if ch in ("　", " "):
                y += 28
                continue
            glyph = "﹁" if ch == "「" else "﹂" if ch == "」" else ch
            draw.text((col_x, y), glyph, font=font, fill=(252, 248, 238, 255), stroke_width=1, stroke_fill=(0, 0, 0, 255))
            y += 35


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

    style = spec.get("style", "dark-box")
    if style == "vertical":
        _render_vertical(draw, spec)
    elif style == "nvl":
        # Full-screen semi-transparent NVL wash with dimmed backlog lines above active lines
        draw.rectangle([0, 0, WIDTH, HEIGHT], fill=(8, 12, 20, 150))
        backlog_font = _load_font(32, serif=bool(spec.get("serif")))
        active_font = _load_font(36, serif=bool(spec.get("serif")))
        y = 180
        for line in spec.get("backlog", []):
            draw.text((130, y), line, font=backlog_font, fill=(220, 224, 235, 110))
            y += 62
        y += 18
        for line in spec["lines"]:
            draw.text(
                (130, y),
                line,
                font=active_font,
                fill=(255, 255, 255, 255),
                stroke_width=2,
                stroke_fill=(12, 14, 22, 255),
            )
            y += 64
    else:
        box_left, box_top, box_right, box_bottom = 64, 588, WIDTH - 64, HEIGHT - 28
        if style == "scrim":
            scrim_start = 520
            for y in range(scrim_start, HEIGHT):
                t = (y - scrim_start) / (HEIGHT - scrim_start)
                draw.line([(0, y), (WIDTH, y)], fill=(8, 12, 24, int(210 * (t ** 1.15))))
        elif style == "full-strip":
            box_left, box_right, box_bottom = 0, WIDTH, HEIGHT
            draw.rectangle([0, 578, WIDTH, HEIGHT], fill=(14, 20, 36, 228))
            draw.line([(0, 578), (WIDTH, 578)], fill=(180, 198, 226, 210), width=2)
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

        if spec.get("speaker") and style not in ("scrim", "full-strip"):
            speaker_font = _load_font(23, bold=True)
            draw.rounded_rectangle(
                [box_left + 16, box_top - 42, box_left + 170, box_top + 2],
                radius=8,
                fill=(20, 26, 40, 228),
                outline=(196, 206, 224, 205),
                width=2,
            )
            draw.text((box_left + 44, box_top - 34), spec["speaker"], font=speaker_font, fill=(255, 228, 150, 255))

        if spec.get("scrollbar"):
            bar_x = box_right - 30
            draw.rectangle([bar_x, box_top + 16, bar_x + 14, box_bottom - 16], fill=(40, 48, 66, 210), outline=(180, 192, 214, 200))
            draw.polygon([(bar_x + 7, box_top + 22), (bar_x + 3, box_top + 32), (bar_x + 11, box_top + 32)], fill=(220, 226, 238, 220))
            draw.polygon([(bar_x + 7, box_bottom - 22), (bar_x + 3, box_bottom - 32), (bar_x + 11, box_bottom - 32)], fill=(220, 226, 238, 220))

        if spec.get("chevron"):
            chev_font = _load_font(34, bold=True)
            draw.text((WIDTH - 96, 650), "»", font=chev_font, fill=(245, 206, 94, 255))

        if spec.get("keyhints"):
            hint_font = _load_font(17, bold=False)
            draw.rectangle([WIDTH - 410, HEIGHT - 32, WIDTH, HEIGHT], fill=(238, 242, 248, 240))
            draw.text((WIDTH - 392, HEIGHT - 28), "Esc オプション   Tab 法廷記録   F ログ", font=hint_font, fill=(24, 34, 52, 255))

        text_x = box_left + (84 if style == "full-strip" else 44)
        lines = spec["lines"]
        is_serif = bool(spec.get("serif"))
        is_bright = bool(spec.get("bright"))
        text_font = _load_font(34 if len(lines) > 1 else 38, bold=is_bright, serif=is_serif)
        stroke_w = 3 if is_bright else 2
        text_fill = (252, 248, 238, 255) if is_serif else (255, 255, 255, 255)

        start_y = box_top + (34 if len(lines) > 1 else 54)
        if spec.get("en_sub"):
            en_font = _load_font(22, bold=False)
            draw.text(
                (text_x, box_top + 28),
                spec["en_sub"],
                font=en_font,
                fill=(228, 232, 240, 235),
                stroke_width=1,
                stroke_fill=(12, 16, 24, 240),
            )
            start_y = box_top + 72

        for idx, line in enumerate(lines):
            draw.text(
                (text_x, start_y + idx * 54),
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


@lru_cache(maxsize=16)
def render_fixture_png(scene_id: str) -> bytes | None:
    """Return cached PNG bytes for a known synthetic fixture id, or None."""
    for spec in SYNTHETIC_SCENES:
        if spec["id"] == scene_id:
            return _render_scene(spec)
    return None
