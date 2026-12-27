"""本机使用计时（改版前后对比用的基线）。

只写在这台电脑的 work/.metrics/events.jsonl，不上传、不进 git、不记文稿内容和文件路径。
设环境变量 STUDIO_NO_METRICS=1 可关闭。记录失败不影响剪辑。

看汇总：python tools/metrics.py
指标（见 界面设计规范-v1.md 第 6 节）：
- 导入 → 出文稿（edit.json 生成）的秒数：第一次价值时间
- 导入 → 出成片的秒数
- 每个工程：生成次数、撤销次数、对话修改次数、文稿里改动条数
"""
import json
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIR = os.path.join(ROOT, "work", ".metrics")
PATH = os.path.join(DIR, "events.jsonl")
ALLOWED_UI = {"doc_view"}          # 前端能报的事件，其他一律忽略
_LOCK = threading.Lock()


def record(event, pid=None, **fields):
    if os.environ.get("STUDIO_NO_METRICS"):
        return
    try:
        row = {"t": round(time.time(), 3), "ev": event}
        if pid:
            row["pid"] = pid
        row.update({k: v for k, v in fields.items() if isinstance(v, (int, float, bool)) or v is None})
        with _LOCK:
            os.makedirs(DIR, exist_ok=True)
            with open(PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001  计时坏了也不能挡住剪辑
        pass


def artifact_secs(wd, start):
    """一键成片各步产物离导入开始多少秒（看文件修改时间；没有就不记）。"""
    out = {}
    for key, name in [("audio", "audio16k.wav"), ("chunks", "chunks.json"), ("edit", "edit.json"),
                      ("cut", "cut.mp4"), ("plan", "plan.json"), ("render", "render.mp4")]:
        p = os.path.join(wd, name)
        if os.path.exists(p):
            out["s_" + key] = round(os.path.getmtime(p) - start, 1)
    return out


def summary(path=PATH):
    if not os.path.exists(path):
        return "还没有记录。导入一条视频后再看。"
    rows = [json.loads(line) for line in open(path, encoding="utf-8") if line.strip()]
    per = {}
    for r in rows:
        p = per.setdefault(r.get("pid", "-"), {"apply": 0, "undo": 0, "chat": 0, "ops": 0})
        ev = r["ev"]
        if ev == "import_start":
            p["start"] = r["t"]
        elif ev in ("pipeline_done", "pipeline_error"):
            p.update({k: v for k, v in r.items() if k.startswith("s_")})
            p["total"] = round(r["t"] - p.get("start", r["t"]), 1)
            p["ok"] = ev == "pipeline_done"
        elif ev == "doc_view" and "first_doc" not in p and "start" in p:
            p["first_doc"] = round(r["t"] - p["start"], 1)
        elif ev in ("apply", "undo", "chat"):
            p[ev] += 1
            p["ops"] += r.get("ops", 0) if ev == "apply" else 0
    lines = ["工程 | 出文稿(秒) | 出成片(秒) | 第一次看文稿(秒) | 生成 | 撤销 | 对话 | 改动条数"]
    for pid, p in per.items():
        lines.append(f"{pid} | {p.get('s_edit', '-')} | {p.get('total', '-') if p.get('ok') else ('失败' if 'ok' in p else '-')}"
                     f" | {p.get('first_doc', '-')} | {p['apply']} | {p['undo']} | {p['chat']} | {p['ops']}")
    return "\n".join(lines)


if __name__ == "__main__":
    print(summary(sys.argv[1] if len(sys.argv) > 1 else PATH))
