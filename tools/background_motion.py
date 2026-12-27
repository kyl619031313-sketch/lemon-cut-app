"""根据人物遮罩外的背景角点估计机位平移与旋转。坐标用旋正后的原片像素。"""
from dataclasses import dataclass
from fractions import Fraction
import json
import math
from pathlib import Path
import subprocess

import cv2
import numpy as np

from render import FFMPEG, FFPROBE, TONEMAP_VF

MODEL = Path(__file__).resolve().parent.parent / "models" / "rvm_mobilenetv3_fp32.onnx"
HDR = ("arib-std-b67", "smpte2084")


def video_info(path):
    result = subprocess.check_output([FFPROBE, "-v", "error", "-select_streams", "v:0",
                                      "-show_streams", "-of", "json", str(path)])
    stream = json.loads(result)["streams"][0]
    angle = next((s["rotation"] for s in stream.get("side_data_list", []) if "rotation" in s),
                 stream.get("tags", {}).get("rotate", 0))
    size = (stream["width"], stream["height"])
    if round(float(angle) / 90) % 2:
        size = size[::-1]
    for key in ("avg_frame_rate", "r_frame_rate"):
        try:
            fps = float(Fraction(stream.get(key, "0")))
        except (ValueError, ZeroDivisionError):
            continue
        if 0 < fps < 1000:
            return stream, size, fps
    return stream, size, 30.0  # 仅用于分析时间窗，解码、补偿和编码始终沿用原帧。


class MaskUnavailable(RuntimeError):
    """未能确认人物边界时，调用方会保留原画。"""


class PersonMask:
    """用工作台已有的本地抠像模型，把头发、衣服、手和轮廓一起排除。"""
    def __init__(self):
        if __import__("sys").platform == "darwin": return
        try:
            import onnxruntime as ort
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            self.session = ort.InferenceSession(str(MODEL), sess_options=options,
                                                providers=["CPUExecutionProvider"])
        except Exception as exc:
            raise MaskUnavailable(f"人物遮罩模型无法加载（{type(exc).__name__}）") from exc
        self.reset()

    def reset(self):
        self.state = [np.zeros((1, 1, 1, 1), np.float32) for _ in range(4)]

    def background(self, rgb):
        if __import__("sys").platform == "darwin":
            import matte
            try:
                return cv2.erode((matte.mask(rgb)<20).astype(np.uint8),np.ones((13,13),np.uint8))
            except Exception as exc:
                raise MaskUnavailable("系统人像分割不可用") from exc
        src = rgb.transpose(2, 0, 1)[None].astype(np.float32) / 255
        inputs = dict(zip(("r1i", "r2i", "r3i", "r4i"), self.state))
        inputs.update(src=src, downsample_ratio=np.array([0.6], np.float32))
        try:
            _, alpha, *self.state = self.session.run(None, inputs)
        except Exception as exc:
            raise MaskUnavailable(f"人物遮罩无法计算（{type(exc).__name__}）") from exc
        background = (alpha[0, 0] < 0.08).astype(np.uint8)
        return cv2.erode(background, np.ones((13, 13), np.uint8))


def background_step(prev, gray, old_mask, mask, scale):
    # 从远处分开的格子各取少量点，避免一件有纹理的移动物占满候选点。
    h, w = gray.shape
    corners = []
    for row in range(3):
        for col in range(4):
            x, right = col * w // 4, (col + 1) * w // 4
            y, bottom = row * h // 3, (row + 1) * h // 3
            roi = np.s_[y:bottom, x:right]
            pts = cv2.goodFeaturesToTrack(prev[roi], 10, 0.025, 5, mask=old_mask[roi])
            if pts is not None:
                corners.extend(pts[:, 0] + (x, y))
    if len(corners) < 6:
        return None
    a = np.float32(corners)
    b, ok, _ = cv2.calcOpticalFlowPyrLK(prev, gray, a, None, winSize=(15, 15), maxLevel=3)
    back, reverse, _ = cv2.calcOpticalFlowPyrLK(gray, prev, b, None, winSize=(15, 15), maxLevel=3)
    visible = np.isfinite(b).all(axis=1) & (b >= 0).all(axis=1) & (b < (w-1, h-1)).all(axis=1)
    ix, iy = np.clip(np.rint(np.nan_to_num(b)), 0, (w-1, h-1)).astype(int).T
    keep = visible & ok.ravel().astype(bool) & reverse.ravel().astype(bool)
    keep &= (mask[iy, ix] != 0) & (np.linalg.norm(back - a, axis=1) < 0.7)
    a, b = a[keep], b[keep]
    if len(a) < 6:
        return None
    m, inliers = cv2.estimateAffinePartial2D(a, b, method=cv2.RANSAC, ransacReprojThreshold=1.0)
    if m is None:
        return None
    good = inliers.ravel().astype(bool)
    a, b = a[good], b[good]
    if len(a) < 6 or good.mean() < 0.65:
        return None
    cells = (a * (4 / w, 3 / h)).astype(int)
    if len(np.unique(cells, axis=0)) < 3 or np.max(np.ptp(a, axis=0) / (w, h)) < 0.40:
        return None
    angle = math.atan2(m[1, 0], m[0, 0])
    if abs(math.hypot(m[0, 0], m[1, 0]) - 1) > .025 or abs(angle) > .12:
        return None
    cosine, sine = math.cos(angle), math.sin(angle)
    rotation = np.array([[cosine, -sine], [sine, cosine]])
    center = np.array([w / 2, h / 2])
    delta = np.median((b - center) * scale - ((a - center) * scale) @ rotation.T, axis=0)
    if np.max(np.abs(delta) / (scale * (w, h))) > .12:
        return None
    return rotation, delta, angle


@dataclass
class Motion:
    corrections: np.ndarray       # vid.stab 的绝对平移 x、y 及旋转（弧度）
    windows: np.ndarray           # 每秒的背景抖动（画面宽度百分比）
    reliable: bool
    coverage: float
    width: int
    height: int

    @property
    def score(self):
        return float(np.max(self.windows))


def measure(path, mask_model):
    stream, (width, height), fps = video_info(path)
    factor = min(1, 384 / max(width, height))
    w, h = [max(2, 2 * round(n * factor / 2)) for n in (width, height)]
    scale = np.array([width / w, height / h])
    filt = f"scale={w}:{h},"
    if stream.get("color_transfer") in HDR:
        filt += TONEMAP_VF + ","
    args = [FFMPEG, "-v", "error", "-nostdin", "-i", str(path), "-map", "0:v:0",
            "-vf", filt + "format=rgb24", "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    mask_model.reset()
    poses, valid = [], []
    shift, angle = np.zeros(2), 0.0
    previous = previous_mask = None
    with subprocess.Popen(args, stdout=subprocess.PIPE) as proc:
        try:
            while True:
                buf = proc.stdout.read(w*h*3)
                if not buf:
                    break
                rgb = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
                gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
                mask = mask_model.background(rgb)
                step = None if previous is None else background_step(previous, gray, previous_mask, mask, scale)
                if step is not None:
                    rot, delta, da = step
                    shift, angle = rot @ shift + delta, angle + da
                valid.append(step is not None)
                poses.append((*shift, angle))
                previous, previous_mask = gray, mask
        finally:
            proc.stdout.close()
        if proc.wait():
            raise RuntimeError("防抖分析未能完整读取视频")
    if not poses:
        raise ValueError("防抖分析没有读到画面")
    n = len(poses)
    rate = max(1, round(fps))
    valid = np.asarray(valid)
    coverage = float(valid[1:].mean()) if n > 1 else 0.0
    observed = np.flatnonzero(valid)
    longest_gap = max(np.diff(np.r_[-1, observed, n])) - 1
    reliable = n >= max(6, rate // 2) and coverage >= .85 and longest_gap <= max(2, rate // 4)

    path_pose = np.asarray(poses)
    # 背景点丢失可能是切镜。每段从自己的机位开始，窗口不跨越缺口。
    smooth = path_pose.copy()
    starts = np.flatnonzero(~valid)
    for start, end in zip(starts, np.r_[starts[1:], n]):
        radius = min(end - start - 1, max(1, rate // 2))
        if radius == 0:
            continue
        kernel = cv2.getGaussianKernel(2 * radius + 1, max(1, radius / 2)).ravel()
        extended = np.pad(path_pose[start:end], ((radius, radius), (0, 0)), mode="edge")
        smooth[start:end] = np.column_stack([np.convolve(col, kernel, mode="valid") for col in extended.T])
    # 从目标机位映射回当前原图。vid.stab 的反采样旋转与平移符号不同。
    turn = path_pose[:, 2] - smooth[:, 2]
    c, s = np.cos(turn), np.sin(turn)
    x = c * smooth[:, 0] - s * smooth[:, 1] - path_pose[:, 0]
    y = s * smooth[:, 0] + c * smooth[:, 1] - path_pose[:, 1]
    amount = 100 * np.sqrt(x*x + y*y + (np.hypot(width, height) * turn / 2)**2) / width
    windows = [np.sqrt(np.mean(block**2)) for block in np.array_split(amount, max(1, round(n / rate)))]
    return Motion(np.column_stack((x, y, turn)), np.asarray(windows), reliable, coverage, width, height)
