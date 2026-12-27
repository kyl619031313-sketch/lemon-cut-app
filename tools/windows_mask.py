"""人物抠像（RVM）：逐帧输出人物透明度遮罩，存成无损灰度视频。

用法：python matte.py 视频.mp4 遮罩.mkv
- 用和渲染相同的色调映射解码，保证抠像看到的画面和最终画面一致。
- RVM 是循环网络，按顺序逐帧推理，前后帧连贯，头发边缘不易闪烁。
- 注意：RVM 为 GPL-3.0 许可，做样片可以；打包进商业软件前需换成宽松许可的模型。
"""
import os
import subprocess
import sys
import time

import numpy as np
import onnxruntime as ort

sys.path.insert(0, os.path.dirname(__file__))
from render import FFMPEG, TONEMAP_VF, probe_hdr  # noqa: E402

MODEL = os.path.join(os.path.dirname(__file__), "..", "models", "rvm_mobilenetv3_fp32.onnx")
MW, MH = 720, 1280  # 按素材原生分辨率抠，渲染时再放大


def main():
    video, out = sys.argv[1], sys.argv[2]
    sess = ort.InferenceSession(MODEL, providers=["CPUExecutionProvider"])
    color = TONEMAP_VF + "," if probe_hdr(video) else ""
    dec = subprocess.Popen([FFMPEG, "-v", "error", "-i", video, "-vf",
                            f"{color}scale={MW}:{MH}:in_color_matrix=bt709,format=rgb24",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    enc = subprocess.Popen([FFMPEG, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
                            "-s", f"{MW}x{MH}", "-r", "30", "-i", "-", "-c:v", "ffv1", out],
                           stdin=subprocess.PIPE)
    rec = [np.zeros((1, 1, 1, 1), np.float32)] * 4
    ratio = np.array([0.4], np.float32)  # RVM 建议 720p 用 0.4
    n, t0 = 0, time.time()
    while True:
        buf = dec.stdout.read(MW * MH * 3)
        if len(buf) < MW * MH * 3:
            break
        src = np.frombuffer(buf, np.uint8).reshape(MH, MW, 3).astype(np.float32) / 255.0
        src = src.transpose(2, 0, 1)[None]
        _, pha, *rec = sess.run(None, {"src": src, "r1i": rec[0], "r2i": rec[1], "r3i": rec[2],
                                       "r4i": rec[3], "downsample_ratio": ratio})
        enc.stdin.write((np.clip(pha[0, 0], 0, 1) * 255).astype(np.uint8).tobytes())
        n += 1
        if n % 300 == 0:
            print(f"{n} 帧  {n / (time.time() - t0):.1f} 帧/秒", flush=True)
    enc.stdin.close()
    enc.wait()
    print(f"done {n} 帧 -> {out}，平均 {n / (time.time() - t0):.1f} 帧/秒")


if __name__ == "__main__":
    main()
