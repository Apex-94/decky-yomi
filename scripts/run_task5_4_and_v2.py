"""TASK-39/TASK-40: Clean deduplicated YOLOX-Nano v3 training from pretrained yolox_nano.pth."""
import json
import sys
from pathlib import Path

SCRATCH = Path(__file__).resolve().parent
ROOT = Path("/home/deck/Decky_yomi")
sys.path.insert(0, str(SCRATCH))

from train_yolox_vn import train_model
from eval_yolox_vn import export_and_bench


def main():
    base_items = json.loads(Path("/tmp/yolox_dev/dataset_clean.json").read_text())
    pseudo = json.loads(Path("/tmp/yolox_dev/pseudo_clean.json").read_text())["items"]
    synth_all = json.loads(Path("/tmp/yolox_dev/synth_items.json").read_text())

    # Assert zero franchise/hash leakage before training.
    base_groups = {x["group"] for x in base_items}
    val_groups = {x["group"] for x in base_items if x["fold"] == 4}
    train_groups = {x["group"] for x in base_items if x["fold"] != 4}
    assert not (val_groups & train_groups), f"Cross-fold dev group leak: {val_groups & train_groups}"
    pseudo_groups = {x["group"] for x in pseudo}
    assert not (val_groups & pseudo_groups), f"Val-pseudo group leak: {val_groups & pseudo_groups}"

    val_items = [x for x in base_items if x["train_eligible"] and x["fold"] == 4]
    real_only = base_items + pseudo
    real_train = [x for x in real_only if x["train_eligible"] and x["fold"] != 4]

    # 90/10 real/synthetic ratio for Task 40
    n_synth = max(40, len(real_train) // 9)
    synth_sub = synth_all[:n_synth]

    ds_real = Path("/tmp/yolox_dev/ds_v3_real.json")
    ds_real.write_text(json.dumps(real_only, ensure_ascii=False))

    real_synth = real_only + synth_sub
    ds_synth = Path("/tmp/yolox_dev/ds_v3_synth.json")
    ds_synth.write_text(json.dumps(real_synth, ensure_ascii=False))

    out_real = Path("/tmp/yolox_dev/runs_v3_real")
    out_synth = Path("/tmp/yolox_dev/runs_v3_synth")

    print(f"=== Training v3 Real-Only from pretrained yolox_nano.pth ({len(real_train)} train / {len(val_items)} val) ===")
    train_model(ds_real, out_real, 960, 256, epochs=10, batch_size=8, resume=None)
    res_real = export_and_bench(out_real / "yolox_nano_960x256.pt", 960, 256, val_items, calib_items=real_train)

    print(f"=== Training v3 90/10 Real+Synth + Real FT ({len(real_train)}+{len(synth_sub)} train / {len(val_items)} val) ===")
    train_model(ds_synth, out_synth, 960, 256, epochs=8, batch_size=8, resume=None, real_ft_epochs=2)
    res_synth = export_and_bench(out_synth / "yolox_nano_960x256.pt", 960, 256, val_items, calib_items=real_train)

    summary = {
        "train_counts": {
            "base_real_train": len([x for x in base_items if x["train_eligible"] and x["fold"] != 4]),
            "pseudo_clean": len(pseudo),
            "synth_10pct": len(synth_sub),
            "val_fold4_real": len(val_items),
            "val_groups": len(val_groups),
        },
        "v3_real_only": res_real,
        "v3_synth_reweighted_real_ft": res_synth,
    }
    out_dir = ROOT / "test_runs/task39"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "v3_ablation.json").write_text(json.dumps(summary, indent=2))
    print("V3 ABLATION SUMMARY:", json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()