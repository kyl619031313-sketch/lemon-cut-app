"""轻度美颜：磨皮 + 美白（2026-11-10 用户："小克给软件加轻度美颜功能吧，就是磨皮和美白功能"）。

计划里 "beauty": {"smooth": 0–100, "whiten": 0–100}；没有这一项或两个都是 0 = 原画，一个像素都不动。
旧工程的 plan.json 里没有 beauty，所以旧工程、旧成片不受影响。不做瘦脸、大眼、换脸。

做法（只动脸和脖子的皮肤，其他地方原样）：
1. 哪里是脸：用人脸轨迹 faces.json（faces.py，每秒 5 帧），按时间插值出这一帧的脸框；
   框外扩成"脸 + 脖子"的椭圆区域，边缘羽化。离最近的检测超过 0.25 秒开始减弱，超过 0.6 秒完全不处理
   （认不出脸 = 安全退回原画）。多张脸各自处理，分数 < 0.7 的不算。
2. 哪里是皮肤：区域里再按肤色（YCrCb）挑皮肤，头发、眉毛、眼睛、背景、衣服大多不是肤色，自然排除。
3. 磨皮：保边滤波（双边滤波）后按比例混回去，100% 时最多混 45%；明显的边（睫毛、眉毛、嘴唇轮廓、发丝）
   按梯度扣掉，眼睛那一条再减到 25%，五官不会被磨糊。
4. 美白：皮肤亮度（LAB 的 L）往上提，100% 时最多 +4.5；越亮的地方提得越少，接近过曝的不提（不会把脸冲白）；
   顺手减一点点黄（b 通道 -2.5）。
5. 任何一步出错：这一帧返回原画，只打印一次提示，不让渲染失败。

用法（单独测试）：python beauty.py 帧.png faces.json 时间 磨皮 美白 输出.png
"""
import json
import os
import sys

import cv2
import numpy as np


SMOOTH_MAX = 0.45     # 磨皮 100% 时最多混入 45% 的滤波结果
WHITEN_MAX_L = 4.5    # 美白 100% 时皮肤亮度最多 +4.5（L 是 0–100，约 +11/255）
WHITEN_MAX_B = 2.5    # 美白 100% 时减黄多少（b 通道）
MIN_SCORE = 0.7
HOLD, FADE = 0.25, 0.6   # 离最近一次检测到人脸：0.25 秒内全强度，0.6 秒外不处理
_warned = set()


def level(cfg):
    """计划里的 beauty → (磨皮 0–1, 美白 0–1)。没有 / 非法值都按 0。"""
    if not isinstance(cfg, dict):
        return 0.0, 0.0
    out = []
    for k in ("smooth", "whiten"):
        try:
            v = float(cfg.get(k, 0) or 0)
        except (TypeError, ValueError):
            v = 0.0
        out.append(min(max(v, 0.0), 100.0) / 100.0)
    return tuple(out)


def active(cfg):
    s, w = level(cfg)
    return s > 0 or w > 0


class Faces:
    """faces.json 的人脸轨迹（坐标在 1080x1920 画布上）。scale：画面不是 1080 宽时按比例缩放。"""

    def __init__(self, path=None, track=None, scale=1.0):
        if track is None:
            track = json.load(open(path, encoding="utf-8"))["track"] if path and os.path.exists(path) else []
        self.samples = [(r["t"], [{k: f[k] * scale if k != "score" else f[k] for k in ("x0", "x1", "top", "eyes", "chin", "score")}
                                  for f in r["faces"] if f.get("score", 1) >= MIN_SCORE])
                        for r in track]
        self.samples = [s for s in self.samples if s[1]]
        self.times = np.array([t for t, _ in self.samples]) if self.samples else np.zeros(0)

    def at(self, t):
        """这一帧的脸框列表 [(框, 权重)]；附近没检测到人脸返回 []。"""
        if not len(self.times):
            return []
        i = int(np.searchsorted(self.times, t))
        prev = self.samples[i - 1] if i > 0 else None
        nxt = self.samples[i] if i < len(self.samples) else None
        cands = [s for s in (prev, nxt) if s is not None]
        near = min(cands, key=lambda s: abs(s[0] - t))
        d = abs(near[0] - t)
        if d >= FADE:
            return []
        wgt = 1.0 if d <= HOLD else (FADE - d) / (FADE - HOLD)
        other = (nxt if near is prev else prev)
        out = []
        for f in near[1]:
            box = dict(f)
            if other is not None and abs(other[0] - t) < FADE and other[0] != near[0]:
                cx = (f["x0"] + f["x1"]) / 2
                m = min(other[1], key=lambda g: abs((g["x0"] + g["x1"]) / 2 - cx))
                if abs((m["x0"] + m["x1"]) / 2 - cx) < 0.5 * (f["x1"] - f["x0"]):
                    a = (t - near[0]) / (other[0] - near[0])   # 线性插值，避免脸框一跳一跳
                    box = {k: f[k] + (m[k] - f[k]) * a for k in ("x0", "x1", "top", "eyes", "chin")}
            out.append((box, wgt))
        return out


def _ramp(x, lo, hi):
    return np.clip((x - lo) / (hi - lo), 0, 1)


def _face(out, box, wgt, s, wh):
    H, W = out.shape[:2]
    x0, x1, top, eyes, chin = (box[k] for k in ("x0", "x1", "top", "eyes", "chin"))
    w, fh = x1 - x0, chin - top
    if w < 40 or fh < 40:
        return False
    cx = (x0 + x1) / 2
    X0, X1 = int(max(0, cx - 0.9 * w)), int(min(W, cx + 0.9 * w))
    Y0, Y1 = int(max(0, top - 0.1 * fh)), int(min(H, chin + 0.45 * fh))
    if X1 - X0 < 20 or Y1 - Y0 < 20:
        return False
    crop = out[Y0:Y1, X0:X1]
    ch, cw = crop.shape[:2]
    
    hw_, hh_ = max(8, cw // 2), max(8, ch // 2)
    small = cv2.resize(crop, (hw_, hh_), interpolation=cv2.INTER_AREA)
    sx, sy = hw_ / cw, hh_ / ch
    up = lambda a: cv2.resize(a, (cw, ch), interpolation=cv2.INTER_LINEAR)  # noqa: E731

    # 脸 + 脖子的区域，羽化
    gate = np.zeros((hh_, hw_), np.float32)
    cv2.ellipse(gate, (int((cx - X0) * sx), int(((top + chin) / 2 + 0.05 * fh - Y0) * sy)),
                (int(0.62 * w * sx), int(0.6 * fh * sy)), 0, 0, 360, 1.0, -1)
    cv2.rectangle(gate, (int((cx - 0.38 * w - X0) * sx), int((chin - 0.1 * fh - Y0) * sy)),
                  (int((cx + 0.38 * w - X0) * sx), int((chin + 0.4 * fh - Y0) * sy)), 1.0, -1)
    k = int(w * 0.06) | 1
    gate = cv2.GaussianBlur(gate, (k, k), 0)

    # 肤色
    ycc = cv2.cvtColor(small, cv2.COLOR_RGB2YCrCb).astype(np.float32)
    Y, Cr, Cb = ycc[..., 0], ycc[..., 1], ycc[..., 2]
    skin = _ramp(Cr, 128, 136) * _ramp(-Cr, -180, -172) * _ramp(Cb, 78, 86) * _ramp(-Cb, -138, -130) * _ramp(Y, 40, 60)
    skin = cv2.GaussianBlur(skin, (3, 3), 0)
    m = gate * skin * wgt
    if m.max() < 0.05:
        return False
    res = crop.astype(np.float32)

    if s > 0:
        # 明显的边（睫毛、眉毛、唇线、发丝、镜框）不磨
        g = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY).astype(np.float32)
        mag = cv2.magnitude(cv2.Sobel(g, cv2.CV_32F, 1, 0), cv2.Sobel(g, cv2.CV_32F, 0, 1))
        protect = 1 - _ramp(mag, 40, 110)
        rows = (np.arange(hh_, dtype=np.float32)[:, None] / sy) + Y0
        eye = 1 - 0.75 * np.clip(1.4 - np.abs(rows - eyes) / (0.1 * fh), 0, 1)   # 眼睛那一条只磨 25%
        ms = up(cv2.GaussianBlur(m * protect * eye, (3, 3), 0))
        smooth = up(cv2.bilateralFilter(small, 0, 24, max(2.0, w * 0.01))).astype(np.float32)
        res += (SMOOTH_MAX * s * ms)[..., None] * (smooth - res)

    if wh > 0:
        sm = cv2.resize(res, (hw_, hh_), interpolation=cv2.INTER_AREA)
        lab = cv2.cvtColor(np.clip(sm / 255.0, 0, 1).astype(np.float32), cv2.COLOR_RGB2LAB)
        L = lab[..., 0]
        lift = WHITEN_MAX_L * wh * m * np.clip((100 - L) / 40, 0, 1)   # 越亮提得越少，接近过曝不提
        lab[..., 0] = L + lift
        lab[..., 2] -= WHITEN_MAX_B * wh * m
        res += up(cv2.cvtColor(lab, cv2.COLOR_LAB2RGB) * 255.0 - sm)

    out[Y0:Y1, X0:X1] = np.clip(res + 0.5, 0, 255).astype(np.uint8)
    return True


def apply(frame, cfg, faces, t):
    """frame：RGB uint8（H×W×3）。返回处理后的新数组；不处理时原样返回同一个数组。"""
    s, wh = level(cfg)
    if (s <= 0 and wh <= 0) or faces is None:
        return frame
    try:
        boxes = faces.at(t)
        if not boxes:
            return frame
        out = frame.copy()
        done = False
        for box, wgt in boxes:
            done |= _face(out, box, wgt, s, wh)
        return out if done else frame
    except Exception as e:  # noqa: BLE001  美颜出错不能让整条渲染失败：这一帧用原画
        msg = f"{type(e).__name__}: {e}"
        if msg not in _warned:
            _warned.add(msg)
            print(f"[美颜] 出错，这一帧用原画：{msg}", flush=True)
        return frame


def face_crop_box(faces, t, W, H):
    """对比图用：这一帧主要那张脸外扩后的范围 (x0, y0, x1, y1)；没有脸返回 None。"""
    boxes = faces.at(t) if faces else []
    if not boxes:
        return None
    b = max(boxes, key=lambda x: x[0]["x1"] - x[0]["x0"])[0]
    w, fh = b["x1"] - b["x0"], b["chin"] - b["top"]
    cx, cy = (b["x0"] + b["x1"]) / 2, (b["top"] + b["chin"]) / 2 + 0.1 * fh
    half = max(w * 0.95, fh * 0.75)
    return (int(max(0, cx - half)), int(max(0, cy - half * 1.15)), int(min(W, cx + half)), int(min(H, cy + half * 1.15)))


if __name__ == "__main__":
    img = cv2.cvtColor(cv2.imread(sys.argv[1]), cv2.COLOR_BGR2RGB)
    res = apply(img, {"smooth": float(sys.argv[4]), "whiten": float(sys.argv[5])}, Faces(sys.argv[2]), float(sys.argv[3]))
    cv2.imwrite(sys.argv[6], cv2.cvtColor(res, cv2.COLOR_RGB2BGR))
