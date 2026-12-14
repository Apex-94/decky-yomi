"""Tier 3 end-to-end YOLOX-Nano 960x256 FP32 training on clean deduplicated data + hard synthetic samples."""
import argparse
import hashlib
import json
import sys
from pathlib import Path
from time import perf_counter

import numpy as np
import onnxruntime as ort
import torch

SCRATCH = Path(__file__).resolve().parent
ROOT = Path("/home/deck/Decky_yomi")
sys.path.insert(0, str(SCRATCH.parent))
sys.path.insert(0, str(SCRATCH))

from train_yolox_vn import eval_ap50, train_model
from yolox_nano import YOLOXNano


def _eval_shas() -> set[str]:
    shas = set()
    for p in ("test_runs/task26/labels.json", "test_runs/holdout/holdout_labels.json",
              "test_runs/task32/labels.json", "test_runs/task41/labels.json"):
        fp = ROOT / p
        if not fp.is_file():
            continue
        for r in json.loads(fp.read_text()):
            ip = Path(r["path"]) if "path" in r else (fp.parent / "images" / r["image"])
            if ip.is_file():
                shas.add(hashlib.sha256(ip.read_bytes()).hexdigest())
    return shas


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=10)
    ap.add_argument("--real-ft", type=int, default=2)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--out", type=Path, default=Path("/tmp/yolox_dev/runs_v4_e2e"))
    args = ap.parse_args()

    base_items = json.loads(Path("/tmp/yolox_dev/dataset_clean.json").read_text())
    pseudo = json.loads(Path("/tmp/yolox_dev/pseudo_clean.json").read_text())["items"]
    synth_all = json.loads(Path("/tmp/yolox_dev/synth_items.json").read_text())
    trans_all = json.loads(Path("/tmp/yolox_dev/translucent_items.json").read_text())

    val_groups = {x["group"] for x in base_items if x["fold"] == 4}
    train_groups = {x["group"] for x in base_items if x["fold"] != 4}
    assert not (val_groups & train_groups), f"Cross-fold dev group leak: {val_groups & train_groups}"
    assert not (val_groups & {x["group"] for x in pseudo}), "Val-pseudo group leak"

    held_shas = _eval_shas()
    t41_groups = {r["series_group"] for r in json.loads((ROOT / "test_runs/task41/labels.json").read_text())}
    pseudo = [
        x for x in pseudo
        if x.get("group") not in t41_groups
        and (not Path(x["path"]).is_file() or hashlib.sha256(Path(x["path"]).read_bytes()).hexdigest() not in held_shas)
    ]

    val_items = [x for x in base_items if x["train_eligible"] and x["fold"] == 4]
    real_train = [x for x in (base_items + pseudo) if x["train_eligible"] and x["fold"] != 4]

    # Cap hard synthetic + translucent mix at ~25% of real train frames to keep precision high.
    n_trans = min(len(trans_all), max(60, len(real_train) // 8))
    n_synth = min(len(synth_all), max(120, len(real_train) // 5))
    combined = base_items + pseudo + synth_all[:n_synth] + trans_all[:n_trans]

    ds_path = Path("/tmp/yolox_dev/ds_v4_e2e.json")
    ds_path.write_text(json.dumps(combined, ensure_ascii=False))
    print(f"Dataset: real_train={len(real_train)} (pseudo={len(pseudo)}) + synth={n_synth} + trans={n_trans} | val={len(val_items)}", flush=True)

    train_model(ds_path, args.out, 960, 256, epochs=args.epochs, batch_size=args.batch,
                resume=None, real_ft_epochs=args.real_ft)

    pt_path = args.out / "yolox_nano_960x256.pt"
    onnx_path = args.out / "yolox_nano_960x256_v4_fp32.onnx"
    model = YOLOXNano(num_classes=3).eval()
    model.load_state_dict(torch.load(pt_path, map_location="cpu", weights_only=True))
    x = torch.randn(1, 3, 256, 960)
    torch.onnx.export(model, x, str(onnx_path), opset_version=17, input_names=["images"], output_names=["output"], dynamo=False)

    so = ort.SessionOptions()
    so.intra_op_num_threads = 3
    sess = ort.InferenceSession(str(onnx_path), so, providers=["CPUExecutionProvider"])
    inp = sess.get_inputs()[0].name
    aps, npos = eval_ap50(lambda arr: sess.run(None, {inp: arr})[0], val_items, 960, 256)
    dummy = np.random.randn(1, 3, 256, 960).astype(np.float32)
    for _ in range(3):
        sess.run(None, {inp: dummy})
    ts = []
    for _ in range(20):
        t0 = perf_counter()
        sess.run(None, {inp: dummy})
        ts.append((perf_counter() - t0) * 1000.0)
    summary = {
        "counts": {"real_train": len(real_train), "pseudo": len(pseudo), "synth": n_synth, "trans": n_trans, "val": len(val_items)},
        "onnx": str(onnx_path),
        "size_mb": round(onnx_path.stat().st_size / (1024 * 1024), 2),
        "sha256": hashlib.sha256(onnx_path.read_bytes()).hexdigest(),
        "p50_ms": round(float(np.percentile(ts, 50)), 2),
        "p95_ms": round(float(np.percentile(ts, 95)), 2),
        "ap50": aps,
        "npos": npos,
    }
    (args.out / "v4_summary.json").write_text(json.dumps(summary, indent=2))
    print("V4 EXPORT SUMMARY:", json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
