"""案例规则卡的唯一存取入口。读取无副作用，开关只影响下一次运行。"""
import contextlib
import datetime as dt
import json
import logging
import os
import tempfile
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_LOCK = threading.RLock()
IMPLEMENTED = {"R1": "program"}  # 其余规则分批交付，不能仅靠改 JSON 开启。
LOGS = {"剪辑决定": "edit.llm-log.json", "效果计划": "plan.llm-log.json"}
LOG_TIME_FORMAT = "%Y-%m-%d %H:%M"


def work_file(env_name, default):
    """测试文件位于本副本的 work 下；解析符号链接后再检查。"""
    override = os.environ.get(env_name)
    if override is None:
        return os.path.join(ROOT, default)
    work = os.path.normcase(os.path.join(os.path.realpath(ROOT), "work"))
    path = os.path.realpath(override)
    try:
        inside_work = os.path.commonpath([work, os.path.normcase(path)]) == work
    except ValueError:
        inside_work = False  # Windows 不同盘符。
    if not override or not inside_work or os.path.normcase(path) == work or os.path.isdir(path):
        raise SystemExit(f"{env_name} 必须指向本项目 work 目录内的文件")
    return path


PATH = work_file("STUDIO_CASE_RULES_PATH", os.path.join("cases", "规则卡.json"))


def load():
    if not os.path.exists(PATH): return []
    try:
        with open(PATH, encoding="utf-8") as f:
            rules = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError("规则卡读不出来，请检查规则卡文件") from e
    ids = set()
    if not isinstance(rules, list):
        raise ValueError("规则卡必须是数组")
    for r in rules:
        if (not isinstance(r, dict) or not isinstance(r.get("id"), str) or r["id"] in ids
                or not isinstance(r.get("rule"), str) or not r["rule"] or not isinstance(r.get("stage"), str)
                or r.get("how") not in ("program", "prompt", "pending")
                or type(r.get("enabled")) is not bool
                or type(r.get("basis")) is not int or r["basis"] < 0
                or not isinstance(r.get("updated"), str)):
            raise ValueError("规则卡字段不完整或有重复编号")
        ids.add(r["id"])
        if r["enabled"] and IMPLEMENTED.get(r["id"]) != r["how"]:
            raise ValueError("规则尚未实现，不能启用：" + r["id"])
    return rules


def enabled(rid):
    return any(r["id"] == rid and r["enabled"] for r in load())


def disabled_program_rules(warn=print):
    """剪辑用的开关快照；卡片缺失、待定或读不出来时保留默认修正。"""
    try:
        rules = load()
    except ValueError as e:
        warn(f"提示：{e}。本次使用默认修正（R1 关键词对齐、旧效果避让）。")
        return set()
    return {r["id"] for r in rules
            if r["how"] == "program" and IMPLEMENTED.get(r["id"]) == "program" and not r["enabled"]}


@contextlib.contextmanager
def _write_lock():
    # 原子替换保护读者；文件锁保护多个进程的读-改-写，线程锁补足 Windows 行为。
    with _LOCK:
        with open(PATH + ".lock", "a+b") as f:
            if os.name == "nt":
                import msvcrt
                f.seek(0, 2)
                if not f.tell():
                    f.write(b"\0")
                    f.flush()
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def set_enabled(rid, value):
    if not isinstance(rid, str) or type(value) is not bool:
        raise ValueError("请提供规则编号和布尔类型的 enabled")
    with _write_lock():
        rules = load()
        r = next((r for r in rules if r["id"] == rid), None)
        if r is None:
            raise ValueError("没有这条规则")
        if value and (r["how"] == "pending" or IMPLEMENTED.get(rid) != r["how"]):
            raise ValueError("这条规则尚未实现，暂时不能启用")
        r["enabled"] = value
        r["updated"] = dt.datetime.now().isoformat(sep=" ", timespec="microseconds")
        write_json_atomic(PATH, rules, prefix=".rules-")
        return rules


def write_json_atomic(path, data, *, prefix):
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=".json", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def cutoff(days=None, now=None):
    if days is None or days == "":
        return None
    if isinstance(days, bool) or not str(days).isascii() or not str(days).isdigit() or int(days) < 1:
        raise ValueError("days 必须是正整数")
    try:
        return (now or dt.datetime.now()) - dt.timedelta(days=int(days))
    except (OverflowError, ValueError) as e:
        raise ValueError("days 超出可用范围") from e


def rounds_for(project, since=None, stage=None):
    """每工程每环节只读当前日志，不读 versions；历史日志无时间字段时用文件 mtime。"""
    if stage and stage not in LOGS:
        return {}
    out = {}
    for key, filename in LOGS.items():
        try:
            with open(os.path.join(project, filename), encoding="utf-8") as f:
                log = json.load(f)
                if not isinstance(log, dict) or not isinstance(log.get("rounds"), list):
                    raise ValueError("rounds 不是数组")
                when = None
                if "time" in log:
                    when = dt.datetime.fromisoformat(log["time"])
                    if when.tzinfo is not None:
                        when = when.astimezone().replace(tzinfo=None)
                elif since is not None:
                    when = dt.datetime.fromtimestamp(os.fstat(f.fileno()).st_mtime)
        except FileNotFoundError:
            continue
        except (OSError, ValueError, TypeError, OverflowError, RecursionError) as e:
            project_id = os.path.basename(os.path.normpath(project))
            raise ValueError(f"AI 轮数日志读不出来，工程 {project_id!r}，文件 {filename}（{e}）") from e
        if (not stage or stage == key) and (since is None or when >= since):
            out[key] = len(log["rounds"])
    return out


def average_rounds(projects, since=None, stage=None):
    values = {}
    for p in sorted({os.path.realpath(p) for p in projects}):
        try:
            rounds = rounds_for(p, since, stage)
        except ValueError as e:
            logging.getLogger(__name__).warning("案例库统计跳过工程：%s", e)
            continue
        for key, n in rounds.items():
            values.setdefault(key, []).append(n)
    return {key: round(sum(ns) / len(ns), 1) for key, ns in values.items()}
