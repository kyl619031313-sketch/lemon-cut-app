"""镜头防抖。auto 跟踪静止背景；on 也必须有背景依据；off 直接保留原画。"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import numpy as np

import background_motion as bg
import resume
from render import FFMPEG

THRESHOLD = 0.5            # 最晃的一秒：背景残余位移，以画面宽度百分比计
MIN_IMPROVEMENT = 0.20
MAX_CROP = 12.0            # 最大固定裁边量（占整幅宽或高的百分比）


def color_args(stream):
    if stream.get("color_transfer") in bg.HDR:
        return ["-pix_fmt", "yuv420p10le", "-color_primaries", stream.get("color_primaries", "bt2020"),
                "-color_trc", stream["color_transfer"], "-colorspace", stream.get("color_space", "bt2020nc")]
    return ["-pix_fmt", "yuv420p"]


def static_crop(motion):
    # 用整条片最不利的旋转与位移计算一个固定裁边，不让画面忽大忽小。
    x, y, turn = motion.corrections.T
    hw, hh = motion.width / 2, motion.height / 2
    c, s = np.abs(np.cos(turn)), np.abs(np.sin(turn))
    zx = (hw - np.abs(x) - 2) / (c * hw + s * hh)
    zy = (hh - np.abs(y) - 2) / (s * hw + c * hh)
    return float(100 * (1 - min(zx.min(), zy.min())))


def candidate(original, folder, mode, rec):
    if mode == "off":
        return None, "已关闭防抖"
    if sys.platform != "darwin" and not bg.MODEL.is_file():
        return None, "本机缺少人物遮罩模型，保留原画"
    masks = bg.PersonMask()
    before = bg.measure(original, masks)
    rec.update(jitter_before=round(before.score, 3), background_coverage=round(before.coverage, 3))
    if not before.reliable:
        return None, "可确认的背景不足，保留原画"
    if mode == "auto" and before.score <= THRESHOLD:
        return None, "背景稳定，保留人物自然动作"
    crop = static_crop(before)
    rec["crop_pct"] = round(crop, 3)
    if crop > MAX_CROP:
        return None, "补偿需要裁去过多画面，保留原画"

    # 由背景角点提供最终的逐帧补偿，FFmpeg 只负责按这些数值变换原图。
    track = folder / "background.trf"
    with track.open("w", encoding="ascii") as f:
        for i, (x, y, turn) in enumerate(before.corrections):
            f.write(f"{i} {x:.6f} {y:.6f} {turn:.9f} 0\n")
    vf = ("vidstabtransform=input=background.trf:relative=0:smoothing=0:"
          f"optzoom=0:zoom={crop:.6f}:interpol=bicubic,unsharp=5:5:0.5:3:3:0")
    stream, _, _ = bg.video_info(original)
    output = folder / "candidate.mp4"
    subprocess.run([FFMPEG, "-v", "error", "-nostdin", "-i", str(original),
                    "-vf", vf, "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264",
                    "-preset", "fast", "-crf", "14", "-fps_mode:v", "passthrough",
                    "-enc_time_base:v", "demux", *color_args(stream), "-c:a", "copy", str(output)],
                   cwd=folder, check=True)

    after = bg.measure(output, masks)
    rec["candidate_jitter"] = round(after.score, 3)
    if (len(after.corrections) != len(before.corrections) or
            (after.width, after.height) != (before.width, before.height) or
            not after.reliable or len(after.windows) != len(before.windows)):
        return None, "处理后未能完整确认背景，保留原画"
    if (before.score - after.score < max(0.10, before.score * MIN_IMPROVEMENT) or
            np.any(after.windows > before.windows + 0.10)):
        return None, "复测未确认背景明显变稳，保留原画"
    rec["jitter_after"] = rec["candidate_jitter"]
    return output, "背景抖动已减轻"


def link_or_copy(src, dst):
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def stabilize(wd, mode):
    record = wd / "stabilize.json"
    previous = resume.read(record)
    if previous is not None:  # 新旧记录均有效，不重复处理已出片工程。
        return previous
    source, raw = wd / "source.mp4", wd / "source-raw.mp4"
    original = raw if raw.is_file() else source
    rec = {"rule": "background-v1", "mode": mode, "threshold": THRESHOLD}
    with tempfile.TemporaryDirectory(prefix=".background-stab-", dir=wd) as tmp:
        stage = Path(tmp)
        try:
            result, reason = candidate(original, stage, mode, rec)
        except bg.MaskUnavailable as exc:
            result, reason = None, f"{exc}，保留原画"
        rec.update(applied=result is not None, reason=reason)
        if result is not None:
            if not raw.exists():
                backup = stage / "original.mp4"
                link_or_copy(source, backup)
                os.replace(backup, raw)
            os.replace(result, source)
        elif raw.is_file() and (not source.exists() or not raw.samefile(source)):
            # 上一次若在替换画面与写记录之间中断，恢复的仍是最初的原片。
            restored = stage / "original.mp4"
            link_or_copy(raw, restored)
            os.replace(restored, source)
        resume.write(record, rec)
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("workdir")
    ap.add_argument("--mode", default="auto", choices=["auto", "on", "off"])
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    wd = Path(args.workdir).resolve()
    with resume.lease(wd / ".stabilize.lock"):
        print(json.dumps(stabilize(wd, args.mode), ensure_ascii=False))


if __name__ == "__main__":
    main()
