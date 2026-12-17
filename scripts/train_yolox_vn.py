"""Train & evaluate YOLOX-Nano on game-grouped Bottom-40% Japanese VN dev frames."""
import argparse
import copy
import json
import math
import random
import sys
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

sys.path.insert(0, str(Path(__file__).resolve().parent))
from yolox_nano import YOLOXNano, decode_predictions, letterbox_crop


def raw_head_forward(model, x):
    """Run YOLOXNano returning predicted cx,cy,w,h and raw logits + anchor grids."""
    feats = model.backbone(x)
    regs, objs, clss, x_shifts, y_shifts, strides_list = [], [], [], [], [], []
    device = x.device
    for k, (feat, stride) in enumerate(zip(feats, (8, 16, 32))):
        feat = model.head.stems[k](feat)
        cls_out = model.head.cls_preds[k](model.head.cls_convs[k](feat))
        reg_feat = model.head.reg_convs[k](feat)
        reg_out = model.head.reg_preds[k](reg_feat)
        obj_out = model.head.obj_preds[k](reg_feat)
        _, _, H, W = reg_out.shape
        yv, xv = torch.meshgrid(torch.arange(H, device=device), torch.arange(W, device=device), indexing="ij")
        grid = torch.stack((xv, yv), 2).reshape(1, -1, 2).float()
        x_shifts.append(grid[..., 0])
        y_shifts.append(grid[..., 1])
        strides_list.append(torch.full((1, H * W), float(stride), device=device))
        regs.append(reg_out.flatten(2).permute(0, 2, 1))
        objs.append(obj_out.flatten(2).permute(0, 2, 1))
        clss.append(cls_out.flatten(2).permute(0, 2, 1))

    reg_cat = torch.cat(regs, dim=1)
    obj_cat = torch.cat(objs, dim=1)
    cls_cat = torch.cat(clss, dim=1)
    xs = torch.cat(x_shifts, dim=1)
    ys = torch.cat(y_shifts, dim=1)
    st = torch.cat(strides_list, dim=1)
    cx = (reg_cat[..., 0] + xs) * st
    cy = (reg_cat[..., 1] + ys) * st
    bw = torch.exp(reg_cat[..., 2].clamp(-10, 10)) * st
    bh = torch.exp(reg_cat[..., 3].clamp(-10, 10)) * st
    return torch.stack([cx, cy, bw, bh], dim=-1), obj_cat, cls_cat, (xs + 0.5) * st, (ys + 0.5) * st, st


def box_iou_cxcywh(a, b):
    ax1, ay1 = a[:, 0:1] - 0.5 * a[:, 2:3], a[:, 1:2] - 0.5 * a[:, 3:4]
    ax2, ay2 = a[:, 0:1] + 0.5 * a[:, 2:3], a[:, 1:2] + 0.5 * a[:, 3:4]
    bx1, by1 = b[:, 0:1].T - 0.5 * b[:, 2:3].T, b[:, 1:2].T - 0.5 * b[:, 3:4].T
    bx2, by2 = b[:, 0:1].T + 0.5 * b[:, 2:3].T, b[:, 1:2].T + 0.5 * b[:, 3:4].T
    ix1, iy1 = torch.maximum(ax1, bx1), torch.maximum(ay1, by1)
    ix2, iy2 = torch.minimum(ax2, bx2), torch.minimum(ay2, by2)
    inter = (ix2 - ix1).clamp(min=0) * (iy2 - iy1).clamp(min=0)
    area_a = (a[:, 2:3] * a[:, 3:4]).clamp(min=1e-6)
    area_b = (b[:, 2:3].T * b[:, 3:4].T).clamp(min=1e-6)
    return inter / (area_a + area_b - inter + 1e-6)


def compute_yolox_loss(pred_boxes, obj_logits, cls_logits, anchors_x, anchors_y, strides, targets, num_classes=3, fg_weights=None):
    B, A, _ = pred_boxes.shape
    device = pred_boxes.device
    ax, ay, st = anchors_x[0], anchors_y[0], strides[0]
    fg_masks, cls_targets, reg_targets, obj_targets, fg_loss_weights = [], [], [], [], []
    num_fg = 0

    for b in range(B):
        gt = targets[b]
        obj_t = torch.zeros((A, 1), device=device)
        if gt.numel() == 0:
            fg_masks.append(torch.zeros(A, dtype=torch.bool, device=device))
            obj_targets.append(obj_t)
            continue
        gt_cls, gt_box = gt[:, 0].long(), gt[:, 1:5]
        G = gt_box.shape[0]
        gx1, gy1 = gt_box[:, 0:1] - 0.5 * gt_box[:, 2:3], gt_box[:, 1:2] - 0.5 * gt_box[:, 3:4]
        gx2, gy2 = gt_box[:, 0:1] + 0.5 * gt_box[:, 2:3], gt_box[:, 1:2] + 0.5 * gt_box[:, 3:4]
        in_box = (ax[None, :] > gx1) & (ax[None, :] < gx2) & (ay[None, :] > gy1) & (ay[None, :] < gy2)
        c_rad = 2.5 * st[None, :]
        in_center = ((ax[None, :] > gt_box[:, 0:1] - c_rad) & (ax[None, :] < gt_box[:, 0:1] + c_rad)
                     & (ay[None, :] > gt_box[:, 1:2] - c_rad) & (ay[None, :] < gt_box[:, 1:2] + c_rad))
        cand_mask = (in_box | in_center).any(dim=0)
        if not cand_mask.any():
            fg_masks.append(torch.zeros(A, dtype=torch.bool, device=device))
            obj_targets.append(obj_t)
            continue
        is_in_both = in_box[:, cand_mask] & in_center[:, cand_mask]
        p_box_cand = pred_boxes[b, cand_mask].detach()
        pair_iou = box_iou_cxcywh(gt_box, p_box_cand)
        iou_cost = -torch.log(pair_iou + 1e-8)
        with torch.no_grad():
            gt_onehot = F.one_hot(gt_cls, num_classes).float()[:, None, :].expand(G, p_box_cand.shape[0], num_classes)
            cls_sig = (torch.sigmoid(cls_logits[b, cand_mask].detach()) * torch.sigmoid(obj_logits[b, cand_mask].detach())).sqrt().clamp(1e-5, 1 - 1e-5)
            cls_cost = F.binary_cross_entropy(cls_sig[None, :, :].expand(G, -1, -1), gt_onehot, reduction="none").sum(-1)
        cost = cls_cost + 3.0 * iou_cost + 1e5 * (~is_in_both).float()
        C = cand_mask.sum().item()
        matching = torch.zeros((G, C), dtype=torch.bool, device=device)
        top_ious, _ = torch.topk(pair_iou, k=min(10, C), dim=1)
        dyn_ks = torch.clamp(top_ious.sum(dim=1).int(), min=1)
        for g in range(G):
            _, top_idx = torch.topk(cost[g], k=min(int(dyn_ks[g].item()), C), largest=False)
            matching[g, top_idx] = True
        anchor_matches = matching.sum(dim=0)
        if (anchor_matches > 1).any():
            amb = anchor_matches > 1
            best_g = cost[:, amb].argmin(dim=0)
            matching[:, amb] = False
            matching[best_g, amb] = True
        fg_cand = matching.any(dim=0)
        fg_full = torch.zeros(A, dtype=torch.bool, device=device)
        fg_full[cand_mask] = fg_cand
        fg_masks.append(fg_full)
        if fg_cand.any():
            matched_gt = matching[:, fg_cand].float().argmax(dim=0)
            fg_ious = (pair_iou * matching.float()).sum(dim=0)[fg_cand]
            obj_t[fg_full, 0] = 1.0
            m_cls = gt_cls[matched_gt]
            cls_targets.append(F.one_hot(m_cls, num_classes).float() * fg_ious[:, None].clamp(min=0.05))
            reg_targets.append(gt_box[matched_gt])
            if fg_weights is not None and b < len(fg_weights):
                cw = torch.tensor(fg_weights[b], device=device, dtype=torch.float32)
                fg_loss_weights.append(cw[m_cls])
            else:
                fg_loss_weights.append(torch.ones_like(m_cls, dtype=torch.float32))
            num_fg += int(fg_cand.sum().item())
        obj_targets.append(obj_t)

    num_fg = max(1, num_fg)
    loss_obj = F.binary_cross_entropy_with_logits(obj_logits.reshape(-1, 1), torch.cat(obj_targets, dim=0), reduction="sum") / num_fg
    if not reg_targets:
        return loss_obj, (0.0, float(loss_obj.item()), 0.0)
    fg_mask_all = torch.cat(fg_masks, dim=0)
    pred_fg = pred_boxes.reshape(-1, 4)[fg_mask_all]
    reg_t_all = torch.cat(reg_targets, dim=0)
    w_all = torch.cat(fg_loss_weights, dim=0)
    px1, py1, px2, py2 = pred_fg[:, 0] - 0.5 * pred_fg[:, 2], pred_fg[:, 1] - 0.5 * pred_fg[:, 3], pred_fg[:, 0] + 0.5 * pred_fg[:, 2], pred_fg[:, 1] + 0.5 * pred_fg[:, 3]
    gx1, gy1, gx2, gy2 = reg_t_all[:, 0] - 0.5 * reg_t_all[:, 2], reg_t_all[:, 1] - 0.5 * reg_t_all[:, 3], reg_t_all[:, 0] + 0.5 * reg_t_all[:, 2], reg_t_all[:, 1] + 0.5 * reg_t_all[:, 3]
    inter = (torch.minimum(px2, gx2) - torch.maximum(px1, gx1)).clamp(min=0) * (torch.minimum(py2, gy2) - torch.maximum(py1, gy1)).clamp(min=0)
    union = (pred_fg[:, 2] * pred_fg[:, 3]).clamp(min=1e-6) + (reg_t_all[:, 2] * reg_t_all[:, 3]).clamp(min=1e-6) - inter + 1e-6
    loss_iou = ((1.0 - (inter / union) ** 2) * w_all).sum() / num_fg
    cls_bce = F.binary_cross_entropy_with_logits(cls_logits.reshape(-1, num_classes)[fg_mask_all], torch.cat(cls_targets, dim=0), reduction="none").mean(dim=1) * num_classes
    loss_cls = (cls_bce * w_all).sum() / num_fg
    return 5.0 * loss_iou + loss_obj + loss_cls, (float(loss_iou.item()), float(loss_obj.item()), float(loss_cls.item()))


def eval_ap50(infer_fn, val_items, target_w, target_h, conf_thresh=0.05):
    recs = {0: [], 1: [], 2: []}
    npos = {0: 0, 1: 0, 2: 0}
    for item in val_items:
        bgr = cv2.imread(item["path"])[item["crop_y0"] :]
        arr, gt_cxcywh, _ = letterbox_crop(bgr, item["crop_boxes"], target_w, target_h, jitter=False)
        preds = decode_predictions(infer_fn(arr[None]), target_w, target_h, conf_thresh=conf_thresh, nms_thresh=0.50)
        gt_by_cls = {0: [], 1: [], 2: []}
        for row in gt_cxcywh:
            c = int(row[0])
            cx, cy, w, h = row[1:]
            gt_by_cls[c].append([cx - 0.5 * w, cy - 0.5 * h, cx + 0.5 * w, cy + 0.5 * h])
            npos[c] += 1
        for c in (0, 1, 2):
            cpreds = sorted([p for p in preds if p[0] == c], key=lambda x: -x[1])
            gts = gt_by_cls[c]
            used = [False] * len(gts)
            for _, score, x1, y1, x2, y2 in cpreds:
                best_iou, best_j = 0.0, -1
                for j, (gx1, gy1, gx2, gy2) in enumerate(gts):
                    inter = max(0.0, min(x2, gx2) - max(x1, gx1)) * max(0.0, min(y2, gy2) - max(y1, gy1))
                    ua = max(1e-6, (x2 - x1) * (y2 - y1) + (gx2 - gx1) * (gy2 - gy1) - inter)
                    if inter / ua > best_iou:
                        best_iou, best_j = inter / ua, j
                if best_iou >= 0.5 and best_j >= 0 and not used[best_j]:
                    used[best_j] = True
                    recs[c].append((score, 1))
                else:
                    recs[c].append((score, 0))
    aps = {}
    for c in (0, 1, 2):
        if npos[c] == 0:
            aps[c] = 0.0
            continue
        arr = sorted(recs[c], key=lambda x: -x[0])
        tp = np.cumsum([x[1] for x in arr])
        fp = np.cumsum([1 - x[1] for x in arr])
        rec, prec = tp / npos[c], tp / np.maximum(1, tp + fp)
        aps[c] = round(float(sum((prec[rec >= r].max() if np.any(rec >= r) else 0.0) for r in np.linspace(0, 1, 101)) / 101.0) * 100.0, 2)
    return aps, npos


def _resolve_item_paths(items: list, base_dir: Path) -> list:
    out = []
    for it in items:
        p = Path(it["path"])
        if not p.is_file():
            rel = base_dir / it["path"]
            if rel.is_file():
                it = dict(it, path=str(rel))
        out.append(it)
    return out


def train_model(dataset_path: Path, out_dir: Path, target_w: int, target_h: int, epochs: int, batch_size: int,
                resume: Path | None = None, real_ft_epochs: int = 0, device_name: str = "auto",
                weights_path: Path | None = None, cache_ram: bool = False, export_onnx: bool = False):
    if device_name == "auto":
        dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    else:
        dev = torch.device(device_name)
    if dev.type == "cpu":
        torch.set_num_threads(min(6, torch.get_num_threads() if torch.get_num_threads() > 4 else 6))
    items = [x for x in _resolve_item_paths(json.loads(dataset_path.read_text()), dataset_path.parent) if x["train_eligible"]]
    train_items = [x for x in items if x["fold"] != 4]
    val_items = [x for x in items if x["fold"] == 4]
    print(f"[{target_w}x{target_h}] device={dev} train={len(train_items)} val={len(val_items)} epochs={epochs}+{real_ft_epochs}ft resume={resume}")

    crop_cache = {}
    if cache_ram:
        for x in items:
            key = (x["path"], int(x.get("crop_y0", 0)))
            if key not in crop_cache:
                img = cv2.imread(x["path"])
                if img is not None:
                    crop_cache[key] = img[key[1] :]
        print(f"Cached {len(crop_cache)} crops in RAM", flush=True)

    def read_crop(it):
        key = (it["path"], int(it.get("crop_y0", 0)))
        if key in crop_cache:
            return crop_cache[key]
        return cv2.imread(it["path"])[key[1] :]

    model = YOLOXNano(num_classes=3)
    if resume and resume.is_file():
        model.load_state_dict(torch.load(resume, map_location="cpu", weights_only=True))
    else:
        w_file = weights_path or (Path.home() / ".cache/decky-yomi-bench/yolox/yolox_nano.pth")
        ckpt = torch.load(w_file, map_location="cpu", weights_only=False)
        model.load_state_dict({k: v for k, v in ckpt["model"].items() if not k.startswith("head.cls_preds.")}, strict=False)
        for m in model.head.cls_preds:
            nn.init.constant_(m.bias, -4.6)
        for m in model.head.obj_preds:
            nn.init.constant_(m.bias, -4.6)

    model = model.to(dev)
    ema = copy.deepcopy(model).eval()
    for p in ema.parameters():
        p.requires_grad_(False)

    bb_base = 4e-4 if resume else 8e-4
    hd_base = 1.2e-3 if resume else 2.5e-3
    bb_params = [p for n, p in model.named_parameters() if n.startswith("backbone.backbone.")]
    head_params = [p for n, p in model.named_parameters() if not n.startswith("backbone.backbone.")]
    opt = torch.optim.AdamW([{"params": bb_params, "lr": bb_base}, {"params": head_params, "lr": hd_base}], weight_decay=5e-4)

    rng = random.Random(7 if not resume else 19)
    best_ap0, best_state, log, step = -1.0, None, [], 0
    out_dir.mkdir(parents=True, exist_ok=True)

    total_epochs = epochs + max(0, real_ft_epochs)
    eval_epochs = {1, 3, 6, 9, 12, 15, 18, epochs, total_epochs}
    for ep in range(1, total_epochs + 1):
        model.train()
        if ep > epochs:
            order = [i for i, x in enumerate(train_items) if x.get("source") not in ("synth_vn", "translucent")]
        else:
            order = list(range(len(train_items)))
        rng.shuffle(order)
        lr_mult = 0.08 + 0.92 * 0.5 * (1.0 + math.cos(math.pi * (ep - 1) / max(1, total_epochs)))
        opt.param_groups[0]["lr"] = bb_base * lr_mult
        opt.param_groups[1]["lr"] = hd_base * lr_mult
        losses, t0 = [], perf_counter()
        for start in range(0, len(order), batch_size):
            step += 1
            imgs, tboxes, bweights = [], [], []
            for idx in order[start : start + batch_size]:
                it = train_items[idx]
                bgr = read_crop(it)
                rgb, gt, _ = letterbox_crop(bgr, it["crop_boxes"], target_w, target_h, jitter=(ep <= total_epochs - 2), rng=rng)
                imgs.append(rgb)
                tboxes.append(torch.from_numpy(gt).to(dev))
                bweights.append([1.0, 0.25, 0.25] if it.get("source") in ("synth_vn", "translucent") else [1.0, 1.0, 1.0])
            x = torch.from_numpy(np.stack(imgs, axis=0)).to(dev)
            opt.zero_grad()
            pboxes, olog, clog, ax, ay, st = raw_head_forward(model, x)
            loss, (liou, lobj, lcls) = compute_yolox_loss(pboxes, olog, clog, ax, ay, st, tboxes, fg_weights=bweights)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 10.0)
            opt.step()
            losses.append((float(loss.item()), liou, lobj, lcls))
            d = 0.985 * (1.0 - math.exp(-step / 80.0))
            with torch.no_grad():
                for ep_p, m_p in zip(ema.parameters(), model.parameters()):
                    ep_p.mul_(d).add_(m_p, alpha=1.0 - d)
                for ep_b, m_b in zip(ema.buffers(), model.buffers()):
                    ep_b.copy_(m_b)

        mean_loss = np.mean(losses, axis=0)
        msg = f"ep={ep:02d}/{total_epochs} dt={perf_counter()-t0:.1f}s loss={mean_loss[0]:.3f}"
        if ep in eval_epochs or ep >= max(1, total_epochs - 1):
            with torch.no_grad():
                aps, npos = eval_ap50(lambda arr: ema(torch.from_numpy(arr).to(dev)).cpu().numpy(), val_items, target_w, target_h)
            msg += f" | val AP50={aps}"
            combo = 0.55 * aps[0] + 0.25 * aps[1] + 0.20 * aps[2]
            if combo >= best_ap0:
                best_ap0 = combo
                best_state = {k: v.detach().cpu().clone() for k, v in ema.state_dict().items()}
            log.append({"epoch": ep, "loss": round(float(mean_loss[0]), 4), "aps": aps, "npos": npos})
        print(msg, flush=True)

    torch.save({k: v.detach().cpu() for k, v in ema.state_dict().items()}, out_dir / f"yolox_nano_{target_w}x{target_h}_last.pt")
    if best_state is not None:
        ema.load_state_dict({k: v.to(dev) for k, v in best_state.items()})
    cpu_ema = ema.cpu().eval()
    pt_out = out_dir / f"yolox_nano_{target_w}x{target_h}.pt"
    torch.save(cpu_ema.state_dict(), pt_out)
    (out_dir / f"train_log_{target_w}x{target_h}.json").write_text(json.dumps(log, indent=2))
    print(f"Saved best ({target_w}x{target_h}) weighted AP@50={best_ap0:.2f}")
    if export_onnx:
        onnx_path = out_dir / f"yolox_nano_{target_w}x{target_h}_fp32.onnx"
        torch.onnx.export(cpu_ema, torch.randn(1, 3, target_h, target_w), str(onnx_path),
                          opset_version=17, input_names=["images"], output_names=["output"], dynamo=False)
        print(f"Exported ONNX: {onnx_path} ({onnx_path.stat().st_size} B)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", type=Path, default=Path("/tmp/yolox_dev/dataset.json"))
    ap.add_argument("--out", type=Path, default=Path("/tmp/yolox_dev/runs"))
    ap.add_argument("--w", type=int, default=960)
    ap.add_argument("--h", type=int, default=256)
    ap.add_argument("--epochs", type=int, default=15)
    ap.add_argument("--real-ft", type=int, default=0)
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--resume", type=Path, default=None)
    ap.add_argument("--weights", type=Path, default=None)
    ap.add_argument("--device", default="auto")
    ap.add_argument("--cache-ram", action="store_true")
    ap.add_argument("--export-onnx", action="store_true")
    args = ap.parse_args()
    train_model(args.dataset, args.out, args.w, args.h, args.epochs, args.batch, args.resume,
                real_ft_epochs=args.real_ft, device_name=args.device, weights_path=args.weights,
                cache_ram=args.cache_ram, export_onnx=args.export_onnx)
