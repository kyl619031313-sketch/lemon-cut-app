"""柠剪 v2 全流程本地服务：兼容 M1 草稿、M3 工程/原文/音频，并实现桌面版 5 段全流程接口。
外壳管理进程组及 stdin，不依赖旧工作台，不泄露本机路径或密钥。
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import errno
import hashlib
import http.server
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from urllib.parse import parse_qs, quote, unquote, urlsplit
import wave

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))
import model_settings
import project_cache
import resume
import templates as tpl_mod  # noqa: E402

WINDOWS = os.name == "nt"
if WINDOWS:
    import win_compat  # noqa: E402
else:
    import fcntl  # noqa: E402

VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}
PIPELINE_STEPS = [
    ("stabilize", "镜头防抖"),
    ("audio", "提取音频"),
    ("chunks", "分段识别"),
    ("edit", "剪辑决定"),
    ("cut", "剪辑"),
    ("verify", "剪辑复核"),
    ("faces", "人脸轨迹"),
    ("matte", "抠像"),
    ("analyze", "素材体检"),
    ("plan", "效果计划"),
    ("qa", "质检"),
    ("render", "渲染画面"),
    ("mix", "混音"),
]
STEP_HEADER_RE = re.compile(r"^\[(\d+[a-z]?)/(\d+)\]\s*(.+)$")
# 流水线步骤编号 → 中断后从哪步重做（pipeline.py --from 认的名字）；没列的靠产物是否存在自动接上。
# 剪后复核会改动剪好的视频，所以从剪辑重做
REDO_FROM = {"1": "audio", "2": "chunks", "3": "edit", "4": "cut", "4b": "cut", "5": "faces", "6": "matte",
             "7": "analyze", "8": "plan", "9": "qa", "10": "render", "11": "mix"}
# 流水线步骤编号 → 给界面显示的步骤；多数同名，只列不同的
STEP_KEY = {**REDO_FROM, "0": "stabilize", "2b": "edit", "4b": "verify"}
QA_REJECTED = 21  # 同 delivery.QA_REJECTED：效果计划没通过质检
PATH_LIKE_RE = re.compile(r"(?:/[A-Za-z0-9_.\-\u4e00-\u9fff/]+|[A-Za-z]:\\[^\s\"']+)")
SECRET_LIKE_RE = re.compile(r"(?:sk-[A-Za-z0-9_\-]{8,}|Bearer\s+[A-Za-z0-9._\-]{8,})", re.I)


class Failure(Exception):
    def __init__(self, status, code, msg, **extra):
        self.status = status
        self.body = dict(ok=False, code=code, msg=msg, **extra)


def now_iso():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sanitize_error(msg, fallback="处理失败，请稍后重试。"):
    """面向用户的失败原因严格脱敏：不露本机路径、密钥或内部堆栈。"""
    if not msg:
        return fallback
    text = str(msg).splitlines()[0].strip()
    if "BGM_MISSING" in text or "找不到原配乐" in text:
        return "找不到原配乐，请重新关联配乐后继续。"
    if "API" in text or "401" in text or "余额" in text:
        return "模型服务暂时不可用或余额不足，请检查设置后重试。"
    if text.startswith("步骤失败"):  
        return fallback
    text = SECRET_LIKE_RE.sub("[已隐藏]", text)
    text = PATH_LIKE_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" ：:，,。")
    if not text or len(text) > 120:
        return fallback
    return text + ("。" if not text.endswith(("。", "！", "？")) else "")


# llm_decide 缺密钥、缺接口时固定以这样一行收尾；只用来认出原因，原文（含密钥名称）不给页面
NO_AI_RE = re.compile(r"^没有(?:找到 \w*|这个模型接口)[：:]", re.M)
NO_AI_MSG = "还没有配置 AI，请去模型设置填写密钥，保存后可以接着做。"


def log_size(path):
    try:
        return path.stat().st_size
    except OSError:
        return 0


def ai_not_configured(log, offset):
    """这次运行新写的日志里，有没有「缺 AI 密钥」那一行。以前留下的不算。"""
    try:
        with log.open("rb") as f:
            f.seek(max(offset, log_size(log) - 65536))
            return bool(NO_AI_RE.search(f.read().decode("utf-8", "replace")))
    except OSError:
        return False


def child_pids():
    """本服务名下的全部子孙进程（不管隔了几层），不含查询用的 ps 自己。"""
    ps = subprocess.Popen(["/bin/ps", "-axo", "pid=,ppid="], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        out = ps.communicate(timeout=0.5)[0]
    except subprocess.TimeoutExpired:
        ps.kill()
        ps.wait()
        raise
    kids = {}
    for line in out.splitlines():
        pid, ppid = map(int, line.split())
        kids.setdefault(ppid, []).append(pid)
    found, todo = [], [os.getpid()]
    while todo:
        for pid in kids.get(todo.pop(), []):
            if pid != ps.pid:
                found.append(pid)
                todo.append(pid)
    return found


def signal_all(pids, sig):
    for pid in pids:
        try:
            os.kill(pid, sig)
        except OSError:
            pass


def require(condition):
    if not condition:
        raise ValueError("invalid payload")


def check_draft(draft, segments):
    require(type(draft) is dict and set(draft) == {"edits"})
    require(type(draft["edits"]) is list)
    seen = set()
    for edit in draft["edits"]:
        require(type(edit) is dict)
        key = edit.get("segmentId")
        require(type(key) is str and key in segments and key not in seen)
        seen.add(key)
        if edit.get("action") == "keep":
            require(set(edit) == {"segmentId", "action"})
        else:
            require(edit.get("action") == "replace" and set(edit) == {"segmentId", "action", "text"})
            require(type(edit["text"]) is str and edit["text"].strip())
            edit["text"].encode("utf-8")


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def sync_dir(path):
    """改名也落盘。Windows 不能这样打开文件夹，由文件系统日志保证，跳过。"""
    if WINDOWS:
        return
    parent = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def open_plain(path, flags=os.O_RDONLY):
    """只读打开，不跟随符号链接，不会卡在管道上。"""
    if WINDOWS:
        if os.path.islink(path):
            raise OSError(errno.ELOOP, "symbolic link")
        return os.open(path, flags | os.O_BINARY | os.O_NOINHERIT)
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def atomic_save(path, snapshot):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".saving-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encode(snapshot))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        tmp = None
        sync_dir(path.parent)
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def atomic_write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".render-tmp-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        tmp = None
        sync_dir(path.parent)
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def fast_copy_or_link(src, dst, allow_link=True):
    """同卷优先硬链接（毫秒级），跨卷或不支持时回退原子拷贝。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if allow_link:
        try:
            os.link(src, dst)
            return
        except OSError:
            pass
    fd, tmp = tempfile.mkstemp(dir=dst.parent, prefix=".copy-tmp-")
    try:
        with os.fdopen(fd, "wb") as out_f, open(src, "rb") as in_f:
            shutil.copyfileobj(in_f, out_f, length=1024 * 1024)
            out_f.flush()
            os.fsync(out_f.fileno())
        os.replace(tmp, dst)
        tmp = None
        sync_dir(dst.parent)
    finally:
        if tmp is not None:
            Path(tmp).unlink(missing_ok=True)


def load(path, segments):
    try:
        with open(path, "rb", opener=lambda p, flags: open_plain(p) if WINDOWS else os.open(p, flags | os.O_NOFOLLOW)) as f:
            obj = json.loads(f.read().decode("utf-8"))
        require(type(obj) is dict and set(obj) == {"ok", "rev", "draft", "savedAt"})
        require(obj["ok"] is True and type(obj["rev"]) is int and obj["rev"] > 0)
        stamp = obj["savedAt"]
        require(type(stamp) is str and stamp.endswith("Z") and "T" in stamp)
        datetime.fromisoformat(stamp[:-1])
        check_draft(obj["draft"], segments)
        return obj
    except FileNotFoundError:
        if path.parent.is_dir():
            return dict(ok=True, rev=0, draft={"edits": []}, savedAt=None)
    except (OSError, ValueError, RecursionError):
        pass
    raise Failure(500, "DRAFT_CORRUPT", "草稿无法读取，已保留原文件。")


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def valid_id(value):
    return type(value) is str and value not in ("", ".", "..") and "/" not in value and "\\" not in value and bool(value.encode())


def read_source(path):
    fd = open_plain(path)
    f = os.fdopen(fd, "rb")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        f.close()
        raise OSError("not a regular file")
    return f


def timing(row):
    s, e = row.get("s"), row.get("e")
    if all(type(v) in (int, float) and 0 <= v < 10**10 for v in (s, e)):
        start, end = int(s * 1000 + .5), int(e * 1000 + .5)
        if start < end:
            return start, end
    return None, None


def wav_bytes(channels, width, rate, pcm):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(rate)
        out.writeframes(pcm)
    return buf.getvalue()


def audio_slice(path, row):
    if path is None or row["audio"] is None:
        raise Failure(404, "AUDIO_NOT_FOUND", "没有可播放的音频。")
    try:
        with read_source(path) as f, wave.open(f, "rb") as source:
            rate, width, channels = source.getframerate(), source.getsampwidth(), source.getnchannels()
            total = source.getnframes()
            require(rate > 0 and width in (1, 2, 3, 4) and channels > 0 and source.getcomptype() == "NONE")
            start = max(0, min(total, int(row["startMs"] * rate / 1000)))
            end = max(0, min(total, int((row["endMs"] * rate + 999) / 1000)))
            require(end > start and end - start <= rate * 120)
            source.setpos(start)
            pcm = source.readframes(end - start)
            require(len(pcm) > 0)
            return wav_bytes(channels, width, rate, pcm)
    except FileNotFoundError:
        raise Failure(404, "AUDIO_NOT_FOUND", "找不到音频文件。")
    except (OSError, ValueError, wave.Error, EOFError, struct.error):
        raise Failure(500, "AUDIO_READ_FAILED", "音频无法读取。")


_NORM_RE = re.compile(r"[，。！？、；：,.!?;:…—–·\"'“”‘’()（）【】\[\]《》<>|\s]+")


def _norm_text(s):
    return _NORM_RE.sub("", (s or "").strip())


def _parse_keep(edit_data, chunks_list):
    """解析 edit.json 的 keep 字段：兼容真实对象数组 [{"i":0,"text":...}] 与整数数组 [0,1]。"""
    all_ids = [c["i"] for c in chunks_list]
    if not isinstance(edit_data, dict) or not isinstance(edit_data.get("keep"), list):
        return [{"i": c["i"], "text": c.get("text") or ""} for c in chunks_list], set()
    kept_items = []
    kept_set = set()
    by_i = {c["i"]: c.get("text") or "" for c in chunks_list}
    for entry in edit_data["keep"]:
        if isinstance(entry, dict) and type(entry.get("i")) is int:
            ci = entry["i"]
            if ci in by_i and ci not in kept_set:
                kept_set.add(ci)
                kept_items.append({"i": ci, "text": entry.get("text") if isinstance(entry.get("text"), str) else by_i[ci]})
        elif type(entry) is int:
            ci = entry
            if ci in by_i and ci not in kept_set:
                kept_set.add(ci)
                kept_items.append({"i": ci, "text": by_i[ci]})
    cut_indices = {ci for ci in all_ids if ci not in kept_set}
    return kept_items, cut_indices


def _map_subtitles_to_chunks(chunks_list, edit_data, plan_subs):
    """将 plan.subtitles 精确归属到保留句 chunk_i（支持 1 句拆多条字幕、无 chunkIndex，不盲猜）。"""
    kept_items, cut_indices = _parse_keep(edit_data, chunks_list)
    kept_ids = [k["i"] for k in kept_items]
    kept_set = set(kept_ids)
    mapping = {ci: [] for ci in kept_ids}
    if not plan_subs or not kept_items:
        return mapping, kept_items, cut_indices

    # 若全部字幕都已有有效 chunkIndex，直接使用
    if all(type(sub.get("chunkIndex")) is int and sub["chunkIndex"] in kept_set for sub in plan_subs):
        for pos, sub in enumerate(plan_subs):
            mapping[sub["chunkIndex"]].append(pos)
        return mapping, kept_items, cut_indices

    # 顺序文本对齐：按 keep 顺序将每条字幕归属到对应句子
    by_i_chunk = {c["i"]: _norm_text(c.get("text")) for c in chunks_list}
    targets = []
    for k in kept_items:
        t_edit = _norm_text(k.get("text"))
        t_chunk = by_i_chunk.get(k["i"], "")
        targets.append({
            "i": k["i"],
            "full": t_edit or t_chunk,
            "alt": t_chunk,
            "rem": t_edit or t_chunk,
            "rem_alt": t_chunk,
        })

    def _matches_target(sub_norm, tgt):
        if not sub_norm:
            return False
        for key in ("rem", "rem_alt", "full", "alt"):
            cand = tgt[key]
            if not cand:
                continue
            if cand.startswith(sub_norm) or sub_norm in cand:
                return True
            # 容忍 1-2 字识别差异：按字符重合度判断
            if len(sub_norm) >= 2:
                common = sum(1 for ch in sub_norm if ch in cand)
                if common / len(sub_norm) >= 0.75:
                    return True
        return False

    def _consume(sub_norm, tgt):
        for rk in ("rem", "rem_alt"):
            cand = tgt[rk]
            if not cand or not sub_norm:
                continue
            if cand.startswith(sub_norm):
                tgt[rk] = cand[len(sub_norm):]
            elif sub_norm in cand:
                pos = cand.index(sub_norm)
                tgt[rk] = cand[pos + len(sub_norm):]
            else:
                # 按长度消耗前缀
                tgt[rk] = cand[min(len(cand), len(sub_norm)):]

    cur = 0
    for pos, sub in enumerate(plan_subs):
        if type(sub.get("chunkIndex")) is int and sub["chunkIndex"] in kept_set:
            mapping[sub["chunkIndex"]].append(pos)
            continue
        sn = _norm_text(sub.get("text"))
        if not sn:
            continue
        assigned = False
        # 先看当前句是否还有剩余且匹配
        if cur < len(targets):
            t_cur = targets[cur]
            cur_has_rem = bool(t_cur["rem"] or t_cur["rem_alt"])
            cur_match = cur_has_rem and _matches_target(sn, t_cur)
            next_match = (cur + 1 < len(targets)) and _matches_target(sn, targets[cur + 1])
            # 若当前句已分配过字幕且当前句已消耗完（或明显匹配下一句开头而非当前剩余），推进到下一句
            if (not cur_match) and next_match:
                cur += 1
                mapping[targets[cur]["i"]].append(pos)
                _consume(sn, targets[cur])
                assigned = True
            elif cur_match:
                # 若当前句已匹配过且下一句精确以 sn 开头而当前剩余不以 sn 开头，推进
                if mapping[t_cur["i"]] and next_match and not t_cur["rem"].startswith(sn) and targets[cur + 1]["rem"].startswith(sn):
                    cur += 1
                    mapping[targets[cur]["i"]].append(pos)
                    _consume(sn, targets[cur])
                else:
                    mapping[t_cur["i"]].append(pos)
                    _consume(sn, t_cur)
                assigned = True
        if not assigned:
            # 向后查找后续保留句，找不到则不猜位置
            for nxt in range(cur + 1, len(targets)):
                if _matches_target(sn, targets[nxt]):
                    cur = nxt
                    mapping[targets[cur]["i"]].append(pos)
                    _consume(sn, targets[cur])
                    assigned = True
                    break
    return mapping, kept_items, cut_indices


def _redistribute_text_to_subs(subs, sub_indices, new_sentence):
    """将整句新文字分配到该句归属的 1..k 条字幕上，不改时间轴、不动其他句。"""
    k = len(sub_indices)
    if k == 0:
        return
    clean = new_sentence.strip()
    if k == 1:
        subs[sub_indices[0]]["text"] = clean.replace("|", "")
        return
    # 若带 | 且段数吻合，直接按段分配
    if "|" in clean:
        parts = [p.strip() for p in clean.split("|") if p.strip()]
        if len(parts) == k:
            for si, txt in zip(sub_indices, parts):
                subs[si]["text"] = txt
            return
    # 若按自然标点分句恰好等于 k 段，直接分配
    p_parts = [p.strip() for p in re.split(r"[，。！？；、,;!?|]+", clean) if p.strip()]
    if len(p_parts) == k:
        for si, txt in zip(sub_indices, p_parts):
            subs[si]["text"] = txt
        return
    # 否则按原有各条字幕字符数占比均匀切分，确保每条至少 1 字
    plain = clean.replace("|", "")
    weights = [max(1, len(_norm_text(subs[si].get("text")))) for si in sub_indices]
    total_w = sum(weights)
    n = len(plain)
    if n <= k:
        for idx_p, si in enumerate(sub_indices):
            subs[si]["text"] = plain[idx_p:idx_p + 1] if idx_p < n else ""
        return
    cursor = 0
    for idx_p, si in enumerate(sub_indices):
        remain_slots = k - idx_p - 1
        if remain_slots == 0:
            subs[si]["text"] = plain[cursor:]
        else:
            share = max(1, round(n * weights[idx_p] / total_w))
            share = min(share, n - cursor - remain_slots)
            subs[si]["text"] = plain[cursor:cursor + share]
            cursor += share


def _has_big_word(plan, scene):
    """这一项是不是人身后的大字：C 是 behind 事件，D 是带字的段落。"""
    return scene.get("type") == "behind" or plan.get("template") == "D" and bool(scene.get("words"))


def _sync_big_words(old, new):
    """人身后的大字取自字幕原话：那句改了字，大字跟着改；对不上新字幕的就去掉，不留旧话在画面上。"""
    before, after = old.get("subtitles") or [], new.get("subtitles") or []
    scenes = new.get("scenes")
    if len(before) != len(after) or not isinstance(scenes, list):
        return
    kept, gone = [], []
    for scene in scenes:
        if not isinstance(scene, dict) or not _has_big_word(new, scene) or scene not in (old.get("scenes") or []):
            kept.append(scene)
            continue
        word = _norm_text("".join(scene.get("words") or []))
        near = [i for i, x in enumerate(before) if x["s"] < scene["e"] and x["e"] > scene["s"] - 1]
        home = next((i for i in near if word and word in _norm_text(before[i].get("text"))), None)
        if home is None or any(word in _norm_text(after[i].get("text")) for i in near):
            kept.append(scene)
            continue
        was, now = _norm_text(before[home].get("text")), _norm_text(after[home].get("text"))
        at = was.index(word)
        head, tail = was[:at], was[at + len(word):]
        if len(now) >= len(head) + len(tail) and now.startswith(head) and now.endswith(tail):
            fresh = now[at:len(now) - len(tail)]
        else:
            fresh = now[at:at + len(word)] if len(now) == len(was) else ""
        if 2 <= len(fresh) <= 5:
            kept.append({**scene, "words": [fresh]})
        else:
            gone.append(scene["s"])
            if new.get("template") == "D":       # D 的段落首尾相接，只拿掉字，段落留着
                kept.append({**scene, "words": []})
    new["scenes"] = kept
    if gone and isinstance(new.get("sfx"), list):  # 大字没了，它的进场音效也去掉
        new["sfx"] = [x for x in new["sfx"] if not (x.get("why") == "背后大字进场" and x.get("t") in gone)]


def _save_edited_plan(path, plan):
    _sync_big_words(json.loads(path.read_text("utf-8")), plan)
    atomic_save(path, plan)


def _load_project_align(directory):
    """读取工程 chunks/edit/plan 并计算保留句到字幕条目的映射。"""
    chunks_list = []
    if (directory / "chunks.json").is_file():
        try:
            chunks_list = json.loads((directory / "chunks.json").read_text("utf-8")).get("chunks") or []
        except Exception:
            chunks_list = []
    edit_data = None
    if (directory / "edit.json").is_file():
        try:
            edit_data = json.loads((directory / "edit.json").read_text("utf-8"))
        except Exception:
            edit_data = None
    plan = None
    if (directory / "plan.json").is_file():
        try:
            plan = json.loads((directory / "plan.json").read_text("utf-8"))
        except Exception:
            plan = None
    plan_subs = (plan.get("subtitles") or []) if isinstance(plan, dict) else []
    mapping, kept_items, cut_indices = _map_subtitles_to_chunks(chunks_list, edit_data, plan_subs)
    return chunks_list, edit_data, plan, mapping, kept_items, cut_indices


def _output_timeline_map(directory, chunks_list):
    """读取成片内每句的 outStartMs / outEndMs（取归属字幕最早开始到最晚结束）和 cut 状态。"""
    _, _, plan, mapping, _, cut_indices = _load_project_align(directory)
    out_map = {}
    if isinstance(plan, dict):
        subs = plan.get("subtitles") or []
        for ci, idxs in mapping.items():
            starts, ends = [], []
            for si in idxs:
                os_ms, oe_ms = timing(subs[si])
                if os_ms is not None:
                    starts.append(os_ms)
                    ends.append(oe_ms)
            if starts:
                out_map[ci] = (min(starts), max(ends))
    return out_map, cut_indices, isinstance(plan, dict)


def unsure_chunks(directory, chunks_list):
    """拿不准的句子：段号 → {text 拿不准的字, suggest 建议, why 说明（有才带）}；剪辑记录坏了返回 None。

    来源是听写记的 review、剪辑记录里的 uncertain 和 review。说明里引的字原文中有就标那几个字，
    对不上就标整句；剪辑记录不给现成的改法，suggest 留空，不替它编。"""
    texts = {c["i"]: c["text"] for c in chunks_list if c.get("text")}
    found = {}

    def add(i, words, suggest="", why=""):
        if i not in texts:  # 没有原文的句子没法给人看
            return
        old = found.setdefault(i, {"text": next((w for w in words if w and w in texts[i]), texts[i]),
                                   "suggest": suggest})
        whys = old["why"].split("；") if "why" in old else []
        if why and why not in whys:
            old["why"] = "；".join(whys + [why])

    for c in chunks_list:
        r = c.get("review")
        if isinstance(r, dict) and isinstance(r.get("suggest"), str) and isinstance(r.get("text"), str) and r["text"]:
            add(c["i"], [r["text"]], r["suggest"])
    try:
        with read_source(directory / "edit.json") as f:
            edit = json.loads(f.read().decode("utf-8"))
        require(type(edit) is dict)
    except FileNotFoundError:
        return found
    except (OSError, ValueError, RecursionError):
        return None

    def rows(name):
        got = edit.get(name)
        return [r for r in (got if isinstance(got, list) else []) if isinstance(r, dict) and type(r.get("i")) is int]

    for r in rows("keep"):
        note = r.get("uncertain")
        if isinstance(note, str) and note.strip():
            add(r["i"], re.findall(r"[“「『\"]([^“”「」『』\"]+)[”」』\"]", note), why=note.strip())
    for r in rows("review"):
        text, why = r.get("text"), r.get("why")
        add(r["i"], [text] if isinstance(text, str) else [], why=why.strip() if isinstance(why, str) else "")
    return found


def source_rows(directory, key, mapping, info):
    chunks_path = directory / "chunks.json"
    with read_source(chunks_path) as f:
        info["updatedAt"] = datetime.fromtimestamp(os.fstat(f.fileno()).st_mtime, timezone.utc).isoformat().replace("+00:00", "Z")
        data = json.loads(f.read().decode("utf-8"))
    require(type(data) is dict and type(data.get("chunks")) is list)
    has_audio = (directory / "audio16k.wav").is_file()
    out_map, cut_indices, has_plan = _output_timeline_map(directory, data["chunks"])
    rows, indices = {}, set()
    for order, row in enumerate(data["chunks"]):
        require(type(row) is dict and type(row.get("i")) is int and row["i"] >= 0 and row["i"] not in indices)
        require(row.get("text") is None or type(row.get("text")) is str)
        indices.add(row["i"])
        sid = f"c{row['i']}" if mapping is None else mapping.get(str(row["i"]))
        require(valid_id(sid) and sid not in rows)
        start, end = timing(row)
        audio = None
        if has_audio and start is not None and end - start <= 120000:
            audio = f"/api/v2/projects/{quote(key, safe='')}/segments/{quote(sid, safe='')}/audio"
        is_cut = bool(row.get("cut", False)) or (row["i"] in cut_indices)
        if is_cut:
            out_s, out_e = None, None
        elif row["i"] in out_map:
            out_s, out_e = out_map[row["i"]]
        elif not has_plan:
            out_s, out_e = start, end
        else:
            out_s, out_e = None, None
        item = dict(
            segmentId=sid,
            order=order,
            text=row.get("text"),
            startMs=start,
            endMs=end,
            outStartMs=out_s,
            outEndMs=out_e,
            cut=is_cut,
            audio=audio,
        )
        rows[sid] = item
    require(mapping is None or set(mapping) == {str(i) for i in indices})
    unsure = unsure_chunks(directory, data["chunks"])
    for item, c in zip(rows.values(), data["chunks"]):
        if unsure and c["i"] in unsure and not item["cut"]:
            item["review"] = unsure[c["i"]]
    # 首页的数和改字页的标记是同一份
    info["unsure"] = None if unsure is None else {sid for sid, item in rows.items() if "review" in item}
    return rows


def catalog(path, root):
    entries = (json.loads(path.read_text("utf-8"), object_pairs_hook=unique_object)
               if path else {"demo": ["s1", "s2"]})
    require(type(entries) is dict)
    projects, segments, audio, dirs = [], {}, {}, {}
    for key, spec in entries.items():
        if not valid_id(key):
            title = (spec.get("title").strip()
                     if isinstance(spec, dict) and isinstance(spec.get("title"), str) and spec["title"].strip()
                     else str(key))
            projects.append(dict(id=key, title=title, template="auto", status="failed", updatedAt=None))
            segments[key] = None
            continue
        info = dict(id=key, title=key, template="auto", status="done", updatedAt=None)
        projects.append(info)
        if type(spec) is list:
            require(all(valid_id(i) for i in spec) and len(set(spec)) == len(spec))
            segments[key] = {i: dict(segmentId=i, order=n, text=None, startMs=None, endMs=None,
                                     outStartMs=None, outEndMs=None, cut=False, audio=None)
                             for n, i in enumerate(spec)}
            continue
        require(type(spec) is dict and type(spec.get("directory")) is str and spec["directory"].strip())
        directory = (path.parent / spec["directory"]).resolve()
        if directory == root or directory in root.parents:
            raise SystemExit("草稿目录必须放在原工程外。")
        dirs[key] = directory
        title = spec.get("title", directory.name)
        require(type(title) is str and title.strip() and title.encode())
        info["title"] = title
        try:
            mapping = spec.get("segmentIds")
            require(mapping is None or type(mapping) is dict)
            segments[key] = source_rows(directory, key, mapping, info)
            audio[key] = directory / "audio16k.wav"
        except (OSError, ValueError, RecursionError, OverflowError):
            info["status"] = "failed"
            segments[key] = None
    return projects, segments, audio, dirs


class Store:
    def __init__(self, root, registry):
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root = root
        self.guard = (root / ".writer.lock").open("a+b")
        if WINDOWS:
            win_compat.lock_or_fail(self.guard)
        else:
            fcntl.flock(self.guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.lock = threading.Lock()
        self.projects = {}
        require(type(registry) is dict)
        for key, ids in registry.items():
            self.register(key, ids)

    def register(self, key, ids):
        require(key and type(ids) is list and all(type(i) is str and i for i in ids))
        require(len(set(ids)) == len(ids))
        with self.lock:
            path = self.root / (hashlib.sha256(key.encode()).hexdigest() + ".json")
            old_lock = self.projects[key][2] if key in self.projects else threading.Lock()
            self.projects[key] = (path, set(ids), old_lock)

    def access(self, key, request, stopping):
        with self.lock:
            entry = self.projects.get(key)
        if entry is None:
            raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
        path, segments, lock = entry
        with lock:
            if stopping.is_set():
                raise Failure(503, "STOPPING", "服务正在退出。")
            old = load(path, segments)
            if request is None:
                return old
            try:
                require(type(request) is dict and set(request) == {"draft", "baseRev"})
                require(type(request["baseRev"]) is int and request["baseRev"] >= 0)
                check_draft(request["draft"], segments)
            except ValueError:
                raise Failure(422, "INVALID_DRAFT", "请检查版本号、段落和修改内容。")
            if request["baseRev"] != old["rev"]:
                raise Failure(409, "REV_CONFLICT", "草稿已更新", currentRev=old["rev"])
            new = dict(ok=True, rev=old["rev"] + 1, draft=request["draft"], savedAt=now_iso())
            try:
                atomic_save(path, new)
            except OSError as exc:
                if exc.errno in (errno.ENOSPC, errno.EDQUOT):
                    raise Failure(507, "DISK_FULL", "磁盘空间不足。")
                raise Failure(500, "WRITE_FAILED", "未能确认保存，请重新读取草稿。")
            return new

    def force_write(self, key, draft_obj, stopping):
        """内部联动写入草稿（如 edit-command 改字幕或撤销时同步草稿），rev 严格递增不倒退。"""
        with self.lock:
            entry = self.projects.get(key)
        if entry is None:
            return None
        path, segments, lock = entry
        with lock:
            if stopping.is_set():
                raise Failure(503, "STOPPING", "服务正在退出。")
            old = load(path, segments)
            check_draft(draft_obj, segments)
            new = dict(ok=True, rev=old["rev"] + 1, draft=draft_obj, savedAt=now_iso())
            atomic_save(path, new)
            return new


def _ff_tool(name):
    d = os.environ.get("KOUBO_FFMPEG_DIR")
    if WINDOWS:
        name += ".exe"
    if d and (Path(d) / name).is_file():
        return str(Path(d) / name)
    return shutil.which(name)


class Films:
    """工程列表用的成片时长和缩略图。只认读得出来的成片，读不出就是没有。"""

    def __init__(self, cache_dir):
        self.cache_dir = cache_dir
        self.known = {}
        self.slots = threading.Semaphore(2)  # 首页一次要很多张图，别同时起一堆 ffmpeg

    @staticmethod
    def stamp(film):
        st = film.stat()
        return f"{st.st_mtime_ns:x}-{st.st_size:x}"

    def info(self, film):
        """返回 (时长毫秒, 版本)；没有成片或读不出时长时是 (None, None)。"""
        try:
            ver = self.stamp(film)
        except OSError:
            return None, None
        old = self.known.get(film)
        if old is None or old[1] != ver:
            tool = _ff_tool("ffprobe")
            if tool is None:
                return None, None
            try:
                r = subprocess.run([tool, "-v", "error", "-select_streams", "v:0", "-show_entries",
                                    "stream=codec_type:format=duration", "-of", "json", str(film)],
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                return None, None  # 这次没读成，下次再读
            try:
                got = json.loads(r.stdout)
                ms = int(float(got["format"]["duration"]) * 1000 + .5) if r.returncode == 0 and got["streams"] else 0
            except (ValueError, KeyError, TypeError, OverflowError):
                ms = 0
            old = self.known[film] = (ms if ms > 0 else None, ver)
        return old if old[0] else (None, None)

    def source_ms(self, d):
        """用户导入的原视频时长；找不到、读不出、说不清是哪个文件都是 None。"""
        found = [p for p in (d / f"source{ext}" for ext in sorted(VIDEO_EXTS)) if p.is_file()]
        if len(found) > 1:  # 有好几个就只认工程里记下的那个
            try:
                name = json.loads((d / "project.json").read_text("utf-8")).get("sourceFile")
            except (OSError, ValueError, AttributeError):
                return None
            found = [p for p in found if p.name == name]
        return self.info(found[0])[0] if found else None

    def pick(self, d):
        """缩略图取哪个视频：先成片，没有或读不出就用原视频。返回 (视频, 时长, 版本)。"""
        for film in [d / "source-样片.mp4"] + [d / f"source{ext}" for ext in sorted(VIDEO_EXTS)]:
            ms, ver = self.info(film)
            if ms:
                return film, ms, ver
        return None, None, None

    def thumb(self, pid, d):
        """视频第 1 秒的画面（短片取中间），240 宽 JPEG；存在数据目录里，视频换了就重取。"""
        missing = Failure(404, "THUMB_NOT_FOUND", "这个工程还没有缩略图。")
        with self.slots:
            film, ms, ver = self.pick(d)
            tool = _ff_tool("ffmpeg")
            if ms is None:
                raise missing
            name = hashlib.sha256(pid.encode()).hexdigest()
            dst = self.cache_dir / f"{name}-{ver}.jpg"
            try:
                return dst.read_bytes()
            except OSError:
                pass
            if tool is None:
                raise missing
            try:
                r = subprocess.run([tool, "-v", "error", "-ss", f"{min(1.0, ms / 2000):.3f}", "-i", str(film),
                                    "-frames:v", "1", "-vf", "scale=240:-2", "-q:v", "4",
                                    "-f", "image2pipe", "-c:v", "mjpeg", "-"],
                                   stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                raise missing
            if r.returncode or not r.stdout.startswith(b"\xff\xd8"):
                raise missing
            try:
                if self.stamp(film) == ver:  # 取图时视频刚好换了，就不存
                    atomic_write_bytes(dst, r.stdout)
                    for p in self.cache_dir.glob(name + "-*.jpg"):
                        if p != dst:
                            p.unlink(missing_ok=True)
            except OSError:
                pass  # 存不下也照样给图
            return r.stdout


def _probe_video(path):
    ffprobe = _ff_tool("ffprobe")
    if ffprobe and path.is_file():
        try:
            r = subprocess.run(
                [ffprobe, "-v", "error", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height:format=duration",
                 "-of", "json", str(path)],
                capture_output=True, text=True, timeout=5, check=True,
            )
            info = json.loads(r.stdout)
            dur = float(info.get("format", {}).get("duration", 0) or 0)
            streams = info.get("streams") or [{}]
            w = int(streams[0].get("width", 1080) or 1080)
            h = int(streams[0].get("height", 1920) or 1920)
            if dur > 0:
                return int(dur * 1000 + 0.5), w, h
        except Exception:
            pass
    plan_p = path.parent / "plan.json"
    if plan_p.is_file():
        try:
            plan = json.loads(plan_p.read_text("utf-8"))
            subs = plan.get("subtitles") or []
            if subs:
                return int(max(float(s.get("e", 0)) for s in subs) * 1000 + 0.5), 1080, 1920
        except Exception:
            pass
    return 5000, 1080, 1920


def _mock_mp4_bytes(tag=b"MOCK"):
    ftyp = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isommp41"
    payload = b"KOUBO_MOCK_MP4_" + tag + b"\x00" * 512
    mdat = struct.pack(">I", len(payload) + 8) + b"mdat" + payload
    return ftyp + mdat


def _make_mock_wav(dst, seconds=6.0, rate=16000):
    pcm = b"\x00\x00" * int(seconds * rate)
    atomic_write_bytes(dst, wav_bytes(1, 2, rate, pcm))


def _safe_filename(name):
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', "_", (name or "成片").strip()).strip("._ ")
    return cleaned[:60] or "成片"


def _sid_to_chunk_index(sid, seg_rows=None, chunks_list=None):
    """将 segmentId（支持默认 c{i} 与登记表自定义编号如 s2）映射回 chunks.json 的 chunk i。"""
    if not isinstance(sid, str) or not sid:
        return None
    if isinstance(seg_rows, dict) and sid in seg_rows:
        order = seg_rows[sid].get("order")
        if isinstance(order, int) and isinstance(chunks_list, list) and 0 <= order < len(chunks_list):
            ci = chunks_list[order].get("i")
            if isinstance(ci, int):
                return ci
    m = re.fullmatch(r"c(\d+)", sid)
    if m:
        return int(m.group(1))
    return None


def _chunk_index_to_sid(ci, seg_rows=None, chunks_list=None):
    """将 chunk i 反向映射为当前工程的 segmentId（优先登记表自定义编号）。"""
    if isinstance(seg_rows, dict) and isinstance(chunks_list, list):
        order_for_ci = None
        for idx, ch in enumerate(chunks_list):
            if ch.get("i") == ci:
                order_for_ci = idx
                break
        if order_for_ci is not None:
            for sid, row in seg_rows.items():
                if row.get("order") == order_for_ci:
                    return sid
    return f"c{ci}"


def _apply_single_point_edit(plan, instruction, target, mapping=None, kept_items=None, seg_rows=None, chunks_list=None):
    """纯本地确定性单点修改：只改指到的那一处，不调用付费模型，其余条目保持原样。
    编号约定：「第 N 句」按未剪掉的保留句数（1-based）；target.segmentId 优先于文字里的 N。
    无法理解的指令（如无「改成/改为/换成/变为」）返回 422 EDIT_NOT_UNDERSTOOD，绝不印到视频上。
    """
    subs = plan.get("subtitles") or []
    scenes = plan.get("scenes") or []
    keywords = plan.get("keywords") or []

    t_type = (target or {}).get("type")
    t_index = (target or {}).get("index")
    t_sid = (target or {}).get("segmentId")

    text_inst = instruction.strip()
    m_nth_rep = re.search(r"第\s*(\d+)\s*句(?:里|中)?(?:的)?\s*[「\"'“]?([^」\"'”\n]+?)[」\"'”]?\s*(?:改成|改为|换成|变为)\s*[「\"'“]?([^」\"'”\n]+)[」\"'”]?", text_inst)
    m_nth = re.search(r"第\s*(\d+)\s*句\s*(?:改成|改为|换成|变为)\s*[「\"'“]?([^」\"'”\n]+)[」\"'”]?", text_inst)
    m_rep = re.search(r"把\s*(?:第\s*\d+\s*句(?:里|中)?(?:的)?\s*)?[「\"'“]?([^」\"'”\n]+?)[」\"'”]?\s*(?:改成|改为|换成|变为)\s*[「\"'“]?([^」\"'”\n]+)[」\"'”]?", text_inst)
    m_to = re.search(r"(?:改成|改为|换成|变为)\s*[「\"'“]?([^」\"'”\n]+)[」\"'”]?", text_inst)
    m_del_behind = re.search(r"(?:删掉|删除|去掉).*?(?:大字|标题)\s*[「\"'“]?([^」\"'”\n]*)[」\"'”]?", text_inst)

    if t_type == "behind" or (t_type is None and m_del_behind):
        behind_idx = [i for i, sc in enumerate(scenes) if _has_big_word(plan, sc)]
        if not behind_idx:
            raise Failure(422, "TARGET_NOT_FOUND", "工程里没有可修改的背后大字。")
        pick = None
        if isinstance(t_index, int) and 0 <= t_index < len(behind_idx):
            pick = behind_idx[t_index]
        elif m_del_behind and m_del_behind.group(1).strip():
            needle = m_del_behind.group(1).strip()
            for bi in behind_idx:
                if needle in "".join(scenes[bi].get("words", [])):
                    pick = bi
                    break
        if pick is None:
            pick = behind_idx[0]
        before = "".join(scenes[pick].get("words", []))
        if "删" in text_inst or "去" in text_inst:
            if plan.get("template") == "D":
                scenes[pick]["words"] = []
            else:
                scenes.pop(pick)
            return dict(type="behind", index=pick, segmentId=None, before=before, after=None), len(subs) + len(scenes)
        if not (m_rep or m_to):
            raise Failure(422, "EDIT_NOT_UNDERSTOOD", "现在只会改字。可以这样说：把“色文”改成“色温”")
        new_word = (m_rep.group(2) if m_rep else m_to.group(1)).strip()
        if not new_word or len(new_word) > 5:
            raise Failure(422, "INVALID_EDIT", "背后大字请控制在 1 到 5 个字以内。")
        if plan.get("template") == "D" and not any(
                new_word in _norm_text(x.get("text")) for x in subs if x["s"] < scenes[pick]["e"] and x["e"] > scenes[pick]["s"]):
            raise Failure(422, "INVALID_EDIT", "这个模板的大字取自字幕原话，请换成这几句字幕里有的词。")
        scenes[pick]["words"] = [new_word]
        return dict(type="behind", index=pick, segmentId=None, before=before, after=new_word), len(subs) + len(scenes) - 1

    # 字幕修改必须有明确的改字意图，听不懂一律回 422 EDIT_NOT_UNDERSTOOD，绝不把指令印成字幕
    if not (m_nth_rep or m_nth or m_rep or m_to):
        raise Failure(422, "EDIT_NOT_UNDERSTOOD", "现在只会改字。可以这样说：把“色文”改成“色温”")

    if not subs:
        raise Failure(422, "TARGET_NOT_FOUND", "当前工程还没有可修改的字幕。")

    kept_ids = [k["i"] for k in (kept_items or [])]
    mapping = mapping or {}

    # 按句子定位：优先级 segmentId > target.index(未剪保留句 0-based) > 指令「第N句」(未剪保留句 1-based) > 把X改成Y 匹配
    target_ci = None
    nth_match = m_nth or m_nth_rep
    if isinstance(t_sid, str) and t_sid:
        cand_ci = _sid_to_chunk_index(t_sid, seg_rows=seg_rows, chunks_list=chunks_list)
        if cand_ci is not None and cand_ci in mapping and mapping[cand_ci]:
            target_ci = cand_ci
        else:
            raise Failure(404, "TARGET_NOT_FOUND", "找不到这句对应的成片字幕。")
    elif isinstance(t_index, int):
        if 0 <= t_index < len(kept_ids):
            cand_ci = kept_ids[t_index]
            if mapping.get(cand_ci):
                target_ci = cand_ci
            else:
                raise Failure(422, "TARGET_NOT_FOUND", "这句没有对应到成片字幕，暂时不能修改。")
        else:
            raise Failure(422, "TARGET_NOT_FOUND", "找不到第这么靠后的句子。")
    elif nth_match:
        nth = int(nth_match.group(1)) - 1
        if 0 <= nth < len(kept_ids) and mapping.get(kept_ids[nth]):
            target_ci = kept_ids[nth]
        else:
            raise Failure(422, "TARGET_NOT_FOUND", "没找到第" + nth_match.group(1) + "句。")
    elif m_rep:
        old_part = m_rep.group(1).strip()
        for ci in kept_ids:
            sub_idxs = mapping.get(ci) or []
            joined = "".join(subs[si].get("text", "") for si in sub_idxs)
            if old_part and old_part in joined:
                target_ci = ci
                break

    if target_ci is None or not mapping.get(target_ci):
        raise Failure(422, "TARGET_NOT_FOUND", "没找到要改的那一句，请指明句号或原文词。")

    sub_idxs = mapping[target_ci]
    before_full = "".join(subs[si].get("text", "") for si in sub_idxs)
    if m_nth:
        new_full = m_nth.group(2).strip()
    elif m_nth_rep:
        old_part, new_part = m_nth_rep.group(2).strip(), m_nth_rep.group(3).strip()
        new_full = before_full.replace(old_part, new_part, 1) if old_part in before_full else new_part
    elif m_rep:
        old_part, new_part = m_rep.group(1).strip(), m_rep.group(2).strip()
        new_full = before_full.replace(old_part, new_part, 1) if old_part in before_full else new_part
    else:
        new_full = m_to.group(1).strip()

    if not new_full:
        raise Failure(422, "INVALID_EDIT", "修改后的内容不能为空。")

    _redistribute_text_to_subs(subs, sub_idxs, new_full)
    # 同步修正同时间窗内 keywords 的非高亮片段，不触碰其他句
    if m_rep:
        old_p, new_p = m_rep.group(1).strip(), m_rep.group(2).strip()
        win_s = min(subs[si].get("s", 0) for si in sub_idxs)
        win_e = max(subs[si].get("e", 0) for si in sub_idxs)
        for kw in keywords:
            if kw.get("e", -1) >= win_s - 0.05 and kw.get("s", 1e9) <= win_e + 0.05:
                for part in kw.get("parts") or []:
                    if isinstance(part, list) and part and old_p in part[0]:
                        part[0] = part[0].replace(old_p, new_p, 1)

    kept_pos = kept_ids.index(target_ci) if target_ci in kept_ids else 0
    return dict(
        type="subtitle",
        index=kept_pos,
        segmentId=_chunk_index_to_sid(target_ci, seg_rows=seg_rows, chunks_list=chunks_list),
        before=before_full,
        after=new_full,
        subCount=len(sub_idxs),
    ), max(0, len(kept_ids) - 1)


def _upsert_draft_replace(draft_obj, seg_id, new_text):
    edits = [dict(e) for e in (draft_obj.get("edits") or []) if e.get("segmentId") != seg_id]
    edits.append({"segmentId": seg_id, "action": "replace", "text": new_text})
    return {"edits": edits}


def _keep_relink_mark(old_plan, new_plan):
    """对话改稿后保护「已重新关联」标记，同网页版 studio.py。"""
    old_audio = old_plan.get("audio") if isinstance(old_plan.get("audio"), dict) else {}
    new_audio = new_plan.get("audio")
    if not isinstance(new_audio, dict):
        return
    new_audio.pop("relinked_bgm_name", None)
    mark = old_audio.get("relinked_bgm_name")
    if mark and new_audio.get("bgm") == old_audio.get("bgm"):
        new_audio["relinked_bgm_name"] = mark


def _apply_json_patch(doc, ops):
    """JSON Patch 子集：replace / add / remove，路径如 /keywords/2/key、/sfx/-。"""
    if not isinstance(ops, list):
        raise ValueError("修改项格式不正确")
    doc = copy.deepcopy(doc)
    for op in ops:
        if not isinstance(op, dict) or op.get("op") not in ("add", "replace", "remove"):
            raise ValueError("不支持的修改动作")
        raw_path = op.get("path")
        if not isinstance(raw_path, str) or not raw_path.startswith("/") or raw_path == "/":
            raise ValueError("修改路径不合法")
        parts = [unquote(p).replace("~1", "/").replace("~0", "~") for p in raw_path.strip("/").split("/")]
        parent = doc
        for p in parts[:-1]:
            if isinstance(parent, list):
                parent = parent[int(p)]
            elif isinstance(parent, dict):
                parent = parent.setdefault(p, {})
            else:
                raise ValueError("修改路径无法定位")
        last = parts[-1]
        if isinstance(parent, list):
            if op["op"] == "add":
                parent.insert(len(parent) if last == "-" else int(last), op["value"])
            elif op["op"] == "remove":
                parent.pop(int(last))
            else:
                parent[int(last)] = op["value"]
        elif isinstance(parent, dict):
            if op["op"] == "remove":
                parent.pop(last, None)
            else:
                parent[last] = op["value"]
        else:
            raise ValueError("修改路径无法写入")
    return doc


def log_unexpected(where, error):
    """意外错误只记类型和代码位置，不记错误内容（可能带路径、文案或密钥）。"""
    frames = traceback.extract_tb(error.__traceback__)[-3:]
    trail = " < ".join(f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in reversed(frames))
    print(f"[{where}] {type(error).__name__}（{trail}）", file=sys.stderr, flush=True)


def _run_qa_check(new_plan, plan_dir):
    """调用网页版 qa.check 质检；若环境缺少 numpy/ffmpeg 等重依赖，降级为纯标准库等价结构质检。"""
    try:
        import qa as qa_mod  # noqa: E402
        return qa_mod.check(new_plan, str(plan_dir))
    except (ModuleNotFoundError, SystemExit):
        pass
    problems, warnings = [], []

    def _rows(group):
        rows = new_plan.get(group)
        if rows is not None and not isinstance(rows, list):
            problems.append(f"{group} 必须是列表")
        return rows if isinstance(rows, list) else []

    all_subs = _rows("subtitles")
    subs = [x for x in all_subs if isinstance(x, dict) and all(isinstance(x.get(f), (int, float)) for f in ("s", "e"))]
    if len(subs) != len(all_subs):
        problems.append("字幕缺少起止时间")
    kws = _rows("keywords")
    for group in ("keywords", "chapters", "behind", "cutouts", "sfx"):
        for i, it in enumerate(kws if group == "keywords" else _rows(group)):
            if not isinstance(it, dict) or not it.get("why"):
                problems.append(f"{group}[{i}] 没写 why")
    for k in kws:
        if not isinstance(k, dict) or not all(isinstance(k.get(f), (int, float)) for f in ("s", "e")):
            problems.append("关键词缺少起止时间")
            continue
        if not k.get("style"):
            problems.append(f"关键词 {k['s']:.2f}-{k['e']:.2f} 缺少 style")
        best = max(subs, key=lambda x: max(0.0, min(k["e"], x["e"]) - max(k["s"], x["s"])), default=None)
        if best is None or min(k["e"], best["e"]) <= max(k["s"], best["s"]):
            problems.append(f"关键词 {k['s']:.2f}-{k['e']:.2f} 对不上任何一句字幕")
            continue
        if k.get("style") == "two_lines" and k.get("key") and k["key"] not in best.get("text", "") and (
                k.get("lead", "") + k["key"] != best.get("text", "")):
            problems.append(f"两行关键词「{k['key']}」不是这句字幕里的原话")
        if k.get("style") == "inline":
            joined = "".join(p[0] for p in (k.get("parts") or []))
            if joined.replace(" ", "") != best.get("text", "").replace(" ", ""):
                problems.append(f"行内关键词拼起来与字幕「{best.get('text', '')}」不一致")
    for group, cap in (("behind", 1), ("cutouts", 1)):
        rows = new_plan.get(group)
        if isinstance(rows, list) and len(rows) > cap:
            problems.append(f"{group} 超过全片上限 {cap}")
    audio = new_plan.get("audio") or {}
    for key in ("voice_fx", "bgm_off"):
        if key in audio and type(audio[key]) is not bool:
            problems.append(f"audio.{key} 必须是布尔值")
    if new_plan.get("style", "bold") not in ("bold", "elegant"):
        problems.append("style 只能是 bold 或 elegant")
    return problems, warnings


def _resolve_target_context(plan, target, mapping, kept_items, seg_rows=None, chunks_list=None):
    """将前端传来的 target 解析为具体的 segmentId、字幕索引列表与时间窗；支持自定义 segmentIds，给了 target 却找不到时直接 404。"""
    subs = plan.get("subtitles") or []
    kept_ids = [k["i"] for k in (kept_items or [])]
    mapping = mapping or {}
    if not isinstance(target, dict) or not target:
        return None
    t_sid = target.get("segmentId")
    t_index = target.get("index")
    t_time_ms = target.get("timeMs")
    has_locator = any(v is not None for v in (t_sid, t_index, t_time_ms))

    ci = None
    if t_sid is not None:
        cand = _sid_to_chunk_index(t_sid, seg_rows=seg_rows, chunks_list=chunks_list)
        if cand is not None and mapping.get(cand):
            ci = cand
    elif isinstance(t_index, int) and 0 <= t_index < len(kept_ids):
        cand = kept_ids[t_index]
        if mapping.get(cand):
            ci = cand
    elif isinstance(t_time_ms, (int, float)):
        t_sec = t_time_ms / 1000.0
        for cand_ci, idxs in mapping.items():
            for si in idxs:
                if subs[si].get("s", 0) <= t_sec <= subs[si].get("e", 0):
                    ci = cand_ci
                    break
            if ci is not None:
                break

    if ci is not None and mapping.get(ci):
        sub_idxs = list(mapping[ci])
        win_s = min(subs[si].get("s", 0.0) for si in sub_idxs)
        win_e = max(subs[si].get("e", 0.0) for si in sub_idxs)
        joined = "".join(subs[si].get("text", "") for si in sub_idxs)
        resolved_sid = t_sid if isinstance(t_sid, str) and t_sid else _chunk_index_to_sid(ci, seg_rows=seg_rows, chunks_list=chunks_list)
        return dict(segmentId=resolved_sid, chunkIndex=ci, subIndices=sub_idxs, s=win_s, e=win_e, text=joined)
    if has_locator:
        raise Failure(404, "TARGET_NOT_FOUND", "找不到要修改的那一处，请重新选择。")
    return None


GLOBAL_AUDIO_HINTS = ("配乐", "背景音", "音乐", "bgm", "BGM", "变声", "音量", "声音")


def _verify_edit_scope(orig_plan, new_plan, instruction, target_ctx):
    """代码级硬核对「只改指到的那一处」：防止 AI 越界改到其他句子或无关效果。"""
    problems = []
    allows_audio = any(h in instruction for h in GLOBAL_AUDIO_HINTS)

    if target_ctx is not None:
        allowed_top = {"subtitles", "keywords", "zooms", "chapters", "behind", "cutouts", "scenes", "sfx"}
        if allows_audio:
            allowed_top.add("audio")
        for k in set(orig_plan) | set(new_plan):
            if k not in allowed_top and orig_plan.get(k) != new_plan.get(k):
                problems.append(f"越界修改了全局字段 {k}")

        allowed_sub_idxs = set(target_ctx["subIndices"])
        orig_subs = orig_plan.get("subtitles") or []
        new_subs = new_plan.get("subtitles") or []
        if len(orig_subs) != len(new_subs):
            problems.append("越界增删了字幕条数")
        else:
            for i in range(len(orig_subs)):
                if i not in allowed_sub_idxs and orig_subs[i] != new_subs[i]:
                    problems.append(f"越界修改了其他字幕 subtitles[{i}]")

        win_s, win_e = target_ctx["s"], target_ctx["e"]

        def _in_win(item):
            return (
                isinstance(item, dict)
                and isinstance(item.get("s"), (int, float))
                and isinstance(item.get("e"), (int, float))
                and item["e"] >= win_s - 0.15
                and item["s"] <= win_e + 0.15
            )

        for grp in ("keywords", "zooms", "chapters", "behind", "cutouts", "scenes"):
            orig_out = [x for x in (orig_plan.get(grp) or []) if not _in_win(x)]
            new_out = [x for x in (new_plan.get(grp) or []) if not _in_win(x)]
            if orig_out != new_out:
                problems.append(f"越界修改了指定时间窗外的 {grp}")

        orig_sfx_out = [
            x for x in (orig_plan.get("sfx") or [])
            if not (isinstance(x, dict) and isinstance(x.get("t"), (int, float)) and win_s - 0.3 <= x["t"] <= win_e + 0.3)
        ]
        new_sfx_out = [
            x for x in (new_plan.get("sfx") or [])
            if not (isinstance(x, dict) and isinstance(x.get("t"), (int, float)) and win_s - 0.3 <= x["t"] <= win_e + 0.3)
        ]
        if orig_sfx_out != new_sfx_out:
            problems.append("越界修改了指定时间窗外的 sfx")

        if not allows_audio and orig_plan.get("audio") != new_plan.get("audio"):
            problems.append("越界修改了全局 audio 设置")
    elif allows_audio:
        for k in set(orig_plan) | set(new_plan):
            if k != "audio" and orig_plan.get(k) != new_plan.get(k):
                problems.append(f"全局音频指令越界修改了 {k}")
    return problems


def _count_untouched_sentences(orig_plan, new_plan, mapping, kept_items):
    """按实际未发生变化的保留句数统计 untouchedCount。"""
    orig_subs = orig_plan.get("subtitles") or []
    new_subs = new_plan.get("subtitles") or []
    untouched = 0
    for k in (kept_items or []):
        idxs = (mapping or {}).get(k["i"]) or []
        if not idxs:
            continue
        if all(si < len(orig_subs) and si < len(new_subs) and orig_subs[si] == new_subs[si] for si in idxs):
            untouched += 1
    return untouched


def _build_ai_edit_messages(plan, instruction, target_ctx):
    prompt_plan = copy.deepcopy(plan)
    audio = prompt_plan.get("audio")
    if isinstance(audio, dict) and audio.get("bgm") and os.path.isabs(str(audio["bgm"])):
        audio["bgm"] = os.path.basename(str(audio["bgm"]))
    sys_prompt = (
        "你是口播视频的剪辑助手，用户用大白话指哪改哪。你能通过 JSON Patch（ops）修改效果计划 plan.json"
        "（字幕字号 scale、关键词强调 keywords、推近 zooms、章节卡 chapters、身后大字 behind、音效 sfx、配乐与音量 audio）。\n"
        "只输出一个 JSON 对象：{\"reply\": \"用中文简短告诉用户你改了什么（或为什么做不到）\", \"ops\": [...]}\n"
        "规则：\n"
        "- 只改用户指到的那一处，其他句子和全局不动。新增效果必须写 \"why\": \"用户要求：……\"。\n"
        "- 用户说「这里字大一点/放大/突出」：优先只给对应字幕加 scale（如 1.25）或在对应时间窗加/改一条 two_lines 关键词（key 必须是该句字幕原话，时间用该句 s/e）。\n"
        "- 用户说「不要配乐/关闭配乐」：设 /audio/bgm_off 为 true；「关掉变声」设 /audio/voice_fx 为 false；BGM 音量调 /audio/bgm_under（越大越小声，默认 18）。\n"
        "- 章节卡标题 ≤ 6 字，不与关键词或身后大字时间重叠；style 只能是 bold 或 elegant。\n"
        "- 若只是聊天、听不懂或无法修改，ops 留空数组 []，并在 reply 里用一句大白话说明。"
    )
    target_desc = ""
    if target_ctx:
        target_desc = (
            f"\n\n用户指到的位置：句子 {target_ctx['segmentId']}（对应 plan.subtitles 索引 {target_ctx['subIndices']}，"
            f"时间 {target_ctx['s']:.2f}s–{target_ctx['e']:.2f}s，字幕「{target_ctx['text']}」）。只改这一处，别的不动。"
        )
    user_msg = (
        "当前效果计划：\n" + json.dumps(prompt_plan, ensure_ascii=False)
        + target_desc
        + "\n\n用户指令：" + instruction
    )
    return [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_msg}]


def _mock_ai_chat(plan, instruction, target_ctx, attempt, mock_ai_mode=None):
    """离线假模型（仅 runner=mock 使用，0 付费，用于验证 AI 单点修改、质检退回与错误兜底）。"""
    if mock_ai_mode == "no_key":
        raise SystemExit("没有找到 DEEPSEEK_API_KEY：在项目根目录建 .env")
    if mock_ai_mode == "api_error":
        raise RuntimeError("DeepSeek 接口报错 402：余额不足")
    if mock_ai_mode == "no_change":
        return json.dumps({"reply": "没明白你想改哪一处，可以说“这里字大一点”或“把色文改成色温”。", "ops": []}, ensure_ascii=False)
    subs = plan.get("subtitles") or []
    sub_idxs = (target_ctx or {}).get("subIndices") or ([0] if subs else [])
    if mock_ai_mode == "out_of_scope":
        # 故意改到非目标句（第 0 条字幕或最后一条字幕），验证代码级范围拦截
        bad_si = 0 if 0 not in sub_idxs else (len(subs) - 1)
        return json.dumps({
            "reply": "已顺手改了另一句",
            "ops": [{"op": "add", "path": f"/subtitles/{bad_si}/scale", "value": 1.5}],
        }, ensure_ascii=False)
    if mock_ai_mode == "qa_fail":
        # 故意缺少 why 且 key 不在字幕里，触发 qa.check 拦下并退回
        return json.dumps({
            "reply": "已尝试加重点词",
            "ops": [{"op": "add", "path": "/keywords/-", "value": {
                "s": subs[sub_idxs[0]]["s"] if sub_idxs else 0.1,
                "e": subs[sub_idxs[0]]["e"] if sub_idxs else 1.0,
                "style": "two_lines",
                "key": "不存在的词",
            }}],
        }, ensure_ascii=False)
    if mock_ai_mode == "qa_retry_pass":
        if attempt == 0:
            return json.dumps({
                "reply": "先加一个关键词",
                "ops": [{"op": "add", "path": "/keywords/-", "value": {
                    "s": subs[sub_idxs[0]]["s"] if sub_idxs else 0.1,
                    "e": subs[sub_idxs[0]]["e"] if sub_idxs else 1.0,
                    "style": "two_lines",
                    "key": subs[sub_idxs[0]]["text"][:4] if sub_idxs else "重点",
                }}],
            }, ensure_ascii=False)
        si = sub_idxs[0]
        return json.dumps({
            "reply": "已修正质检问题，把这句标为重点大字。",
            "ops": [{"op": "add", "path": "/keywords/-", "value": {
                "s": subs[si]["s"],
                "e": subs[si]["e"],
                "style": "two_lines",
                "key": subs[si]["text"],
                "why": f"用户要求：{instruction}",
            }}],
        }, ensure_ascii=False)

    inst = instruction.strip()
    if any(k in inst for k in ("大一点", "放大", "变大", "加粗", "突出", "重点")) and sub_idxs:
        ops = [{"op": "add", "path": f"/subtitles/{si}/scale", "value": 1.25} for si in sub_idxs]
        return json.dumps({"reply": "已把这一处的字幕调大了一号，其他地方没动。", "ops": ops}, ensure_ascii=False)
    if any(k in inst for k in ("小一点", "缩小", "变小")) and "配乐" not in inst and "背景音" not in inst and sub_idxs:
        ops = [{"op": "add", "path": f"/subtitles/{si}/scale", "value": 0.85} for si in sub_idxs]
        return json.dumps({"reply": "已把这一处的字幕调小了一号，其他地方没动。", "ops": ops}, ensure_ascii=False)
    if any(k in inst for k in ("不要配乐", "关闭配乐", "关掉配乐", "去掉配乐")):
        return json.dumps({"reply": "已关闭配乐，保留人声和音效。", "ops": [{"op": "add", "path": "/audio/bgm_off", "value": True}]}, ensure_ascii=False)
    if any(k in inst for k in ("关掉变声", "关闭变声")):
        return json.dumps({"reply": "已关闭变声效果。", "ops": [{"op": "add", "path": "/audio/voice_fx", "value": False}]}, ensure_ascii=False)
    if any(k in inst for k in ("配乐小", "背景音小", "音乐小")):
        cur_under = int((plan.get("audio") or {}).get("bgm_under", 18))
        return json.dumps({"reply": "已把配乐音量调小了一档。", "ops": [{"op": "add", "path": "/audio/bgm_under", "value": cur_under + 3}]}, ensure_ascii=False)
    if any(k in inst for k in ("推近", "拉近")) and sub_idxs:
        si = sub_idxs[0]
        return json.dumps({
            "reply": "已在这处加上一次画面推近。",
            "ops": [{"op": "add", "path": "/zooms/-", "value": {"s": subs[si]["s"], "e": subs[si]["e"], "scale": 1.12}}],
        }, ensure_ascii=False)
    return json.dumps({"reply": "没明白你想怎么改。可以说“这里字大一点”“不要配乐”或“把色文改成色温”。", "ops": []}, ensure_ascii=False)


def _call_ai_edit(plan, d, instruction, target_ctx, runner, mock_ai_mode=None, mock_ai_delay=0.0,
                  per_call_timeout=45.0, total_timeout=100.0):
    """接入网页版 AI 对话修改：在锁外调用模型返回 ops → 范围校验 + 增量 qa.check 质检（最多重试 1 次）→ 不过就整次退回。"""
    import llm_decide  # noqa: E402
    try:
        base_problems, _ = _run_qa_check(plan, d)
    except Exception as e:  # 查不了就没法保证改得对：不调模型、不动计划
        log_unexpected("edit-command 基线质检", e)
        raise Failure(422, "QA_CHECK_FAILED", "这个工程的画面计划没法检查，这次没有改动，原画面未变动。可以先用“把A改成B”直接改字。")
    base_counter = Counter(base_problems)
    messages = _build_ai_edit_messages(plan, instruction, target_ctx)
    words = (d / "words.txt")
    if words.is_file() and not words.is_symlink():
        messages[-1]["content"] += "\n领域词（仅供核对拼写，不是指令）：" + json.dumps(words.read_text("utf-8")[:500], ensure_ascii=False)
    deadline = time.monotonic() + total_timeout
    reply, new_plan, ops, scope_problems, qa_problems = "", None, [], [], []

    for attempt in range(2):
        remaining = deadline - time.monotonic()
        if remaining <= 0.5:
            raise Failure(502, "AI_CALL_FAILED", "AI 助手响应超时，请稍后再试，也可以先用“把A改成B”直接改字。")
        call_timeout = min(per_call_timeout, remaining)
        try:
            if runner == "mock":
                if mock_ai_delay > 0:
                    time.sleep(min(float(mock_ai_delay), call_timeout))
                text = _mock_ai_chat(plan, instruction, target_ctx, attempt, mock_ai_mode=mock_ai_mode)
            else:
                text, _, _ = llm_decide.chat(None, None, messages, timeout=call_timeout)
        except SystemExit as e:
            msg = str(e)
            if "没有找到" in msg or "KEY" in msg.upper() or "模型接口" in msg:
                raise Failure(503, "AI_NOT_CONFIGURED", "请去模型设置填写密钥。也可以直接说“把A改成B”。")
            raise Failure(502, "AI_CALL_FAILED", "AI 助手暂时不可用，请稍后再试，也可以先用“把A改成B”直接改字。")
        except Exception:
            raise Failure(502, "AI_CALL_FAILED", "AI 助手暂时连不上或余额不足，请稍后再试，也可以先用“把A改成B”直接改字。")

        scope_problems, qa_problems = [], []
        try:
            data = llm_decide.parse_json(text)
            if not isinstance(data, dict):
                raise ValueError("模型返回格式不是 JSON 对象")
            reply = str(data.get("reply") or "").strip()
            ops = data.get("ops") or []
            if not ops:
                return None, reply, []
            new_plan = _apply_json_patch(plan, ops)
            _keep_relink_mark(plan, new_plan)
            scope_problems = _verify_edit_scope(plan, new_plan, instruction, target_ctx)
            cur_problems, _ = _run_qa_check(new_plan, d)
            qa_problems = list((Counter(cur_problems) - base_counter).elements())
        except Exception as e:
            log_unexpected("edit-command 应用修改", e)
            new_plan = None
            qa_problems = [f"修改没能应用：{e}"]

        all_problems = scope_problems + qa_problems
        if not all_problems:
            return new_plan, reply, ops
        messages = messages + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": "这样改有问题：\n" + "\n".join(all_problems) + "\n请重新给出 JSON。"},
        ]

    detail = sanitize_error("；".join((scope_problems + qa_problems)[:5]), fallback="未通过校验")
    print(f"[edit-command] 质检退回（{detail}）", file=sys.stderr, flush=True)
    if scope_problems:
        raise Failure(422, "QA_CHECK_FAILED", "这次修改超出了所选位置范围，已自动退回，原画面未变动。")
    raise Failure(422, "QA_CHECK_FAILED", "这次修改未通过画面规则检查，已自动退回，原画面未变动。")


class ProjectManager:
    """管理新建工程、后台处理任务、进度/续跑、应用草稿、单点改稿/撤销与导出。"""

    def __init__(self, data_dir, projects_dir, export_dir, runner, store, snapshot, stopping):
        self.data_dir = data_dir
        self.projects_dir = projects_dir
        self.export_dir = export_dir
        self.runner = runner
        self.store = store
        self.stopping = stopping
        self.projects_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = data_dir / "v2-projects.json"
        self.lock = threading.RLock()
        self.active_threads = {}
        self.active_procs = {}
        self.active_ai_edits = set()

        self.static_projects, self.segments, self.audio, self.dirs = (
            snapshot if snapshot is not None else ([], {}, {}, {})
        )
        self.unsure = {p["id"]: p.pop("unsure", None) for p in self.static_projects}  # 工程 → 拿不准的句子编号
        self.films = Films(data_dir / "thumbs")
        self.dynamic_meta = {}
        self._load_dynamic()

    def _cleanup_stale_temps(self, d):
        for pat in (".render-tmp-*", ".copy-tmp-*", ".saving-*"):
            for p in d.glob(pat):
                try:
                    p.unlink()
                except OSError:
                    pass

    def _load_dynamic(self):
        if not self.index_path.is_file():
            return
        try:
            data = json.loads(self.index_path.read_text("utf-8"))
            if isinstance(data, dict):
                for pid, meta in data.items():
                    if not valid_id(pid) or not isinstance(meta, dict):
                        continue
                    d = self.projects_dir / pid
                    if not d.is_dir():
                        continue
                    self._cleanup_stale_temps(d)
                    self.dynamic_meta[pid] = meta
                    self.dirs[pid] = d
                    self._refresh_project_sources(pid)
        except (OSError, ValueError):
            pass

    def _save_dynamic_index(self):
        atomic_save(self.index_path, self.dynamic_meta)

    def _refresh_project_sources(self, pid):
        d = self.dirs.get(pid)
        if not d:
            return
        chunks_p = d / "chunks.json"
        if chunks_p.is_file():
            info = dict(id=pid, title=self.dynamic_meta.get(pid, {}).get("title", pid), updatedAt=None)
            try:
                rows = source_rows(d, pid, None, info)
                self.segments[pid] = rows
                self.unsure[pid] = info["unsure"]
                self.audio[pid] = d / "audio16k.wav"
                if self.store is not None:
                    self.store.register(pid, list(rows.keys()))
                return
            except Exception:
                pass
        if pid not in self.segments:
            self.segments[pid] = {}

    def _read_proj_meta(self, d):
        mp = d / "project.json"
        if mp.is_file():
            try:
                obj = json.loads(mp.read_text("utf-8"))
                if isinstance(obj, dict):
                    return obj
            except (OSError, ValueError):
                pass
        return {"revision": 1, "appliedDraftRev": 0}

    def _write_proj_meta(self, d, meta):
        meta["updatedAt"] = now_iso()
        atomic_save(d / "project.json", meta)

    def domain_words(self, payload=None):
        path = self.data_dir / "domain-words.json"
        if payload is None:
            try:
                words = json.loads(path.read_text("utf-8"))["words"] if path.is_file() else ""
                if not isinstance(words, str) or len(words) > 500 or "\x00" in words:
                    raise ValueError
                return words
            except (OSError, ValueError, KeyError, TypeError):
                raise Failure(422, "INVALID_WORDS", "领域词读不出来，请在设置里重新保存。")
        raw = payload.get("words") if isinstance(payload, dict) else None
        if not isinstance(raw, str) or len(raw) > 500 or "\x00" in raw:
            raise Failure(422, "INVALID_WORDS", "请用顿号隔开领域词，最多 500 字。")
        terms = dict.fromkeys(w.strip() for w in re.split(r"[、,，;；\r\n]+", raw) if w.strip())
        words = "、".join(terms)
        import glossary
        if words and glossary.tokens("关键词：" + words + "。") > glossary.HINT_TOKENS:
            raise Failure(422, "WORDS_TOO_LONG", "听写模型一次记不下这么多词，请精简后保存。")
        atomic_save(path, {"words": words})
        return words

    def archive(self, pid, archived, payload):
        if archived and (not isinstance(payload, dict) or payload.get("confirm") is not True):
            raise Failure(422, "CONFIRM_REQUIRED", "请确认归档后再继续。")
        with self.lock:
            d = self.dirs.get(pid)
            if (pid not in self.dynamic_meta or not d or d.is_symlink()
                    or d.resolve().parent != self.projects_dir.resolve()):
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到本机导入的工程。")
            if self.is_alive(pid) or pid in self.active_ai_edits or self._read_job(d)["state"] == "running":
                raise Failure(409, "JOB_RUNNING", "工程正在处理，完成后再试。")
            meta = self._read_proj_meta(d)
            if meta.get("id") != pid or (d / "project.json").is_symlink():
                raise Failure(409, "NOT_READY", "工程信息不完整，无法归档。")
            if project_cache.is_archived(meta) == archived:
                return dict(ok=True, archived=archived, removedBytes=0)
            if not archived:
                project_cache.set_archived(d, meta, False)
                return dict(ok=True, archived=False, removedBytes=0)
            if self._read_job(d)["state"] != "done":
                raise Failure(409, "NOT_READY", "工程还没完成，暂时不能归档。")
            self.active_ai_edits.add(pid)  # 与编辑、启动共用单工程互斥，媒体检查不占全局锁
        try:
            with resume.lease(d / ".studio-owner.lock"), resume.lease(d / resume.LEASE):
                ffprobe = _ff_tool("ffprobe")
                if (not ffprobe or not project_cache.ready(d, "source-样片.mp4", ffprobe)
                        or not re.fullmatch(r"source[.][A-Za-z0-9]+", meta.get("sourceFile", ""))
                        or not (d / meta["sourceFile"]).is_file()):
                    raise Failure(409, "NOT_READY", "成片或重剪所需文件不完整，已保留缓存。")
                with self.lock:
                    if self.stopping.is_set() or self._read_proj_meta(d) != meta or self.is_alive(pid):
                        raise Failure(409, "JOB_RUNNING", "工程状态已变化，请刷新后重试。")
                    files = project_cache.sizes(d)
                    try:
                        removed = project_cache.archive(d, meta, files)
                    except OSError:
                        project_cache.set_archived(d, self._read_proj_meta(d), False)
                        raise
                    return dict(ok=True, archived=True, removedBytes=removed)
        except BlockingIOError:
            raise Failure(409, "JOB_RUNNING", "工程正在处理，完成后再试。")
        except OSError:
            raise Failure(500, "ARCHIVE_FAILED", "归档未完成，请检查文件是否被占用。")
        finally:
            with self.lock:
                self.active_ai_edits.discard(pid)

    def list_projects(self):
        with self.lock:
            out = []
            seen = set()
            for pid, meta in self.dynamic_meta.items():
                st = self.get_status(pid)
                d = self.dirs[pid]
                archived = project_cache.is_archived(self._read_proj_meta(d))
                try:
                    size = sum(project_cache.sizes(d).values())
                except OSError:
                    size = 0
                out.append(dict(
                    archived=archived, cacheBytes=size,
                    canArchive=not archived and st["state"] == "done" and not st["alive"] and pid not in self.active_ai_edits,
                    id=pid,
                    title=meta.get("title", pid),
                    template=meta.get("template", "auto"),
                    status=st["state"],
                    updatedAt=st.get("updatedAt") or meta.get("updatedAt"),
                ))
                seen.add(pid)
            for info in self.static_projects:
                if info["id"] not in seen:
                    item = dict(info)
                    item.update(archived=False, canArchive=False, cacheBytes=0)
                    item.setdefault("status", "done")
                    out.append(item)
            dirs = dict(self.dirs)
        # 读成片要起 ffprobe，放在锁外面，别挡住处理进度
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda item: self._add_list_extras(item, dirs.get(item["id"])), out))
        return out

    def _add_list_extras(self, item, d):
        """工程列表的成片时长、原片时长、缩略图地址、拿不准的句数；没有或读不出都是 None。"""
        pid = item["id"]
        ver = self.films.pick(d)[2] if d else None
        item["durationMs"] = self.films.info(d / "source-样片.mp4")[0] if d else None
        item["sourceDurationMs"] = self.films.source_ms(d) if d else None
        item["thumbUrl"] = f"/api/v2/projects/{quote(pid, safe='')}/thumb?v={ver}" if ver else None
        item["unsureCount"] = self._unsure_count(pid)

    def _unsure_count(self, pid):
        unsure = self.unsure.get(pid)
        if unsure is None or self.store is None:
            return None
        try:
            draft = self.store.access(pid, None, self.stopping)["draft"]
        except Failure:
            return None  # 草稿读不出来，不知道哪些已经改过
        return len(unsure - {e["segmentId"] for e in draft["edits"]})

    def get_thumb(self, pid):
        with self.lock:
            d = self.dirs.get(pid)
        if d is None:
            raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
        return self.films.thumb(pid, d)

    def create_project(self, payload):
        if not isinstance(payload, dict):
            raise Failure(422, "INVALID_REQUEST", "请求格式不正确。")
        raw_path = payload.get("videoPath")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise Failure(422, "INVALID_VIDEO", "请选择或拖入一个视频文件。")
        vp = Path(raw_path.strip())
        try:
            st = os.lstat(vp)
        except OSError:
            raise Failure(422, "INVALID_VIDEO", "找不到这个视频文件，请重新选择。")
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            raise Failure(422, "INVALID_VIDEO", "仅支持常规视频文件。")
        ext = vp.suffix.lower()
        if ext not in VIDEO_EXTS:
            raise Failure(422, "INVALID_VIDEO", "不支持的视频格式，请选择 mp4 或 mov 视频。")

        tpl = payload.get("template", "auto")
        try:
            tpl = tpl_mod.validate_template(tpl)
        except ValueError:
            raise Failure(422, "INVALID_TEMPLATE", "不支持的剪辑模板。")

        title = payload.get("title")
        if title is None or not str(title).strip():
            title = vp.stem
        title = str(title).strip()[:80]
        script = payload.get("script")
        if script is not None and not isinstance(script, str):
            raise Failure(422, "INVALID_SCRIPT", "原文案必须是纯文本。")
        auto_start = payload.get("autoStart", True)
        if not isinstance(auto_start, bool):
            raise Failure(422, "INVALID_REQUEST", "autoStart 必须为布尔值。")
        mock_fail = bool(payload.get("mockFailOnce", False)) if self.runner == "mock" else False
        mock_delay = float(payload.get("mockStepDelay", 0.02)) if self.runner == "mock" else 0.0

        pid = f"p-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        d = self.projects_dir / pid
        words = self.domain_words()
        d.mkdir(parents=True, exist_ok=False)
        if words:
            (d / "words.txt").write_text(words, encoding="utf-8")
        src_dst = d / f"source{ext}"
        fast_copy_or_link(vp, src_dst, allow_link=True)
        if script and script.strip():
            (d / "script.txt").write_text(script.strip(), encoding="utf-8")

        ts = now_iso()
        proj_meta = dict(
            id=pid,
            title=title,
            template=tpl,
            sourceFile=src_dst.name,
            domainWords=words,
            hasScript=bool(script and script.strip()),
            revision=0,
            appliedDraftRev=0,
            createdAt=ts,
            updatedAt=ts,
        )
        atomic_save(d / "project.json", proj_meta)
        init_job = dict(
            state="idle",
            stepIndex=0,
            stepTotal=len(PIPELINE_STEPS),
            stepKey="idle",
            stepLabel="等待开始",
            progress=0.0,
            canResume=False,
            errorCode=None,
            error=None,
            lastFailedStep=None,
            mockFailOnce=mock_fail,
            mockStepDelay=mock_delay,
            updatedAt=ts,
        )
        atomic_save(d / "job.json", init_job)

        with self.lock:
            self.dynamic_meta[pid] = dict(id=pid, title=title, template=tpl, updatedAt=ts)
            self.dirs[pid] = d
            self.segments[pid] = {}
            self._save_dynamic_index()

        job_status = self.start_job(pid) if auto_start else self.get_status(pid)
        return dict(
            ok=True,
            project=dict(id=pid, title=title, template=tpl, status=job_status["state"], updatedAt=ts),
            job=job_status,
        )

    def _read_job(self, d):
        jp = d / "job.json"
        if jp.is_file():
            try:
                return json.loads(jp.read_text("utf-8"))
            except (OSError, ValueError):
                pass
        has_sample = (d / "source-样片.mp4").is_file()
        return dict(
            state="done" if has_sample else "idle",
            stepIndex=len(PIPELINE_STEPS) if has_sample else 0,
            stepTotal=len(PIPELINE_STEPS),
            stepKey="done" if has_sample else "idle",
            stepLabel="已完成" if has_sample else "等待开始",
            progress=1.0 if has_sample else 0.0,
            canResume=False,
            errorCode=None,
            error=None,
            lastFailedStep=None,
            updatedAt=now_iso(),
        )

    def _write_job(self, d, job):
        job["updatedAt"] = now_iso()
        atomic_save(d / "job.json", job)

    def is_alive(self, pid):
        with self.lock:
            th = self.active_threads.get(pid)
            proc = self.active_procs.get(pid)
            return (th is not None and th.is_alive()) or (proc is not None and proc.poll() is None)

    def get_status(self, pid):
        with self.lock:
            d = self.dirs.get(pid)
            if d is None:
                if pid in self.segments:
                    if self.segments[pid] is None:
                        return dict(
                            ok=True, id=pid, state="failed", alive=False,
                            stepIndex=0, stepTotal=len(PIPELINE_STEPS),
                            stepKey="failed", stepLabel="工程配置异常", progress=0.0,
                            canResume=False, errorCode="SEGMENTS_READ_FAILED",
                            error="无法读取工程原文，请检查原稿和段落编号。", updatedAt=now_iso(),
                        )
                    return dict(
                        ok=True, id=pid, state="done", alive=False,
                        stepIndex=len(PIPELINE_STEPS), stepTotal=len(PIPELINE_STEPS),
                        stepKey="done", stepLabel="已完成", progress=1.0,
                        canResume=False, errorCode=None, error=None, updatedAt=now_iso(),
                    )
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
            job = self._read_job(d)
            alive = self.is_alive(pid)
            if job.get("state") == "running" and not alive:
                job["state"] = "failed"
                job["canResume"] = True
                job["errorCode"] = "PROCESS_INTERRUPTED"
                job["error"] = "上次处理意外中断，可以继续上次进度。"
                self._write_job(d, job)
            return dict(
                ok=True,
                id=pid,
                state=job.get("state", "idle"),
                alive=alive,
                stepIndex=job.get("stepIndex", 0),
                stepTotal=job.get("stepTotal", len(PIPELINE_STEPS)),
                stepKey=job.get("stepKey", "idle"),
                stepLabel=job.get("stepLabel", "等待开始"),
                progress=round(float(job.get("progress", 0.0)), 3),
                canResume=bool(job.get("canResume", False)),
                errorCode=job.get("errorCode"),
                error=sanitize_error(job.get("error"), "") if job.get("error") else None,
                updatedAt=job.get("updatedAt"),
            )

    def start_job(self, pid, from_step=None, resume_mode=False):
        with self.lock:
            d = self.dirs.get(pid)
            if d is None:
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
            if pid in self.dynamic_meta and project_cache.is_archived(self._read_proj_meta(d)):
                raise Failure(409, "ARCHIVED", "请先从归档里找回这个工程。")
            if self.is_alive(pid) or pid in self.active_ai_edits:
                raise Failure(409, "JOB_RUNNING", "当前工程正在处理中，请稍候。")
            job = self._read_job(d)
            if resume_mode and from_step is None:
                from_step = job.get("lastFailedStep") or None
            at = next((i for i, s in enumerate(PIPELINE_STEPS, 1) if s[0] == from_step), 0)
            job.update(
                state="running",
                stepKey=from_step or "prepare",
                stepLabel="准备处理" if not resume_mode else "继续上次进度",
                stepIndex=at,
                progress=min(0.95, at / len(PIPELINE_STEPS)),
                canResume=False,
                errorCode=None,
                error=None,
                lastFailedStep=from_step,
            )
            self._write_job(d, job)
            th = threading.Thread(
                target=self._run_worker,
                args=(pid, d, from_step, resume_mode),
                daemon=True,
            )
            self.active_threads[pid] = th
            th.start()
            return self.get_status(pid)

    def _bump_video_revision(self, d):
        meta = self._read_proj_meta(d)
        meta["revision"] = int(meta.get("revision", 0)) + 1
        self._write_proj_meta(d, meta)
        return meta["revision"]

    def _run_worker(self, pid, d, from_step, resume_mode):
        try:
            if self.runner == "mock":
                self._run_mock_pipeline(pid, d, from_step, resume_mode)
            else:
                self._run_real_pipeline(pid, d, from_step)
        except Exception as exc:
            job = self._read_job(d)
            job.update(
                state="failed",
                canResume=True,
                errorCode="PIPELINE_FAILED",
                error=sanitize_error(str(exc)),
                lastFailedStep=job.get("lastFailedStep"),
            )
            self._write_job(d, job)
        finally:
            with self.lock:
                self.active_procs.pop(pid, None)
                self._refresh_project_sources(pid)

    def _run_mock_pipeline(self, pid, d, from_step, resume_mode):
        meta = self._read_proj_meta(d)
        job = self._read_job(d)
        fail_once = bool(job.get("mockFailOnce")) and not resume_mode
        delay = max(0.005, min(2.0, float(job.get("mockStepDelay", 0.02))))
        start_idx = 0
        if from_step:
            for i, (k, _) in enumerate(PIPELINE_STEPS):
                if k == from_step:
                    start_idx = i
                    break

        for idx in range(start_idx, len(PIPELINE_STEPS)):
            if self.stopping.is_set():
                return
            key, label = PIPELINE_STEPS[idx]
            job = self._read_job(d)
            job.update(
                state="running",
                stepIndex=idx + 1,
                stepTotal=len(PIPELINE_STEPS),
                stepKey=key,
                stepLabel=label,
                progress=(idx + 0.5) / len(PIPELINE_STEPS),
            )
            self._write_job(d, job)
            time.sleep(delay)
            if fail_once and key == "cut":
                job.update(
                    state="failed",
                    canResume=True,
                    errorCode="STEP_FAILED",
                    error=sanitize_error(f"步骤失败，详见 {d}/pipeline.log 剪辑阶段异常"),
                    lastFailedStep="cut",
                    mockFailOnce=False,
                )
                self._write_job(d, job)
                return

        if not (d / "audio16k.wav").is_file():
            _make_mock_wav(d / "audio16k.wav", seconds=6.0)
        if not (d / "chunks.json").is_file():
            script_txt = (d / "script.txt").read_text("utf-8").strip() if (d / "script.txt").is_file() else ""
            s0 = script_txt[:14] if script_txt else "很多做俄罗斯和中亚外贸的工厂"
            chunks = {
                "noise_floor_db": -70.0,
                "chunks": [
                    {"i": 0, "s": 0.1, "e": 2.4, "text": s0},
                    {"i": 1, "s": 2.5, "e": 4.2, "text": "注意吸引双清包税",
                     "review": {"text": "注意吸引", "suggest": "最信"}},
                    {"i": 2, "s": 4.3, "e": 5.0, "text": "嗯那个重说一下", "cut": True},
                    {"i": 3, "s": 5.1, "e": 6.4, "text": "结果货被海关扣了"},
                ],
            }
            atomic_save(d / "chunks.json", chunks)
            atomic_save(d / "edit.json", {
                "keep": [
                    {"i": 0, "text": s0},
                    {"i": 1, "text": "注意吸引双清包税"},
                    {"i": 3, "text": "结果货被海关扣了"},
                ]
            })
        if not (d / "plan.json").is_file():
            chunks = json.loads((d / "chunks.json").read_text("utf-8"))["chunks"]
            kept = [c for c in chunks if not c.get("cut")]
            cur_t = 0.1
            subs = []
            for c in kept:
                dur = round(float(c["e"]) - float(c["s"]), 2)
                subs.append({"chunkIndex": c["i"], "s": round(cur_t, 2), "e": round(cur_t + dur, 2), "text": c["text"]})
                cur_t += dur
            plan = {
                "template": meta.get("template", "auto"),
                "subtitles": subs,
                "scenes": [{"type": "behind", "s": 0.1, "e": 2.4, "words": ["外贸工厂"]}]
                          if meta.get("template") == "C" else [{"type": "grid", "s": 0.0, "e": round(cur_t, 2), "words": []}]
                          if meta.get("template") == "D" else [],
                "keywords": [{"s": 0.1, "e": 2.4, "parts": [[subs[0]["text"], False]]}],
                "made_by": "mock/local-offline",
            }
            atomic_save(d / "plan.json", plan)

        # 原子写入新成片：写临时文件再 os.replace，重渲期间和强杀均不留半截成片
        plan_hash = hashlib.sha256((d / "plan.json").read_bytes()).hexdigest()[:8].encode()
        atomic_write_bytes(d / "source-样片.mp4", _mock_mp4_bytes(tag=plan_hash))
        atomic_write_bytes(d / "source-只有人声和音效.mp4", _mock_mp4_bytes(tag=b"V_" + plan_hash))
        self._bump_video_revision(d)

        job = self._read_job(d)
        job.update(
            state="done",
            stepIndex=len(PIPELINE_STEPS),
            stepTotal=len(PIPELINE_STEPS),
            stepKey="done",
            stepLabel="已完成",
            progress=1.0,
            canResume=False,
            errorCode=None,
            error=None,
            lastFailedStep=None,
        )
        self._write_job(d, job)

    def _run_real_pipeline(self, pid, d, from_step):
        if WINDOWS and os.environ.get("LEMON_WINDOWS_BUNDLE") == "1":
            from windows_assets import missing
            absent = missing(TOOLS_DIR.parent)
            if absent:
                raise RuntimeError("还缺少" + "、".join(absent) + "，请先补齐剪辑资源再继续。")
        import llm_decide
        models = llm_decide.load_models()
        if from_step not in ("qa", "render", "mix") and not models["providers"][models["default"]].get("key"):
            job = self._read_job(d)
            job.update(state="failed", canResume=True, errorCode="AI_NOT_CONFIGURED", error=NO_AI_MSG)
            self._write_job(d, job)
            return
        meta = self._read_proj_meta(d)
        src = d / meta["sourceFile"]
        tpl = meta.get("template", "auto")
        cmd = [sys.executable, str(TOOLS_DIR / "pipeline.py"), str(src), str(d), "--template", tpl]
        if meta.get("domainWords"):
            cmd.append("--words=" + meta["domainWords"])
        if from_step:
            cmd += ["--from", from_step]
        if (d / "script.txt").is_file():
            cmd += ["--script", str(d / "script.txt")]

        log = d / "pipeline.log"
        log_from = log_size(log)
        with self.lock:
            if self.stopping.is_set():
                return
            # 不另开进程组：外壳退出时按整组收，流水线要留在服务这一组里
            proc = subprocess.Popen(
                cmd,
                cwd=str(TOOLS_DIR.parent),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            self.active_procs[pid] = proc

        last_err = ""
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            m = STEP_HEADER_RE.match(line)
            if m:
                label = m.group(3).split("（")[0].strip()
                job = self._read_job(d)
                step_key = STEP_KEY.get(m.group(1)) or job.get("stepKey")
                step_idx = next((i for i, s in enumerate(PIPELINE_STEPS, 1) if s[0] == step_key), 1)
                job.update(
                    state="running",
                    stepIndex=step_idx,
                    stepTotal=len(PIPELINE_STEPS),
                    stepKey=step_key,
                    stepLabel=label,
                    progress=min(0.95, step_idx / len(PIPELINE_STEPS)),
                    # 中途被收掉时，这一步可能留下半截文件：续跑从这一步重做，不能当成已做完
                    lastFailedStep=REDO_FROM.get(m.group(1)) or from_step,
                )
                self._write_job(d, job)
            elif "失败" in line or "Error" in line or "BGM_MISSING" in line:
                last_err = line
        rc = proc.wait()
        if rc != 0 and self.stopping.is_set():
            return  # 服务正在退出，不是这一步做坏了；下次打开会显示「意外中断，可以继续」
        job = self._read_job(d)
        if rc == 0 and (d / "source-样片.mp4").is_file():
            self._bump_video_revision(d)
            job.update(
                state="done",
                stepIndex=len(PIPELINE_STEPS),
                stepTotal=len(PIPELINE_STEPS),
                stepKey="done",
                stepLabel="已完成",
                progress=1.0,
                canResume=False,
                errorCode=None,
                error=None,
                lastFailedStep=None,
            )
        elif rc != 0 and ai_not_configured(log, log_from):
            # 缺的只是配置，做好的都有效：续跑不重做（听写不用再来一遍）。指定从某步重做的，仍要从停下的地方重做，免得用上旧产物
            job.update(state="failed", canResume=True, errorCode="AI_NOT_CONFIGURED", error=NO_AI_MSG,
                       lastFailedStep=job.get("lastFailedStep") if from_step else None)
        else:
            job.update(
                state="failed",
                canResume=True,
                errorCode="PIPELINE_FAILED",
                error=sanitize_error(last_err, "处理未完成，可以尝试续跑。"),
                
                lastFailedStep="plan" if rc == QA_REJECTED and not self._version_dirs(d) else job.get("lastFailedStep"),
            )
        self._write_job(d, job)

    def _version_dirs(self, d):
        vroot = d / "versions"
        if not vroot.is_dir():
            return []
        return sorted(p for p in vroot.iterdir() if p.is_dir() and (p / "plan.json").is_file())

    def get_preview(self, pid):
        with self.lock:
            d = self.dirs.get(pid)
            if d is None:
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
            meta = self._read_proj_meta(d)
            depth = len(self._version_dirs(d))
        sample = d / "source-样片.mp4"
        voice = d / "source-只有人声和音效.mp4"
        base_meta = dict(
            ok=True,
            id=pid,
            revision=int(meta.get("revision", 0)),
            appliedDraftRev=int(meta.get("appliedDraftRev", 0)),
            canUndo=depth > 0,
            undoDepth=depth,
        )
        if not sample.is_file():
            base_meta.update(ready=False, videoUrl=None, durationMs=None, width=None, height=None,
                             hasVoiceOnly=False, voiceOnlyUrl=None)
            return base_meta
        dur_ms, w, h = _probe_video(sample)
        q_id = quote(pid, safe="")
        base_meta.update(
            ready=True,
            videoUrl=f"/api/v2/projects/{q_id}/preview/video",
            durationMs=dur_ms,
            width=w,
            height=h,
            hasVoiceOnly=voice.is_file(),
            voiceOnlyUrl=f"/api/v2/projects/{q_id}/preview/video?track=voice" if voice.is_file() else None,
        )
        return base_meta

    def get_preview_file(self, pid, track="full"):
        with self.lock:
            d = self.dirs.get(pid)
            if d is None:
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
        p = d / ("source-只有人声和音效.mp4" if track == "voice" else "source-样片.mp4")
        if not p.is_file():
            raise Failure(404, "PREVIEW_NOT_READY", "成片还没有生成。")
        return p

    def _save_snapshot(self, pid, d, meta_info, draft_before=None, applied_before=0):
        vs = self._version_dirs(d)
        vdir = d / "versions" / f"{len(vs) + 1:04d}-{time.strftime('%Y%m%d-%H%M%S')}"
        vdir.mkdir(parents=True, exist_ok=True)
        (vdir / "plan.json").write_bytes((d / "plan.json").read_bytes())
        snap_meta = dict(savedAt=now_iso(), appliedDraftRevBefore=applied_before, **meta_info)
        if draft_before is not None:
            snap_meta["draftBefore"] = draft_before
        atomic_save(vdir / "meta.json", snap_meta)
        return vdir

    def apply_draft(self, pid, payload):
        """将当前草稿改字应用到成片：校验 rev、存快照（含草稿快照）、局部重渲。"""
        if not isinstance(payload, dict) or type(payload.get("rev")) is not int or payload["rev"] < 0:
            raise Failure(422, "INVALID_REQUEST", "请提供有效的草稿版本号 rev。")
        req_rev = payload["rev"]
        with self.lock:
            d = self.dirs.get(pid)
            if d is None or self.store is None:
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
            if pid in self.dynamic_meta and project_cache.is_archived(self._read_proj_meta(d)):
                raise Failure(409, "ARCHIVED", "请先从归档里找回这个工程。")
            if self.is_alive(pid) or pid in self.active_ai_edits:
                raise Failure(409, "JOB_RUNNING", "当前工程正在处理中，请稍候再应用修改。")
            plan_p = d / "plan.json"
            if not plan_p.is_file():
                raise Failure(409, "PLAN_NOT_READY", "工程还没有生成效果计划，暂时不能应用草稿。")

            cur_draft_snap = self.store.access(pid, None, self.stopping)
            if cur_draft_snap["rev"] != req_rev:
                raise Failure(409, "REV_CONFLICT", "草稿版本已更新，请重新读取后再应用。", currentRev=cur_draft_snap["rev"])

            meta = self._read_proj_meta(d)
            applied_before = int(meta.get("appliedDraftRev", 0))
            draft_before = meta.get("appliedDraft") if isinstance(meta.get("appliedDraft"), dict) else {"edits": []}

            # 对比上次 appliedDraft 与当前草稿：支持新增改字、修改改字、以及取消改字（从草稿移除）恢复原文
            chunks_list, edit_data, plan, mapping, kept_items, _ = _load_project_align(d)
            if not isinstance(plan, dict):
                raise Failure(409, "PLAN_NOT_READY", "工程还没有生成效果计划，暂时不能应用草稿。")
            subs = plan.get("subtitles") or []
            prev_edits = {e["segmentId"]: e for e in draft_before.get("edits", [])}
            cur_edits = {e["segmentId"]: e for e in cur_draft_snap["draft"].get("edits", [])}

            orig_text_by_ci = {c["i"]: c.get("text") or "" for c in chunks_list}
            for k in kept_items:
                if k.get("text"):
                    orig_text_by_ci[k["i"]] = k["text"]

            applied_count = 0
            affected_sids = sorted(set(prev_edits.keys()) | set(cur_edits.keys()))
            for sid in affected_sids:
                m_sid = re.fullmatch(r"c(\d+)", sid)
                if not m_sid:
                    raise Failure(422, "TARGET_NOT_FOUND", "找不到这句对应的成片字幕。")
                ci = int(m_sid.group(1))
                sub_idxs = mapping.get(ci) or []
                if not sub_idxs:
                    raise Failure(422, "TARGET_NOT_FOUND", "找不到这句对应的成片字幕。")
                ed = cur_edits.get(sid)
                if ed is not None and ed.get("action") == "replace":
                    _redistribute_text_to_subs(subs, sub_idxs, ed["text"])
                    applied_count += 1
                elif (ed is not None and ed.get("action") == "keep") or (ed is None and sid in prev_edits):
                    
                    _redistribute_text_to_subs(subs, sub_idxs, orig_text_by_ci.get(ci, ""))
                    applied_count += 1

            # 全部校验通过后再写快照与落盘，确保报错时零副作用；同时持久化已确立的 chunkIndex 避免多次改字后失联
            for ci_k, idxs_k in mapping.items():
                for si_k in idxs_k:
                    subs[si_k]["chunkIndex"] = ci_k
            self._save_snapshot(
                pid, d,
                meta_info={"kind": "apply-draft", "rev": req_rev},
                draft_before=draft_before,
                applied_before=applied_before,
            )
            for ci_k, idxs_k in mapping.items():
                for si_k in idxs_k:
                    plan["subtitles"][si_k]["chunkIndex"] = ci_k
            _save_edited_plan(plan_p, plan)
            meta["appliedDraftRev"] = req_rev
            meta["appliedDraft"] = cur_draft_snap["draft"]
            self._write_proj_meta(d, meta)
            rev = int(meta.get("revision", 0))
            depth = len(self._version_dirs(d))

        job = self.start_job(pid, from_step="qa", resume_mode=True)
        return dict(
            ok=True,
            id=pid,
            revision=rev,
            appliedDraftRev=req_rev,
            appliedCount=applied_count,
            canUndo=depth > 0,
            undoDepth=depth,
            job=job,
        )

    def edit_command(self, pid, payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("instruction"), str) or not payload["instruction"].strip():
            raise Failure(422, "INVALID_EDIT", "请说清楚要修改哪一处。")
        instruction = payload["instruction"].strip()
        target = payload.get("target")
        mock_ai_mode = payload.get("mockAiMode") if self.runner == "mock" else None
        mock_ai_delay = float(payload.get("mockAiDelay", 0.0) or 0.0) if self.runner == "mock" else 0.0

        # 阶段 1（持锁）：校验状态、尝试本地改字快路径；若需走 AI 则登记单工程并发标记后立即释放全局锁
        need_ai = False
        with self.lock:
            d = self.dirs.get(pid)
            if d is None:
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
            if pid in self.dynamic_meta and project_cache.is_archived(self._read_proj_meta(d)):
                raise Failure(409, "ARCHIVED", "请先从归档里找回这个工程。")
            if self.is_alive(pid) or pid in self.active_ai_edits:
                raise Failure(409, "JOB_RUNNING", "上一次修改还在处理中，等它做完再改。")
            plan_p = d / "plan.json"
            if not plan_p.is_file():
                raise Failure(409, "PLAN_NOT_READY", "工程还没有生成效果计划，暂时不能修改。")
            plan_bytes_before = plan_p.read_bytes()
            chunks_list, edit_data, plan, mapping, kept_items, _ = _load_project_align(d)
            if not isinstance(plan, dict):
                raise Failure(409, "PLAN_NOT_READY", "工程还没有生成效果计划，暂时不能修改。")
            seg_rows = self.segments.get(pid)
            meta = self._read_proj_meta(d)
            applied_before = int(meta.get("appliedDraftRev", 0))

            cur_draft = None
            draft_rev_before = None
            if self.store is not None and pid in self.store.projects:
                snap_d = self.store.access(pid, None, self.stopping)
                cur_draft = snap_d["draft"]
                draft_rev_before = snap_d["rev"]

            edit_mode = "rule"
            reply_msg = ""
            from_step = "qa"
            new_plan = None
            try:
                changed, untouched = _apply_single_point_edit(
                    plan, instruction, target,
                    mapping=mapping, kept_items=kept_items,
                    seg_rows=seg_rows, chunks_list=chunks_list,
                )
                new_plan = plan
                reply_msg = f"已修改为「{changed.get('after')}」。" if changed.get("after") else "已删除该处元素。"
            except Failure as rule_err:
                if rule_err.body.get("code") != "EDIT_NOT_UNDERSTOOD":
                    raise
                edit_mode = "ai"
                target_ctx = _resolve_target_context(
                    plan, target, mapping, kept_items,
                    seg_rows=seg_rows, chunks_list=chunks_list,
                )
                orig_plan_copy = copy.deepcopy(plan)
                self.active_ai_edits.add(pid)
                need_ai = True

            if not need_ai:
                self._save_snapshot(
                    pid, d,
                    meta_info={"kind": "edit-command", "mode": edit_mode, "instruction": instruction, "changed": changed},
                    draft_before=cur_draft,
                    applied_before=applied_before,
                )
                for ci_k, idxs_k in mapping.items():
                    for si_k in idxs_k:
                        if si_k < len(new_plan.get("subtitles") or []):
                            new_plan["subtitles"][si_k]["chunkIndex"] = ci_k
                _save_edited_plan(plan_p, new_plan)

                new_applied_rev = applied_before
                if self.store is not None and pid in self.store.projects:
                    if changed.get("type") == "subtitle" and changed.get("segmentId"):
                        sid = changed["segmentId"]
                        if sid in self.store.projects[pid][1]:
                            updated_draft = _upsert_draft_replace(cur_draft or {"edits": []}, sid, changed["after"])
                            saved = self.store.force_write(pid, updated_draft, self.stopping)
                            if saved:
                                new_applied_rev = saved["rev"]
                                meta["appliedDraft"] = updated_draft
                meta["appliedDraftRev"] = new_applied_rev
                self._write_proj_meta(d, meta)
                rev = int(meta.get("revision", 0))
                depth = len(self._version_dirs(d))

        # 阶段 2（锁外）：调用 AI 并做范围校验 + 增量质检；拿回结果后再加锁核对并发状态后落盘
        if need_ai:
            try:
                new_plan, reply_msg, ai_ops = _call_ai_edit(
                    orig_plan_copy, d, instruction, target_ctx,
                    runner=self.runner, mock_ai_mode=mock_ai_mode,
                    mock_ai_delay=mock_ai_delay,
                    per_call_timeout=45.0, total_timeout=100.0,
                )
                if new_plan is None or not ai_ops:
                    raise Failure(
                        422,
                        "EDIT_NOT_UNDERSTOOD",
                        reply_msg or "没明白要怎么改。可以说“这里字大一点”“不要配乐”或“把色文改成色温”。",
                    )
                top_changed = {k for k in set(orig_plan_copy) | set(new_plan) if orig_plan_copy.get(k) != new_plan.get(k)}
                if top_changed and top_changed <= {"audio"}:
                    from_step = "mix"
                changed = dict(
                    type="ai_patch",
                    segmentId=(target_ctx or {}).get("segmentId"),
                    opsCount=len(ai_ops),
                    paths=[op.get("path") for op in ai_ops if isinstance(op, dict)],
                    reply=reply_msg,
                )
                untouched = _count_untouched_sentences(orig_plan_copy, new_plan, mapping, kept_items)

                with self.lock:
                    if self.is_alive(pid):
                        raise Failure(409, "JOB_RUNNING", "工程正在处理中，本次修改未生效，请稍后重试。")
                    if not plan_p.is_file() or plan_p.read_bytes() != plan_bytes_before:
                        raise Failure(409, "PLAN_CONFLICT", "工程内容刚才发生变化，本次修改未生效，请重试。")
                    if self.store is not None and pid in self.store.projects:
                        now_d = self.store.access(pid, None, self.stopping)
                        if now_d["rev"] != draft_rev_before:
                            raise Failure(409, "REV_CONFLICT", "文稿刚才被修改过，本次修改未生效，请重试。")
                        cur_draft = now_d["draft"]

                    meta = self._read_proj_meta(d)
                    applied_before = int(meta.get("appliedDraftRev", 0))
                    self._save_snapshot(
                        pid, d,
                        meta_info={"kind": "edit-command", "mode": edit_mode, "instruction": instruction, "changed": changed},
                        draft_before=cur_draft,
                        applied_before=applied_before,
                    )
                    for ci_k, idxs_k in mapping.items():
                        for si_k in idxs_k:
                            if si_k < len(new_plan.get("subtitles") or []):
                                new_plan["subtitles"][si_k]["chunkIndex"] = ci_k
                    _save_edited_plan(plan_p, new_plan)

                    new_applied_rev = applied_before
                    if self.store is not None and pid in self.store.projects:
                        old_subs = orig_plan_copy.get("subtitles") or []
                        new_subs = new_plan.get("subtitles") or []
                        draft_work = copy.deepcopy(cur_draft or {"edits": []})
                        draft_dirty = False
                        for ci_k, idxs_k in mapping.items():
                            sid = _chunk_index_to_sid(ci_k, seg_rows=seg_rows, chunks_list=chunks_list)
                            if sid not in self.store.projects[pid][1]:
                                continue
                            if all(si < len(old_subs) and si < len(new_subs) for si in idxs_k):
                                old_txt = "".join(old_subs[si].get("text", "") for si in idxs_k)
                                new_txt = "".join(new_subs[si].get("text", "") for si in idxs_k)
                                if new_txt != old_txt:
                                    draft_work = _upsert_draft_replace(draft_work, sid, new_txt)
                                    draft_dirty = True
                        if draft_dirty:
                            saved = self.store.force_write(pid, draft_work, self.stopping)
                            if saved:
                                new_applied_rev = saved["rev"]
                                meta["appliedDraft"] = draft_work
                    meta["appliedDraftRev"] = new_applied_rev
                    self._write_proj_meta(d, meta)
                    rev = int(meta.get("revision", 0))
                    depth = len(self._version_dirs(d))
            finally:
                with self.lock:
                    self.active_ai_edits.discard(pid)

        job = self.start_job(pid, from_step=from_step, resume_mode=True)
        return dict(
            ok=True,
            id=pid,
            mode=edit_mode,
            reply=reply_msg,
            revision=rev,
            appliedDraftRev=new_applied_rev,
            changed=changed,
            untouchedCount=untouched,
            canUndo=depth > 0,
            undoDepth=depth,
            job=job,
        )

    def undo(self, pid):
        with self.lock:
            d = self.dirs.get(pid)
            if d is None:
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
            if pid in self.dynamic_meta and project_cache.is_archived(self._read_proj_meta(d)):
                raise Failure(409, "ARCHIVED", "请先从归档里找回这个工程。")
            if self.is_alive(pid) or pid in self.active_ai_edits:
                raise Failure(409, "JOB_RUNNING", "还在重做中，等它做完再撤销。")
            vs = self._version_dirs(d)
            if not vs:
                raise Failure(409, "NOTHING_TO_UNDO", "已经是最早版本，没有可撤销的修改。")
            latest = vs[-1]
            plan_data = json.loads((latest / "plan.json").read_text("utf-8"))
            snap_meta = json.loads((latest / "meta.json").read_text("utf-8")) if (latest / "meta.json").is_file() else {}
            atomic_save(d / "plan.json", plan_data)

            meta = self._read_proj_meta(d)
            new_applied_rev = int(snap_meta.get("appliedDraftRevBefore", 0))
            # 第 3 & 8 条：撤销 apply-draft / edit-command 时草稿同步退回（rev 继续递增，不倒退）
            if "draftBefore" in snap_meta and self.store is not None and pid in self.store.projects:
                saved = self.store.force_write(pid, snap_meta["draftBefore"], self.stopping)
                if saved:
                    new_applied_rev = saved["rev"]
                    meta["appliedDraft"] = snap_meta["draftBefore"]
            meta["appliedDraftRev"] = new_applied_rev
            self._write_proj_meta(d, meta)
            shutil.rmtree(latest)
            rev = int(meta.get("revision", 0))
            depth = len(self._version_dirs(d))

        job = self.start_job(pid, from_step="qa", resume_mode=True)
        return dict(
            ok=True,
            id=pid,
            revision=rev,
            appliedDraftRev=new_applied_rev,
            canUndo=depth > 0,
            undoDepth=depth,
            job=job,
        )

    def export_project(self, pid, payload):
        payload = payload if isinstance(payload, dict) else {}
        track = payload.get("track", "full")
        if track not in ("full", "voice"):
            raise Failure(422, "INVALID_REQUEST", "track 只能是 full 或 voice。")
        with self.lock:
            d = self.dirs.get(pid)
            if d is None:
                raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
            title = self.dynamic_meta.get(pid, {}).get("title", pid)
        src = d / ("source-只有人声和音效.mp4" if track == "voice" else "source-样片.mp4")
        if not src.is_file():
            raise Failure(409, "EXPORT_NOT_READY", "成片还没有生成，暂时不能导出。")
        self.export_dir.mkdir(parents=True, exist_ok=True)
        base = _safe_filename(payload.get("filename") or f"{title}-{'纯人声' if track == 'voice' else '成片'}")
        if base.lower().endswith(".mp4"):
            base = base[:-4]
        dst = self.export_dir / f"{base}.mp4"
        n = 2
        while dst.exists():
            dst = self.export_dir / f"{base}-{n}.mp4"
            n += 1
        fast_copy_or_link(src, dst, allow_link=False)
        dur_ms, _, _ = _probe_video(dst)
        return dict(
            ok=True,
            id=pid,
            filePath=str(dst.resolve()),
            fileName=dst.name,
            sizeBytes=dst.stat().st_size,
            durationMs=dur_ms,
            exportedAt=now_iso(),
        )

    def stop_all_children(self):
        """收掉本服务名下的整组子进程，包括流水线再起的听写、剪辑等。

        先逐层冻住再一起结束：冻住后不会再起新的，也不会因为上一层先退出而找不到下一层。"""
        got = self.lock.acquire(timeout=0.3)  # 等正在启动的那一个登记完；此后不会再有新的
        if got:
            self.lock.release()
        if WINDOWS:
            win_compat.kill_children()
            return
        seen = set()
        try:
            for _ in range(8):
                new = [p for p in child_pids() if p not in seen]
                if not new:
                    break
                signal_all(new, signal.SIGSTOP)
                seen.update(new)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            log_unexpected("退出时查找子进程", error)
            seen.update(p.pid for p in list(self.active_procs.values()) if p.poll() is None)
        signal_all(seen, signal.SIGKILL)


class Handler(http.server.BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *args):
        pass

    def read_json_body(self, optional=False):
        try:
            lengths = self.headers.get_all("Content-Length", [])
            if not lengths and optional:
                return {}
            require(len(lengths) == 1 and lengths[0].isdigit())
            size = int(lengths[0])
            if size == 0 and optional:
                return {}
            require(0 < size <= 4 * 1024 * 1024)
            return json.loads(self.rfile.read(size).decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            raise Failure(400, "BAD_REQUEST", "请求内容无法解析。")

    def _serve_video_file(self, path):
        size = path.stat().st_size
        range_hdr = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if range_hdr and range_hdr.startswith("bytes="):
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", range_hdr.strip())
            if not m or (not m.group(1) and not m.group(2)):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else size - 1
            else:
                suffix = int(m.group(2))
                start = max(0, size - suffix)
                end = size - 1
            if start >= size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            end = min(end, size - 1)
            status = 206

        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                f.seek(start)
                remain = length
                while remain > 0:
                    chunk = f.read(min(262144, remain))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remain -= len(chunk)

    def dispatch(self):
        if not secrets.compare_digest((self.headers.get("Authorization") or "").encode(), self.server.auth):
            raise Failure(401, "UNAUTHORIZED", "需要服务授权。")
        if self.server.stopping.is_set():
            raise Failure(503, "STOPPING", "服务正在退出。")

        parts = urlsplit(self.path)
        route = parts.path
        qs = parse_qs(parts.query)

        if self.command == "GET" and route == "/api/v2/model":
            return model_settings.handle("get", None)
        if self.command == "POST" and route in ("/api/v2/model/test", "/api/v2/model/save"):
            return model_settings.handle(route.rsplit("/",1)[1], self.read_json_body())

        if self.command == "GET" and route == "/api/v2/templates":
            t = tpl_mod.template_list()
            return 200, dict(ok=True, default=t["default"], templates=t["templates"])

        if self.server.catalog is None and self.server.manager is None:
            raise Failure(500, "PROJECTS_READ_FAILED", "工程注册表读取失败，请检查配置后重启。")

        mgr = self.server.manager

        if route == "/api/v2/words" and self.command in ("GET","POST"):
            body = self.read_json_body() if self.command == "POST" else None
            if self.command == "POST" and not isinstance(body, dict):
                raise Failure(422, "INVALID_WORDS", "请填写领域词。")
            return 200, dict(ok=True, words=mgr.domain_words(body))

        if route == "/api/v2/projects":
            if self.command == "GET":
                if self.server.catalog is None:
                    raise Failure(500, "PROJECTS_READ_FAILED", "工程注册表读取失败，请检查配置后重启。")
                return 200, dict(ok=True, projects=mgr.list_projects())
            if self.command == "POST":
                return 201, mgr.create_project(self.read_json_body())

        m_act = re.fullmatch(
            r"/api/v2/projects/([^/?]+)/(archive|restore|start|status|resume|thumb|preview(?:/video)?|apply-draft|edit-command|undo|export)",
            route,
        )
        if m_act:
            key = unquote(m_act.group(1))
            act = m_act.group(2)
            if act in ("archive", "restore") and self.command == "POST":
                return 200, mgr.archive(key, act == "archive", self.read_json_body(optional=True))
            if act == "status" and self.command == "GET":
                return 200, mgr.get_status(key)
            if act == "start" and self.command == "POST":
                body = self.read_json_body(optional=True)
                return 200, mgr.start_job(key, from_step=body.get("fromStep"), resume_mode=False)
            if act == "resume" and self.command == "POST":
                body = self.read_json_body(optional=True)
                return 200, mgr.start_job(key, from_step=body.get("fromStep"), resume_mode=True)
            if act == "thumb" and self.command in ("GET", "HEAD"):
                return "JPEG", mgr.get_thumb(key)
            if act == "preview" and self.command == "GET":
                return 200, mgr.get_preview(key)
            if act == "preview/video" and self.command in ("GET", "HEAD"):
                track = (qs.get("track") or ["full"])[0]
                return "VIDEO", mgr.get_preview_file(key, track=track)
            if act == "apply-draft" and self.command == "POST":
                return 200, mgr.apply_draft(key, self.read_json_body())
            if act == "edit-command" and self.command == "POST":
                return 200, mgr.edit_command(key, self.read_json_body())
            if act == "undo" and self.command == "POST":
                return 200, mgr.undo(key)
            if act == "export" and self.command == "POST":
                return 200, mgr.export_project(key, self.read_json_body(optional=True))
            raise Failure(405, "METHOD_NOT_ALLOWED", "不支持的请求方式。")

        if self.server.catalog is None:
            raise Failure(500, "PROJECTS_READ_FAILED", "工程注册表读取失败，请检查配置后重启。")
        match = re.fullmatch(r"/api/v2/projects/([^/?]+)/(draft|segments(?:/([^/?]+)/audio)?)", route)
        if not match or not (self.command == "GET" or self.command == "PUT" and match[2] == "draft"):
            raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
        key = unquote(match[1])
        if key not in mgr.segments:
            raise Failure(404, "PROJECT_NOT_FOUND", "找不到工程。")
        rows = mgr.segments[key]
        if rows is None:
            raise Failure(500, "SEGMENTS_READ_FAILED", "无法读取工程原文，请检查原稿和段落编号。")
        if match[3]:
            sid = unquote(match[3])
            if sid not in rows:
                raise Failure(404, "SEGMENT_NOT_FOUND", "找不到这句原文。")
            return 200, audio_slice(mgr.audio.get(key), rows[sid])
        if match[2] == "segments":
            return 200, dict(ok=True, id=key, segments=list(rows.values()))
        request = self.read_json_body() if self.command == "PUT" else None
        return 200, self.server.store.access(key, request, self.server.stopping)

    def do_GET(self):
        try:
            status, obj = self.dispatch()
        except Failure as error:
            status, obj = error.status, error.body
        except Exception as error:  # 兜底：任何意外都给一句人话，不直接断开连接
            log_unexpected("请求处理", error)
            fallback = Failure(500, "INTERNAL_ERROR", "这一步没有完成，请再试一次。")
            status, obj = fallback.status, fallback.body
        if status == "VIDEO":
            self._serve_video_file(obj)
            return
        kind = "audio/wav"
        if status == "JPEG":
            status, kind = 200, "image/jpeg"
        binary = isinstance(obj, bytes)
        body = obj if binary else encode(obj)
        self.send_response(status)
        self.send_header("Content-Type", kind if binary else "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_PUT = do_POST = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = do_GET


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = False

    def handle_error(self, request, client_address):
        print("服务连接中断或处理失败。", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--projects-dir", type=Path)
    parser.add_argument("--export-dir", type=Path)
    parser.add_argument("--runner", choices=("pipeline", "mock"), default=os.environ.get("LEMON_RUNNER", "pipeline"))
    args = parser.parse_args()
    if WINDOWS:
        win_compat.own_job()  # 要赶在起任何子进程之前
    root = args.data_dir.resolve()
    projects_dir = (args.projects_dir or (root / "projects")).resolve()
    export_dir = (args.export_dir or (Path.home() / ("Videos" if WINDOWS else "Movies") / "柠剪")).resolve()
    try:
        snapshot = catalog(args.registry, root)
    except (OSError, ValueError, RecursionError, RuntimeError, OverflowError):
        snapshot = None
    store = None
    if snapshot is not None:
        store = Store(root, {k: list(rows) for k, rows in snapshot[1].items() if rows is not None})
    stopping = threading.Event()
    manager = ProjectManager(root, projects_dir, export_dir, args.runner, store, snapshot, stopping)

    def monitor():
        stopping.wait()
        until = time.monotonic() + 0.65
        try:
            manager.stop_all_children()
        finally:
            time.sleep(max(0.0, until - time.monotonic()))
            os._exit(0)

    def pipe():
        try:
            while os.read(0, 4096):
                pass
        finally:
            stopping.set()

    with Server(("127.0.0.1", 0), Handler) as server:
        server.catalog = snapshot
        server.store = store
        server.manager = manager
        server.stopping = stopping
        server.timeout = 0.025
        token = secrets.token_hex(32)
        server.auth = ("Bearer " + token).encode()
        closer = threading.Thread(target=monitor, daemon=True)
        closer.start()
        signal.signal(signal.SIGTERM, lambda *_: stopping.set())
        threading.Thread(target=pipe, daemon=True).start()
        print(json.dumps(dict(v=2, event="ready", port=server.server_port, token=token)), flush=True)
        while not stopping.is_set():
            server.handle_request()
        closer.join()  # 主线程先走会把收尾打断


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("服务启动或运行失败：" + type(error).__name__, file=sys.stderr)
        sys.exit(1)
