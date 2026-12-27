"""First-publication resume. Offers are read-only; workers write in a private sibling tree."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import wave
from functools import lru_cache

import delivery

STATE = ".studio-first-run.json"
PROGRESS = ".studio-step.json"
LEASE = ".studio-worker.lock"
STEPS = {
    "stabilize": ("0", "镜头防抖", ("source.mp4", "stabilize.json")),
    "audio": ("1", "提取音频", ("audio16k.wav",)),
    "chunks": ("2", "分段识别", ("chunks.json",)),
    "restarts": ("2b", "废话判断", ("restarts.json",)),
    "edit": ("3", "剪辑决定", ("edit.json",)),
    "cut": ("4", "剪辑", ("cut.mp4", "subs.json")),
    "verify": ("4b", "剪辑复核", ("verify.json",)),
    "faces": ("5", "人脸轨迹", ("faces.json",)),
    "matte": ("6", "抠像", ("matte.mkv",)),
    "analyze": ("7", "素材体检", ("analysis.json",)),
    "plan": ("8", "效果计划", ("plan.json",)),
    "qa": ("9", "效果质检", ("qa.json",)),
    "render": ("10", "渲染画面", ("render.mp4",)),
    "mix": ("11", "混音", ()),
}
ORDER = tuple(STEPS)
FILES = tuple(f for _, _, files in STEPS.values() for f in files)
CONTEXT = ("project.json", "文案.txt", "words.txt")
AUX = ("source-raw.mp4", "ai_task_edit.md", "edit.llm-log.json", "ai_task_plan.md", "plan.llm-log.json")
ACTIVE = {"pipeline", "recut", "rendering", "mixing"}
TOKEN = re.compile("[0-9a-f]{32}")
POLICY = "first-publish-1"
MODEL_CHANGE = "续跑方案发生变化，请刷新起点和费用"
MISSING_KEY = re.compile(r"没有找到 [A-Z][A-Z0-9_]*[：:]")
HERE = Path(__file__).resolve().parent


def read(path, default=None):
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def write(path, value):
    fd, tmp = tempfile.mkstemp(prefix=".studio-record-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(value, f, ensure_ascii=False, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def token(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()[:32]


@lru_cache(maxsize=512)
def _file_hash(path, ino, size, mtime, ctime):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(path):
    if path.is_symlink():
        raise ValueError("工程材料引用了外部位置")
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    if path.suffix in (".json", ".md", ".txt", ".py"):
        return _file_hash(path, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    return [st.st_size, st.st_mtime_ns]


def inputs(d, original):
    return token({name: identity(d / name) for name in (*FILES, *CONTEXT, *AUX, original)})


def original_file(d, state):
    name = state.get("original")
    if name and Path(name).name == name and (d / name).is_file():
        return d / name
    originals = [p for p in d.glob("原始-*") if p.suffix.lower() in (".mov", ".mp4", ".m4v") and p.is_file()]
    return originals[0] if len(originals) == 1 else None


def stage_dir(d, request_id):
    if not TOKEN.fullmatch(request_id):
        raise ValueError("工程的续跑记录损坏")
    # Same depth and basename: relative BGM paths and case annotation project names remain valid.
    path = d.parent.parent / ("." + d.parent.name + "-resume-" + request_id) / d.name
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("续跑工作目录已变化")
    return path


def tail(path):
    try:
        with path.open("rb") as f:
            f.seek(max(0, f.seek(0, os.SEEK_END) - 65536))
            return f.read().decode("utf-8", "replace")
    except FileNotFoundError:
        return ""


def step_from_log(log):
    marks = re.findall(r"^\[(\d+b?)/11\]", log, re.M)
    return next((k for k, v in STEPS.items() if marks and v[0] == marks[-1]), None)


def failure_kind(step, message, log):
    if MODEL_CHANGE in message or MODEL_CHANGE in log[-2400:]:
        return "budget"
    last = log.rstrip().rsplit("\n", 1)[-1]
    if MISSING_KEY.match(last) and step in ("restarts", "edit", "plan"):
        return "key"
    if "剪辑复核没通过" in message:
        return "verify"
    if "质检没通过" in message:
        return "qa"
    if "KeyboardInterrupt" in log[-640:] or "KeyboardInterrupt" in message[-640:]:
        return "interrupted"
    if "No space left on device" in log[-640:] or "No space left on device" in message[-640:]:
        return "space"
    missing = re.search(r"""FileNotFoundError:.*[\\/'"](ffmpeg|ffprobe)(?:\.exe)?['"]\s*$""",
                        last + "\n" + message[-800:], re.M)
    if missing:
        return "missing_" + missing[1]
    return "other"


def legacy_stop(d):
    section = tail(d / "studio-job.log").rsplit("\n=== ", 1)[-1]
    if not re.match(r"^(?:=== )?\d\d:\d\d:\d\d 一键成片\s*$", section.split("\n", 1)[0]):
        return None, None
    step = step_from_log(section)
    if not step or not any(x in section for x in ("没通过", "步骤失败", "KeyboardInterrupt")):
        return None, None
    return step, failure_kind(step, section, tail(d / "pipeline.log"))


@lru_cache(maxsize=256)
def prior_delivery(path, ino, size, modified):
    # Older workbenches did not keep a first-publication receipt when review was off.
    # Only accept the pipeline's terminal three-line confirmation, including the same basename.
    with path.open(encoding="utf-8", errors="replace") as lines:
        for line in lines:
            if line.rstrip() != "完成：":
                continue
            sample = next(lines, "").strip().replace("\\", "/")
            voice = next(lines, "").strip().replace("\\", "/")
            if sample.endswith("-样片.mp4") and voice == sample.removesuffix("-样片.mp4") + "-只有人声和音效.mp4":
                return True
    return False


def published(d, state):
    if (state.get("phase") == "published" or (d / "review/index.json").is_file()
            or any(d.glob("*-样片.mp4")) or any(d.glob("*-只有人声和音效.mp4"))):
        return True
    path = d / "studio-job.log"
    try:
        st = path.stat()
    except FileNotFoundError:
        return False
    return prior_delivery(path, st.st_ino, st.st_size, st.st_mtime_ns)


def first_unpublished(d, state):
    if published(d, state) or not read(d / "project.json", {}).get("imported"):
        return False
    return state.get("kind") == "initial" or legacy_stop(d)[0] is not None


def _lock(stream, acquire):
    if os.name == "nt":
        import msvcrt
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK if acquire else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(stream, (fcntl.LOCK_EX | fcntl.LOCK_NB) if acquire else fcntl.LOCK_UN)


@contextlib.contextmanager
def lease(path, create=True):
    with path.open("a+b" if create else "rb") as stream:
        _lock(stream, True)
        try:
            yield
        finally:
            _lock(stream, False)


def worker_active(directory, name=LEASE):
    try:
        with lease(directory / name, create=False):
            return False
    except FileNotFoundError:
        return False
    except OSError:
        return True


def current_job(d, state, live):
    if live.get("state") in ACTIVE:
        return live
    phase = state.get("phase")
    attempt = state.get("attempt")
    where = stage_dir(d, attempt) if attempt else d
    if (worker_active(d, ".studio-owner.lock") or worker_active(d)
            or (phase in ("running", "publishing") and where != d and worker_active(where))):
        return {"state": "pipeline", "msg": "一键成片仍在运行"}
    if phase == "publishing":
        return {"state": "error", "msg": "上次发布中断，请核对两版成片"}
    if phase == "failed":
        return {"state": "error", "msg": state.get("message") or "上次处理未完成"}
    if phase == "running":
        return {"state": "error", "msg": "上次一键成片已中断"}
    return live


def model_info():
    import llm_decide
    config = llm_decide.load_models()
    name = config["default"]
    p = config["providers"].get(name, {})
    try:
        configured = bool(llm_decide.provider_key(p)) and bool(p.get("model") and p.get("base_url"))
    except (SystemExit, KeyError):
        configured = False
    return {"provider": name, "name": p.get("name") or name, "model": p.get("model"),
            "url": p.get("base_url"), "configured": configured}


def check_charge(provider, model, url):
    guard = os.environ.get("KOUBO_RESUME_BUDGET")
    if not guard:
        return
    budget = json.loads(guard)
    if (os.environ.get("KOUBO_RESUME_STEP") not in budget["steps"]
            or (provider, model, url.rstrip("/")) !=
            (budget["provider"], budget["model"], (budget["url"] or "").rstrip("/"))):
        raise RuntimeError(MODEL_CHANGE)


def present(d, name):
    p = d / name
    return p.is_file() and not p.is_symlink() and p.stat().st_size > 0


def at_least(d, output, *parents):
    return all((d / output).stat().st_mtime_ns >= (d / p).stat().st_mtime_ns for p in parents)


def timed_rows(rows):
    return (isinstance(rows, list) and bool(rows) and
            all(isinstance(r.get("text"), str) and 0 <= r["s"] < r["e"] for r in rows))


def completed(d, step):
    if not all(present(d, n) for n in STEPS[step][2]):
        return False
    try:
        if step == "stabilize":
            return type(read(d / "stabilize.json")["applied"]) is bool
        if step == "audio":
            with wave.open(str(d / "audio16k.wav"), "rb") as f:
                return at_least(d, "audio16k.wav", "source.mp4") and (
                    f.getframerate(), f.getnchannels(), f.getsampwidth()) == (16000, 1, 2) and (
                    0 < f.getnframes() * 2 <= (d / "audio16k.wav").stat().st_size - 44)
        if step == "chunks":
            rows = read(d / "chunks.json")["chunks"]
            return at_least(d, "chunks.json", "audio16k.wav") and timed_rows(rows) and len({r["i"] for r in rows}) == len(rows)
        if step == "restarts":
            obj = read(d / "restarts.json")
            return at_least(d, "restarts.json", "chunks.json") and all(
                isinstance(obj[k], list) for k in ("review", "candidates", "remove"))
        if step == "edit":
            rows = read(d / "edit.json")["keep"]
            ids = {r["i"] for r in read(d / "chunks.json")["chunks"]}
            return at_least(d, "edit.json", "chunks.json", "restarts.json") and bool(rows) and all(
                r["i"] in ids and isinstance(r["text"], str) for r in rows)
        if step == "cut":
            subs = read(d / "subs.json")
            fresh = at_least(d, "cut.mp4", "edit.json")
            if not fresh:
                # The kept-caption verifier can update edit + subs after cutting the audio.
                v = read(d / "verify.json", {})
                fresh = (bool(v.get("restored_words")) and v.get("problems") == []
                         and at_least(d, "verify.json", "edit.json", "subs.json"))
            return fresh and timed_rows(subs) and [s["text"] for s in subs] == [
                line for k in read(d / "edit.json")["keep"] for line in k["text"].split("|")]
        if step == "verify":
            v = read(d / "verify.json")
            return (v["problems"] == [] and isinstance(v["fixed_timing"], list)
                    and at_least(d, "verify.json", "cut.mp4", "subs.json"))
        if step == "faces":
            return isinstance(read(d / "faces.json")["track"], list) and at_least(d, "faces.json", "cut.mp4")
        if step == "matte":
            return at_least(d, "matte.mkv", "cut.mp4")
        if step == "analyze":
            return "constraints" in read(d / "analysis.json") and at_least(d, "analysis.json", "faces.json", "matte.mkv")
        if step == "plan":
            plan = read(d / "plan.json")
            return bool(plan.get("video")) and plan.get("subtitles") == read(d / "subs.json") and at_least(d, "plan.json", "analysis.json")
        if step == "qa":
            return read(d / "qa.json")["problems"] == [] and at_least(d, "qa.json", "plan.json")
        if step == "render":
            return at_least(d, "render.mp4", "cut.mp4", "plan.json")
        return False
    except (KeyError, IndexError, OSError, TypeError, ValueError, AttributeError, EOFError, wave.Error):
        return False


def finished_candidate(d, step):
    if step not in ("edit", "plan") or not completed(d, step):
        return False
    log = d / (step + ".llm-log.json")
    if not log.is_file() or not at_least(d, log.name, step + ".json"):
        return False
    rounds = read(log, {}).get("rounds", [])
    if not rounds or not isinstance(rounds[-1], dict):
        return False
    verdict = rounds[-1]
    if step == "edit":
        return verdict.get("verify") == [] and completed(d, "cut") and completed(d, "verify")
    return verdict.get("qa", {}).get("problems") == []


def can_restore(d):
    import kept_caption
    v = read(d / "verify.json", {})
    problems = v.get("problems", [])
    if not problems or not all(p.get("kind") == "extra" for p in problems):
        return False
    edit = read(d / "edit.json", {})
    if (not edit.get("made_by") or not completed(d, "cut")
            or not re.fullmatch(r"[a-f0-9]{64}", v.get("heard_pcm_sha256", ""))
            or not at_least(d, "verify.json", "cut.mp4", "subs.json")):
        return False
    changes, _ = kept_caption.restore(edit, read(d / "chunks.json")["chunks"], read(d / "subs.json"), v["heard_t"])
    return all(any(abs(c["t"] - p["t"]) < .08 and c["word"] in p["msg"] for c in changes) for p in problems)


def can_fix_plan(d):
    import qa
    import case_rules
    if not completed(d, "plan"):
        return False
    plan = read(d / "plan.json")
    rules = case_rules.disabled_program_rules()
    qa.apply_case_rules(plan, disabled_rules=rules)
    fixed, _ = qa.autofix(plan, disabled_rules=rules)
    return not qa.check(fixed, str(d))[0]


def view(status=None, reason="", step=None, fix=None):
    label = f"第 {STEPS[step][0]} 步「{STEPS[step][1]}」" if step else None
    return {"status": status, "available": status == "ready", "from_step": step, "from_label": label,
            "reason": reason, "fix": fix, "ai_steps": [], "ai_notice": "", "request_id": None, "eta_label": None}


def materials(d, state, basis):
    if basis == state.get("base"):
        for attempt in (state.get("attempt"), state.get("input_attempt")):
            if attempt:
                prior = stage_dir(d, attempt)
                if (prior / PROGRESS).is_file():
                    return prior
    return d


BGM_EXIT = 22
BGM_MESSAGE = "找不到原配乐，不会自动换曲。"   


def missing_bgm(plan, directory):
    audio = plan.get("audio") or {}
    track = audio.get("bgm")
    if audio.get("bgm_off") is True or not track:
        return None
    path = Path(directory) / track
    return None if path.is_file() else path.name


def stop_info(d, state):
    progress = read(d / PROGRESS, {})
    if state.get("phase") == "running":
        return progress.get("step") or state.get("start"), "interrupted"
    if state.get("phase") == "failed":
        return state.get("step"), state.get("cause")
    return legacy_stop(d)


def offer(d, state, job, model):
    if job.get("state") in ACTIVE:
        return view()
    if state.get("phase") == "publishing":
        return view(reason="上次发布中断，请核对已有交付")
    if published(d, state):
        pair = bool(list(d.glob("*-样片.mp4"))) and bool(list(d.glob("*-只有人声和音效.mp4")))
        return view(reason="" if pair else "请先检查已有交付文件")
    if not first_unpublished(d, state):
        return view("unknown", "无法确认上次停在哪一步")
    original = original_file(d, state)
    if not original or not present(d, original.name):
        return view("unknown", "请先恢复完整的导入原片")
    basis = inputs(d, original.name)
    src = materials(d, state, basis)
    step, cause = stop_info(src, state)
    if step not in STEPS:
        return view("unknown", "无法确认上次停在哪一步")
    repair = token([POLICY, identity(HERE / "kept_caption.py"), identity(HERE / "qa.py")])
    if (state.get("phase") == "failed" and cause in ("verify", "qa")
            and state.get("base") == basis and state.get("repair") == repair):
        return view("blocked", "这次仍未通过，请先处理" + STEPS[step][1], step)
    start = step
    fixed = cause in ("key", "interrupted", "budget", "cache")
    if cause == "bgm_missing":
        if missing_bgm(read(src / "plan.json", {}), src):
            return view("blocked", BGM_MESSAGE, step, "relink_bgm")
        fixed, start = True, "qa"
    elif cause == "verify":
        fixed = can_restore(src)
        start = "cut"
    elif cause == "qa":
        fixed = can_fix_plan(src)
    elif cause == "space":
        free = shutil.disk_usage(d).free
        fixed = ("free" in state and free > state["free"] + original.stat().st_size)
    elif cause in ("missing_ffmpeg", "missing_ffprobe"):
        import render
        fixed = bool(shutil.which(render.FFMPEG if cause == "missing_ffmpeg" else render.FFPROBE))
    if not fixed:
        return view("blocked", "请先处理" + STEPS[step][1] + "的问题", start)
    if start == step and cause in ("key", "interrupted") and finished_candidate(src, step):
        start = "cut" if step == "edit" else "qa"
    saved = read(src / PROGRESS, {}).get("confirmed", {})
    for prev in ORDER[:ORDER.index(start)]:
        if (not completed(src, prev) or any(
                n in saved and identity(src / n) != saved[n] for n in STEPS[prev][2])):
            start = prev
            break
    ai = [k for k in ("restarts", "edit", "plan") if ORDER.index(k) >= ORDER.index(start)]
    if ai and not model["configured"]:
        return view("blocked", "请先在模型设置中配好密钥", start, "models")
    # Reopening the page, touches to logs and changes to the clock never enable a failed attempt again.
    source_basis = inputs(src, original.name) if src != d else basis
    condition = token([str(d), basis, source_basis, start, cause, repair, model if ai else None])
    if condition in state.get("conditions", []) and state.get("phase") != "running":
        return view("blocked", "上次重试仍未通过，请先处理停因", start)
    out = view("ready", "上次停在" + STEPS[step][1], start)
    if ai:
        steps = "、".join(STEPS[k][1] for k in ai)
        notice = f"{steps}可能用{model['name']}，按量计费。"
    else:
        notice = "后续步骤在本机完成，不调用付费模型。"
    out.update(ai_steps=ai, ai_notice=notice,
               request_id=token([condition, state.get("attempt"), len(state.get("requests", []))]))
    return out, (condition, basis, src, source_basis)


def decision(d, state, job, model):
    try:
        result = offer(d, state, job, model)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return view("unknown", "请先核对工程材料和上次停点"), None
    return result if isinstance(result, tuple) else (result, None)


def effective_words(d, state, fallback):
    if "words" in state:
        return state["words"]
    if (d / "words.txt").is_file():
        return (d / "words.txt").read_text(encoding="utf-8").strip()
    m = re.search(r"^领域词：(.*)$", tail(d / "ai_task_edit.md"), re.M)
    if m:
        return "" if m[1].strip() == "（未提供）" else m[1].strip()
    return "" if read(d / "project.json", {}).get("client") else fallback


def begin(d, video, words):
    state = read(d / STATE, {})
    state.update(kind="initial", phase="running", original=Path(video).name, words=words, start="stabilize")
    write(d / STATE, state)
    return state


def mark_failure(d, src, state, exc):
    progress = read(src / PROGRESS, {})
    step = progress.get("step") or state.get("start")
    message = str(exc)
    cause = failure_kind(step, message + "\n" + tail(src / "studio-job.log")[-800:], tail(src / "pipeline.log"))
    if message == BGM_MESSAGE:
        cause = "bgm_missing"
    if isinstance(exc, InvalidCheckpoint):
        step, cause = exc.step, "cache"
    if cause == "key":
        message = "缺少模型密钥，请先在模型设置中配置"
    elif cause == "budget":
        message = MODEL_CHANGE
    if cause in ("verify", "qa"):
        step = cause
    state.update(phase="failed", step=step, cause=cause, message=message, free=shutil.disk_usage(d).free)
    write(d / STATE, state)


def reserve(d, state, offered, snapshot, model, words):
    original = original_file(d, state)
    rid = offered["request_id"]
    condition, basis, src, source_basis = snapshot
    stage = stage_dir(d, rid)
    new_state = dict(state, kind="initial", original=original.name, words=effective_words(d, state, words),
                     phase="running", attempt=rid, start=offered["from_step"], base=basis,
                     input_attempt=src.parent.name.rsplit("-", 1)[-1] if src != d else None, source_base=source_basis,
                     recovery=stop_info(src, state)[1],
                     repair=token([POLICY, identity(HERE / "kept_caption.py"), identity(HERE / "qa.py")]),
                     requests=[*state.get("requests", []), rid], conditions=[*state.get("conditions", []), condition])
    budget = {k: model[k] for k in ("provider", "model", "url")}
    budget["steps"] = offered["ai_steps"]
    write(d / STATE, new_state)
    return src, stage, new_state, budget


def checked_media(path, video_only, ffprobe):
    if not video_only:
        delivery.validate_media(str(path), ffprobe)
        return
    p = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:format=duration", "-of", "json", str(path)],
                       text=True, capture_output=True, timeout=45)
    data = json.loads(p.stdout) if p.returncode == 0 else {}
    if not data.get("streams") or float(data.get("format", {}).get("duration", 0)) <= 0:
        raise ValueError("抠像缓存不完整，请重新核对起点")


def video_duration(path, ffprobe):
    probe = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=duration:format=duration", "-of", "json", str(path)],
                           text=True, capture_output=True, timeout=45, check=True)
    data = json.loads(probe.stdout)
    duration = data["streams"][0].get("duration")
    return float(data["format"]["duration"] if duration in ("N/A", None) else duration)


class InvalidCheckpoint(ValueError):
    def __init__(self, step):
        self.step = step
        super().__init__(STEPS[step][1] + "的缓存未通过检查，请刷新起点后再点")


def prepare(d, src, stage, state, budget, ffprobe):
    if (inputs(d, state["original"]) != state["base"] or
            (src != d and inputs(src, state["original"]) != state["source_base"])):
        raise ValueError(MODEL_CHANGE)
    if state.get("recovery") == "verify":
        import verify_cut
        heard = read(src / "verify.json")["heard_pcm_sha256"]
        if not can_restore(src) or hashlib.sha256(verify_cut.speech_pcm(str(src / "cut.mp4"))).hexdigest() != heard:
            raise ValueError("剪后听写与当前音轨不一致，请先核对剪辑")
    stage.mkdir(parents=True, exist_ok=False)
    prefix = ORDER[:ORDER.index(state["start"])]
    for step in prefix:
        if not completed(src, step):
            raise ValueError(MODEL_CHANGE)
        for name in STEPS[step][2]:
            if name.endswith((".mp4", ".mkv")):
                try:
                    checked_media(src / name, name.endswith(".mkv"), ffprobe)
                    if step in ("matte", "render"):
                        # A truncated file can have a valid header; its video must span the cut.
                        if abs(video_duration(src / name, ffprobe) - video_duration(src / "cut.mp4", ffprobe)) > .25:
                            raise ValueError("缓存画面时长与剪后视频不一致")
                except (RuntimeError, ValueError, KeyError, IndexError, subprocess.CalledProcessError) as exc:
                    raise InvalidCheckpoint(step) from exc
            shutil.copy2(src / name, stage / name)
    if not prefix:
        checked_media(d / state["original"], False, ffprobe)
    for name in CONTEXT:
        if present(d, name):
            shutil.copy2(d / name, stage / name)
    for name, step in (("source-raw.mp4", "stabilize"), ("ai_task_edit.md", "edit"),
                       ("edit.llm-log.json", "edit"), ("ai_task_plan.md", "plan"), ("plan.llm-log.json", "plan")):
        if step in prefix and present(src, name):
            shutil.copy2(src / name, stage / name)
    if (inputs(d, state["original"]) != state["base"] or
            (src != d and inputs(src, state["original"]) != state["source_base"])):
        raise ValueError(MODEL_CHANGE)
    write(stage / ".studio-budget.json", budget)


def publish(d, stage, state):
    import review
    names = review.output_names(state["original"])
    pair = [names["sample"], names["voice"]]
    if inputs(d, state["original"]) != state["base"] or published(d, state):
        raise ValueError("工程或成片已变化，已保留本次工作副本")
    if not all(present(stage, name) for name in pair):
        raise ValueError("两版成片未全部生成，请检查本次记录")
    # The pipeline validated both mixes. Install their matching evidence before making either public.
    outputs = [n for n in (*FILES, *AUX, "words.txt") if present(stage, n) and identity(stage/n) != identity(d/n)]
    backup = stage / ".previous"
    backup.mkdir()
    state["phase"] = "publishing"
    write(d / STATE, state)
    try:
        delivery._publish([(str(stage / n), str(d / n)) for n in outputs + pair], str(backup))
    except delivery.PublicationRecoveryError:
        raise  # Leave phase=publishing and the backup directory for recovery.
    except Exception:
        state["phase"] = "running"  # _publish has restored the previous files.
        raise
    state["phase"] = "published"
    write(d / STATE, state)


class Progress:
    def __init__(self, directory, enabled):
        self.directory = directory
        self.enabled = enabled
        self.budget = read(directory / ".studio-budget.json") if enabled else None
        if self.budget is not None:
            os.environ["KOUBO_RESUME_BUDGET"] = json.dumps(self.budget)

    def start(self, step):
        if not self.enabled:
            return
        os.environ["KOUBO_RESUME_STEP"] = step
        confirmed = {n: identity(self.directory / n) for k in ORDER[:ORDER.index(step)] for n in STEPS[k][2]}
        write(self.directory / PROGRESS, {"step": step, "pid": os.getpid(), "confirmed": confirmed})
        print("@studio-step " + step, flush=True)
