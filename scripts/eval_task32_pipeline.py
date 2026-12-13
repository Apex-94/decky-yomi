"""Independent evaluation of Pilot, cheap menu-guard, TASK-24, YOLOX-Nano v2 + adaptive VOCR6, and quality classifier."""
import argparse
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

import cv2
import numpy as np

OCR_REPO = Path(__file__).resolve().parents[1]
ROOT = Path("/home/deck/Decky_yomi")
sys.path.insert(0, str(OCR_REPO))
sys.path.insert(0, str(OCR_REPO / "scripts"))

import main
from meikiocr import MeikiOCR
import backend.speaker_candidates as sc
from backend.speaker_classifier import norm
from backend.speaker_ocr import MODEL, SPOTTER, read_name
from backend.speaker_yolox import YOLOX_MODEL

MODELS_DIR = Path.home() / ".cache/decky-yomi-bench/vocr6"


def score(records, key):
    c = Counter()
    for r in records:
        p = norm(r[key])
        if r["status"] == "readable":
            ref = norm(r["name"])
            c["exact" if p == ref else "wrong" if p else "miss"] += 1
        else:
            c["absent_fp" if p else "absent_ok"] += 1
    return dict(c)


def incremental_precision(records, base_key, arm_key):
    wins, losses = 0, 0
    for r in records:
        if r["status"] == "readable":
            ref = norm(r["name"])
            bp, ap = norm(r[base_key]), norm(r[arm_key])
            if bp != ref and ap == ref:
                wins += 1
            elif ap and ap != ref and ap != bp:
                losses += 1
        else:
            if not norm(r[base_key]) and norm(r[arm_key]):
                losses += 1
    return {"wins": wins, "losses": losses, "precision": round(wins / max(1, wins + losses), 4)}


def bootstrap_ci(records, arm_a, arm_b, seed=32):
    readable = [r for r in records if r["status"] == "readable"]
    games = sorted({r.get("series_group") or r["vn_id"] for r in readable})
    pairs = np.array([
        [
            sum((r.get("series_group") or r["vn_id"]) == g for r in readable),
            sum(
                int(norm(r[arm_b]) == norm(r["name"])) - int(norm(r[arm_a]) == norm(r["name"]))
                for r in readable
                if (r.get("series_group") or r["vn_id"]) == g
            ),
        ]
        for g in games
    ])
    rng = np.random.default_rng(seed)
    draws = pairs[rng.integers(len(games), size=(5000, len(games)))].sum(axis=1)
    diffs = 100.0 * draws[:, 1] / np.maximum(1, draws[:, 0])
    lo, hi = np.percentile(diffs, [2.5, 97.5])
    return [round(float(lo), 2), round(float(hi), 2)]


def eval_dataset(name, items, engine, yolox_onnx_path: Path, quality_model: dict | None, clean_images: set[str] | None = None):
    # Temporarily patch ASSETS digest/size for candidate v2 model evaluation
    import backend.speaker_yolox as sy
    orig_assets = dict(sy.ASSETS)
    import hashlib
    data = yolox_onnx_path.read_bytes()
    sy.ASSETS[YOLOX_MODEL] = (len(data), hashlib.sha256(data).hexdigest())
    sy._load_yolox.cache_clear()

    records = []
    yolo_times = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "models/vocr6").mkdir(parents=True)
            Path(tmp, "models/yolox").mkdir(parents=True)
            for f in MODELS_DIR.iterdir():
                (Path(tmp, "models/vocr6") / f.name).symlink_to(f)
            (Path(tmp, "models/yolox") / YOLOX_MODEL).symlink_to(yolox_onnx_path)
            crop_path = str(Path(tmp) / "crop.png")

            p = main.Plugin()
            p.data_dir = tmp
            p.config = dict(
                ocr_mode="bottom_40", ocr_engine="meikiocr",
                enable_hud_filter=True, enable_mecab_dakuten_fix=True,
                enable_roi_cache=False,
            )
            bounds = p._result_box_bounds

            for it in items:
                if it["status"] not in ("readable", "absent"):
                    continue
                img_path = Path(it["path"]) if "path" in it else (ROOT / f"test_runs/{name}/images" / it["image"])
                full = cv2.imread(str(img_path))
                bgr = full[len(full) * 60 // 100 :]
                rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
                cv2.imwrite(crop_path, bgr, [cv2.IMWRITE_PNG_COMPRESSION, 0])
                raw = main.run_meiki_with_topk(engine, bgr)

                with patch.object(main, "run_meiki_with_topk", return_value=raw):
                    p.config.update(enable_textspot_names=True, enable_vocr6_retry=True, enable_hybrid_speakers=False, enable_yolox_speakers=False)
                    r_pil = p._run_meiki_detailed(crop_path, "crop")
                    p.config.update(enable_textspot_names=True, enable_vocr6_retry=True, enable_hybrid_speakers=True, enable_yolox_speakers=False)
                    r_24 = p._run_meiki_detailed(crop_path, "crop")
                    p.config.update(enable_textspot_names=True, enable_vocr6_retry=True, enable_hybrid_speakers=False, enable_yolox_speakers=True)
                    r_yolo = p._run_meiki_detailed(crop_path, "crop")

                pilot_auto = r_pil["speaker"]
                pilot = r_pil["speaker"] or r_pil["speaker_candidate"]
                t24 = r_24["speaker"] or r_24["speaker_candidate"]

                cheap = pilot
                if not cheap and not pilot_auto and r_pil["detector_status"] == "abstained":
                    m_rows = [(bounds(r), r.get("text") or "", min(float(c.get("conf", 1)) for c in r["chars"])) for r in raw if r.get("chars") and not r.get("is_vertical") and bounds(r)]
                    if any(sc._is_dialogue_text(t) and len(t) >= 12 and sum("\u3040" <= ch <= "\u309f" for ch in t) >= 6 for _, t, _ in m_rows) and sc._looks_like_menu_or_status(m_rows):
                        regs = sc.name_regions(rgb, MODELS_DIR / SPOTTER)
                        with patch.object(sc, "_looks_like_menu_or_status", return_value=False):
                            cheap = sc.rank_names(regs, m_rows, lambda b: read_name(rgb[b[1]:b[3], b[0]:b[2]], MODELS_DIR / MODEL)) or sc._inline_or_beside_candidate(m_rows)

                yolo_pred = r_yolo["speaker"] or r_yolo["speaker_candidate"]
                y_status = r_yolo["detector_status"]
                if not pilot and r_yolo.get("detector_ms"):
                    yolo_times.append(float(r_yolo["detector_ms"]))

                rec = {
                    **it,
                    "pilot_auto": pilot_auto,
                    "pilot": pilot,
                    "cheap_menu": cheap,
                    "task24": t24,
                    "yolox": yolo_pred,
                    "y_status": y_status,
                }
                if quality_model:
                    orig_detect = sy.detect_speaker
                    with patch.object(main, "run_meiki_with_topk", return_value=raw), patch.object(
                        sy,
                        "detect_speaker",
                        lambda *da, **dk: orig_detect(*da, **{**dk, "quality_model": quality_model}),
                    ):
                        r_yq = p._run_meiki_detailed(crop_path, "crop")
                    rec["yolox_q"] = r_yq["speaker"] or r_yq["speaker_candidate"]
                records.append(rec)
    finally:
        sy.ASSETS.clear()
        sy.ASSETS.update(orig_assets)
        sy._load_yolox.cache_clear()

    arms = ("pilot_auto", "pilot", "cheap_menu", "task24", "yolox") + (("yolox_q",) if quality_model else ())
    res = {
        "n_readable": sum(1 for r in records if r["status"] == "readable"),
        "n_absent": sum(1 for r in records if r["status"] == "absent"),
        "scores": {a: score(records, a) for a in arms},
        "inc_precision_yolox": incremental_precision(records, "pilot", "yolox"),
        **({"inc_precision_yolox_q": incremental_precision(records, "pilot", "yolox_q")} if quality_model else {}),
        "ci95_yolox_vs_pilot": bootstrap_ci(records, "pilot", "yolox"),
        "triggered_ms_p50_p95": [
            round(float(np.percentile(yolo_times, 50)), 2) if yolo_times else 0.0,
            round(float(np.percentile(yolo_times, 95)), 2) if yolo_times else 0.0,
        ],
        "diffs": [
            {k: r[k] for k in (("i", "image", "status", "name", "pilot", "cheap_menu", "yolox", "y_status") + (("yolox_q",) if quality_model else ()))}
            for r in records
            if norm(r["yolox"]) != norm(r["pilot"]) or (r["status"] == "readable" and norm(r["yolox"]) != norm(r["name"])) or (r["status"] == "absent" and norm(r["yolox"]))
        ],
    }
    if clean_images:
        crecs = [r for r in records if r["image"] in clean_images]
        res["clean"] = {
            "n_readable": sum(1 for r in crecs if r["status"] == "readable"),
            "n_absent": sum(1 for r in crecs if r["status"] == "absent"),
            "scores": {a: score(crecs, a) for a in arms},
            "inc_precision_yolox": incremental_precision(crecs, "pilot", "yolox"),
            "ci95_yolox_vs_pilot": bootstrap_ci(crecs, "pilot", "yolox"),
        }
    return res


def main_eval():
    ap = argparse.ArgumentParser()
    ap.add_argument("--onnx", type=Path, required=True)
    ap.add_argument("--quality", type=Path, default=None)
    ap.add_argument("--clean-json", type=Path, default=ROOT / "test_runs/task34/clean_eval.json")
    ap.add_argument("--out", type=Path, default=ROOT / "test_runs/task32/pipeline_report.json")
    args = ap.parse_args()

    engine = MeikiOCR(provider="CPUExecutionProvider")
    main.meiki_ocr_engine = engine
    q_model = json.loads(args.quality.read_text()) if (args.quality and args.quality.is_file()) else None
    clean_map = {}
    if args.clean_json and args.clean_json.is_file():
        clean_map = {k: {x["image"] for x in v} for k, v in json.loads(args.clean_json.read_text()).items()}

    datasets = {
        "task26": [dict(r, path=str(ROOT / "test_runs/task26/images" / r["image"])) for r in json.loads((ROOT / "test_runs/task26/labels.json").read_text())],
        "holdout": [dict(r, path=str(ROOT / "test_runs/holdout/images" / r["image"])) for r in json.loads((ROOT / "test_runs/holdout/holdout_labels.json").read_text())],
        "task32": json.loads((ROOT / "test_runs/task32/labels.json").read_text()),
    }
    report = {k: eval_dataset(k, v, engine, args.onnx, q_model, clean_map.get(k)) for k, v in datasets.items()}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False))
    for name, d in report.items():
        print(f"=== {name} (readable={d['n_readable']}, absent={d['n_absent']}) ===")
        for arm, sc_d in d["scores"].items():
            print(f"  {arm:12s}: {sc_d}")
        print("  inc_precision:", d["inc_precision_yolox"], "| CI95 pp:", d["ci95_yolox_vs_pilot"], "| ms:", d["triggered_ms_p50_p95"])


if __name__ == "__main__":
    main_eval()