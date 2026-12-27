"""复核时改字幕错字：剪辑决定、字幕、效果计划（关键词、圆形窗口、身后大字）里的字一起改，只改字不改时间。

用法：python fix_text.py 工作目录 错=对 [错=对 ...] [--note "改的理由"]
例：  python fix_text.py work/projects/示例口播2 乐会中心=会展中心 拉美南海=拉美蓝海

改完要重新渲染、混音（pipeline.py --from qa），不用重新剪辑。
（2026-11-05：示例 1～6 识别错字多，DeepSeek 标了"拿不准"却没改，复核时一条条手改太慢。）
"""
import json
import os
import sys


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    note = ""
    if "--note" in args:
        k = args.index("--note")
        note = args[k + 1]
        args = args[:k] + args[k + 2:]
    wd, pairs = args[0], [a.split("=", 1) for a in args[1:]]
    
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import glossary
    for a, b in pairs:
        bad = glossary.wrong_in(b, wd)
        if bad:
            raise SystemExit(f"「{a}」→「{b}」不行：专名纠错表写明「{bad[0][0]}」应为「{bad[0][1]}」")

    def fix(t):
        for a, b in pairs:
            t = t.replace(a, b)
        return t

    def load(name):
        p = os.path.join(wd, name)
        return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else None

    def save(name, d):
        json.dump(d, open(os.path.join(wd, name), "w", encoding="utf-8"), ensure_ascii=False, indent=1)

    edit = load("edit.json")
    hits = 0
    for k in edit["keep"]:
        new = fix(k["text"])
        if new != k["text"]:
            hits += 1
            done = "、".join(f"“{a}”→“{b}”" for a, b in pairs if a in k["text"])
            k["fix"] = (k.get("fix", "") + "｜" if k.get("fix") else "") + "复核改字：" + done + (f"（{note}）" if note else "")
            # 改掉的字不再算拿不准
            if k.get("uncertain"):
                k["uncertain"] = "；".join(u for u in k["uncertain"].split("；") if not any(a in u for a, _ in pairs))
            k["text"] = new
    save("edit.json", edit)
    subs = load("subs.json")
    for s in subs:
        s["text"] = fix(s["text"])
    save("subs.json", subs)
    for name in ("plan.json", "plan-nobgm.json"):
        plan = load(name)
        if plan is None:
            continue
        plan["subtitles"] = subs
        for k in plan.get("keywords", []):
            if "parts" in k:
                k["parts"] = [[fix(a), b] for a, b in k["parts"]]
            for f in ("key", "lead"):
                if k.get(f):
                    k[f] = fix(k[f])
        for c in plan.get("cutouts", []):
            for f in ("lead", "key", "bottom"):
                if c.get(f):
                    c[f]["text"] = fix(c[f]["text"])
        for b in plan.get("behind", []):
            b["text"] = fix(b.get("text", ""))
        # 关键词被拆在两截文字里的（"物流、清关和" + "尾程资源"），逐截替换对不上：按新字幕重新对齐，对不上的去掉
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import doc_edit
        plan, notes = doc_edit.sync_fx_text(plan)
        for line in notes:
            print("  效果文字：", line)
        save(name, plan)
    print(f"改了 {hits} 段字幕：" + "、".join(f"{a}→{b}" for a, b in pairs))


if __name__ == "__main__":
    main()
