"""Read-only shadow review of one published pair, with local evidence only."""
import argparse
import hashlib
import json
import logging
import math
import os
import queue
import re
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
from urllib.parse import urlencode

import review_rules

LOG = logging.getLogger(__name__)
REPORT_ENV = "STUDIO_REVIEW_REPORT"
TIMEOUT = 120
WAITING_LIMIT = 2
REPORT_ID = re.compile(r"[0-9a-f]{32}")
MEDIA = ("source", "sample", "voice")
INPUTS = {"edit": "edit.json", "plan": "plan.json", "subtitles": "subs.json",
          "chunks": "chunks.json", "cut_verification": "verify.json", "script": "文案.txt",
          "cut": "cut.mp4", "render_cache": "render.mp4", "hint_words": "words.txt", "edit_task": "ai_task_edit.md"}
SUMMARY_KEYS = ("mode", "state", "report_id", "revision", "delivery_state",
                "rounds_used", "unresolved_count", "msg", "stale")
REPORT_KEYS = ("origin", "started_at", "finished_at", "outputs", "checks", "coverage",
               "evidence", "issues", "user_decisions", "rounds", "usage", "failure")


class SnapshotChanged(Exception):
    pass


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def ms(seconds):
    return max(0, round(seconds * 1000))


def read_json(path):
    if path.is_symlink():
        raise ValueError("unexpected link")
    return json.loads(path.read_text(encoding="utf-8"))


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.parent.is_symlink():
        raise ValueError("unexpected link")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".review-", delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            stream.close()
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def fingerprint(info):
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("not a regular file")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def identity(directory, name):
    if not isinstance(name, str) or not name or Path(name).name != name or "\\" in name or name == "..":
        raise ValueError("invalid file name")
    path = directory / name
    try:
        return fingerprint(path.lstat())
    except FileNotFoundError:
        return None


def file_manifest(directory, names):
    return {role: {"name": name, "identity": identity(directory, name)} for role, name in names.items()}


def current_status(directory, files):
    unknown = False
    for item in files.values():
        try:
            if identity(directory, item["name"]) != item["identity"]:
                return True
        except (ValueError, OSError):
            unknown = True
    return None if unknown else False


def open_bound(directory, item):
    if item["identity"] is None or identity(directory, item["name"]) != item["identity"]:
        raise SnapshotChanged
    stream = (directory / item["name"]).open("rb")
    try:
        if fingerprint(os.fstat(stream.fileno())) != item["identity"]:
            raise SnapshotChanged
        return stream
    except BaseException:
        stream.close()
        raise


def freeze(directory, files, temp):
    hashes = {}
    for role, item in files.items():
        if item["identity"] is None or role == "render_cache":
            # Only the render's identity and modification time are needed for provenance.
            continue
        digest = hashlib.sha256()
        with open_bound(directory, item) as source, (temp / role).open("wb") as target:
            for block in iter(lambda: source.read(1 << 20), b""):
                digest.update(block)
                target.write(block)
            if fingerprint(os.fstat(source.fileno())) != item["identity"]:
                raise SnapshotChanged
        hashes[role] = digest.hexdigest()
    if current_status(directory, files) is not False:
        raise SnapshotChanged
    return hashes


def output_names(input_name):
    stem = Path(input_name).stem.removeprefix("原始-")
    return {"source": "source.mp4", "sample": stem + "-样片.mp4", "voice": stem + "-只有人声和音效.mp4"}


def usage(queue_wait_ms=None, elapsed_ms=None):
    return {"queue_wait_ms": queue_wait_ms, "elapsed_ms": elapsed_ms, "model_calls": 0,
            "provider": None, "model": None, "input_tokens": 0, "output_tokens": 0, "cost_cny": 0}


def summary_fields(state="not_run", msg="", published=False):
    return {"mode": "off", "state": state, "report_id": None, "revision": None,
            "delivery_state": "published" if published else None, "rounds_used": 0,
            "unresolved_count": None, "msg": msg, "stale": None}


def failure_record(ticket, stage, code, message, started_at=None, queue_ms=None, elapsed_ms=None):
    report = {key: [] for key in REPORT_KEYS}
    report.update(origin=None, started_at=started_at, finished_at=utc(), usage=usage(queue_ms, elapsed_ms),
                  failure={"stage": stage, "code": code, "message": message})
    return {"files": ticket["files"], "playable": [], "report": report,
            "summary": summary_fields("error", message, published=True)}


def number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def fps(value):
    try:
        parsed = float(Fraction(value))
        return parsed if parsed > 0 and math.isfinite(parsed) else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def probe(path, ffprobe):
    data = json.loads(subprocess.check_output([
        ffprobe, "-v", "error", "-show_entries",
        "format=duration,start_time:stream=codec_type,codec_name,width,height,avg_frame_rate,start_time,duration",
        "-of", "json", str(path)], stderr=subprocess.DEVNULL))
    streams = data.get("streams", [])
    picture = [item for item in streams if item["codec_type"] == "video"]
    sound = [item for item in streams if item["codec_type"] == "audio"]
    video = picture[0] if picture else {}
    audio = sound[0] if sound else {}
    spec = {"duration_s": number(data["format"].get("duration")), "width_px": video.get("width"),
            "height_px": video.get("height"), "fps": fps(video.get("avg_frame_rate")),
            "video_codec": video.get("codec_name"), "audio_codec": audio.get("codec_name"),
            "video_streams": len(picture), "audio_streams": len(sound),
            "loudness_lufs": None, "bytes": path.stat().st_size}
    marks = tuple(number(stream.get("start_time")) for stream in (data["format"], video, audio))
    return spec, marks, number(video.get("duration"))


def safe_clock(marks):
    return all(value is not None and abs(value) <= 0.001 for value in marks)


def shared_clock(first, second):
    for spec, marks, video_duration in (first, second):
        if not safe_clock(marks) or not spec["duration_s"] or not video_duration or not spec["fps"]:
            return False
    return (abs(first[0]["duration_s"] - second[0]["duration_s"]) <= 0.01
            and abs(first[2] - second[2]) <= 0.001 and first[0]["fps"] == second[0]["fps"])


def measure_loudness(path, ffmpeg):
    result = subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-nostats", "-i", str(path),
                             "-vn", "-sn", "-dn", "-af", "ebur128", "-f", "null", "-"],
                            capture_output=True, text=True, errors="replace")
    measurements = re.findall(r"I:\s+(-?[\d.]+) LUFS", result.stderr)
    return number(measurements[-1]) if result.returncode == 0 and measurements else None


def time_range(media, start, end):
    return {"media": media, "start_s": round(start, 3), "end_s": round(end, 3)}


def snapshot_rules(ticket, temp, inspected, pair_safe, final_asr=None):
    """Bind caption text to this published render and hearing to this cut before comparing."""
    files = ticket["files"]

    def mtime(role):
        ident = files.get(role, {}).get("identity")
        return ident[3] if ident else None

    def ordered(*roles):
        times = [mtime(role) for role in roles]
        return all(t is not None for t in times) and all(a <= b for a, b in zip(times, times[1:]))

    def optional(role, as_text=False):
        try:
            return (temp / role).read_text(encoding="utf-8-sig") if as_text else read_json(temp / role)
        except (FileNotFoundError, ValueError):
            return None

    plan = None
    if pair_safe and all(ordered("plan", "render_cache", role) for role in ("sample", "voice")):
        plan = optional("plan")
    edit = optional("edit") if all(ordered("edit", role) for role in ("sample", "voice")) else None
    subs = optional("subtitles") if ordered("subtitles", "render_cache") else None
    chunks = optional("chunks") if ordered("chunks", "cut") else None
    verification = final_asr
    if verification is None and isinstance(plan, dict) and plan.get("video") in ("cut.mp4", "./cut.mp4"):
        # As in the publish gate, a verification older than the cut belongs to another version.
        if (ordered("cut", "render_cache") and all(ordered("cut", "cut_verification", role)
                                                   for role in ("sample", "voice"))):
            from render import FFPROBE
            from verify_cut import speech_pcm

            saved = optional("cut_verification")
            digest = saved.get("heard_pcm_sha256") if isinstance(saved, dict) else None
            if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
                try:
                    cut, marks, _ = probe(temp / "cut", FFPROBE)
                    sample = inspected["sample"][0]
                    if (safe_clock(marks) and cut["duration_s"] and sample["fps"]
                            and abs(cut["duration_s"] - sample["duration_s"]) <= max(.08, 2 / sample["fps"])
                            and hashlib.sha256(speech_pcm(temp / "cut")).hexdigest() == digest):
                        verification = saved
                except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                    LOG.warning("剪后听写无法绑定本次成片 project=%s", ticket["pid"])
    heard = verification.get("heard_t") if isinstance(verification, dict) else None
    terms = set()
    if all(ordered("hint_words", role) for role in ("sample", "voice")):
        terms.update(review_rules.hint_terms(optional("hint_words", True) or ""))
    if all(ordered("edit_task", role) for role in ("sample", "voice")):
        task = optional("edit_task", True) or ""
        domain = re.search(r"^领域词：([^\r\n]*)\r?\n\r?\n## 专有名词", task, re.M)
        if domain and domain[1].strip() != "（未提供）":
            terms.update(review_rules.hint_terms(domain[1]))
    return review_rules.evaluate(edit, plan, subs, chunks, heard, terms)


def playback_range(kind, span, inspected, playable):
    if not span or kind not in playable:
        return None
    duration = inspected[kind][0]["duration_s"]
    start, end = span
    # Rounding must not push the last millisecond beyond the file's actual duration.
    end = min(round(end, 3), math.floor(duration * 1000) / 1000)
    start = round(start, 3)
    return time_range(kind, start, end) if 0 <= start < end else None


def collect(ticket, temp):
    from render import FFMPEG, FFPROBE

    directory = Path(ticket["directory"])
    files = ticket["files"]
    hashes = freeze(directory, files, temp)
    revision = json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()
    inspected = {kind: probe(temp / kind, FFPROBE) for kind in MEDIA}
    outputs = []
    coverage = []
    evidence = []
    checks = []
    issues = []
    decisions = []

    def check(key, label, status, message, refs=(), areas=(), blocking=False):
        checks.append({"id": key, "label": label, "status": status, "message": message,
                       "evidence_refs": list(refs), "coverage_refs": list(areas), "blocking": blocking})

    def cover(key, kind, media, method, status, unit, covered, total, note):
        coverage.append({"id": key, "kind": kind, "media": media, "method": method, "status": status,
                         "unit": unit, "covered": covered, "total": total, "note": note})

    def cite(key, kind, message, output=None, source=None):
        evidence.append({"id": key, "kind": kind, "summary": message, "source_range": source,
                         "output_range": output})

    def issue(key, kind, severity, check_id, refs, message, target=None, question=None, source=None):
        issues.append({"id": key, "kind": kind, "severity": severity, "check_id": check_id,
                       "evidence_refs": list(refs), "source_range": source, "output_range": target,
                       "status": "needs_user" if question else "open", "message": message})
        if question:
            decisions.append({"issue_id": key, "kind": "listen", "question": question})

    def media(kind, name):
        return {"kind": kind, "name": name, "sha256": hashes[kind], "playback_url": None,
                "spec": inspected[kind][0]}

    cover("c-media", "media_spec", None, "ffprobe", "full", "items", 2, 2, "分别探测两版容器与音画流。")
    valid = True
    for kind in ("sample", "voice"):
        spec = inspected[kind][0]
        valid &= bool(spec["duration_s"] and spec["duration_s"] > 0
                      and spec["video_streams"] and spec["audio_streams"])
    playable = []
    if safe_clock(inspected["source"][1]) and (inspected["source"][0]["duration_s"] or 0) > 0:
        playable.append("source")
    pair_safe = valid and shared_clock(inspected["sample"], inspected["voice"])
    if pair_safe:
        playable.extend(("sample", "voice"))
    msg = ("两版有有效音画流，时间轴对齐。" if pair_safe else
           "两版都有音画流，时间轴未能核对，成片跳转停用。" if valid else "至少一版缺少有效音画。")
    cite("e-media", "media_probe", msg)
    check("media_spec", "两版媒体规格", "pass" if pair_safe else "warn" if valid else "fail", msg,
          ("e-media",), ("c-media",), blocking=True)
    if not valid:
        issue("i-media", "media_spec", "blocking", "media_spec", ("e-media",), msg)
    measured = []
    loudness_cover = []
    for kind, label in (("sample", "带配乐版"), ("voice", "人声音效版")):
        spec = inspected[kind][0]
        lufs = measure_loudness(temp / kind, FFMPEG) if spec["audio_streams"] else None
        spec["loudness_lufs"] = lufs
        result = "未测得整体响度" if lufs is None else f"{lufs:.1f} LUFS"
        measured.append(f"{label} {result}")
        key = "c-loud-" + kind
        loudness_cover.append(key)
        cover(key, "mix_loudness", kind, "ebur128", "full" if lufs is not None else "missing",
              "seconds", spec["duration_s"] if lufs is not None else 0, spec["duration_s"],
              "测量整条最终混音。")
        outputs.append(media(kind, files[kind]["name"]))
    cite("e-loudness", "audio_measurement", "、".join(measured) + "。未测分轨相对电平。")
    complete = all(item["spec"]["loudness_lufs"] is not None for item in outputs)
    check("mix_loudness", "整轨响度", "pass" if complete else "not_checked",
          "已测两版整体响度，听感需人工判断。" if complete else "至少一版无法测得整体响度。",
          ("e-loudness",), loudness_cover)

    verification = None
    if ticket.get("asr_model") and "subtitles" in hashes and valid:
        verification_file = temp / "final-asr.json"
        subprocess.run([sys.executable, str(Path(__file__).with_name("verify_cut.py")), str(temp / "sample"),
                        str(temp / "subtitles"), str(verification_file), "--model", ticket["asr_model"]],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       env={**os.environ, "TMPDIR": str(temp), "TEMP": str(temp), "TMP": str(temp),
                            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
        verification = read_json(verification_file)
        msg = "已采集带配乐版的本机重识别听写。"
        cite("e-final-asr", "transcript_diff", msg)
        cover("c-final-asr", "speech_alignment", "sample", "local_asr", "full", "seconds",
              inspected["sample"][0]["duration_s"], inspected["sample"][0]["duration_s"],
              "重识别只输入带配乐版整轨。")
        check("subtitle_alignment", "最终混音与字幕", "not_checked", "已取听写，未判定一般字幕与声音是否一致。",
              ("e-final-asr",), ("c-final-asr",))
    else:
        check("subtitle_alignment", "最终混音与字幕", "not_checked", "本次未对最终混音做重识别。")

    for key, result in snapshot_rules(ticket, temp, inspected, pair_safe, verification).items():
        is_repeat = key == review_rules.REPEAT
        area = "c-" + key
        refs = []
        for n, finding in enumerate(result.findings, 1):
            output = playback_range("sample", finding.output, inspected, playable)
            if output is None:
                continue
            source = playback_range("source", finding.source, inspected, playable)
            ref = f"e-{key}-{n}"
            found_refs = [ref]
            later = playback_range("sample", finding.later, inspected, playable)
            if is_repeat:
                if later is None:
                    continue
                cite(ref, "transcript_diff", "前一遍在这里中断。", output, source)
                cite(ref + "-later", "transcript_diff", "后一遍从这里重新说完整。", later)
                found_refs.append(ref + "-later")
            else:
                cite(ref, "transcript_diff", finding.message, output, source)
            refs.extend(found_refs)
            issue(f"i-{key}-{n}", "speech_repeat" if is_repeat else "subtitle_mismatch",
                  "warning" if is_repeat else "blocking", key, found_refs, finding.message, output,
                  "请试听前一遍和紧随其后的完整一句。" if is_repeat else None, source)
        scope = "missing" if not result.checked else "full" if result.checked == result.total else "partial"
        cover(area, key, "sample", "local_rule", scope, "items", result.checked, result.total or None,
              {review_rules.REPEAT: "按相邻保留段对计数。", review_rules.HINT: "按成片字幕行计数。",
               review_rules.EDIT: "按保留段计数，只对照本版字幕文字记录。"}[key])
        if refs:
            status = "warn" if is_repeat else "fail"
            message = review_rules.REPEAT_MESSAGE if is_repeat else f"发现{review_rules.LABELS[key]}问题，见标记时间。"
        elif result.findings:
            status, message = "not_checked", "无法把证据位置绑定到可播放的本版成片。"
        elif result.checked:
            status, message = "pass", "在已核对的范围内，未发现符合本条规则的问题。"
        else:
            status, message = "not_checked", "缺少可用于本项判断的同版证据。"
        check(key, review_rules.LABELS[key], status, message, refs, (area,), blocking=not is_repeat)

    for key, label, msg in (
        ("speech_integrity", "误剪与残留重说", "仅单列有听写证据的中断重说，本次未作整体语义核对。"),
        ("proper_name", "专名核对", "本次未核对专名。"),
        ("visual_layout", "文字遮挡与出画", "缺少成片画面证据。"),
    ):
        check(key, label, "not_checked", msg)
    check("listening", "人工试听", "not_checked", "本次未作人工试听。")
    blocked = any(c["blocking"] and c["status"] == "fail" for c in checks)
    state = "blocked" if blocked else "needs_user" if decisions else "passed"
    msg = {"blocked": "发现严重问题（不影响出片）", "needs_user": "有待你核对的项目", "passed": "检查完成"}[state]
    summary = summary_fields(state, msg, published=True)
    summary.update(revision="sha256:" + hashlib.sha256(revision).hexdigest(), unresolved_count=len(issues))
    origin = {"trigger": ticket["trigger"], "runner": "local", "reviewer_version": "2",
              "rules_sha256": None, "prompt_version": None, "source": media("source", ticket["display_name"]),
              "inputs": [{"role": role, "sha256": digest} for role, digest in hashes.items() if role not in MEDIA]}
    report = {"origin": origin, "outputs": outputs, "checks": checks, "coverage": coverage, "evidence": evidence,
              "issues": issues, "user_decisions": decisions, "rounds": [], "failure": None}
    return {"files": files, "playable": playable, "report": report, "summary": summary}


def worker(ticket_file, result_file):
    ticket = read_json(ticket_file)
    try:
        result = collect(ticket, ticket_file.parent)
    except SnapshotChanged:
        result = failure_record(ticket, "snapshot", "input_changed", "素材或成片已变化，这次报告无法生成。")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, SystemExit):
        result = failure_record(ticket, "measure", "measurement_failed", "本机取证失败，请查看工作台日志。")
        LOG.exception("报告取证失败 project=%s report=%s", ticket["pid"], ticket["id"])
    atomic_json(result_file, result)


def run_worker(ticket, timeout):
    started_at = utc()
    started = time.monotonic()
    queue_ms = ms(started - ticket["queued"])
    with tempfile.TemporaryDirectory(prefix=".review-work-", dir=Path(ticket["directory"]) / "review") as scratch:
        request = Path(scratch) / "request.json"
        target = Path(scratch) / "result.json"
        atomic_json(request, ticket)
        with subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--worker", str(request), str(target)],
                              stdin=subprocess.DEVNULL, start_new_session=os.name == "posix") as process:
            try:
                status = process.wait(timeout=max(0, timeout - (time.monotonic() - started)))
            except subprocess.TimeoutExpired:
                if os.name == "posix":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    process.kill()
                process.wait()
                return failure_record(ticket, "measure", "timeout", "报告生成超时（不影响出片）。",
                                      started_at, queue_ms, ms(time.monotonic() - started))
        if status != 0:
            raise RuntimeError("review worker failed")
        result = read_json(target)
    result["report"].update(started_at=started_at, finished_at=utc(),
                            usage=usage(queue_ms, ms(time.monotonic() - started)))
    return result


def review_dir(directory):
    folder = directory / "review"
    if folder.is_symlink():
        raise ValueError("unexpected review directory")
    return folder


def index(folder):
    try:
        row = read_json(folder / "index.json")
    except FileNotFoundError:
        return None
    if (not isinstance(row, dict) or not isinstance(row.get("id"), str)
            or not REPORT_ID.fullmatch(row["id"]) or row.get("state") not in {"running", "finished"}):
        raise ValueError("invalid review index")
    return row


def stored(folder, pid, report_id):
    reports = folder / "reports"
    if reports.is_symlink():
        raise ValueError("unexpected report directory")
    record = read_json(reports / f"{report_id}.json")
    if (not isinstance(record, dict) or record.get("project_id") != pid
            or not isinstance(record.get("summary"), dict) or set(record["summary"]) != set(SUMMARY_KEYS)
            or not isinstance(record.get("report"), dict) or set(record["report"]) != set(REPORT_KEYS)
            or not isinstance(record.get("files"), dict) or not isinstance(record.get("playable"), list)):
        raise ValueError("invalid review record")
    return record


class Reviewer:
    def __init__(self, work, projects, timeout=TIMEOUT, waiting=WAITING_LIMIT):
        self.work = Path(work).resolve()
        self.projects = Path(projects).resolve()
        self.enabled = os.environ.get(REPORT_ENV) != "0"
        self.timeout = timeout
        self.queue = queue.Queue(maxsize=waiting)
        self.lock = threading.Lock()
        self.active = set()
        self.write_errors = set()
        self.worker = None

    def enabled_for(self, directory):
        return self.enabled and Path(directory).resolve().parent == self.projects

    def capture(self, directory, input_name):
        try:
            if not self.enabled_for(directory):
                return None
            directory = Path(directory).resolve()
            names = output_names(input_name)
            if any(identity(directory, names[kind]) is not None for kind in ("sample", "voice")):
                return None
            return names
        except Exception:
            LOG.exception("验收跳过：出片前无法记录产物身份")
            return None

    def published(self, pid, directory, names, display_name):
        if names is None:
            return
        try:
            self.submit(pid, directory, names, display_name, "initial_publish")
        except Exception:
            LOG.exception("验收启动失败 project=%s", pid)

    def submit(self, pid, directory, names, display_name, trigger, asr_model=None):
        directory = Path(directory).resolve()
        if not self.enabled_for(directory) or self.project(pid) != directory:
            return False
        files = file_manifest(directory, {**names, **INPUTS})
        if any(files[kind]["identity"] is None for kind in ("sample", "voice")):
            return False
        folder = review_dir(directory)
        with self.lock:
            if index(folder) is not None or pid in self.write_errors:
                return False
            ticket = {"id": uuid.uuid4().hex, "pid": pid, "directory": str(directory), "files": files,
                      "display_name": Path(display_name).name, "trigger": trigger, "queued": time.monotonic(),
                      "asr_model": asr_model}
            try:
                atomic_json(folder / "index.json", {"id": ticket["id"], "state": "running"})
            except (OSError, ValueError):
                self.write_errors.add(pid)
                LOG.exception("验收索引写入失败 project=%s report=%s", pid, ticket["id"])
                return False
            if self.worker is None:
                self.worker = threading.Thread(target=self.consume, name="finished-video-review", daemon=True)
                self.worker.start()
            try:
                self.queue.put_nowait(ticket)
            except queue.Full:
                self.persist(ticket, failure_record(ticket, "queue", "queue_full", "验收队列已满（不影响出片）。"))
            else:
                self.active.add(ticket["id"])
        return True

    def consume(self):
        while True:
            ticket = self.queue.get()
            try:
                if ticket["files"]["source"]["identity"] is None:
                    result = failure_record(ticket, "snapshot", "source_missing", "原片缺失，无法生成验收报告。")
                else:
                    result = run_worker(ticket, self.timeout)
            except Exception:
                LOG.exception("验收执行失败 project=%s report=%s", ticket["pid"], ticket["id"])
                result = failure_record(ticket, "worker", "worker_failed", "报告生成失败（不影响出片）。")
            with self.lock:
                try:
                    self.persist(ticket, result)
                finally:
                    self.active.discard(ticket["id"])
                    self.queue.task_done()

    def persist(self, ticket, result):
        pid, report_id = ticket["pid"], ticket["id"]
        try:
            folder = review_dir(Path(ticket["directory"]))
            result["project_id"] = pid
            body = result["report"]
            if body["evidence"]:
                evidence_root = folder / "evidence"
                if evidence_root.is_symlink():
                    raise ValueError("unexpected evidence directory")
                atomic_json(evidence_root / report_id / "snapshot.json",
                            {"inputs": body["origin"]["inputs"], "evidence": body["evidence"],
                             "coverage": body["coverage"]})
            atomic_json(folder / "reports" / f"{report_id}.json", result)
            atomic_json(folder / "index.json", {"id": report_id, "state": "finished"})
            if body["failure"]:
                LOG.warning("验收失败 project=%s report=%s stage=%s code=%s", pid, report_id,
                            body["failure"]["stage"], body["failure"]["code"])
        except (OSError, ValueError):
            self.write_errors.add(pid)
            LOG.exception("验收落盘失败 project=%s report=%s", pid, report_id)

    def project(self, pid):
        if not isinstance(pid, str) or not pid or "\\" in pid or "\0" in pid:
            raise RequestError("没有这个项目")
        parts = pid.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise RequestError("没有这个项目")
        directory = self.work.joinpath(*parts)
        if self.work not in directory.parents or directory.resolve() != directory or not directory.is_dir():
            raise RequestError("没有这个项目")
        return directory

    def envelope(self, pid, directory, report_id=None, include_body=True):
        folder = review_dir(directory)
        mode = "report" if self.enabled_for(directory) else "off"
        with self.lock:
            latest = index(folder) if report_id is None else None
            record_id = report_id or (latest["id"] if latest else None)
            record = None
            if record_id is not None:
                try:
                    record = stored(folder, pid, record_id)
                except FileNotFoundError:
                    if report_id is not None:
                        raise RequestError("这个工程里没有这份验收报告") from None
                    if latest["state"] == "finished" and pid not in self.write_errors:
                        raise OSError("missing finished review") from None
            if record is not None:
                summary = record["summary"]
                summary.update(report_id=record_id)
            elif pid in self.write_errors:
                summary = summary_fields("error", "验收报告写入失败（不影响出片）。", published=True)
            elif latest and record_id in self.active:
                summary = summary_fields("running", "验收中…", published=True)
            elif latest:
                summary = summary_fields("error", "验收检查中断（不影响出片）。", published=True)
            else:
                summary = summary_fields()
        summary["mode"] = mode
        body = None
        if record is not None:
            if summary["revision"]:
                summary["stale"] = current_status(directory, record["files"])
            if include_body:
                body = record["report"]
                if body["origin"] is not None:
                    for item in (body["origin"]["source"], *body["outputs"]):
                        kind = item["kind"]
                        if self.playable(record, directory, kind, summary["stale"]):
                            item["playback_url"] = "/video?" + urlencode(
                                {"id": pid, "report_id": record_id, "kind": kind})
        return {"schema_version": 1, "project_id": pid, **summary, "report": body}

    @staticmethod
    def playable(record, directory, kind, stale):
        if kind not in record["playable"]:
            return False
        try:
            if kind == "source":
                return current_status(directory, {"source": record["files"]["source"]}) is False
            return stale is False
        except (KeyError, TypeError):
            raise ValueError("invalid review media") from None

    def summary(self, pid, directory):
        directory = Path(directory).resolve()
        try:
            if self.project(pid) != directory:
                return None
            envelope = self.envelope(pid, directory, include_body=False)

            if envelope["mode"] == "off" and envelope["state"] == "not_run":
                return None
            return {key: envelope[key] for key in SUMMARY_KEYS}
        except RequestError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            LOG.exception("工程页无法读取验收摘要 project=%s", pid)
            partial = summary_fields("error", "验收报告读取失败，请查看工作台日志。")
            partial["mode"] = "report" if self.enabled_for(directory) else "off"
            return partial

    def get(self, params):
        query = self.parameters(params, {"id", "report_id"})
        return self.envelope(query["id"], self.project(query["id"]), query.get("report_id"))

    def open_media(self, params):
        query = self.parameters(params, {"id", "report_id", "kind"})
        kind, report_id = query.get("kind"), query.get("report_id")
        if kind not in MEDIA or report_id is None:
            raise ValueError("没有这份报告媒体")
        pid = query["id"]
        directory = self.project(pid)
        record = stored(review_dir(directory), pid, report_id)
        stale = None if kind == "source" else current_status(directory, record["files"])
        if not self.playable(record, directory, kind, stale):
            raise SnapshotChanged
        return open_bound(directory, record["files"][kind])

    @staticmethod
    def parameters(params, allowed):
        query = {}
        for key, value in params:
            if key not in allowed or key in query or not value.strip():
                raise RequestError("参数不正确")
            query[key] = value
        if "id" not in query or ("report_id" in query and not REPORT_ID.fullmatch(query["report_id"])):
            raise RequestError("参数不正确")
        return query


class RequestError(ValueError):
    pass


def main():
    parser = argparse.ArgumentParser(description="回放现成的两版成片，生成本机报告。")
    actions = parser.add_mutually_exclusive_group(required=True)
    actions.add_argument("--worker", nargs=2, metavar=("REQUEST", "RESULT"), help=argparse.SUPPRESS)
    actions.add_argument("--replay", metavar="PROJECT_ID")
    parser.add_argument("--input-name", help="首次导入时的文件名，按此定位两版固定成片")
    parser.add_argument("--asr-model", type=Path, help="可选：本机已存在的 faster-whisper 模型目录")
    args = parser.parse_args()
    if args.worker:
        worker(*map(Path, args.worker))
        return
    work = Path(__file__).resolve().parents[1] / "work"
    projects = os.environ.get("STUDIO_PROJECTS_DIR") or work / "projects"
    reviewer = Reviewer(work, projects)
    if not reviewer.enabled or not args.input_name:
        parser.error(f"须启用报告（{REPORT_ENV} 不能为 0），并给出 --input-name")
    model = args.asr_model
    if model and (not (model / "model.bin").is_file() or not (model / "tokenizer.json").is_file()):
        parser.error("本机模型目录缺 model.bin 或 tokenizer.json")
    directory = reviewer.project(args.replay)
    submitted = reviewer.submit(args.replay, directory, output_names(args.input_name),
                                args.input_name, "offline_replay", str(model.resolve()) if model else None)
    if not submitted:
        parser.error("工程不在配置的工程目录中、已有报告，或缺少本次两版固定成片")
    reviewer.queue.join()
    result = reviewer.envelope(args.replay, directory)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if result["state"] == "error":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
