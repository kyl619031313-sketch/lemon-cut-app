"""Stage and publish deliverables only after every output has passed validation.

Standard-library only. Media processes are supplied by callers; importing this
module does not run FFmpeg or touch project data.
"""
import json
import math
import os
import shutil
import subprocess
import tempfile

# Reserved for pipeline quality refusals, distinct from process failures.
VERIFY_REJECTED = 20
QA_REJECTED = 21


def validate_media(path, ffprobe):
    """Reject empty, unreadable or audio/video-less outputs before publication."""
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise RuntimeError("输出文件为空，保留上一版成片")
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type",
             "-of", "json", path], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("输出文件检查未完成，保留上一版成片") from exc
    if result.returncode:
        raise RuntimeError("输出文件检查失败，保留上一版成片")
    try:
        data = json.loads(result.stdout)
        duration = float(data["format"]["duration"])
        kinds = {s.get("codec_type") for s in data["streams"]}
    except (ValueError, TypeError, KeyError) as exc:
        raise RuntimeError("输出文件信息不完整，保留上一版成片") from exc
    if not math.isfinite(duration) or duration <= 0 or not {"video", "audio"} <= kinds:
        raise RuntimeError("输出文件缺少有效音画，保留上一版成片")


class PublicationRecoveryError(RuntimeError):
    """Rollback failed; leave private backups in place for manual recovery."""


def _publish(pairs, backup_dir):
    """Roll back ordinary replacement errors; not a crash-safe multi-file transaction."""
    previous, replaced = {}, []
    for n, (_, dest) in enumerate(pairs):
        if os.path.exists(dest):
            saved = os.path.join(backup_dir, f"previous-{n}{os.path.splitext(dest)[1]}")
            shutil.copy2(dest, saved)
            previous[dest] = saved
        else:
            previous[dest] = None
    try:
        for source, dest in pairs:
            os.replace(source, dest)
            replaced.append(dest)
    except Exception as publish_error:
        rollback_errors = []
        for dest in reversed(replaced):
            saved = previous[dest]
            try:
                if saved is None:
                    os.unlink(dest)  # Only the new output created by this invocation.
                else:
                    os.replace(saved, dest)
            except OSError as exc:
                rollback_errors.append(exc)
        if rollback_errors:
            raise PublicationRecoveryError(f"替换及回退失败，已保留备份：{backup_dir}") from publish_error
        raise


def publish_verified_json(wd, documents):
    """一起发布补字后的剪辑决定、字幕和复核结果；普通写入失败恢复旧版。"""
    stage = tempfile.mkdtemp(prefix=".koubo-verify-", dir=wd)
    keep_backups = False
    try:
        pairs = []
        for n, (dest, data) in enumerate(documents):
            candidate = os.path.join(stage, f"new-{n}.json")
            with open(candidate, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1, allow_nan=False)
            pairs.append((candidate, dest))
        _publish(pairs, stage)
    except PublicationRecoveryError:
        keep_backups = True
        raise
    finally:
        if not keep_backups:
            shutil.rmtree(stage, ignore_errors=True)


def render_staged(wd, output, render, ffprobe):
    """Do not destroy a reusable render when a new encoder/decoder fails."""
    wd, output = os.path.abspath(wd), os.path.abspath(output)
    with tempfile.TemporaryDirectory(prefix=".koubo-render-", dir=wd, ignore_cleanup_errors=True) as stage:
        candidate = os.path.join(stage, "render.mp4")
        render(candidate)
        validate_media(candidate, ffprobe)
        os.replace(candidate, output)


def mix_pair(wd, plan_path, render_path, sample, voice, mix, ffprobe):
    """Run both mixes, validate, then publish together with exception rollback.

    The no-BGM plan stays beside the original plan so relative asset paths keep
    their meaning. Only invocation-private files are cleaned up.
    """
    wd = os.path.abspath(wd)
    plan_path, render_path = os.path.abspath(plan_path), os.path.abspath(render_path)
    sample, voice = os.path.abspath(sample), os.path.abspath(voice)
    if sample == voice:
        raise ValueError("两版成片必须使用不同文件名")
    stage = tempfile.mkdtemp(prefix=".koubo-mix-", dir=wd)
    keep_backups = False
    try:
        staged_sample = os.path.join(stage, "sample.mp4")
        staged_voice = os.path.join(stage, "voice.mp4")
        with open(plan_path, encoding="utf-8") as f:
            plan = json.load(f)
        plan_nobgm = dict(plan, audio={**plan.get("audio", {}), "bgm": None})
        fd, nobgm_path = tempfile.mkstemp(prefix=".koubo-nobgm-", suffix=".json",
                                          dir=os.path.dirname(plan_path))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(plan_nobgm, f, ensure_ascii=False, indent=1)
            mix(plan_path, render_path, staged_sample)
            mix(nobgm_path, render_path, staged_voice)
            validate_media(staged_sample, ffprobe)
            validate_media(staged_voice, ffprobe)
            _publish([(staged_sample, sample), (staged_voice, voice)], stage)
        finally:
            try:
                os.unlink(nobgm_path)
            except OSError:
                pass  # Cleanup must not turn an already-published success into failure.
    except PublicationRecoveryError:
        keep_backups = True
        raise
    finally:
        if not keep_backups:
            shutil.rmtree(stage, ignore_errors=True)
