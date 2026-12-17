"""Build canonical leakage-free 70/15/15 game/series-grouped manifest from data/vn_ja_screenshots."""
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import cv2
import numpy as np

ROOT = Path("/home/deck/Decky_yomi")
DATA_DIR = ROOT / "data"
IMG_DIR = DATA_DIR / "vn_ja_screenshots"

_POPCNT_LUT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)

EXPLICIT_FRANCHISES = {
    "clannad": "key_clannad",
    "kanon": "key_kanon",
    "air": "key_air",
    "little_busters": "key_lb",
    "planetarian": "key_planetarian",
    "rewrite": "key_rewrite",
    "summer_pockets": "key_summer",
    "fate": "typemoon_fate",
    "tsukihime": "typemoon_tsukihime",
    "mahoyo": "typemoon_mahoyo",
    "mahoutsukai_no_yoru": "typemoon_mahoyo",
    "steins_gate": "sciadv_steins",
    "chaos_head": "sciadv_chaos",
    "chaos_child": "sciadv_chaos",
    "robotics_notes": "sciadv_robotics",
    "rance": "alicesoft_rance",
    "evenicle": "alicesoft_evenicle",
    "toushin_toshi": "alicesoft_toushin",
    "subarashiki_hibi": "sca_subahibi",
    "tsui_no_sora": "sca_subahibi",
    "kara_no_shoujo": "innocent_kara",
    "cartagra": "innocent_kara",
    "noble_works": "yuzusoft_noble",
    "senren_banka": "yuzusoft_senren",
    "sabbat_of_the_witch": "yuzusoft_sabbat",
    "sanoba_witch": "yuzusoft_sabbat",
    "riddle_joker": "yuzusoft_riddle",
    "d_c": "da_capo",
    "da_capo": "da_capo",
    "dramatical_murder": "dramatical_murder",
    "princess_evangile": "princess_evangile",
    "hoshizora_no_memoria": "hoshizora_no_memoria",
    "tokeijikake_no_ley": "tokeijikake_no_ley",
    "nukige_mitai_na": "nukige_mitai_na",
    "monmusu_quest": "monmusu_quest",
    "muv_luv": "muv_luv",
    "amakano": "amakano",
    "9_nine": "9_nine",
    "sono_hanabira": "sono_hanabira",
    "bishoujo_mangekyou": "bishoujo_mangekyou",
    "grisaia_no": "grisaia",
    "white_album": "white_album",
    "neko_para": "nekopara",
    "nekopara": "nekopara",
    "maji_de_watashi": "majikoi",
    "majikoi": "majikoi",
    "bunnyblack": "bunnyblack",
    "daitoshokan_no": "daitoshokan_no",
    "ao_no_kanata": "ao_no_kanata",
    "hello_lady": "hello_lady",
    "soukou_akki_muramasa": "muramasa",
    "baldr": "baldr",
    "saimin_class": "saimin_class",
    "zombie_no_afureta": "zombie_no_afureta",
    "higurashi_no": "higurashi",
    "umineko_no": "umineko",
    "flowers": "flowers",
    "venusblood": "venusblood",
    "utawarerumono": "utawarerumono",
    "danganronpa": "danganronpa",
    "new_danganronpa": "danganronpa",
    "tsuyokiss": "tsuyokiss",
    "taimanin": "taimanin",
    "akatsuki_no_goei": "akatsuki_no_goei",
    "kazoku_keikaku": "kazoku_keikaku",
    "kabe_no_mukou": "kabe_no_mukou",
    "kashidashi_tsuma": "kashidashi_tsuma",
    "starry_sky": "starry_sky",
    "kono_oozora_ni": "kono_oozora",
}

MULTI_PREFIX_FAMILIES = {
    "sono", "bishoujo", "higurashi", "umineko", "kono", "daitoshokan",
    "tokeijikake", "hoshizora", "akatsuki", "kashidashi", "kabe",
    "kazoku", "hello", "neko", "white", "saimin", "mesu", "honoo",
    "amairo", "zombie", "onii", "soukou", "muv", "venusblood",
}


def compute_dhash(path: Path) -> bytes | None:
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    sm = cv2.resize(img, (9, 8), interpolation=cv2.INTER_AREA)
    return bytes(np.packbits((sm[:, 1:] > sm[:, :-1]).reshape(-1)).tolist())


def dhash_distances(target_dh: bytes, ref_mat: np.ndarray) -> np.ndarray:
    if ref_mat.shape[0] == 0:
        return np.zeros((0,), dtype=np.int32)
    row = np.frombuffer(target_dh, dtype=np.uint8)
    return _POPCNT_LUT[np.bitwise_xor(ref_mat, row[None, :])].sum(axis=1)


def norm_title(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def canonical_series(title: str, vn_id: str) -> str:
    s = (title or "").strip()
    if not s:
        return vn_id
    s = re.sub(r"~[^~]*~", " ", s)
    s = re.split(r"[:\u300c\uff5e/]| - ", s)[0]
    s = re.sub(r"[_\s]+(?:[0-9]+|II|III|IV|V|VI|Vol\.?\s*\d+)$", "", s, flags=re.I)
    toks = re.findall(r"[a-z0-9]+", s.lower())
    if not toks:
        return vn_id
    for n in (3, 2, 1):
        cand = "_".join(toks[:n])
        if cand in EXPLICIT_FRANCHISES:
            return EXPLICIT_FRANCHISES[cand]
    if len(toks) >= 2 and toks[0] in MULTI_PREFIX_FAMILIES:
        return "_".join(toks[:2])
    if len(toks) >= 2 and toks[0] in ("maji", "ao", "ore", "ren", "kono"):
        return "_".join(toks[:3])
    return "_".join(toks[:2]) if len(toks) >= 2 and len(toks[0]) <= 3 else toks[0]


def series_fold(series_group: str) -> int:
    return int(hashlib.sha256(series_group.encode()).hexdigest()[:8], 16) % 5


def main():
    manifest_rows = list(csv.DictReader((DATA_DIR / "manifest.csv").open(encoding="utf-8-sig")))
    title_by_vn = {r["vn_id"]: r["vn_title"] for r in manifest_rows}
    for p_str in ("test_runs/holdout/manifest.json", "test_runs/task26/manifest.json", "test_runs/unseen/manifest.json", "test_runs/task32/manifest.json"):
        for r in json.loads((ROOT / p_str).read_text()):
            title_by_vn[r["vn_id"]] = r.get("vn_title") or r.get("title") or title_by_vn.get(r["vn_id"], "")

    # Map existing VN5k SHA-256 to recover exact VNDB IDs for unmapped dev90 filenames.
    vn_by_sha = {}
    for r in manifest_rows:
        fp = IMG_DIR / r["filename"]
        if fp.is_file() and fp.stat().st_size > 0:
            sh = hashlib.sha256(fp.read_bytes()).hexdigest()
            vn_by_sha[sh] = (r["vn_id"], r["vn_title"])

    reserved_vns = set()
    reserved_series = set()
    reserved_shas = set()
    reserved_dhashes = []

    def reserve_image(fp: Path, title_hint: str, vn_id: str = ""):
        if not fp.is_file():
            return
        sh = hashlib.sha256(fp.read_bytes()).hexdigest()
        reserved_shas.add(sh)
        dh = compute_dhash(fp)
        if dh is not None:
            reserved_dhashes.append(dh)
        mapped = vn_by_sha.get(sh)
        vid = vn_id or (mapped[0] if mapped else "")
        title = (mapped[1] if mapped else "") or title_by_vn.get(vid, "") or title_hint
        if vid:
            reserved_vns.add(vid)
        ser = canonical_series(title, vid)
        if ser:
            reserved_series.add(ser)

    for p in sorted((ROOT / "test_images").iterdir()):
        if p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
            stem = re.sub(r"^\d+_", "", p.stem)
            stem = re.sub(r"_\d+$", "", stem).replace("_", " ")
            reserve_image(p, stem)

    for p_str, img_root in (
        ("test_runs/unseen/manifest.json", ROOT / "test_runs/unseen/images"),
        ("test_runs/holdout/holdout_labels.json", ROOT / "test_runs/holdout/images"),
        ("test_runs/task26/labels.json", ROOT / "test_runs/task26/images"),
        ("test_runs/task32/labels.json", None),
    ):
        for r in json.loads((ROOT / p_str).read_text()):
            img_fp = Path(r["path"]) if img_root is None else (img_root / r["image"])
            reserve_image(img_fp, r.get("vn_title") or r.get("title") or "", r.get("vn_id", ""))

    ref_mat = np.array([np.frombuffer(x, dtype=np.uint8) for x in reserved_dhashes], dtype=np.uint8) if reserved_dhashes else np.zeros((0, 8), dtype=np.uint8)

    kept = []
    skipped = Counter()
    seen_shas = set(reserved_shas)
    kept_dhashes = []
    for r in manifest_rows:
        fn = r["filename"]
        fp = IMG_DIR / fn
        if not fp.is_file() or fp.stat().st_size == 0:
            skipped["missing_file"] += 1
            continue
        vn_id = r["vn_id"]
        if vn_id in reserved_vns:
            skipped["reserved_vn_overlap"] += 1
            continue
        ser = canonical_series(r["vn_title"], vn_id)
        if ser in reserved_series:
            skipped["reserved_series_overlap"] += 1
            continue
        w, h = int(r["width"]), int(r["height"])
        if w < 640 or h < 360:
            skipped["low_res"] += 1
            continue
        sh = hashlib.sha256(fp.read_bytes()).hexdigest()
        if sh in seen_shas:
            skipped["sha256_duplicate"] += 1
            continue
        dh = compute_dhash(fp)
        if dh is not None and len(ref_mat) > 0 and int(dhash_distances(dh, ref_mat).min()) <= 6:
            skipped["phash_duplicate"] += 1
            continue
        seen_shas.add(sh)
        if dh is not None:
            kept_dhashes.append(dh)
        kept.append({
            "filename": fn,
            "path": str(fp),
            "vn_id": vn_id,
            "vn_title": r["vn_title"],
            "series_group": ser,
            "sha256": sh,
            "fold": series_fold(ser),
            "width": w,
            "height": h,
            "index": int(r["index"]),
        })

    # Deterministic 70/15/15 split by canonical series_group.
    groups = defaultdict(list)
    for item in kept:
        groups[item["series_group"]].append(item)

    split_counts = Counter()
    group_counts = Counter()
    for ser, items in sorted(groups.items()):
        hval = int(hashlib.sha256(ser.encode()).hexdigest()[:8], 16) % 100
        split = "train" if hval < 70 else ("val" if hval < 85 else "test")
        group_counts[split] += 1
        for it in items:
            it["split"] = split
            split_counts[split] += 1

    out_dir = ROOT / "test_runs/task5_4"
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {
        "total_manifest": len(manifest_rows),
        "skipped": dict(skipped),
        "kept_frames": len(kept),
        "kept_groups": len(groups),
        "split_frames": dict(split_counts),
        "split_groups": dict(group_counts),
    }
    (out_dir / "split_manifest.json").write_text(json.dumps({"summary": summary, "items": kept}, indent=2, ensure_ascii=False))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
