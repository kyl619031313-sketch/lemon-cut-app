"""人脸轨迹：每秒采样几帧检测人脸，供字幕、标题避让。

用法：python faces.py 视频.mp4 faces.json [每秒采样数]
输出坐标统一换算到 1080x1920 画布（未推近时）。
"""
import json
import os
import subprocess
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from render import FFMPEG, H, W  # noqa: E402

MODEL = os.path.join(os.path.dirname(__file__), "..", "models", "face_detection_yunet_2023mar.onnx")
DW, DH = 360, 640  # 检测用的缩小尺寸，够用且快


def main():
    video, out = sys.argv[1], sys.argv[2]
    fps = float(sys.argv[3]) if len(sys.argv) > 3 else 5
    if os.name == "nt":  # OpenCV 在 Windows 上打不开带中文的路径，自己读进来再给它
        with open(MODEL, "rb") as f:
            det = cv2.FaceDetectorYN.create("onnx", np.frombuffer(f.read(), np.uint8), np.empty(0, np.uint8), (DW, DH), score_threshold=0.6)
    else:
        det = cv2.FaceDetectorYN.create(MODEL, "", (DW, DH), score_threshold=0.6)
    proc = subprocess.Popen([FFMPEG, "-v", "error", "-i", video, "-vf", f"fps={fps},scale={DW}:{DH}",
                             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], stdout=subprocess.PIPE)
    sx, sy = W / DW, H / DH
    track, n = [], 0
    while True:
        buf = proc.stdout.read(DW * DH * 3)
        if len(buf) < DW * DH * 3:
            break
        img = np.frombuffer(buf, np.uint8).reshape(DH, DW, 3)
        _, faces = det.detect(img)
        rec = {"t": round(n / fps, 3), "faces": []}
        for f in faces if faces is not None else []:
            x, y, w, h = f[:4]
            eyes_y = (f[5] + f[7]) / 2
            rec["faces"].append({
                # YuNet 的框从眉毛附近到下巴；头发和额头另按比例外扩
                "x0": round(float(x * sx)), "x1": round(float((x + w) * sx)),
                "top": round(float((y - 0.35 * h) * sy)),  # 估计头顶
                "eyes": round(float(eyes_y * sy)),
                "chin": round(float((y + h) * sy)),
                "score": round(float(f[14]), 2),
            })
        track.append(rec)
        n += 1
    json.dump({"fps": fps, "track": track}, open(out, "w", encoding="utf-8"), indent=0)
    hits = sum(1 for r in track if r["faces"])
    chins = [max(f["chin"] for f in r["faces"]) for r in track if r["faces"]]
    if not chins:
        print("未检出人脸，跳过人脸位置统计")
        return
    print(f"{n} 帧采样，{hits} 帧有人脸；下巴 y 范围 {min(chins)}–{max(chins)}，中位 {int(np.median(chins))}")


if __name__ == "__main__":
    main()
