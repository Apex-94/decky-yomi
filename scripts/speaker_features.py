"""Offline candidate extraction from the TASK-6 pilot, without typography."""
import re
from pathlib import Path

from backend.speaker_classifier import extract_frame_candidates as extract
from backend.speaker_ocr import MODEL, read_name

MODELS = Path.home() / ".cache/decky-yomi-bench/vocr6"

GROUP_MAP_SERIES = [
    ("majikoi", ["maji_de_watashi"]),
    ("nekopara", ["neko_para"]),
    ("monmusu", ["monmusu"]),
    ("tsukihime_melty", ["tsukihime", "melty"]),
    ("scaji", ["tsui_no_sora", "sakura_no_uta", "subarashiki"]),
    ("yuzusoft_adv", ["senren_banka", "sanoba", "sabbat", "riddle_joker", "caf_stella", "dracu_riot", "tenshi"]),
    ("9_nine", ["9_nine"]),
    ("chaos", ["chaos_head", "chaos_child"]),
    ("key_adv", ["clannad", "air", "kanon", "little_busters", "planetarian", "rewrite", "summer_pockets"]),
    ("danganronpa", ["danganronpa", "dangan_ronpa"]),
    ("ace_attorney", ["ace_attorney"]),
    ("07th", ["higurashi", "umineko"]),
    ("mahoyo", ["mahoyo", "mahoutsukai"]),
    ("dc", ["da_capo"]),
    ("alicesoft", ["rance", "evenicle"]),
]


def canonical_group(fname: str, vn_id: str = "") -> str:
    low = fname.lower()
    for grp, toks in GROUP_MAP_SERIES:
        if any(t in low for t in toks):
            return grp
    if vn_id:
        return vn_id
    # Strip leading numeric index from dev_90 filenames (e.g., 01_CLANNAD.jpg -> clannad)
    return re.sub(r"^\d+_", "", low.rsplit(".", 1)[0])


def extract_frame_candidates(rgb, raw_rows, ts_regions, bounds_fn):
    def read(box):
        x, y, right, bottom = box
        return read_name(rgb[y:bottom, x:right], MODELS / MODEL)

    return extract(rgb, raw_rows, ts_regions, bounds_fn, read)
