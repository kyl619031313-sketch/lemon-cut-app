"""按效果计划渲染口播视频。

用法：python render.py 计划.json 输出.mp4 [--start 秒] [--dur 秒]

计划格式（时间都是计划里 video 的秒数）：
{
  "video": "cut-v1.mp4",
  "faces": "faces-v1.json",          # 可选，人脸轨迹（faces.py 生成），用于避让
  "title": {"text": "...", "color": "white", "s": 0, "e": 999, "cy": 300},
  "subtitle_cy": 1100,
  "subtitles": [{"s": 0.0, "e": 1.2, "text": "..."}],
  "keywords": [
    {"s": 3.0, "e": 4.5, "style": "two_lines", "lead": "...", "key": "...", "accent": "orange"},
    {"s": 5.0, "e": 6.0, "style": "inline", "parts": [["白字", false], ["关键词", true]]}
  ],
  "zooms": [{"s": 3.0, "e": 4.5, "scale": 1.12, "cx": 540, "cy": 700}],
  "cutouts": [{"s": 29.1, "e": 33.2,   # 圆形窗口 + 虚线轮廓（cutout.py），需要 matte
               "lead": {"text": "...", "s": 29.1}, "key": {"text": "...", "s": 30.0}}]  # 黑底重点词（可选）
}

画面处理：
- HDR（HLG/PQ）素材先用 libplacebo 按 BT.2390 色调映射到 SDR BT.709，否则颜色发灰发白。
- 输出明确标记 BT.709，避免播放器猜错色彩矩阵。
"""
import argparse
import json
import os
import subprocess
import sys

import cv2
import numpy as np

import beauty as bt
import cutout as cu
import textfx as tx
from templates import validate_scene_plan

def _find_ffmpeg():
    """找 ffmpeg / ffprobe：环境变量 KOUBO_FFMPEG_DIR > PATH > 常见安装位置（Windows winget、Mac Homebrew）。"""
    import glob
    import shutil
    exe = ".exe" if os.name == "nt" else ""
    d = os.environ.get("KOUBO_FFMPEG_DIR")
    if d and os.path.exists(os.path.join(d, "ffmpeg" + exe)):
        return os.path.join(d, "ffmpeg" + exe), os.path.join(d, "ffprobe" + exe)
    ff, fp = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ff and fp:
        return ff, fp
    home = os.path.expanduser("~")
    cands = glob.glob(home + "/AppData/Local/Microsoft/WinGet/Packages/Gyan.FFmpeg*/ffmpeg-*-full_build/bin") + [
        "/opt/homebrew/bin", "/usr/local/bin"]
    for c in cands:
        if os.path.exists(os.path.join(c, "ffmpeg" + exe)) and os.path.exists(os.path.join(c, "ffprobe" + exe)):
            return os.path.join(c, "ffmpeg" + exe), os.path.join(c, "ffprobe" + exe)
    raise SystemExit("找不到 ffmpeg/ffprobe：请装好并加进 PATH，或设环境变量 KOUBO_FFMPEG_DIR=<含 ffmpeg 的文件夹>")


FFMPEG, FFPROBE = _find_ffmpeg()
W, H, FPS = tx.W, tx.H, 30

# HDR→SDR：iPhone HLG 把人脸曝在偏高光区，标准曲线（BT.2390/2446a/spline）会让皮肤红通道
# 冲顶 30–70%，看起来过曝。实测 npl=130 + hable 高光柔压 + 对比度 1.12：
# 脸部亮度约 141/255、皮肤与全画面冲顶 0%、对比度与标准曲线相当（tools/tone_sweep.py）。
TONEMAP_VF = ("zscale=t=linear:npl=130,format=gbrpf32le,zscale=p=bt709,tonemap=hable:desat=0,"
              "zscale=t=bt709:m=bt709:r=tv,format=yuv420p,eq=contrast=1.12:saturation=1.05")
TONEMAP_NOTE = "npl130 + hable + 对比度 1.12"

FACE_MARGIN = 40     # 字幕顶部离下巴至少这么远
TITLE_EYE_MARGIN = 90  # 标题底部离眼睛至少这么远（留出眉毛）
SUB_MAX_BOTTOM = 1440  # 底部禁区上沿
CIRCLE_MAX_DUR = 1.8   # 单段圆窗上限（含进出各 0.27 秒）；超出的时间回到满屏
CIRCLE_SUB_GAP = 56    # 圆窗期间字幕中心离圆窗下沿的距离
# 红线只用于「错误做法 / 负面」，号召、合规、正面词绝不划。
NEGATIVE_MARKERS = ("没收", "罚款", "罚", "扣", "查税", "被查", "严查", "查封", "违规", "违法",
                    "走私", "偷税", "漏税", "虚报", "造假", "假单", "假冒", "骗", "坑", "损失",
                    "扣留", "退单", "退运", "混淆", "灰清", "走灰", "黑关", "风险")


# ---------------------------------------------------------------- 图层工具

class Layer:
    """预乘 RGB + alpha，记录文字墨迹范围，方便按"看得见的字"的中心定位。"""

    def __init__(self, img):
        a = np.asarray(img, dtype=np.float32) / 255.0
        self.alpha = a[..., 3:4].copy()
        self.rgb = a[..., :3] * self.alpha * 255.0
        rows = np.where(self.alpha[..., 0].max(axis=1) > 0.3)[0]
        cols = np.where(self.alpha[..., 0].max(axis=0) > 0.3)[0]
        self.ink = (cols[0], rows[0], cols[-1] + 1, rows[-1] + 1) if len(rows) else (0, 0, 1, 1)

    @property
    def ink_h(self):
        return self.ink[3] - self.ink[1]

    @property
    def ink_center(self):
        x0, y0, x1, y1 = self.ink
        return (x0 + x1) / 2, (y0 + y1) / 2


def draw(frame, layer, cx, cy, scale=1.0, opacity=1.0, anchor=None, blur=0.0, wipe=None):
    """把图层贴到 frame，使墨迹中心（或 anchor 指定的图层内坐标）落在 (cx, cy)。

    blur：高斯模糊半径（像素），做"模糊入场"；wipe：0–1，从左往右揭开的进度（手写体"写出来"）。
    """
    if opacity <= 0.001 or (wipe is not None and wipe <= 0.001):
        return
    ax, ay = anchor if anchor else layer.ink_center
    rgb, alpha = layer.rgb, layer.alpha
    if wipe is not None and wipe < 1:
        x0, _, x1, _ = layer.ink
        feather = 60
        edge = x0 - feather + (x1 - x0 + 2 * feather) * wipe
        m = np.clip((edge - np.arange(alpha.shape[1], dtype=np.float32)) / feather, 0, 1)[None, :, None]
        rgb, alpha = rgb * m, alpha * m
    if blur > 0.3:
        k = int(blur * 3) | 1
        rgb = cv2.GaussianBlur(rgb, (k, k), blur)
        alpha = cv2.GaussianBlur(alpha, (k, k), blur)[..., None]
    if abs(scale - 1) > 1e-3:
        h, w = alpha.shape[:2]
        nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
        rgb = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_LINEAR)
        alpha = cv2.resize(alpha, (nw, nh), interpolation=cv2.INTER_LINEAR)[..., None]
        ax, ay = ax * scale, ay * scale
    if opacity < 1:
        rgb, alpha = rgb * opacity, alpha * opacity
    x, y = int(round(cx - ax)), int(round(cy - ay))
    h, w = alpha.shape[:2]
    x0, y0, x1, y1 = max(x, 0), max(y, 0), min(x + w, W), min(y + h, H)
    if x1 <= x0 or y1 <= y0:
        return
    sx, sy = x0 - x, y0 - y
    region = frame[y0:y1, x0:x1]
    region *= 1.0 - alpha[sy:sy + y1 - y0, sx:sx + x1 - x0]
    region += rgb[sy:sy + y1 - y0, sx:sx + x1 - x0]


def subtitle_scale(plan, s, e):
    """这段时间那条字幕的字号倍数（「这里字大一点」写在 subtitles[].scale），没写就是 1。"""
    mid = (s + e) / 2
    k = next((x.get("scale") for x in plan.get("subtitles", []) if x["s"] <= mid < x["e"]), None)
    if isinstance(k, bool) or not isinstance(k, (int, float)) or not np.isfinite(k):
        return 1.0
    return min(1.6, max(0.6, float(k)))


def zoom_art(k, *imgs):
    """几张对齐的文字图按同一倍数放大缩小；以第一张为准，放大不超出画面安全宽度。"""
    if k > 1:
        x0, _, x1, _ = Layer(imgs[0]).ink
        k = max(1.0, min(k, W * 0.92 / (x1 - x0)))
    if abs(k - 1) < 1e-3:
        return imgs
    return tuple(im.resize((max(1, round(im.width * k)), max(1, round(im.height * k)))) for im in imgs)


def zoom_lines(lines, plan, side=56):
    """模板 C 已排好的字幕行按字号倍数放大缩小：同时出现的两行一起绕中线缩放，不互相压、不出画。"""
    out = []
    for line in lines:
        s, e, cx, cy, lay, sc, is_big = line
        k = subtitle_scale(plan, s, e)
        if k != 1:
            rows = [x for x in lines if x[0] == s and x[1] == e]
            k = min(k, max(1.0, min((W - 2 * side) / max(1, (x[4].ink[2] - x[4].ink[0]) * x[5]) for x in rows)))
            mid = (min(x[3] for x in rows) + max(x[3] for x in rows)) / 2
            half = (lay.ink[2] - lay.ink[0]) * sc * k / 2
            cx = min(max(cx, side + half), W - side - half) if half * 2 <= W - 2 * side else W / 2
            cy, sc = mid + (cy - mid) * k, sc * k
        out.append((s, e, cx, cy, lay, sc, is_big))
    return out


# ---------------------------------------------------------------- 动画曲线

def ease_out(t):
    return 1 - (1 - t) ** 3


def ease_in_out(t):
    return 3 * t * t - 2 * t * t * t


def pop(t_in, t_left):
    """关键词进场：0.25 秒内 0.6→1.08→1.0 并淡入；最后 0.15 秒淡出。返回 (缩放, 透明度)。"""
    k, a = 1.0, 1.0
    if t_in < 0.25:
        p = t_in / 0.25
        k = 0.6 + 0.48 * ease_out(p / 0.7) if p < 0.7 else 1.08 - 0.08 * ease_in_out((p - 0.7) / 0.3)
        a = min(1.0, p / 0.5)
    if t_left < 0.15:
        a *= max(0.0, t_left / 0.15)
    return k, a


def blur_in(t_in, t_left, dur=0.4):
    """高级感入场（ref-user-03）：0.4 秒内从模糊、略大、偏上，落到清晰原位并淡入；最后 0.2 秒淡出。
    返回 (缩放, 透明度, 模糊半径, 纵向偏移)。"""
    p = ease_out(min(1.0, t_in / dur))
    a = min(1.0, t_in / (dur * 0.7))
    if t_left < 0.2:
        a *= max(0.0, t_left / 0.2)
    return 1.06 - 0.06 * p, a, 16 * (1 - p), -28 * (1 - p)


def enter(t_in, t_left):
    """按当前风格选关键词入场动画。返回 (缩放, 透明度, 模糊, 纵向偏移)。"""
    if tx.STYLE.get("enter") == "blur":
        return blur_in(t_in, t_left)
    k, a = pop(t_in, t_left)
    return k, a, 0.0, 0.0


def fade_out(t_left):
    return max(0.0, min(1.0, t_left / 0.15))


def zoom_at(zooms, t):
    """A 推拉：0.35 秒推到目标倍数，保持到 e，再用 0.5 秒拉回。返回 (倍数, cx, cy)。"""
    for z in zooms:
        s, e, k = z["s"], z["e"], z.get("scale", 1.12)
        cx, cy = z.get("cx", W / 2), z.get("cy", H * 0.36)
        if s <= t < s + 0.35:
            return 1 + (k - 1) * ease_out((t - s) / 0.35), cx, cy
        if s + 0.35 <= t <= e:
            return k, cx, cy
        if e < t <= e + 0.5:
            return k - (k - 1) * ease_in_out((t - e) / 0.5), cx, cy
    return 1.0, W / 2, H / 2


# ---------------------------------------------------------------- 人脸避让

class FaceTrack:
    def __init__(self, path):
        self.samples = []
        if path and os.path.exists(path):
            d = json.load(open(path, encoding="utf-8"))
            for r in d["track"]:
                if r["faces"]:
                    # 只取置信度最高的一张：手、背景偶尔会被误检成脸
                    self.samples.append((r["t"], max(r["faces"], key=lambda f: f["score"])))

    def in_window(self, s, e):
        return [f for t, f in self.samples if s - 0.2 <= t <= e + 0.2]


def face_extent(track, zooms, s, e):
    """时间窗内（考虑推近放大后）的最低下巴和最高眼睛位置。没有人脸返回 None。"""
    chin, eyes = None, None
    for t, f in [(t, f) for t, f in track.samples if s - 0.2 <= t <= e + 0.2]:
        k, cx, cy = zoom_at(zooms, t)
        c = cy + (f["chin"] - cy) * k
        ey = cy + (f["eyes"] - cy) * k
        chin = c if chin is None else max(chin, c)
        eyes = ey if eyes is None else min(eyes, ey)
    return chin, eyes


def place_below_face(default_cy, ink_above, ink_below, chin, label, log):
    """字幕类：默认 default_cy；若墨迹顶部压到下巴，往下挪；不越过底部禁区。

    ink_above / ink_below 是墨迹相对定位点向上、向下的高度。
    """
    cy = default_cy
    if chin is not None and cy - ink_above < chin + FACE_MARGIN:
        cy = chin + FACE_MARGIN + ink_above
        limit = SUB_MAX_BOTTOM - ink_below
        if cy > limit:
            log.append(f"无法完全避开人脸：{label}（需要 y={cy:.0f}，最多 {limit:.0f}）")
            cy = limit
        else:
            log.append(f"避让人脸下移：{label} → y={cy:.0f}")
    return cy


# ---------------------------------------------------------------- 构建元素

def build(plan, track):
    zooms = plan.get("zooms", [])
    sub_cy = plan.get("subtitle_cy", 1100)
    log, items = [], []

    # 关键词对齐到它替换的那句字幕（重叠最多的那句）：计划里手填的时间常有零点几秒误差，
    # 不对齐的话，原字幕和关键词会叠在一起显示。"snap": false 可以关掉。
    raw_subs = plan.get("subtitles", [])
    for k in plan.get("keywords", []):
        if k.get("snap", True) and raw_subs:
            ov = [(min(k["e"], x["e"]) - max(k["s"], x["s"]), x) for x in raw_subs]
            best, sub = max(ov, key=lambda o: o[0])
            if best > 0:
                k["s"], k["e"] = sub["s"], sub["e"]
    kw_windows = [(k["s"], k["e"]) for k in plan.get("keywords", [])]

    def covered(s, e):
        m = (s + e) / 2   # 按字幕中点判断：字幕为了不闪空会被延长，按首尾判断会漏
        return any(a <= m <= b for a, b in kw_windows)

    # B 普通字幕（被关键词接管的那一句不再单独画）
    # 相邻两句间隔很短时，上一句一直留到下一句出现，避免字幕闪空
    plan_subs = [dict(s) for s in plan.get("subtitles", [])]
    for a, b in zip(plan_subs, plan_subs[1:]):
        if 0 < b["s"] - a["e"] < 0.6:
            a["e"] = b["s"]
    subs = []
    for s in plan_subs:
        layer = Layer(*zoom_art(subtitle_scale(plan, s["s"], s["e"]), tx.subtitle(s["text"])))
        chin, _ = face_extent(track, zooms, s["s"], s["e"])
        cy = place_below_face(sub_cy, layer.ink_h / 2, layer.ink_h / 2, chin, s["text"], log)
        subs.append({"s": s["s"], "e": s["e"], "text": s["text"], "layer": layer, "cy": cy})
    for s in subs:
        if not covered(s["s"], s["e"]):
            items.append({"kind": "sub", **s})

    # D 关键词
    for k in plan.get("keywords", []):
        accent = k.get("accent", tx.STYLE["accent"])
        size = subtitle_scale(plan, k["s"], k["e"])
        if k["style"] == "two_lines":
            key = Layer(*zoom_art(size, tx.keyword_key_line(k["key"], accent)))
            prev = max((s for s in subs if s["e"] <= k["s"] + 0.05), key=lambda s: s["e"], default=None)
            lead_from_cy = prev["cy"] if prev and prev["text"] == k["lead"] else None
            lead = prev["layer"] if lead_from_cy is not None else Layer(*zoom_art(size, tx.subtitle(k["lead"])))
            lead_scale, gap = 0.86, 16
            lead_h = lead.ink_h * lead_scale
            chin, _ = face_extent(track, zooms, k["s"], k["e"])
            # 关键词占据原字幕的位置，上一句被顶到它上方
            cy = place_below_face(sub_cy, key.ink_h / 2 + gap + lead_h, key.ink_h / 2, chin,
                                  f"{k['lead']}/{k['key']}", log)
            lead_to_cy = cy - key.ink_h / 2 - gap - lead_h / 2
            items.append({"kind": "push_up", "s": k["s"], "e": k["e"], "key": key, "cy": cy,
                          "script": _script(k),
                          "lead": lead, "lead_from": lead_from_cy if lead_from_cy is not None else lead_to_cy,
                          "lead_to": lead_to_cy, "lead_scale": lead_scale,
                          "lead_fresh": lead_from_cy is None})
        else:
            full, base, keyimg = zoom_art(size, *tx.keyword_inline_layers([tuple(p) for p in k["parts"]], accent))
            full_l = Layer(full)
            chin, _ = face_extent(track, zooms, k["s"], k["e"])
            cy = place_below_face(sub_cy, full_l.ink_h / 2, full_l.ink_h / 2, chin,
                                  "".join(p[0] for p in k["parts"]), log)
            key_l = Layer(keyimg)
            items.append({"kind": "inline", "s": k["s"], "e": k["e"], "cy": cy, "full": full_l,
                          "script": _script(k),
                          "base": Layer(base), "key": key_l})

    # E 字在人物身后：属于场景层，跟画面一起推近；位置按这段时间的头顶轮廓自动找
    behind = []
    for b in plan.get("behind", []):
        color = tx.ACCENT.get(b.get("color"), tx.WHITE)
        # 推近 1.12 倍后仍要在画面内，所以宽度上限取 86%
        layer = Layer(tx.title(b["text"], color, size=b.get("size", 180), max_width=int(W * 0.86),
                               shadow_alpha=190, shadow_blur=14))
        mattes, shrink = b["_mattes"], False
        top = head_top(mattes)
        if top is not None and top < H * HEAD_TOP_TRIGGER:
            # 大头特写：头顶高于画面 20%，身后放不下大字。人像以底边中点为基准缩到 90%，
            
            shrink = True
            mattes = [shrink_mask(m, PORTRAIT_SHRINK) for m in mattes]
        cy, info = place_behind(layer, mattes, b.get("occlude", 0.15))
        if shrink:
            info += f"；头顶 y={top:.0f}（<{HEAD_TOP_TRIGGER:.0%}），人像缩到 {PORTRAIT_SHRINK:.0%} 下移 {(H - top) * (1 - PORTRAIT_SHRINK):.0f}px"
        log.append(f"身后大字「{b['text']}」{b['s']:.1f}–{b['e']:.1f}s：y={cy:.0f}，{info}")
        behind.append({"s": b["s"], "e": b["e"], "layer": layer, "cy": cy, "shrink": shrink})

    # C 标题：底部不能压到眉眼，压到就上移
    title = None
    if plan.get("title"):
        t = plan["title"]
        layer = Layer(tx.title(t["text"], tx.ACCENT.get(t.get("color", tx.STYLE["title_color"]), tx.WHITE)))
        cy = t.get("cy", 300)
        _, eyes = face_extent(track, zooms, t.get("s", 0), min(t.get("e", 1e9), 1e6))
        if eyes is not None and cy + layer.ink_h / 2 > eyes - TITLE_EYE_MARGIN:
            new_cy = max(150 + layer.ink_h / 2, eyes - TITLE_EYE_MARGIN - layer.ink_h / 2)
            log.append(f"标题避让眉眼：y {cy:.0f} → {new_cy:.0f}" +
                       ("（仍会压到眉眼，建议缩小或换位置）" if new_cy + layer.ink_h / 2 > eyes - TITLE_EYE_MARGIN else ""))
            cy = new_cy
        title = {"s": t.get("s", 0), "e": t.get("e", 1e9), "layer": layer, "cy": cy}
    return items, title, behind, log


def _script(k):
    """关键词上的手写体点缀：{"text": .., "pos": "bl"|"tr", "cursive": false, "color": "white"|强调色名}。"""
    sc = k.get("script")
    if not sc:
        return None
    color = tx.WHITE if sc.get("color", "white") == "white" else tx.ACCENT[sc["color"]]
    return {"layer": Layer(tx.script_text(sc["text"], color, sc.get("size", 78), sc.get("cursive", False))),
            "pos": sc.get("pos", "bl")}


def build_chapters(plan, log, items=()):
    """章节卡放在人物身后（ref-user-03 的红色大标题也是被头挡住一点）：
    近景自拍头顶上方没有空位，放前面会压在头发上看不清。位置按头顶轮廓自动找，
    被挡的笔画控制在 10% 左右、单字不超过 30%。"""
    out = []
    for c in plan.get("chapters", []):
        layer = Layer(tx.chapter_block(c["step"], c["title"], c.get("accent", tx.STYLE["accent"])))
        cy, info = place_behind(layer, c["_mattes"], c.get("occlude", 0.10), max_char=0.30)
        front = info.startswith("头部太高")
        if front:
            # 头顶贴着画面上沿（近景自拍常见），身后放不下：改放到前景下三分之一，
            # 落在胸口这类纯色区域，字幕下方、底部禁区上方
            cy = SUB_MAX_BOTTOM - 10 - layer.ink_h / 2
            # 不能贴着同时段的字幕：放到字幕下面至少 36 px；放不下就允许稍微进底部禁区（最多 60 px）
            sub_bottom = max([it["cy"] + it["layer"].ink_h / 2 for it in items
                              if it["kind"] == "sub" and it["s"] < c["e"] and it["e"] > c["s"]], default=0)
            cy = max(cy, min(sub_bottom + 36 + layer.ink_h / 2, SUB_MAX_BOTTOM + 60 - layer.ink_h / 2))
            info = f"头顶离上沿太近、身后放不下，改放前景下三分之一 y={cy:.0f}"
        log.append(f"章节卡「{c['step']} / {c['title']}」{c['s']:.1f}–{c['e']:.1f}s：{info}")
        out.append({"s": c["s"], "e": c["e"], "layer": layer, "cy": cy, "front": front})
    return out


PORTRAIT_SHRINK = 0.90   # 大头特写出身后大字时人像缩放比例
HEAD_TOP_TRIGGER = 0.20  # 头顶高于画面这个比例才缩


def head_top(mattes):
    """时间窗内人物头顶的最高位置（像素 y）：只看画面中间一半的列，避开举手。没有人返回 None。"""
    tops = []
    for m in mattes:
        rows = np.flatnonzero((m[:, int(W * .25):int(W * .75)] > 0.5).any(axis=1))
        if len(rows):
            tops.append(int(rows[0]))
    return min(tops) if tops else None


def _shrink_matrix(k):
    return np.float32([[k, 0, W * .5 * (1 - k)], [0, k, H * (1 - k)]])


def shrink_mask(m, k):
    return cv2.warpAffine(m, _shrink_matrix(k), (W, H), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def shrink_scene(img, k):
    """整幅画面以底边中点为基准缩到 k。露出的上方和左右两侧：把缩小后画面的边缘像素向外延展再大半径模糊，
    接缝宽羽化，看起来像背景自然延伸，不出现画中画的方框，也不会在衣服两侧拉出直边。"""
    m = _shrink_matrix(k)
    fg = cv2.warpAffine(img, m, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    small = cv2.resize(fg, (W // 4, H // 4), interpolation=cv2.INTER_AREA)
    fill = cv2.resize(cv2.GaussianBlur(small, (0, 0), 10), (W, H), interpolation=cv2.INTER_LINEAR)
    cover = cv2.warpAffine(np.ones((H, W), np.float32), m, (W, H), flags=cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    cover = np.clip(cv2.GaussianBlur(cover, (0, 0), 24) * 2 - 1, 0, 1)[..., None]   # 羽化只往里收
    return fg * cover + fill * (1 - cover)


def matte_profiles(matte_path, s, e, step=0.5):
    """在时间窗内每 step 秒取一帧遮罩，返回人物 alpha 图（1080x1920，0–1）列表。"""
    out = []
    for t in np.arange(s, e, step):
        raw = subprocess.run([FFMPEG, "-v", "error", "-ss", f"{t:.2f}", "-i", matte_path, "-frames:v", "1",
                              "-vf", f"scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                             capture_output=True).stdout
        if len(raw) == W * H:
            out.append(np.frombuffer(raw, np.uint8).reshape(H, W).astype(np.float32) / 255.0)
    return out


def place_behind(layer, mattes, target=0.15, top_limit=110, max_char=0.35):
    """给身后大字找纵向位置：被人物挡住的笔画面积约等于 target，
    且任何一个字（按列分组）被挡不超过 max_char，保证认得出又看得出"在身后"。

    对时间窗内所有采样帧取"最坏情况"（挡得最多的那帧）来判断。
    """
    ink = layer.alpha[..., 0] > 0.3
    x0, y0, x1, y1 = layer.ink
    ink = ink[y0:y1, x0:x1]
    ih, iw = ink.shape
    left = int(W / 2 - iw / 2)
    total = ink.sum()
    # 按列切成约一字宽的块，检查每块被挡比例
    blocks = max(1, round(iw / (ih * 0.95)))
    edges = np.linspace(0, iw, blocks + 1).astype(int)
    best = None
    for top in range(top_limit, 700, 4):
        hids, worsts = [], []
        for m in mattes:
            occ = (m[top:top + ih, left:left + iw] > 0.5) & ink
            hids.append(occ.sum() / total)
            w = 0.0
            for a, b in zip(edges, edges[1:]):
                blk = ink[:, a:b].sum()
                if blk:
                    w = max(w, occ[:, a:b].sum() / blk)
            worsts.append(w)
        # 按 75% 分位判断：偶尔手从字前划过是自然的，不该因此把字赶走
        hidden_all, worst_block = np.percentile(hids, 75), np.percentile(worsts, 75)
        if worst_block > max_char:
            break  # 再往下只会挡得更多
        score = abs(hidden_all - target)
        if best is None or score < best[0]:
            best = (score, top, hidden_all, worst_block)
    if best is None:
        return top_limit + ih / 2, "头部太高，无法放到身后，退回顶端"
    _, top, hid, worst = best
    return top + ih / 2, f"最多被挡 {hid * 100:.0f}% 笔画，单字最多被挡 {worst * 100:.0f}%（目标 {target * 100:.0f}%）"


def span_opacity(s, e, t, fade=0.3):
    """元素在 [s, e] 内显示；不是从片头/到片尾的，进出各淡 fade 秒。"""
    if not (s <= t <= e):
        return 0.0
    a = 1.0
    if s > 0.05:
        a = min(a, (t - s) / fade)
    if e < 1e5:
        a = min(a, (e - t) / fade)
    return max(0.0, min(1.0, a))


def draw_script(f, it, kcx, kcy, t_in, t_left):
    """手写体点缀：关键词落定后 0.25 秒开始，0.7 秒从左往右"写"出来，压在关键词左下角或右上角。"""
    sc = it.get("script")
    if not sc:
        return
    lay, key = sc["layer"], it["key"]
    # 两行关键词的上方已经有铺垫那一行，右上角会压字，一律放左下角
    pos = "bl" if it["kind"] == "push_up" else sc["pos"]
    kw, kh = key.ink[2] - key.ink[0], key.ink_h
    if pos == "bl":
        cx, cy = kcx - kw * 0.32, kcy + kh * 0.55
    else:
        cx, cy = kcx + kw * 0.32, kcy - kh * 0.62
    p = (t_in - 0.25) / 0.7
    if p > 0:
        draw(f, lay, cx, cy, opacity=fade_out(t_left), wipe=min(1.0, p))


def draw_chapters(f, chapters, t, front=False):
    """章节卡（ref-user-03 "第一步 / 先加文字动画"）：模糊、略大、偏上 → 清晰落位，0.5 秒；
    结束前 0.3 秒淡出。画在场景层（人物身后）。返回是否画了东西。"""
    drawn = False
    for c in chapters:
        if c["front"] != front or not (c["s"] <= t <= c["e"]):
            continue
        t_in, t_left = t - c["s"], c["e"] - t
        k, a, b, dy = blur_in(t_in, 1.0, dur=0.5)
        draw(f, c["layer"], W / 2, c["cy"] + dy, scale=k, opacity=a * min(1.0, t_left / 0.3), blur=b)
        drawn = True
    return drawn


def draw_items(f, items, title, t, dy=0.0):
    """dy：字幕类元素整体下移量（圆形窗口时把字幕挪进圆里，避开脖子和圆的上沿）。"""
    if title:
        a = span_opacity(title["s"], title["e"], t)
        draw(f, title["layer"], W / 2, title["cy"], opacity=a)
    for it in items:
        if not (it["s"] <= t < it["e"]):
            continue
        t_in, t_left = t - it["s"], it["e"] - t
        it = {**it, "cy": it["cy"] + dy}
        if "lead_from" in it:
            it["lead_from"] += dy
            it["lead_to"] += dy
        if it["kind"] == "sub":
            draw(f, it["layer"], W / 2, it["cy"])
        elif it["kind"] == "inline":
            # 白字静止，关键词以自身为中心弹出
            a = fade_out(t_left)
            k, ka, kb, kdy = enter(t_in, t_left)
            draw(f, it["base"], W / 2, it["cy"], opacity=a, anchor=it["full"].ink_center)
            # 关键词图与整行图对齐，按偏移算出它在画面上的中心
            kx, ky = it["key"].ink_center
            fx, fy = it["full"].ink_center
            kcx, kcy = W / 2 + (kx - fx), it["cy"] + (ky - fy)
            draw(f, it["key"], kcx, kcy + kdy, scale=k, opacity=ka, blur=kb)
            draw_script(f, it, kcx, kcy, t_in, t_left)
        elif it["kind"] == "push_up":
            # 上一句从原位置被顶上去并缩小，关键词在原字幕位置弹出
            p = ease_out(min(1.0, t_in / 0.22))
            lead_cy = it["lead_from"] + (it["lead_to"] - it["lead_from"]) * p
            lead_k = 1 + (it["lead_scale"] - 1) * p
            lead_a = fade_out(t_left) * (min(1.0, t_in / 0.15) if it["lead_fresh"] else 1.0)
            draw(f, it["lead"], W / 2, lead_cy, scale=lead_k, opacity=lead_a)
            k, ka, kb, kdy = enter(t_in, t_left)
            draw(f, it["key"], W / 2, it["cy"] + kdy, scale=k, opacity=ka, blur=kb)
            draw_script(f, it, W / 2, it["cy"], t_in, t_left)


# ---------------------------------------------------------------- 主流程

def probe_hdr(video):
    out = subprocess.run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=color_transfer", "-of", "csv=p=0", video],
                         capture_output=True, text=True).stdout.strip()
    return out in ("arib-std-b67", "smpte2084")


def source_vf(video):
    """原视频 → 1080x1920 RGB 画面的滤镜（渲染和工作台的美颜对比图共用，保证两边是同一张画面）。"""
    color_vf = TONEMAP_VF + "," if probe_hdr(video) else ""
    return f"{color_vf}scale={W}:{H}:flags=lanczos:in_color_matrix=bt709,fps={FPS},format=rgb24"


def template_a_items(plan, serif=False):
    """整句字幕在首帧完成高亮，避免逐字弹出造成样式跳变。serif=True 是 B 组的思源宋体字幕。"""
    result = []
    for sub in plan.get("subtitles", []):
        highlights = list(sub.get("highlights", []))
        for keyword in plan.get("keywords", []):
            if min(sub["e"], keyword["e"]) <= max(sub["s"], keyword["s"]):
                continue
            if keyword.get("key"):
                highlights.append(keyword["key"])
            highlights.extend(p[0] for p in keyword.get("parts", []) if len(p) >= 2 and p[1])
        result.append({"s": sub["s"], "e": sub["e"], "layer": Layer(*zoom_art(subtitle_scale(plan, sub["s"], sub["e"]),
                                                 tx.template_subtitle(sub["text"], highlights, serif=serif)))})
    return result


def template_a_zoom(zooms, t):
    """每个推近段 0.30 秒进出，同一帧只处理一份画面。"""
    scale = 1.0
    for z in zooms:
        s, e = float(z["s"]), float(z["e"])
        if s <= t < e:
            q = min(1.0, max(0.0, (t-s)/0.30), max(0.0, (e-t)/0.30))
            scale = max(scale, 1 + (min(1.12, max(1.08, float(z.get("scale", 1.10)))) - 1) * ease_in_out(q))
    return scale


def template_circle_geo(scene, t, track):
    """圆窗中心、当前半径和进出进度；人脸轨迹缺失时报错。"""
    p = min(1.0, max(0.0, (t-scene["s"])/0.27), max(0.0, (scene["e"]-t)/0.27))
    p = ease_in_out(p)
    faces = track.in_window(scene["s"], scene["e"])
    if not faces:
        raise ValueError("A 圆窗需要人脸轨迹，无法保证圆窗完整包脸")
    x0, x1 = min(f["x0"] for f in faces), max(f["x1"] for f in faces)
    y0, y1 = min(f["top"] for f in faces), max(f["chin"] for f in faces)
    cx, cy = (x0+x1)/2, (y0+y1)/2
    target = max(150.0, np.hypot(x1-x0, y1-y0)*0.65)
    outer = np.hypot(max(cx, W-cx), max(cy, H-cy)) + 8
    return cx, cy, outer + (target-outer)*p, p, target


def is_negative(text):
    """判断短词是否属于错误做法/负面；正面与号召词一律不划红线。"""
    return any(marker in str(text) for marker in NEGATIVE_MARKERS)


def template_circle_subtitle_width(scene, t, track):
    """圆窗期间字幕可用宽度 = 圆窗直径的 92%，且不超过屏宽 92%。"""
    _, _, radius, _, _ = template_circle_geo(scene, t, track)
    return min(W * 0.92, 2 * radius * 0.92)


def template_circle_subtitle_y(scene, t, track, default_y):
    """圆窗期间把字幕压到圆窗下沿之外，避免盖在脸上；空间不足就退回底部安全区。"""
    cx, cy, radius, p, _ = template_circle_geo(scene, t, track)
    if p <= 0.5 or radius >= H * 0.42:
        return default_y
    return max(default_y, min(H - 90, cy + radius + CIRCLE_SUB_GAP))


def enforce_single_effect(scenes):
    """同一时刻只能一种主要效果：后一个事件若与前一个重叠，就延后到前一个结束，放不下则丢弃。"""
    resolved = []
    for scene in scenes:
        if not isinstance(scene, dict):
            resolved.append(scene)
            continue
        scene = dict(scene)
        if resolved:
            prev_end = resolved[-1].get("e")
            if isinstance(prev_end, (int, float)) and isinstance(scene.get("s"), (int, float)) and scene["s"] < prev_end:
                if isinstance(scene.get("e"), (int, float)) and scene["e"] - prev_end < 0.4:
                    print(f"[模板] 事件 {scene.get('type')} 与前一效果重叠且剩余不足，丢弃")
                    continue
                print(f"[模板] 事件 {scene.get('type')} 与前一效果重叠，起点从 {scene['s']:.2f} 延到 {prev_end:.2f}")
                scene["s"] = prev_end
        resolved.append(scene)
    return resolved


def limit_circle_scenes(scenes):
    """圆窗只做重点处短闪：单段超过上限就截断，剩余时间回到满屏。"""
    limited = []
    for scene in scenes:
        if scene["type"] == "circle" and scene["e"] - scene["s"] > CIRCLE_MAX_DUR:
            end = round(scene["s"] + CIRCLE_MAX_DUR, 3)
            print(f"[模板] 圆窗 {scene['s']:.2f}-{scene['e']:.2f} 超过 {CIRCLE_MAX_DUR:.1f} 秒，截到 {end:.2f}")
            scene = dict(scene, e=end)
        limited.append(scene)
    return limited


def template_scene_plan(plan, template, duration):
    """模板事件按渲染规则整理后的最终时间表（去重叠、校验、圆窗截短）。渲染和混音共用。"""
    if template == "D":
        import template_d
        return template_d.scenes_of(plan, duration)
    if template not in ("A", "B", "C"):
        return []
    scenes = validate_scene_plan(template, enforce_single_effect(plan.get("scenes", [])), duration)
    return limit_circle_scenes(scenes)


def template_scene_at(template, scenes, subs, t):
    """这一帧真正画出来的模板场景。B 组一句字幕横跨两个事件时，只画和这句重叠最多的那个。

    渲染和混音（圆窗变声）都用它，保证声音和画面逐帧对齐。subs 只需要 s/e。
    """
    scene = next((c for c in scenes if c["s"] <= t < c["e"]), None)
    if template == "B" and scene:
        sub_now = next((x for x in subs if x["s"] <= t < x["e"]), None)
        if sub_now:
            def overlap(c):
                return max(0.0, min(c["e"], sub_now["e"]) - max(c["s"], sub_now["s"]))
            if scene is not max(scenes, key=overlap):
                return None
    return scene


VOICE_FX_SCENES = ("circle",)   


def voice_fx_frames(plan, template, duration, start=0.0, frames=None):
    """返回需要变声的帧号集合（相对 start，按 FPS）。"""
    scenes = template_scene_plan(plan, template, duration)
    if not scenes:
        return set()
    subs = [{"s": x["s"], "e": x["e"]} for x in plan.get("subtitles", [])]
    total = frames if frames is not None else int(round((duration - start) * FPS))
    out = set()
    for n in range(total):
        scene = template_scene_at(template, scenes, subs, start + n / FPS)
        if scene and scene["type"] in VOICE_FX_SCENES:
            out.add(n)
    return out


def template_a_circle(frame, scene, t, track, background=None):
    """圆窗从屏幕外平滑收拢；只对同一帧做蒙版，不叠加两份人物。"""
    cx, cy, radius, p, _ = template_circle_geo(scene, t, track)
    mask = np.zeros((H, W), dtype=np.uint8)
    cv2.circle(mask, (round(cx), round(cy)), round(radius), 255, -1, cv2.LINE_AA)
    alpha = mask[..., None].astype(np.float32)/255.0
    result = frame * alpha
    if background is not None:
        result += background * (1-alpha)
    if p > 0.01:
        cv2.circle(result, (round(cx), round(cy)), round(radius), (255*p, 255*p, 255*p), 4, cv2.LINE_AA)
    return result


def template_b_paper_wall():
    """无客户信息的示意资料墙；大小与位置按画幅比例布局。"""
    wall = np.empty((H, W, 3), np.uint8)
    wall[:] = (35, 47, 49)
    for row in range(5):
        for col in range(4):
            x = int((col * .32 - .10 + .04 * (row % 2)) * W)
            y = int((row * .24 - .08) * H)
            w, h = int(.42 * W), int(.31 * H)
            cv2.rectangle(wall, (x + 10, y + 13), (x + w + 10, y + h + 13), (20, 27, 28), -1)
            cv2.rectangle(wall, (x, y), (x + w, y + h), (169, 177, 172), -1)
            cv2.rectangle(wall, (x, y), (x + w, y + int(h*.12)), (65, 100, 105), -1)
            for j in range(6):
                yy = y + int(h * (.22 + j * .10))
                cv2.line(wall, (x + 25, yy), (x + int(w * (.76 if j % 2 else .90)), yy), (125, 140, 136), 4)
    return cv2.GaussianBlur(wall, (0, 0), 2).astype(np.float32) * .76


def template_b_background(video, matte, duration):
    """从同时间采样的原画和遮罩重建背景；无可见背景区域用金字塔补色。"""
    import warnings
    width, height = 360, 640
    rate = min(2.0, 24.0 / duration)
    vf = source_vf(video).replace(f"scale={W}:{H}", f"scale={width}:{height}").replace(f"fps={FPS}", f"fps={rate:.8f}")
    def read(path, filters, pixel, channels):
        proc = subprocess.run([FFMPEG, '-v', 'error', '-i', path, '-vf', filters,
                               '-frames:v', '24', '-f', 'rawvideo', '-pix_fmt', pixel, '-'],
                              capture_output=True, check=True)
        size = width * height * channels
        count = len(proc.stdout) // size
        if not count or len(proc.stdout) != count * size:
            raise ValueError('背景重建解码失败：原画或遮罩没有完整帧')
        return np.frombuffer(proc.stdout, np.uint8).reshape(count, height, width, channels)
    frames = read(video, vf, 'rgb24', 3)
    masks = read(matte, f'scale={width}:{height},fps={rate:.8f}', 'gray', 1)
    if len(frames) != len(masks):
        raise ValueError('背景重建失败：原画与遮罩采样帧数不一致')
    valid = np.stack([cv2.dilate(m[..., 0], np.ones((11, 11), np.uint8)) < 6 for m in masks])
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        plate = np.nan_to_num(np.nanmedian(np.where(valid[..., None], frames, np.nan), axis=0)).astype(np.float32)
    weight = (valid.sum(axis=0) >= min(3, len(frames))).astype(np.float32)
    levels = []
    image = plate * weight[..., None]
    while True:
        levels.append((image, weight))
        if min(weight.shape) < 8:
            break
        image, weight = cv2.pyrDown(image), cv2.pyrDown(weight)
    image, weight = levels[-1]
    result = image / np.maximum(weight[..., None], 1e-4)
    for image, weight in reversed(levels[:-1]):
        up = cv2.resize(result, (weight.shape[1], weight.shape[0]))
        blend = np.clip(weight * 4, 0, 1)[..., None]
        result = image / np.maximum(weight[..., None], 1e-4) * blend + up * (1-blend)
    return cv2.resize(np.clip(result, 0, 255), (W, H), interpolation=cv2.INTER_CUBIC)


def template_b_person(frame, mask, bg, scale, dx, dy):
    matrix = np.float32([[scale, 0, W * .5 * (1-scale) + dx],
                         [0, scale, H * (1-scale) + dy]])
    fg = cv2.warpAffine(frame, matrix, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    alpha = cv2.warpAffine(mask, matrix, (W, H), flags=cv2.INTER_LINEAR,
                           borderMode=cv2.BORDER_CONSTANT, borderValue=0)[..., None]
    return fg * alpha + bg * (1-alpha)


def template_b_glass(out, layer, cx, cy, width, height, opacity, strike):
    """透明磨砂面、亮边与柔影；文字与划线由事件短词驱动。"""
    x0, x1 = max(0, int(cx-width/2)), min(W, int(cx+width/2))
    y0, y1 = max(0, int(cy-height/2)), min(H, int(cy+height/2))
    if x1 <= x0 or y1 <= y0 or opacity <= 0:
        return
    w, h = x1-x0, y1-y0
    mask = np.zeros((h,w), np.uint8)
    cv2.rectangle(mask, (h//4,0), (max(h//4,w-h//4),h-1), 255, -1)
    cv2.rectangle(mask, (0,h//4), (w-1,max(h//4,h-h//4)), 255, -1)
    for x in (h//4, max(h//4,w-h//4)):
        for y in (h//4, max(h//4,h-h//4)):
            cv2.circle(mask, (x,y), h//4, 255, -1, cv2.LINE_AA)
    alpha = mask[...,None].astype(np.float32) / 255 * opacity
    roi = out[y0:y1,x0:x1]
    blur = cv2.GaussianBlur(roi, (0,0), 12)
    frost = blur * .65 + np.array([240,246,250], np.float32) * .35
    light = np.linspace(.18, 0, h, dtype=np.float32)[:,None,None]
    frost += (255-frost)*light
    roi[:] = roi*(1-alpha*.80) + frost*alpha*.80
    edge = cv2.morphologyEx(mask, cv2.MORPH_GRADIENT, np.ones((3,3),np.uint8)).astype(np.float32)[...,None]/255*opacity*.65
    roi[:] = roi*(1-edge)+255*edge
    # 按墨迹中心的最大上下左右边界约束，连描边和柔影一起留在卡片内。
    ax, ay = layer.ink_center
    layer_h, layer_w = layer.rgb.shape[:2]
    extent_x = max(ax, layer_w-ax, 1)
    extent_y = max(ay, layer_h-ay, 1)
    text_scale = min(1.0, width*.45/extent_x, height*.43/extent_y)
    draw(out, layer, cx, cy, scale=text_scale, opacity=opacity)
    if strike > 0:
        xa, xb = int(cx-width*.30), int(cx-width*.30+width*.60*strike)
        cv2.line(out, (xa,int(cy+3)), (xb,int(cy-3)), (220,65,53), 5, cv2.LINE_AA)


def template_b_frame(frame, mask, scene, t, track, state, words=True):
    """按事件时间比例驱动，不依赖指定样片的时间或文案。"""
    kind = scene['type']
    duration = scene['e']-scene['s']
    q = min(1.0, max(0.0, (t-scene['s'])/duration))
    fade = min(1.0, max(0.0,(t-scene['s'])/.27), max(0.0,(scene['e']-t)/.27))
    p = ease_in_out(fade)
    if kind == 'circle':
        grid = np.full((H,W,3), (8,18,16), np.float32)
        grid[::72,:,:] = (16,37,29)
        grid[:,::72,:] = (16,37,29)
        circ = template_a_circle(frame, scene, t, track, grid)
        if words:   # 同一句已有底字幕时不再画艺术字，避免上下各一条
            for i, layer in enumerate(scene['_layers']):
                draw(circ, layer, W/2, H*.71+i*H*.075, opacity=p)
        return circ
    if kind == 'headline':
        # 所有短词一起完整显示，不做逐词延期；稳定段完全不透明。
        layers = scene['_layers'] or []
        n = max(1, len(layers))
        step = H * 0.085
        fade_in = min(1.0, max(0.0, (t-scene['s'])/0.18))
        fade_out_ = min(1.0, max(0.0, (scene['e']-t)/0.15))
        opacity = min(fade_in, fade_out_)
        for i, layer in enumerate(layers):
            y = H*0.62 + (i - (n-1)/2) * step
            draw(frame, layer, W/2, y, scale=.94+.06*p, opacity=opacity)
        return frame
    if mask is None:
        raise ValueError('B 组玻璃卡和资料墙需要与视频同步的遮罩')
    key = (kind,scene['s'],scene['e'])
    if key not in state:
        clean = state['_clean']
        state[key] = {'clean':clean, 'blur':cv2.GaussianBlur(clean,(0,0),35)}
    clean = state[key]['clean']
    # 人物移位前先在背景中抹去原位置，避免变换时叠出第二个人。
    erased = frame*(1-mask[...,None]) + clean*mask[...,None]
    if kind == 'glass':
        move = ease_in_out(min(1.0,max(0.0,(q-.22)/.22)))
        restore = ease_in_out(min(1.0,max(0.0,(q-.88)/.12)))
        pe = move*(1-restore)
        card_alpha = min(1.0, max(0.0,q/.12), max(0.0,(.88-q)/.12))
        background = erased*(1-pe) + state[key]['blur']*pe
        out = template_b_person(frame,mask,background,1-.40*pe,-W*.16*pe,0)
        count = len(scene['_layers'])
        width, height = W*(.56+.04*move), H*(.075+.005*move)
        step = height + H*.012
        # 入场从画面右侧滑入，起始高度留在字幕带以上（≤ 0.46H），任何一张卡都不会压到字幕。
        top_limit = H*.46
        start_y = min(H*.40, top_limit - height*.5 - max(0, count-1)*step)
        end_y = min(H*.16, H*.30 - height*.5)
        for i, layer in enumerate(scene['_layers']):
            appear = min(1.0, max(0.0,(q-i*.08)/.12)) * card_alpha
            # 先从画面外侧滑入，再升到中上方；入场全程高于字幕，不与字幕相交。
            cx = W*(1.06-.56*move)
            cy = start_y + (end_y-start_y)*move + i*step
            # 红线按语义白名单：只划错误做法/负面短词，号召和正面词不划。
            word = scene['words'][i] if i < len(scene['words']) else ''
            strike = min(1.0,max(0.0,(q-.55-i*.04)/.10)) if is_negative(word) else 0.0
            template_b_glass(out,layer,cx,cy,width,height,appear,strike)
        return out
    wall = state.get('_wall')
    if wall is None:
        wall = state['_wall'] = template_b_paper_wall()
    bg = erased*(1-p) + wall*p
    # 层层纸张以不同进度入场，中间额外一张斜放的横向资料。
    for i in range(7):
        appear = min(1.0, max(0.0, (t-scene['s']-i*.12)/.22), max(0.0, (scene['e']-t)/.22))
        if appear <= 0:
            continue
        x = int(W*([.06,.57,.02,.62,.06,.60,.23][i]) + (1-appear)*(-W*.25 if i%2==0 else W*.25))
        y = int(H*([.07,.05,.34,.32,.63,.60,.23][i]))
        w, h = (int(W*.58),int(H*.13)) if i==6 else (int(W*.38),int(H*.27))
        angle = -10 if i==6 else (6 if i%2 else -7)
        rect = ((x+w/2,y+h/2),(w,h),angle)
        poly = cv2.boxPoints(rect).astype(np.int32)
        cv2.fillConvexPoly(bg,poly,(194,200,193),cv2.LINE_AA)
        cv2.polylines(bg,[poly],True,(95,115,112),3,cv2.LINE_AA)
        # 旋转页面上的横线随纸张一起倾斜，表示文档内容而不伪造文字。
        import math
        rad = math.radians(angle)
        rot = np.array([[math.cos(rad),-math.sin(rad)],[math.sin(rad),math.cos(rad)]])
        center = np.array([x+w/2,y+h/2])
        for j in range(5):
            yline = -h*.30 + j*h*.13
            a0 = center + rot @ np.array([-w*.38,yline])
            a1 = center + rot @ np.array([w*(.26 if j%2 else .37),yline])
            cv2.line(bg,tuple(a0.astype(int)),tuple(a1.astype(int)),(125,145,140),4,cv2.LINE_AA)
    return template_b_person(frame,mask,bg,1-.14*p,0,0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan")
    ap.add_argument("out")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--dur", type=float, default=None)
    ap.add_argument("--template", choices=("auto", "A", "B", "C", "D"), default=None)
    args = ap.parse_args()

    plan_dir = os.path.dirname(os.path.abspath(args.plan))
    plan = json.load(open(args.plan, encoding="utf-8"))
    template = plan.get("template", "auto")
    if args.template is not None and args.template != template:
        raise SystemExit("模板与计划不一致，请重新生成计划")
    if template not in ("auto", "A", "B", "C", "D"):
        raise SystemExit("未知模板")
    tx.set_style(plan.get("style", "bold"), plan.get("subtitle_contrast", "normal"))
    video = os.path.join(plan_dir, plan["video"])
    track = FaceTrack(os.path.join(plan_dir, plan["faces"]) if plan.get("faces") else None)
    template_subs = template_a_items(plan, serif=(template == "B")) if template in ("A", "B") else []
    template_scenes = []
    if template in ("A", "B", "C", "D"):
        info = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video], capture_output=True, text=True, check=True)
        template_scenes = template_scene_plan(plan, template, float(info.stdout.strip()))
        if template == "B":
            for scene in template_scenes:
                scene['_layers'] = [Layer(tx.template_art(word, (235, 75, 62) if scene['type'] in ('circle', 'headline') and i % 2 else (255, 217, 137)))
                                    for i, word in enumerate(scene['words'])]
    matte = os.path.join(plan_dir, plan["matte"]) if plan.get("matte") else None
    if template == "B" and any(s['type'] in ('glass', 'papers') for s in template_scenes) and not matte:
        raise SystemExit("B 组玻璃卡和资料墙需要 matte")
    if template == "C" and template_scenes and not matte:
        raise SystemExit("模板 C 人身后大字需要 matte")
    if template == "D" and not matte:
        raise SystemExit("模板 D 需要 matte（人物要从背景里剪出来）")
    template_state = {}
    if template == 'B' and any(s['type'] in ('glass', 'papers') for s in template_scenes):
        template_state['_clean'] = template_b_background(video, matte, float(info.stdout.strip()))
    if template == "auto" and plan.get("behind"):
        if not matte:
            raise SystemExit("behind 需要在计划里提供 matte（tools/matte.py 生成）")
        for b in plan["behind"]:
            b["_mattes"] = matte_profiles(matte, b["s"], b["e"], step=0.25)
    # 模板出片只走模板自己的场景效果：旧抠像、虚线描边、抠像重点词和旧章节卡全部跳过。
    cutouts = [] if template in ("A", "B", "C", "D") else plan.get("cutouts", [])
    if cutouts and not matte:
        raise SystemExit("cutouts 需要在计划里提供 matte（tools/matte.py 生成）")
    for c in cutouts:
        c["_geo"] = cu.layout(c, track.in_window(c["s"], c["e"]))
        c["_words"] = cu.word_layers(c, track.in_window(c["s"], c["e"]), tx, Layer)
    outline = cu.Outline()
    for c in plan.get("chapters", []):
        if not matte:
            raise SystemExit("chapters 需要在计划里提供 matte（章节卡放在人物身后）")
        c["_mattes"] = matte_profiles(matte, c["s"], c["e"], step=0.25)
    items, title, behind, log = build(plan, track) if template == "auto" else ([], None, [], [])
    chapters = [] if template in ("A", "B", "C", "D") else build_chapters(plan, log, items)
    tc_mod, tc_lines, tc_big = None, [], []
    if template == "C":
        import template_c as tc_mod
        tc_lines, tc_big = tc_mod.prepare(plan, template_scenes, matte, W, H, sys.modules[__name__])
        tc_lines = zoom_lines(tc_lines, plan)
    painter = None
    if template == "D":
        import template_d
        faces_file = os.path.join(plan_dir, plan["faces"]) if plan.get("faces") else None
        faces_data = json.load(open(faces_file, encoding="utf-8")) if faces_file else {}
        painter = template_d.Painter(plan, template_scenes, video, matte, faces_data, float(info.stdout.strip()), sys.modules[__name__])
    for line in log:
        print("[布局]", line)
    zooms = [] if template in ('B', 'C', 'D') else plan.get("zooms", [])

    if probe_hdr(video):
        print("[色彩] 检测到 HDR 素材，色调映射到 SDR BT.709（" + TONEMAP_NOTE + "）")
    # 轻度美颜（磨皮 / 美白）：计划里没有 beauty 或都是 0 就完全不处理
    beauty = plan.get("beauty")
    beauty_faces = None
    if bt.active(beauty):
        beauty_faces = bt.Faces(os.path.join(plan_dir, plan["faces"]) if plan.get("faces") else None)
        s, w = bt.level(beauty)
        print(f"[美颜] 磨皮 {s * 100:.0f}%、美白 {w * 100:.0f}%" +
              ("" if beauty_faces.samples else "；没有人脸轨迹，整条不处理（原画）"))
    hw = []
    seek = ["-ss", str(args.start)] + (["-t", str(args.dur)] if args.dur else [])
    dec = subprocess.Popen(
        [FFMPEG, "-v", "error", *hw, *seek, "-i", video, "-vf", source_vf(video),
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        stdout=subprocess.PIPE)
    enc = subprocess.Popen(
        [FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS),
         "-i", "-", *seek, "-i", video, "-map", "0:v", "-map", "1:a",
         "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18",
         "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
         "-c:a", "aac", "-b:a", "192k", "-shortest", "-movflags", "+faststart", args.out],
        stdin=subprocess.PIPE)

    mdec = None
    if behind or cutouts or chapters or (template in ("B", "C", "D") and matte):
        mdec = subprocess.Popen([FFMPEG, "-v", "error", *seek, "-i", matte, "-vf", f"scale=720:1280,fps={FPS}",
                                 "-f", "rawvideo", "-pix_fmt", "gray", "-"], stdout=subprocess.PIPE)
        mw, mh = 720, 1280

    n, frame_bytes, matte_short = 0, W * H * 3, 0
    while True:
        buf = dec.stdout.read(frame_bytes)
        if len(buf) < frame_bytes:
            break
        t = args.start + n / FPS
        frame = np.frombuffer(buf, np.uint8).reshape(H, W, 3)
        if beauty_faces is not None:   # 最先做：后面"用遮罩把人物盖回来"用的也是美颜后的画面
            frame = bt.apply(frame, beauty, beauty_faces, t)
        if painter is not None:        # 模板 D：整帧由自己的画笔合成
            mbuf = mdec.stdout.read(mw * mh)
            if len(mbuf) == mw * mh:
                a = cv2.resize(np.frombuffer(mbuf, np.uint8).reshape(mh, mw).astype(np.float32) / 255.0, (W, H), interpolation=cv2.INTER_LINEAR)
            else:
                matte_short += 1
                a = np.zeros((H, W), np.float32)
            enc.stdin.write(painter.frame(np.ascontiguousarray(np.asarray(frame, np.uint8)), a, t).tobytes())
            n += 1
            if n % 300 == 0:
                print(f"{t:6.1f}s", flush=True)
            continue
        f = frame.astype(np.float32)

        # 场景层：背景 → 身后大字 → 人物（用遮罩把原画面里的人物盖回来）
        a = None
        if mdec is not None:
            mbuf = mdec.stdout.read(mw * mh)
            if len(mbuf) == mw * mh:
                a = np.frombuffer(mbuf, np.uint8).reshape(mh, mw).astype(np.float32) / 255.0
                a = cv2.resize(a, (W, H), interpolation=cv2.INTER_LINEAR)
            else:
                matte_short += 1
            active = [(b, span_opacity(b["s"], b["e"], t)) for b in behind]
            active = [(b, op) for b, op in active if op > 0]
            if a is not None:
                person = frame
                shrink = max((ease_in_out(op) for b, op in active if b.get("shrink")), default=0.0)
                if shrink > 0.001:   # 大头特写：人像缩小下移，和大字同步 0.3 秒进出
                    k = 1 - (1 - PORTRAIT_SHRINK) * shrink
                    f = shrink_scene(f, k)
                    person = f.copy()
                    a = shrink_mask(a, k)
                for b, op in active:
                    draw(f, b["layer"], W / 2, b["cy"], opacity=op)
                if draw_chapters(f, chapters, t) or active:
                    f = f * (1 - a[..., None]) + np.asarray(person, np.float32) * a[..., None]

        # 模板场景：同一时刻只能有一个主要效果，先确定当前场景再决定其他效果是否让位。
        scene = next((c for c in template_scenes if c["s"] <= t < c["e"]), None) if template in ("A", "B") else None
        # A 推近：作用于整个场景层（身后大字跟着放大），前景字幕不缩放。
        # 圆窗期间不再推近，否则两种效果会同时出现。
        live_zooms = [] if (scene and scene["type"] == "circle") else zooms
        k, cx, cy = (template_a_zoom(live_zooms, t), W / 2, H * 0.36) if template == "A" else zoom_at(live_zooms, t)
        if k > 1.0001:
            m = np.float32([[k, 0, cx * (1 - k)], [0, k, cy * (1 - k)]])
            f = cv2.warpAffine(f, m, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        # 圆形窗口 + 虚线：整个场景缩小进圆里，字幕仍画在最上层
        cut = next((c for c in cutouts if c["s"] <= t <= c["e"]), None)
        sub_dy = 0.0
        if cut is not None and a is not None:
            p = cu.progress(cut, t)
            f = cu.composite(f, a, cut, cut["_geo"], outline, t, p)
            for lay, ws, wcx, wcy in cut["_words"]:   # 黑底重点词：说到才弹出，跟着圆一起退场
                if t >= ws:
                    k, ka, kb, kdy = enter(t - ws, cut["e"] - t)
                    draw(f, lay, wcx, wcy + kdy, scale=k, opacity=ka * min(1.0, p * 1.5), blur=kb)
            sub_dy = (cu.subtitle_cy(cut) - plan.get("subtitle_cy", 1100)) * p
        else:
            outline.reset()
        if template in ("A", "B"):
            sub_now = next((s for s in template_subs if s['s'] <= t < s['e']), None)
            scene = template_scene_at(template, template_scenes, template_subs, t)
            sub_y = plan.get("subtitle_cy", 1478 if template == 'B' else 1100)
            sub_scale = 1.0
            if scene and scene["type"] == "circle":
                sub_y = template_circle_subtitle_y(scene, t, track, sub_y)
                sub_scale = template_circle_subtitle_width(scene, t, track)
            if scene and template == "A":
                f = template_a_circle(f, scene, t, track)
            elif scene:
                f = template_b_frame(f, a, scene, t, track, template_state, words=sub_now is None)
            for sub in template_subs:
                # B 组全屏隆口艺术字已经是这句的重点表达，此时不再叠底字幕，避免同一句两套字。
                if template == 'B' and scene and scene['type'] == 'headline':
                    break
                if sub["s"] <= t < sub["e"]:
                    k = 1.0
                    if scene and scene["type"] == "circle":
                        # 快规则：字幕宽度不得超过圆窗直径，超宽就按比例缩字号。
                        ink = sub["layer"].ink
                        ink_w = max(1, ink[2] - ink[0])
                        k = min(1.0, sub_scale / ink_w)
                    draw(f, sub["layer"], W / 2, sub_y, scale=k)
        elif template == "C":
            tc_mod.draw_frame(f, frame.astype(np.float32), a, t, tc_big, tc_lines, sys.modules[__name__])
        else:
            draw_items(f, items, title, t, sub_dy)
        draw_chapters(f, chapters, t, front=True)
        enc.stdin.write(np.clip(f, 0, 255).astype(np.uint8).tobytes())
        n += 1
        if n % 300 == 0:
            print(f"{t:6.1f}s", flush=True)

    enc.stdin.close()
    enc.wait()
    dec.wait()
    if mdec is not None:
        # Extra mask frames are valid: the matte is a couple of frames longer than the
        # video. Stop the mask decoder BEFORE closing its stdout, otherwise FFmpeg logs
        # a scary "Error writing trailer: Broken pipe" on shutdown. Only missing
        # *needed* mask frames reject output (counted in matte_short).
        if mdec.poll() is None:
            mdec.terminate()
        try:
            mdec.wait(timeout=5)
        except subprocess.TimeoutExpired:
            mdec.kill()
            mdec.wait()
        mdec.stdout.close()
    if n == 0 or enc.returncode != 0 or dec.returncode != 0:
        raise SystemExit("画面渲染失败：编码或视频解码未完成")
    if matte_short:
        raise SystemExit(f"画面渲染失败：遮罩缺少 {matte_short} 帧，未发布新成片")
    print(f"done {n} frames -> {args.out}")


if __name__ == "__main__":
    main()
