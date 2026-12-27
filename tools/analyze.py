"""素材体检：自动测出"画面允许做什么"，给效果计划当依据。

用法：python analyze.py 视频.mp4 遮罩.mkv faces.json 输出.json

为什么要有这一步：效果用不用、放哪，取决于素材条件。v1 那条素材的条件靠人眼看出来
（头顶离上沿太近、肩膀贴边），换素材就得重来。这里把它们量化：

- headroom：头顶（人物遮罩最上沿）的 y，取 10% / 50% / 90% 分位。
  头顶上方空位决定"字在人物身后""章节卡放身后""顶部标题"能不能做。
- sub_zone：字幕区（y 1000～1200）背景的亮度。白字要靠和背景的亮度差才看得清；
  背景亮（白墙、浅色衣服）时字幕要自动加深投影或描边。
- title_zone：标题区（y 160～470，去掉人物）背景亮度，同理。
- shoulders_touch_edges：人物是否贴着画面两边（近景自拍常见），影响圆形窗口能否露肩。
- hands_in_sub_zone：手进入字幕区的时间比例（遮罩在字幕区里比躯干更宽的部分），手多时字幕避开或加底。
"""
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from render import FFMPEG, H, TONEMAP_VF, W, probe_hdr  # noqa: E402

SAMPLE_STEP = 1.0  # 每秒取一帧


def frames(path, vf, fmt, ch, step=SAMPLE_STEP):
    p = subprocess.Popen([FFMPEG, "-v", "error", "-i", path, "-vf", f"fps=1/{step},{vf}",
                          "-f", "rawvideo", "-pix_fmt", fmt, "-"], stdout=subprocess.PIPE)
    size = W * H * ch
    while True:
        b = p.stdout.read(size)
        if len(b) < size:
            break
        yield np.frombuffer(b, np.uint8).reshape(H, W, ch) if ch > 1 else np.frombuffer(b, np.uint8).reshape(H, W)
    p.wait()


def luma(rgb):
    return rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722


def main():
    video, matte, faces_path, out = sys.argv[1:5]
    color = TONEMAP_VF + "," if probe_hdr(video) else ""
    vf = f"{color}scale={W}:{H}:in_color_matrix=bt709,format=rgb24"
    tops, sub_l, sub_l_p90, title_l, edge_touch, hands = [], [], [], [], [], []
    for rgb, m in zip(frames(video, vf, "rgb24", 3), frames(matte, f"scale={W}:{H}", "gray", 1)):
        person = m > 128
        rows = np.where(person.any(axis=1))[0]
        tops.append(int(rows[0]) if len(rows) else H)
        y = luma(rgb.astype(np.float32))
        # 字幕区：字幕居中、宽约 700，取中间 760 宽的条带
        band = y[1000:1200, 160:920]
        sub_l.append(float(band.mean()))
        sub_l_p90.append(float(np.percentile(band, 90)))
        tz = y[160:470]
        bg = ~person[160:470]
        title_l.append(float(tz[bg].mean()) if bg.any() else float(tz.mean()))
        # 贴边：画面下半部分左右各 10 列里人物占比
        lower = person[H // 2:]
        edge_touch.append(float(lower[:, :10].mean() + lower[:, -10:].mean()) / 2)
        # 手进字幕区：字幕区每行人物宽度明显大于下方躯干宽度（躯干取 y 1500～1700 的中位宽）
        torso = np.median(person[1500:1700].sum(axis=1))
        zone = person[1000:1200].sum(axis=1)
        hands.append(float((zone > torso * 1.15 + 40).mean()))
    faces = json.load(open(faces_path, encoding="utf-8"))["track"]
    fs = [max(r["faces"], key=lambda f: f["score"]) for r in faces if r["faces"]]

    def pct(a, q):
        return round(float(np.percentile(a, q)), 1) if a else None

    rep = {
        "frames": len(tops),
        "headroom": {"top_p10": pct(tops, 10), "top_p50": pct(tops, 50), "top_p90": pct(tops, 90)},
        "face": {"eyes_p50": pct([f["eyes"] for f in fs], 50), "chin_p50": pct([f["chin"] for f in fs], 50),
                 "chin_p90": pct([f["chin"] for f in fs], 90), "width_p50": pct([f["x1"] - f["x0"] for f in fs], 50)},
        "sub_zone": {"luma_mean": pct(sub_l, 50), "luma_p90": pct(sub_l_p90, 50)},
        "title_zone": {"bg_luma": pct(title_l, 50)},
        "shoulders_touch_edges": pct(edge_touch, 50) > 0.5,
        "hands_in_sub_zone": round(float(np.mean(hands)), 3),
    }
    # 由测量直接得出的约束（规则见 导演规则.md）
    hp = rep["headroom"]["top_p10"]
    rep["constraints"] = {
        "behind_text_ok": bool(fs) and hp >= 230,          # 头顶上方要放得下约 150 px 高的字、再被挡一点
        "top_title_ok": rep["headroom"]["top_p50"] >= 200 or (rep["face"]["eyes_p50"] or 0) - 90 >= 330,
        "subtitle_needs_heavy_shadow": rep["sub_zone"]["luma_p90"] > 170,   # 白字背后亮，要加重投影/描边
        "title_needs_heavy_shadow": rep["title_zone"]["bg_luma"] > 170,
        "cutout_shoulders_out": not rep["shoulders_touch_edges"],
    }
    json.dump(rep, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(rep, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
