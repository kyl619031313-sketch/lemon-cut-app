"""模板配乐风格硬规则。

B 组「干货商务」只能从沉稳/商务向曲库挑，排除可爱俏皮曲（Be Happy 2、Playful、
Owies Ukulele、Playground Fun 等）；A 组「清爽网感」保持轻快不变。
计划生成和混音两处都调用这里，避免 AI 自己挑错风格。
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BGM_LIB = os.path.join(ROOT, "work", "audio", "bgm_lib")
LOCAL = os.path.join(ROOT, "work", "audio", "ab-template-local-20261211")

# 可爱/俏皮向：文件名特征，任一命中即视为不合 B 组风格
CUTE = ("mixkit-823", "be happy", "mixkit-10.mp3", "playful",
        "mixkit-1072", "owies", "mixkit-12", "playground", "ukulele")

# 沉稳/商务向：B 组只允许这些
BUSINESS = ("mixkit-953", "mixkit-1052", "mixkit-529", "mixkit-1167",
            
            "mixkit-1183.", "mixkit-288.", "mixkit-1154.", "mixkit-837.", "mixkit-838.", "mixkit-34.", "mixkit-1002.", "mixkit-732.", "mixkit-615.", "mixkit-606.", "mixkit-613.", "mixkit-797.", "mixkit-646.", "mixkit-647.", "mixkit-131.", "mixkit-1141.")


def _name(path):
    return os.path.basename(str(path or "")).lower()


def is_cute(path):
    return any(marker in _name(path) for marker in CUTE)


def is_business(path):
    return any(marker in _name(path) for marker in BUSINESS) and not is_cute(path)


def _candidates():
    """可用的商务曲：优先默认曲库，附带 B 组本地商务曲。"""
    tracks = []
    lib_path = os.path.join(BGM_LIB, "library.json")
    if os.path.isfile(lib_path):
        try:
            lib = json.load(open(lib_path, encoding="utf-8"))
        except (OSError, ValueError):
            lib = {"tracks": []}
        for track in lib.get("tracks", []):
            if is_business(track.get("file", "")):
                tracks.append((os.path.join(BGM_LIB, track["file"]), float(track.get("dur") or 0)))
    close_up = os.path.join(LOCAL, "mixkit-1167-Close-Up.mp3")
    if os.path.isfile(close_up):
        tracks.append((close_up, 0.0))
    return [t for t in tracks if os.path.isfile(t[0])]


def pick_business(duration=None):
    """按时长挑商务曲：够长优先，其次取最长；没有可用文件返回 None。"""
    tracks = _candidates()
    if not tracks:
        return None
    if duration:
        long_enough = [t for t in tracks if t[1] >= duration]
        if long_enough:
            return min(long_enough, key=lambda t: t[1])[0]
    return max(tracks, key=lambda t: t[1])[0]


def plan_bgm_path(work_dir, duration=None):
    """给计划文件用的相对路径。"""
    track = pick_business(duration)
    if not track:
        return None
    return os.path.relpath(track, work_dir).replace("\\", "/")
