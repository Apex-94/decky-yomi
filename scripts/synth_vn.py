"""Generate 300 realistic Bottom-40% synthetic Japanese VN crops (corner pills, ornate plates, HUD bars)."""
import json
import random
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path("/home/deck/Decky_yomi")
MANI_5K = ROOT / "test_runs/task5_4/split_manifest.json"
OUT_DIR = Path("/tmp/yolox_dev/synth_imgs")

FONTS = [
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Medium.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Black.ttc",
    "/usr/share/fonts/noto-cjk/NotoSerifCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSerifCJK-Medium.ttc",
    "/usr/share/fonts/noto-cjk/NotoSerifCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSerifCJK-Black.ttc",
]

NAMES = [
    "サチコ", "委員長", "沢渡ココ", "亜子", "たくろう", "美咲", "伊織", "黒沢みさき",
    "東武カイト", "あかね", "花子", "ユウキ", "白銀", "涼宮", "長門", "椎名まゆり",
    "橘ありす", "神崎蘭子", "高垣楓", "新田美波", "藤原", "蒼井", "さくら", "風見一姫",
    "周防天音", "松嶋みちる", "入巣蒔菜", "小嶺幸", "謎の声", "女子生徒", "店長", "先生",
]

LINES = [
    "「おはようございます。今日もいい天気ですね。」",
    "『も〜お〜…何いってんのよ！この子ったら！』",
    "「ここは先負学園のマドンナ、舞ちゃんの家だぞ。」",
    "いらっしゃい………あら、たくろう君。",
    "「水着は用意してきたかい？サンオイルはあるかい？」",
    "「思い立ったが吉日っていうじゃない。」",
    "このまま立ち止まっているわけにはいかない。",
    "「ふふ、そんなに慌てなくても逃げたりしないよ」",
    "窓の外では春一番が桜の花びらを運んでいた。",
    "「ちょっと待って！今なんて言ったの！？」",
]

HUD_LABELS = ["SKIP", "AUTO", "ALLSKIP", "Q.SAVE", "Q.LOAD", "SAVE", "LOAD", "MENU", "HISTORY", "CONFIG"]
CHOICES = ["そのまま進む", "様子を見る", "話しかける", "立ち去る", "もう一度確認する"]
EN_HARD_UI = ["HlarstareaParasite", "CHAPTER 03", "SYSTEM MENU", "VOICE REPLAY", "LV 14 HP 420", "BACKLOG"]
QUOTED_SHORT_DLGS = ["「おっきな足！」", "「えっ……」", "『ちょっと待って！』", "「……そうなのか？」"]


def text_box(draw, xy, text, font, stroke_width=0):
    bb = draw.textbbox(xy, text, font=font, stroke_width=stroke_width)
    return [int(bb[0]), int(bb[1]), int(bb[2]), int(bb[3])]


def generate(n=300, seed=54):
    rng = random.Random(seed)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    mani = json.loads(MANI_5K.read_text())
    bg_paths = [it["path"] for it in mani["items"] if it["split"] == "train"]

    items = []
    for i in range(n):
        W, H = rng.choice([(1280, 288), (1920, 432), (1024, 307), (1440, 432)])
        # Sample top/upper crop of real train VN image and blur mildly so no background text causes false positives
        bg_bgr = cv2.imread(rng.choice(bg_paths))
        if bg_bgr is None:
            bg_bgr = np.full((H, W, 3), 40, dtype=np.uint8)
        else:
            bh = bg_bgr.shape[0]
            bg_bgr = cv2.resize(bg_bgr[: max(1, bh * 55 // 100)], (W, H))
            bg_bgr = cv2.GaussianBlur(bg_bgr, (21, 21), 0)

        img = Image.fromarray(cv2.cvtColor(bg_bgr, cv2.COLOR_BGR2RGB)).convert("RGBA")
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        odraw = ImageDraw.Draw(overlay)

        style = rng.choice([
            "classic_hud", "corner_pill", "ornate_dark", "beside_or_inline",
            "translucent_bright", "dropcap_beveled",
            "menu_neg", "english_ui_neg", "quoted_dlg_neg",
        ])
        boxes = []

        f_spk_path = rng.choice(FONTS)
        f_dlg_path = rng.choice(FONTS)
        fs_dlg = max(18, int(H * rng.uniform(0.068, 0.095)))
        fs_spk = max(18, int(fs_dlg * rng.uniform(0.92, 1.25)))
        font_spk = ImageFont.truetype(f_spk_path, fs_spk, index=0)
        font_dlg = ImageFont.truetype(f_dlg_path, fs_dlg, index=0)
        font_hud = ImageFont.truetype(FONTS[0], max(12, int(fs_dlg * 0.55)), index=0)

        if style == "menu_neg":
            # Pure choice/HUD screen without speaker
            y_cur = int(H * 0.15)
            for ch in rng.sample(CHOICES, rng.randint(2, 3)):
                bw, bh = int(W * 0.45), int(fs_dlg * 1.6)
                bx = (W - bw) // 2
                odraw.rounded_rectangle([bx, y_cur, bx + bw, y_cur + bh], radius=8, fill=(20, 24, 42, 200), outline=(180, 190, 220, 220), width=2)
                tx = bx + (bw - int(odraw.textlength(ch, font=font_dlg))) // 2
                ty = y_cur + (bh - fs_dlg) // 2
                odraw.text((tx, ty), ch, font=font_dlg, fill=(255, 255, 255, 255))
                boxes.append([2, bx, y_cur, bx + bw, y_cur + bh])
                y_cur += bh + int(H * 0.06)
        elif style in ("english_ui_neg", "quoted_dlg_neg"):
            # Hard negative: English chapter/status badge or short quoted line above dialogue (zero speaker).
            box_x1, box_x2 = int(W * 0.08), int(W * 0.92)
            box_y1, box_y2 = int(H * 0.34), int(H * 0.92)
            odraw.rounded_rectangle([box_x1, box_y1, box_x2, box_y2], radius=8, fill=(18, 22, 34, 190), outline=(180, 190, 220, 170), width=2)
            dx = box_x1 + int(W * 0.05)
            dy = box_y1 + int((box_y2 - box_y1) * 0.25)
            line = rng.choice(LINES)
            odraw.text((dx, dy), line, font=font_dlg, fill=(248, 248, 252, 255), stroke_width=1, stroke_fill=(0, 0, 0, 220))
            tb = text_box(odraw, (dx, dy), line, font_dlg, stroke_width=1)
            boxes.append([1, max(0, tb[0] - 2), max(0, tb[1] - 2), min(W, tb[2] + 2), min(H, tb[3] + 2)])
            if style == "english_ui_neg":
                ui_lbl = rng.choice(EN_HARD_UI)
                ux, uy = box_x1 + int(W * 0.02), max(6, box_y1 - int(fs_spk * 1.4))
                odraw.text((ux, uy), ui_lbl, font=font_spk, fill=(220, 235, 255, 245), stroke_width=1, stroke_fill=(10, 15, 25, 220))
                ub = text_box(odraw, (ux, uy), ui_lbl, font_spk, stroke_width=1)
                boxes.append([2, max(0, ub[0] - 2), max(0, ub[1] - 2), min(W, ub[2] + 2), min(H, ub[3] + 2)])
            else:
                ql = rng.choice(QUOTED_SHORT_DLGS)
                qx, qy = dx, max(6, box_y1 - int(fs_dlg * 1.35))
                odraw.text((qx, qy), ql, font=font_dlg, fill=(255, 255, 255, 250), stroke_width=1, stroke_fill=(0, 0, 0, 220))
                qb = text_box(odraw, (qx, qy), ql, font_dlg, stroke_width=1)
                boxes.append([1, max(0, qb[0] - 2), max(0, qb[1] - 2), min(W, qb[2] + 2), min(H, qb[3] + 2)])
        else:
            # Dialogue box geometry
            box_x1 = int(W * rng.uniform(0.04, 0.14))
            box_x2 = int(W * rng.uniform(0.86, 0.96))
            box_y1 = int(H * rng.uniform(0.26, 0.38))
            box_y2 = int(H * rng.uniform(0.86, 0.96))
            alpha = rng.randint(155, 225)
            bg_col = rng.choice([(16, 18, 28, alpha), (32, 22, 46, alpha), (240, 240, 245, alpha), (12, 34, 48, alpha)])
            light_bg = bg_col[0] > 180
            dlg_fill = (25, 25, 35, 255) if light_bg else (248, 248, 252, 255)
            dlg_stroke = (255, 255, 255, 180) if light_bg else (0, 0, 0, 210)

            if style != "corner_pill" or rng.random() < 0.7:
                odraw.rounded_rectangle([box_x1, box_y1, box_x2, box_y2], radius=10, fill=bg_col, outline=(210, 210, 230, 180), width=2)
                # Dialogue line(s)
                line = rng.choice(LINES)
                dx = box_x1 + int(W * rng.uniform(0.03, 0.12)) if style != "beside_or_inline" else box_x1 + int(W * 0.18)
                dy = box_y1 + int((box_y2 - box_y1) * 0.18)
                odraw.text((dx, dy), line, font=font_dlg, fill=dlg_fill, stroke_width=1, stroke_fill=dlg_stroke)
                tb = text_box(odraw, (dx, dy), line, font_dlg, stroke_width=1)
                boxes.append([1, max(0, tb[0] - 2), max(0, tb[1] - 2), min(W, tb[2] + 2), min(H, tb[3] + 2)])

            name = rng.choice(NAMES)
            if style == "corner_pill":
                on_right = rng.random() < 0.5
                nw = int(odraw.textlength(name, font=font_spk)) + int(fs_spk * 1.4)
                nh = int(fs_spk * 1.55)
                px1 = W - nw if on_right else int(W * 0.04)
                py1 = int(H * rng.uniform(0.55, 0.72)) if not boxes else max(4, box_y1 - nh - 6)
                pill_fill = rng.choice([(165, 160, 215, 215), (45, 48, 72, 210), (225, 185, 200, 215)])
                odraw.rounded_rectangle([px1, py1, px1 + nw, py1 + nh], radius=nh // 2, fill=pill_fill)
                tx = px1 + int(fs_spk * 0.55)
                ty = py1 + (nh - fs_spk) // 2 - 2
                odraw.text((tx, ty), name, font=font_spk, fill=(255, 255, 255, 245))
                sb = text_box(odraw, (tx, ty), name, font_spk)
                boxes.append([0, max(0, sb[0] - 4), max(0, sb[1] - 2), min(W, sb[2] + 4), min(H, sb[3] + 2)])
            elif style == "ornate_dark":
                nw = int(odraw.textlength(name, font=font_spk)) + int(fs_spk * 1.0)
                nh = int(fs_spk * 1.5)
                px1 = box_x1 + int(W * 0.02)
                py1 = box_y1 + int((box_y2 - box_y1) * 0.20)
                odraw.rectangle([px1 - 6, py1 - 4, px1 + nw, py1 + nh], fill=(18, 12, 24, 210), outline=(145, 110, 175, 200), width=2)
                tx, ty = px1 + 6, py1 + (nh - fs_spk) // 2 - 2
                odraw.text((tx + 2, ty + 2), name, font=font_spk, fill=(0, 0, 0, 210))
                odraw.text((tx, ty), name, font=font_spk, fill=(235, 235, 242, 245), stroke_width=1, stroke_fill=(20, 20, 30, 230))
                sb = text_box(odraw, (tx, ty), name, font_spk, stroke_width=1)
                boxes.append([0, max(0, sb[0] - 4), max(0, sb[1] - 2), min(W, sb[2] + 4), min(H, sb[3] + 2)])
            elif style == "beside_or_inline":
                tx = box_x1 + int(W * 0.025)
                ty = box_y1 + int((box_y2 - box_y1) * 0.18)
                odraw.text((tx, ty), name, font=font_spk, fill=(255, 225, 130, 255), stroke_width=1, stroke_fill=(0, 0, 0, 220))
                sb = text_box(odraw, (tx, ty), name, font_spk, stroke_width=1)
                boxes.append([0, max(0, sb[0] - 4), max(0, sb[1] - 2), min(W, sb[2] + 4), min(H, sb[3] + 2)])
            elif style == "translucent_bright":
                tx = box_x1 + int(W * rng.uniform(0.02, 0.08))
                ty = max(6, box_y1 - int(fs_spk * rng.uniform(1.3, 1.8)))
                ink = rng.choice([(255, 220, 120, 240), (255, 255, 255, 235), (255, 205, 230, 235)])
                odraw.text((tx, ty), name, font=font_spk, fill=ink, stroke_width=2, stroke_fill=(45, 25, 10, 200))
                sb = text_box(odraw, (tx, ty), name, font_spk, stroke_width=2)
                cy, d = (sb[1] + sb[3]) // 2, max(3, fs_spk // 4)
                for cx in (sb[0] - 2 * d, sb[2] + 2 * d):
                    odraw.polygon([(cx - d, cy), (cx, cy - d), (cx + d, cy), (cx, cy + d)], fill=ink, outline=(45, 25, 10, 200))
                boxes.append([0, max(0, sb[0] - 4), max(0, sb[1] - 2), min(W, sb[2] + 4), min(H, sb[3] + 2)])
            elif style == "dropcap_beveled":
                tx = box_x1 + int(W * rng.uniform(0.02, 0.06))
                ty = max(6, box_y1 - int(fs_spk * 1.45))
                cap_font = ImageFont.truetype(f_spk_path, int(fs_spk * 1.32), index=0)
                cap_c = name[0]
                rest_s = name[1:]
                cap_w = int(odraw.textlength(cap_c, font=cap_font))
                odraw.text((tx, ty - int(fs_spk * 0.18)), cap_c, font=cap_font, fill=(255, 210, 90, 255), stroke_width=2, stroke_fill=(15, 15, 30, 240))
                if rest_s:
                    odraw.text((tx + cap_w + 1, ty), rest_s, font=font_spk, fill=(245, 245, 255, 255), stroke_width=2, stroke_fill=(15, 15, 30, 240))
                b0 = text_box(odraw, (tx, ty - int(fs_spk * 0.18)), cap_c, cap_font, stroke_width=2)
                b1 = text_box(odraw, (tx + cap_w + 1, ty), rest_s, font_spk, stroke_width=2) if rest_s else b0
                boxes.append([0, max(0, min(b0[0], b1[0]) - 4), max(0, min(b0[1], b1[1]) - 2),
                              min(W, max(b0[2], b1[2]) + 4), min(H, max(b0[3], b1[3]) + 2)])
            else:  # classic_hud
                nw = int(odraw.textlength(name, font=font_spk)) + int(fs_spk * 1.0)
                nh = int(fs_spk * 1.45)
                px1 = box_x1 + int(W * rng.uniform(0.01, 0.06))
                py1 = max(4, box_y1 - nh - int(H * rng.uniform(0.01, 0.05)))
                odraw.rounded_rectangle([px1, py1, px1 + nw, py1 + nh], radius=6, fill=bg_col, outline=(210, 210, 230, 200), width=2)
                tx = px1 + int(fs_spk * 0.45)
                ty = py1 + (nh - fs_spk) // 2 - 2
                odraw.text((tx, ty), name, font=font_spk, fill=dlg_fill, stroke_width=1, stroke_fill=dlg_stroke)
                sb = text_box(odraw, (tx, ty), name, font_spk, stroke_width=1)
                boxes.append([0, max(0, sb[0] - 4), max(0, sb[1] - 2), min(W, sb[2] + 4), min(H, sb[3] + 2)])

            # Add bottom/corner HUD buttons on 70% of frames so detector learns class 2 UI rejection
            if rng.random() < 0.70:
                hx = int(W * rng.uniform(0.48, 0.62))
                hy = min(H - int(fs_dlg * 0.9), box_y2 - int(fs_dlg * 0.75))
                for lbl in rng.sample(HUD_LABELS, rng.randint(3, 5)):
                    hw = int(odraw.textlength(lbl, font=font_hud)) + 14
                    hh = int(fs_dlg * 0.65)
                    if hx + hw >= box_x2:
                        break
                    odraw.rounded_rectangle([hx, hy, hx + hw, hy + hh], radius=4, fill=(35, 40, 60, 210), outline=(150, 160, 190, 200), width=1)
                    odraw.text((hx + 7, hy + 2), lbl, font=font_hud, fill=(230, 235, 245, 240))
                    boxes.append([2, hx, hy, hx + hw, hy + hh])
                    hx += hw + 8

        out_img = Image.alpha_composite(img, overlay).convert("RGB")
        # Mild JPEG compression artifact for realism
        bgr_out = cv2.cvtColor(np.array(out_img), cv2.COLOR_RGB2BGR)
        ok, enc = cv2.imencode(".jpg", bgr_out, [cv2.IMWRITE_JPEG_QUALITY, rng.randint(75, 95)])
        out_path = OUT_DIR / f"synth_{i:04d}.jpg"
        out_path.write_bytes(enc.tobytes())
        items.append({
            "image": out_path.name,
            "path": str(out_path),
            "group": f"synth_{i}",
            "fold": 0,
            "w": W,
            "h": H,
            "crop_y0": 0,
            "crop_boxes": boxes,
            "source": "synth_vn",
            "train_eligible": True,
        })

    Path("/tmp/yolox_dev/synth_items.json").write_text(json.dumps(items, indent=2, ensure_ascii=False))
    print(f"Generated {len(items)} synthetic VN crops in {OUT_DIR}")


def translucent_examples(manifest, out_dir, split, count, seed):
    """Render outlined names and speaker-free controls on disjoint, detailed backgrounds."""
    out_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    backgrounds = [it for it in manifest["items"] if it["split"] == split]
    for i in range(count):
        it = rng.choice(backgrounds)
        w, h = rng.choice([(1280, 320), (1280, 288), (960, 256), (1024, 307)])
        with Image.open(it["path"]) as source:
            # Preserve sharp scenery. Keep the original dialogue out of the crop.
            top = source.crop((0, 0, source.width, int(source.height * .50)))
            image = top.convert("RGB").resize((w, h))
        tint = rng.choice([(255, 250, 234), (223, 236, 255), (65, 52, 42)])
        image = Image.blend(image, Image.new("RGB", image.size, tint), rng.uniform(.08, .54))
        draw = ImageDraw.Draw(image, "RGBA")
        size = round(h * rng.uniform(.059, .085))
        x, y = round(w * rng.uniform(.065, .27)), round(h * rng.uniform(.32, .62))
        font = ImageFont.truetype(rng.choice(FONTS), size)
        line = rng.choice([t for t in LINES if t.startswith(("「", "『"))])
        draw.text((x, y), line, font=font, fill="white", stroke_width=2, stroke_fill="black")
        boxes = [[1, *text_box(draw, (x, y), line, font, 2)]]
        name = ""
        background = image.copy()
        if i % 4:
            name = rng.choice(NAMES)
            font = ImageFont.truetype(rng.choice(FONTS), round(size * rng.uniform(.9, 1.27)))
            pos = x + round(size * rng.uniform(-.5, 1.6)), y - round(size * rng.uniform(1.6, 2.7))
            color = rng.choice([(255, 215, 115), (255, 236, 170), (255, 192, 90), (255, 243, 231)])
            ink = (*color, rng.randint(210, 255))
            edge = (55, 30, 14, rng.randint(130, 255))
            stroke = rng.choice([1, 1, 2])
            draw.text(pos, name, font=font, fill=ink, stroke_width=stroke, stroke_fill=edge)
            left, top, right, bottom = text_box(draw, pos, name, font, stroke)
            if rng.random() < .72:
                cy, d = (top + bottom) // 2, max(3, size // 4)
                for cx in (left - 2*d, right + 2*d):
                    draw.polygon([(cx-d, cy), (cx, cy-d), (cx+d, cy), (cx, cy+d)], ink, edge)
            boxes.append([0, left, top, right, bottom])
        path = out_dir / f"{split}-{i:04d}.png"
        image.save(path, compress_level=1)
        item = dict(path=str(path), crop_y0=0, crop_boxes=boxes, group=it["series_group"],
                    source="translucent", ref_name=name, line=line, split=split)
        yield item
        if name:
            # A second view varies only the label opacity. The dialogue stays legible.
            faint_path = path.with_name("faint-" + path.name)
            Image.blend(background, image, .55).save(faint_path, compress_level=1)
            yield dict(item, path=str(faint_path))


if __name__ == "__main__":
    generate()
