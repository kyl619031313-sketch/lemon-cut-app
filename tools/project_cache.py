"""Cache for finished projects. Mutations require the workbench project lock."""

from functools import lru_cache
import os
import stat
import time

import delivery
import resume

FILES = ("matte.mkv", "render.mp4")
DEFAULT_LIMIT = 3 * 1024 ** 3


def limit_bytes():
    try:
        value = int(os.environ.get("STUDIO_CACHE_LIMIT_BYTES", "0"))
    except ValueError:
        return DEFAULT_LIMIT
    return value if value > 0 else DEFAULT_LIMIT


def sizes(directory):
    files = {}
    for name in FILES:
        path = directory / name
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(info.st_mode):
            files[path] = info.st_size
    return files


def is_archived(project):
    cache = project.get("cache")
    return isinstance(cache, dict) and bool(cache.get("archived_at"))


def set_archived(directory, project, archived):
    if archived == is_archived(project):
        return
    value = project.get("cache")
    cache = dict(value) if isinstance(value, dict) else {}
    if archived:
        cache["archived_at"] = time.time()
    else:
        cache.pop("archived_at", None)
    resume.write(directory / "project.json", dict(project, cache=cache))


@lru_cache(maxsize=256)
def checked_output(path, ffprobe, fingerprint):
    # Unchanged finished videos do not need to be probed on every UI refresh.
    try:
        delivery.validate_media(str(path), ffprobe)
    except RuntimeError:
        return False
    return True


def ready(directory, sample, ffprobe):
    if not sample or not all(resume.present(directory, name) for name in
                             ("cut.mp4", "plan.json", "edit.json", "chunks.json", "audio16k.wav", "verify.json")):
        return False
    try:
        edit = resume.read(directory / "edit.json")
        source = edit["video"]
        if (not source or os.path.basename(source) != source or not resume.present(directory, source)):
            return False
        plan = resume.read(directory / "plan.json")
        if plan["video"] != "cut.mp4":
            return False
        matte = plan.get("matte")
        if matte and matte != "matte.mkv" and not resume.present(directory, matte):
            return False
        faces = plan.get("faces")
        if faces and not resume.present(directory, faces):
            return False
        if resume.read(directory / "verify.json")["problems"] != []:
            return False
        if not resume.at_least(directory, "verify.json", "cut.mp4"):
            return False

        voice = sample.removesuffix("-样片.mp4") + "-只有人声和音效.mp4"
        for name in (sample, voice):
            path = directory / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or not info.st_size:
                return False
            fingerprint = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            if not checked_output(path, ffprobe, fingerprint):
                return False
    except (ValueError, KeyError, TypeError, OSError, RuntimeError):
        return False
    return True


def archive(directory, project, files):
    set_archived(directory, project, True)
    removed = 0
    for path, size in files.items():
        path.unlink()
        removed += size
    return removed
