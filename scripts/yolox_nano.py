"""Apache-2.0 YOLOX-Nano (depth=0.33, width=0.25, depthwise=True) architecture & ONNX helpers."""
from pathlib import Path

import cv2
import numpy as np
import torch
import torch.nn as nn

CLASSES = ("speaker_name", "dialogue_text", "choice_or_ui")
PINNED_960X256_FP32_SHA256 = "3375f255d575372ef2537bbf72bbca7e6fae332e9e070ff443a67fb44ec80683"
PINNED_PRETRAINED_SHA256 = "cd28f55fbbc1829f99d9ac9b38a16d259a22889739c8728ea877610201feff7b"


class SiLU(nn.Module):
    def forward(self, x):
        return x * torch.sigmoid(x)


class BaseConv(nn.Module):
    def __init__(self, in_c, out_c, ksize, stride=1, groups=1):
        super().__init__()
        pad = (ksize - 1) // 2
        self.conv = nn.Conv2d(in_c, out_c, ksize, stride, pad, groups=groups, bias=False)
        self.bn = nn.BatchNorm2d(out_c)
        self.act = SiLU()

    def forward(self, x):
        return self.act(self.bn(self.conv(x)))


class DWConv(nn.Module):
    def __init__(self, in_c, out_c, ksize, stride=1):
        super().__init__()
        self.dconv = BaseConv(in_c, in_c, ksize=ksize, stride=stride, groups=in_c)
        self.pconv = BaseConv(in_c, out_c, ksize=1, stride=1, groups=1)

    def forward(self, x):
        return self.pconv(self.dconv(x))


class Bottleneck(nn.Module):
    def __init__(self, in_c, out_c, shortcut=True, expansion=0.5, depthwise=False):
        super().__init__()
        hidden = int(out_c * expansion)
        conv = DWConv if depthwise else BaseConv
        self.conv1 = BaseConv(in_c, hidden, 1, stride=1)
        self.conv2 = conv(hidden, out_c, 3, stride=1)
        self.use_add = shortcut and in_c == out_c

    def forward(self, x):
        y = self.conv2(self.conv1(x))
        return x + y if self.use_add else y


class CSPLayer(nn.Module):
    def __init__(self, in_c, out_c, n=1, shortcut=True, expansion=0.5, depthwise=False):
        super().__init__()
        hidden = int(out_c * expansion)
        self.conv1 = BaseConv(in_c, hidden, 1, stride=1)
        self.conv2 = BaseConv(in_c, hidden, 1, stride=1)
        self.conv3 = BaseConv(2 * hidden, out_c, 1, stride=1)
        self.m = nn.Sequential(*[Bottleneck(hidden, hidden, shortcut, 1.0, depthwise) for _ in range(n)])

    def forward(self, x):
        return self.conv3(torch.cat((self.m(self.conv1(x)), self.conv2(x)), dim=1))


class SPPBottleneck(nn.Module):
    def __init__(self, in_c, out_c, kernels=(5, 9, 13)):
        super().__init__()
        hidden = in_c // 2
        self.conv1 = BaseConv(in_c, hidden, 1, stride=1)
        self.m = nn.ModuleList([nn.MaxPool2d(k, stride=1, padding=k // 2) for k in kernels])
        self.conv2 = BaseConv(hidden * (len(kernels) + 1), out_c, 1, stride=1)

    def forward(self, x):
        x = self.conv1(x)
        return self.conv2(torch.cat([x] + [m(x) for m in self.m], dim=1))


class Focus(nn.Module):
    def __init__(self, in_c, out_c, ksize=3):
        super().__init__()
        self.conv = BaseConv(in_c * 4, out_c, ksize, stride=1)

    def forward(self, x):
        return self.conv(torch.cat([x[..., ::2, ::2], x[..., 1::2, ::2], x[..., ::2, 1::2], x[..., 1::2, 1::2]], dim=1))


class CSPDarknet(nn.Module):
    def __init__(self, dep_mul=0.33, wid_mul=0.25, depthwise=True):
        super().__init__()
        conv = DWConv if depthwise else BaseConv
        base_c = int(wid_mul * 64)
        base_d = max(round(dep_mul * 3), 1)
        self.stem = Focus(3, base_c, ksize=3)
        self.dark2 = nn.Sequential(conv(base_c, base_c * 2, 3, 2), CSPLayer(base_c * 2, base_c * 2, n=base_d, depthwise=depthwise))
        self.dark3 = nn.Sequential(conv(base_c * 2, base_c * 4, 3, 2), CSPLayer(base_c * 4, base_c * 4, n=base_d * 3, depthwise=depthwise))
        self.dark4 = nn.Sequential(conv(base_c * 4, base_c * 8, 3, 2), CSPLayer(base_c * 8, base_c * 8, n=base_d * 3, depthwise=depthwise))
        self.dark5 = nn.Sequential(
            conv(base_c * 8, base_c * 16, 3, 2),
            SPPBottleneck(base_c * 16, base_c * 16),
            CSPLayer(base_c * 16, base_c * 16, n=base_d, shortcut=False, depthwise=depthwise),
        )

    def forward(self, x):
        x = self.dark2(self.stem(x))
        c3 = self.dark3(x)
        c4 = self.dark4(c3)
        c5 = self.dark5(c4)
        return c3, c4, c5


class YOLOPAFPN(nn.Module):
    def __init__(self, depth=0.33, width=0.25, depthwise=True):
        super().__init__()
        self.backbone = CSPDarknet(depth, width, depthwise=depthwise)
        in_c = [int(256 * width), int(512 * width), int(1024 * width)]
        conv = DWConv if depthwise else BaseConv
        self.upsample = nn.Upsample(scale_factor=2, mode="nearest")
        self.lateral_conv0 = BaseConv(in_c[2], in_c[1], 1, 1)
        self.C3_p4 = CSPLayer(2 * in_c[1], in_c[1], round(3 * depth), False, depthwise=depthwise)
        self.reduce_conv1 = BaseConv(in_c[1], in_c[0], 1, 1)
        self.C3_p3 = CSPLayer(2 * in_c[0], in_c[0], round(3 * depth), False, depthwise=depthwise)
        self.bu_conv2 = conv(in_c[0], in_c[0], 3, 2)
        self.C3_n3 = CSPLayer(2 * in_c[0], in_c[1], round(3 * depth), False, depthwise=depthwise)
        self.bu_conv1 = conv(in_c[1], in_c[1], 3, 2)
        self.C3_n4 = CSPLayer(2 * in_c[1], in_c[2], round(3 * depth), False, depthwise=depthwise)

    def forward(self, x):
        c3, c4, c5 = self.backbone(x)
        fpn_out0 = self.lateral_conv0(c5)
        p4 = self.C3_p4(torch.cat([self.upsample(fpn_out0), c4], dim=1))
        fpn_out1 = self.reduce_conv1(p4)
        p3 = self.C3_p3(torch.cat([self.upsample(fpn_out1), c3], dim=1))
        n3 = self.C3_n3(torch.cat([self.bu_conv2(p3), fpn_out1], dim=1))
        n4 = self.C3_n4(torch.cat([self.bu_conv1(n3), fpn_out0], dim=1))
        return p3, n3, n4


class YOLOXHead(nn.Module):
    def __init__(self, num_classes=3, width=0.25, depthwise=True):
        super().__init__()
        in_c = [int(256 * width), int(512 * width), int(1024 * width)]
        mid = int(256 * width)
        conv = DWConv if depthwise else BaseConv
        self.stems = nn.ModuleList([BaseConv(c, mid, 1, 1) for c in in_c])
        self.cls_convs = nn.ModuleList([nn.Sequential(conv(mid, mid, 3, 1), conv(mid, mid, 3, 1)) for _ in in_c])
        self.reg_convs = nn.ModuleList([nn.Sequential(conv(mid, mid, 3, 1), conv(mid, mid, 3, 1)) for _ in in_c])
        self.cls_preds = nn.ModuleList([nn.Conv2d(mid, num_classes, 1, 1, 0) for _ in in_c])
        self.reg_preds = nn.ModuleList([nn.Conv2d(mid, 4, 1, 1, 0) for _ in in_c])
        self.obj_preds = nn.ModuleList([nn.Conv2d(mid, 1, 1, 1, 0) for _ in in_c])

    def forward(self, feats):
        outputs = []
        for k, x in enumerate(feats):
            x = self.stems[k](x)
            cls_out = self.cls_preds[k](self.cls_convs[k](x))
            reg_feat = self.reg_convs[k](x)
            reg_out = self.reg_preds[k](reg_feat)
            obj_out = self.obj_preds[k](reg_feat)
            out = torch.cat([reg_out, obj_out.sigmoid(), cls_out.sigmoid()], dim=1)
            outputs.append(out.flatten(start_dim=2).permute(0, 2, 1))
        return torch.cat(outputs, dim=1)


class YOLOXNano(nn.Module):
    def __init__(self, num_classes=3):
        super().__init__()
        self.backbone = YOLOPAFPN(0.33, 0.25, depthwise=True)
        self.head = YOLOXHead(num_classes=num_classes, width=0.25, depthwise=True)

    def forward(self, x):
        return self.head(self.backbone(x))


def letterbox_crop(bgr, boxes_xyxy, target_w, target_h, jitter=False, rng=None):
    """Resize BGR crop preserving aspect ratio with gray(114) padding."""
    h, w = bgr.shape[:2]
    scale = min(target_w / w, target_h / h)
    if jitter and rng is not None:
        scale *= rng.uniform(0.88, 1.12)
    nw = max(1, min(target_w, round(w * scale)))
    nh = max(1, min(target_h, round(h * scale)))
    resized = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
    if jitter and rng is not None:
        alpha = rng.uniform(0.75, 1.25)
        beta = rng.uniform(-24, 24)
        resized = np.clip(resized.astype(np.float32) * alpha + beta, 0, 255).astype(np.uint8)
        if rng.random() < 0.70:
            hsv = cv2.cvtColor(resized, cv2.COLOR_BGR2HSV).astype(np.int16)
            hsv[..., 0] = (hsv[..., 0] + rng.randint(-12, 12)) % 180
            hsv[..., 1] = np.clip(hsv[..., 1] * rng.uniform(0.70, 1.35), 0, 255)
            hsv[..., 2] = np.clip(hsv[..., 2] * rng.uniform(0.80, 1.20), 0, 255)
            resized = cv2.cvtColor(hsv.astype(np.uint8), cv2.COLOR_HSV2BGR)
        if rng.random() < 0.2:
            resized = cv2.GaussianBlur(resized, (3, 3), 0)

    max_dx = target_w - nw
    max_dy = target_h - nh
    dx = rng.randint(0, max_dx) if (jitter and rng is not None and max_dx > 0) else 0
    dy = rng.randint(0, max_dy) if (jitter and rng is not None and max_dy > 0) else 0

    canvas = np.full((target_h, target_w, 3), 114, dtype=np.uint8)
    canvas[dy : dy + nh, dx : dx + nw] = resized

    sx, sy = nw / w, nh / h
    out_boxes = []
    for cls_id, x1, y1, x2, y2 in boxes_xyxy:
        bx1 = max(0.0, min(float(target_w), x1 * sx + dx))
        by1 = max(0.0, min(float(target_h), y1 * sy + dy))
        bx2 = max(0.0, min(float(target_w), x2 * sx + dx))
        by2 = max(0.0, min(float(target_h), y2 * sy + dy))
        if bx2 - bx1 >= 3.0 and by2 - by1 >= 3.0:
            out_boxes.append([cls_id, (bx1 + bx2) * 0.5, (by1 + by2) * 0.5, bx2 - bx1, by2 - by1])
    img_chw = canvas.transpose(2, 0, 1).astype(np.float32)
    return img_chw, np.array(out_boxes, dtype=np.float32).reshape(-1, 5), (sx, sy, dx, dy)


def decode_predictions(raw_out, target_w, target_h, conf_thresh=0.25, nms_thresh=0.45):
    """Decode ONNX / eval YOLOXNano output (1, A, 5+C) into [(cls, score, x1, y1, x2, y2)]."""
    strides = [8, 16, 32]
    grids, expanded_st = [], []
    for s in strides:
        gh, gw = target_h // s, target_w // s
        yv, xv = np.meshgrid(np.arange(gh), np.arange(gw), indexing="ij")
        g = np.stack((xv, yv), axis=2).reshape(-1, 2).astype(np.float32)
        grids.append(g)
        expanded_st.append(np.full((len(g), 1), float(s), dtype=np.float32))
    grid = np.concatenate(grids, axis=0)
    st = np.concatenate(expanded_st, axis=0)

    pred = raw_out[0]
    cx = (pred[:, 0:1] + grid[:, 0:1]) * st
    cy = (pred[:, 1:2] + grid[:, 1:2]) * st
    bw = np.exp(np.clip(pred[:, 2:3], -10, 10)) * st
    bh = np.exp(np.clip(pred[:, 3:4], -10, 10)) * st
    obj = pred[:, 4:5]
    cls_probs = pred[:, 5:]
    scores = obj * cls_probs
    cls_ids = scores.argmax(axis=1)
    cls_scores = scores[np.arange(len(scores)), cls_ids]
    keep = cls_scores >= conf_thresh
    if not np.any(keep):
        return []
    cx, cy, bw, bh = cx[keep, 0], cy[keep, 0], bw[keep, 0], bh[keep, 0]
    cls_ids, cls_scores = cls_ids[keep], cls_scores[keep]
    boxes_xyxy = np.stack([cx - 0.5 * bw, cy - 0.5 * bh, cx + 0.5 * bw, cy + 0.5 * bh], axis=1)

    final = []
    for c in range(cls_probs.shape[1]):
        m = cls_ids == c
        if not np.any(m):
            continue
        b_c = boxes_xyxy[m]
        s_c = cls_scores[m]
        idxs = cv2.dnn.NMSBoxes(
            np.stack([b_c[:, 0], b_c[:, 1], b_c[:, 2] - b_c[:, 0], b_c[:, 3] - b_c[:, 1]], axis=1).tolist(),
            s_c.tolist(),
            conf_thresh,
            nms_thresh,
        )
        if len(idxs) > 0:
            for i in np.array(idxs).reshape(-1):
                final.append((int(c), float(s_c[i]), *b_c[i].tolist()))
    return final
