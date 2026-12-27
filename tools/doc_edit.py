"""文稿编辑：像改文稿一样改剪辑（2026-10-30 用户："我希望能像开拍那种修改字幕或者裁切方式作为后期的修改"；
10-31 确认开做）。工作台（studio.py）的"文稿"页用它。

一行 = 原始口播的一段（按停顿切开的语音段）。每段的原话 heard（识别出的字，去掉标点）上有一张"保留哪些字"的表：
- 整段保留：一个保留项，不带 keep_text；
- 段内剪掉几个字：拆成几个保留项，各带 keep_text（原话）+ keep_at（在原话里的位置）——cut.py 按逐字时间剪。

改动（ops，前端攒着，"生成成片"时一次性提交；预览时也带着，先在副本上算）：
  {"op": "mask", "i": 段号, "a": 起, "b": 止, "keep": true/false}   原话第 a～b 个字保留 / 剪掉
  {"op": "delete", "i": 段号}   {"op": "restore", "i": 段号}         整段剪掉 / 整段加回来
  {"op": "retext", "i": 段号, "text": "第一行|第二行"}               改字幕（只改字，声音不变）
  {"op": "fx_remove", "group": "keywords", "idx": 3}                 去掉一个效果（idx 是当前计划里的序号）

字幕和原话的对应：字幕是改过错字的（"周转舒慢就慢"→"周转说慢就慢"），逐字对齐不上的地方按位置比例对。
"""
import copy
import difflib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cut  # noqa: E402
from make_subs import split_segment  # noqa: E402

SFX_NAMES = {"impact": "咚", "swoosh": "嗖", "whoosh": "呼（转场）", "swipe": "唰", "fail": "失败音", "buzz": "答错音",
             "correct": "答对音", "sparkle": "闪光", "click": "鼠标声", "typing": "打字声", "check": "打勾声",
             "crickets": "虫鸣（冷场）", "pop": "啵", "ding_idea": "叮（灵感）", "ding_sparkle": "叮铃", "ding_cash": "叮（收钱）"}
GROUP_NAMES = {"keywords": "关键词", "zooms": "推近", "chapters": "章节卡", "behind": "身后大字",
               "cutouts": "圆形窗口", "sfx": "音效"}


# ---------------------------------------------------------------- 原话上的"保留表"

def entry_span(k, c):
    """保留项 k 在段 c 原话里的范围 (起, 止)。"""
    h = cut.heard_text(c)
    if not k.get("keep_text"):
        return 0, len(h)
    p, n = cut.find_span(h, k["keep_text"], k.get("keep_at"))
    return (p, p + n) if p >= 0 else (0, len(h))


def char_map(sub, heard, offset=0):
    """字幕（带 | 分行）每个字 → 原话第几个字。返回 [[字, 原话位置]]；| 也占一格，位置跟前一个字。"""
    plain = [(n, ch) for n, ch in enumerate(sub) if ch != "|" and ch not in cut.PUNCT]
    a = "".join(ch for _, ch in plain)
    pos = [None] * len(a)
    for i, j, size in difflib.SequenceMatcher(None, a, heard, autojunk=False).get_matching_blocks():
        for k in range(size):
            pos[i + k] = j + k
    # 对不上的字（改过的错字）：夹在两个对上的字之间按比例分
    known = [(i, p) for i, p in enumerate(pos) if p is not None]
    for i in range(len(a)):
        if pos[i] is None:
            left = max(((x, p) for x, p in known if x < i), default=(-1, -1))
            right = min(((x, p) for x, p in known if x > i), default=(len(a), len(heard)))
            span = right[0] - left[0]
            pos[i] = min(len(heard) - 1, max(0, round(left[1] + (right[1] - left[1]) * (i - left[0]) / span)))
    out, k, last = [], 0, 0
    for n, ch in enumerate(sub):
        if ch == "|" or ch in cut.PUNCT:
            out.append([ch, offset + last])
        else:
            last = pos[k]
            out.append([ch, offset + pos[k]])
            k += 1
    return out


def masks(edit, chunks):
    """每段：保留表（每个字 True/False）+ 字幕字到原话位置的对应（改动后重建保留项时用）。"""
    by_i = {c["i"]: c for c in chunks}
    out = {}
    for k in edit["keep"]:
        c = by_i[k["i"]]
        h = cut.heard_text(c)
        m = out.setdefault(k["i"], {"mask": [False] * len(h), "chars": {}, "entries": []})
        a, b = entry_span(k, c)
        for x in range(a, b):
            m["mask"][x] = True
        for ch, p in char_map(k["text"], h[a:b], a):
            m["chars"].setdefault(p, []).append(ch)
        m["entries"].append((a, b, k))
    return out


def rebuild(i, c, mask, old, orig=None):
    """按保留表重建这一段的保留项：每一截连续保留的字一个保留项；字幕沿用原来对应位置的字，
    原来没保留、新加回来的字用识别原话（按词断行）。orig：打开文稿时（还没改动）的保留表，
    剪掉又恢复的字回到当时的写法和断行。"""
    h = cut.heard_text(c)
    runs, a = [], None
    for x, on in enumerate(mask + [False]):
        if on and a is None:
            a = x
        elif not on and a is not None:
            runs.append((a, x))
            a = None
    words = c.get("words") or []
    wchars = [(ch, w) for w in words for ch in cut.norm(w["w"])]   # 原话每个字所在的词（带时间）
    entries = []
    for a, b in runs:
        parts, fresh = [], []   # parts：一截一截的字幕文字，最后用 | 连起来

        def flush():
            if fresh:
                ws = []
                for x in fresh:
                    w = wchars[x][1] if x < len(wchars) else {"s": 0, "e": 0}
                    if ws and ws[-1]["src"] is w:
                        ws[-1]["w"] += h[x]
                    else:
                        ws.append({"w": h[x], "s": w["s"], "e": w["e"], "src": w})
                parts.extend(l["text"] for l in split_segment(ws, 8))
                parts.append("|")
                fresh.clear()
        for x in range(a, b):
            src = old if old["mask"][x] else orig if orig and orig["mask"][x] else None
            if src:                     # 原来就保留的字：沿用原来的字幕（改过的错字、断行都保留）
                flush()
                parts.append("".join(src["chars"].get(x, [])))
            else:                       # 新加回来的字：用识别原话
                if parts and parts[-1] != "|" and not fresh:
                    parts.append("|")
                fresh.append(x)
        flush()
        text = "|".join(l for l in "".join(parts).split("|") if cut.norm(l))
        prev = max(old["entries"], key=lambda e: min(e[1], b) - max(e[0], a), default=None)
        k = {"i": i, "text": text}
        if prev and min(prev[1], b) > max(prev[0], a):
            for f in ("why", "fix", "uncertain"):
                if prev[2].get(f):
                    k[f] = prev[2][f]
        if (a, b) != (0, len(h)):
            k["keep_text"], k["keep_at"] = h[a:b], a
        entries.append(k)
    return entries


def apply_ops(edit, plan, chunks, ops):
    """在副本上应用改动，返回 (新 edit, 新 plan)。"""
    edit, plan = copy.deepcopy(edit), copy.deepcopy(plan)
    by_i = {c["i"]: c for c in chunks}
    removed = {}
    base = masks(edit, chunks)
    for op in ops:
        kind = op["op"]
        if kind == "fx_remove":
            removed.setdefault(op["group"], set()).add(int(op["idx"]))
            continue
        i = int(op["i"])
        c = by_i[i]
        h = cut.heard_text(c)
        m = masks(edit, chunks).get(i, {"mask": [False] * len(h), "chars": {}, "entries": []})
        if kind == "retext":
            lines = [l for l in op["text"].split("|") if cut.norm(l)]
            mine = [k for k in edit["keep"] if k["i"] == i]
            for n, k in enumerate(mine):
                take = len(k["text"].split("|")) if n < len(mine) - 1 else len(lines)
                k["text"], lines = "|".join(lines[:take]) or k["text"], lines[take:]
                k["fix"] = "用户在文稿里改了字幕"
            continue
        mask = list(m["mask"])
        if kind == "delete":
            mask = [False] * len(h)
        elif kind == "restore":
            mask = [True] * len(h)
        elif kind == "mask":
            a, b = max(0, int(op["a"])), min(len(h), int(op["b"]))
            if not c.get("words") and (a, b) != (0, len(h)):
                raise ValueError(f"#{i:02d} 没有逐字时间，只能整句剪掉或加回")
            for x in range(a, b):
                mask[x] = bool(op["keep"])
        new = rebuild(i, c, mask, m, base.get(i))
        if kind in ("restore", "mask") and op.get("keep", True):
            for k in new:
                k.setdefault("why", "用户在文稿里加回")
        # 按原片顺序插回去
        rest = [k for k in edit["keep"] if k["i"] != i]
        at = next((n for n, k in enumerate(rest) if k["i"] > i), len(rest))
        edit["keep"] = rest[:at] + new + rest[at:]
    for group, idxs in removed.items():
        if group in plan:
            plan[group] = [it for n, it in enumerate(plan[group]) if n not in idxs]
    return edit, plan


def keep_signature(edit):
    return [(k["i"], k.get("keep_text"), k.get("keep_at")) for k in edit["keep"]]


# ---------------------------------------------------------------- 文稿页的数据

def fx_by_row(plan, subs, owner, edit):
    """每个效果挂到它跟着的那句（按效果开始时刻落在哪行字幕）。返回 {段号: [效果]}。"""
    out = {}

    def row_at(t):
        li = next((n for n, s in enumerate(subs) if s["s"] <= t < s["e"]), None)
        if li is None:
            li = max((n for n, s in enumerate(subs) if s["s"] <= t), default=0)
        return edit["keep"][owner[li]]["i"] if subs and li < len(owner) else None

    for group in GROUP_NAMES:
        for n, it in enumerate(plan.get(group, [])):
            t = it.get("t", it.get("s", 0))
            if group == "keywords":
                label = it.get("key") or "".join(p[0] for p in it.get("parts", []) if p[1])
            elif group == "sfx":
                label = SFX_NAMES.get(it.get("sound", ""), it.get("sound", ""))
            elif group == "chapters":
                label = it.get("title", "")
            elif group == "cutouts":
                label = (it.get("key") or {}).get("text", "")
            elif group == "behind":
                label = it.get("text", "")
            else:
                label = f"{it.get('scale', '')} 倍"
            out.setdefault(row_at(t), []).append({"group": group, "idx": n, "name": GROUP_NAMES[group],
                                                  "label": label, "t": round(t, 2), "why": it.get("why", "")})
    return out


def doc(edit, saved_edit, plan, chunks, db, verify=None):
    """文稿页要的全部数据：每行（段）的显示内容 + 秒出预览的剪法和字幕。
    edit：带着还没提交的改动；saved_edit：当前成片用的剪辑（效果时间、复核结果都按它的时间线）。"""
    cd = {"noise_floor_db": chunks["noise_floor_db"], "chunks": chunks["chunks"]}
    ranges, subs, owner = cut.plan_cut(edit, cd, db, log=lambda m: None)
    _, s_subs, s_owner = cut.plan_cut(saved_edit, cd, db, log=lambda m: None)
    cs = chunks["chunks"]
    m = masks(edit, cs)
    plan_subs = plan.get("subtitles") or s_subs
    if len(plan_subs) != len(s_owner):
        plan_subs = s_subs
    fx = fx_by_row(plan, plan_subs, s_owner, saved_edit)
    starts = {}   # 每段在（改动后的）新时间线上的开始时刻
    for li, s in enumerate(subs):
        starts.setdefault(edit["keep"][owner[li]]["i"], s["s"])
    issues = {}
    for p in (verify or {}).get("problems", []):
        t = p.get("t", 0)
        li = max([n for n, s in enumerate(plan_subs) if s["s"] <= t + 0.05] or [0])
        if li < len(s_owner):
            issues.setdefault(saved_edit["keep"][s_owner[li]]["i"], []).append(p["msg"])
    rows = []
    for c in cs:
        h = cut.heard_text(c)
        mm = m.get(c["i"])
        segs = []
        if mm:
            # 按原话顺序：保留的部分显示字幕（逐字带原话位置），剪掉的部分显示原话（划掉）
            spans = sorted(mm["entries"], key=lambda e: e[0])
            x = 0
            for a, b, k in spans:
                if a > x:
                    segs.append({"kept": False, "chars": [[h[p], p] for p in range(x, a)]})
                segs.append({"kept": True, "chars": char_map(k["text"], h[a:b], a)})
                x = max(x, b)
            if x < len(h):
                segs.append({"kept": False, "chars": [[h[p], p] for p in range(x, len(h))]})
        else:
            segs.append({"kept": False, "chars": [[h[p], p] for p in range(len(h))]})
        ks = [k for k in edit["keep"] if k["i"] == c["i"]]
        notes = []
        for k in ks:
            for f, tag in (("why", "why"), ("fix", "fix"), ("uncertain", "uncertain")):
                if k.get(f) and (tag, k[f]) not in notes:
                    notes.append((tag, k[f]))
        saved = [(k.get("keep_text"), k["text"]) for k in saved_edit["keep"] if k["i"] == c["i"]]
        now = [(k.get("keep_text"), k["text"]) for k in ks]
        rows.append({"i": c["i"], "src_s": c["s"], "src_e": c["e"], "t": starts.get(c["i"]), "changed": saved != now,
                     "kept": bool(ks), "partial": bool(ks) and any(not s["kept"] for s in segs),
                     "word_level": bool(c.get("words")), "segs": segs,
                     "text": "|".join(k["text"] for k in ks), "heard": c["text"],
                     "notes": [{"kind": t, "text": v} for t, v in notes],
                     "issues": issues.get(c["i"], []), "fx": fx.get(c["i"], []),
                     # 废话判断拿不准、没剪的（restarts.py）：还保留着的才显示，一键可剪
                     "suspects": [r for r in saved_edit.get("review", []) if r["i"] == c["i"] and mm and
                                  any(mm["mask"][r["a"]:r["b"]])]})
    # 被删的段，理由常写在后面那句保留项的 why 里（"#07 是没说完的…"）
    for r in rows:
        if not r["kept"]:
            for r2 in rows:
                for n in r2["notes"]:
                    if n["kind"] == "why" and f"#{r['i']:02d}" in n["text"] and r2 is not r:
                        r["notes"].append({"kind": "why", "text": n["text"]})
                        break
    total = sum(r["e"] - r["s"] for r in ranges)
    return {"rows": rows, "preview": {"ranges": ranges, "subs": subs, "total": round(total, 2)},
            "auto_fixed": edit.get("auto_fixed", []) + [
                f"{f['rule']} {f['location']}：{f['reason']}" for f in plan.get("case_fixes", [])]}


# ---------------------------------------------------------------- 改了字幕以后，效果上的字跟着改

def sync_fx_text(plan):
    """字幕改过、或者剪掉了几个字以后，效果上的字可能和新字幕对不上（2026-10-31 自测：剪掉「自己」、
    「闷头刷」改成「闷头干」，圆形窗口的大字还是「不是自己闷头刷」——成片里出现她没说的话）。
    能对上的重新对上（行内关键词按新字幕重新拆），对不上的去掉。返回 (新计划, 说明)。"""
    plan = copy.deepcopy(plan)
    subs = plan.get("subtitles", [])
    n = cut.norm
    notes = []

    def overlap(a, b):
        return min(a["e"], b["e"]) - max(a["s"], b["s"])

    def said(s, e):
        return "".join(n(x["text"]) for x in subs if x["e"] > s - 0.3 and x["s"] < e + 0.3)

    def closest(old, text):
        """新台词里和 old 最像的一截。先找对得上的字最多的那一段（从第一个对上的字到最后一个），
        原句头尾没对上的字（改过的错字，"闷头刷"→"闷头干"）按个数往外补。对上的字不到一半就算找不到。"""
        sm = difflib.SequenceMatcher(None, old, text, autojunk=False)
        blocks = [b for b in sm.get_matching_blocks() if b.size]
        best = None
        for x in range(len(blocks)):          # 只要连续出现的一组块（跨太远的不算同一句）
            for y in range(x, len(blocks)):
                a0, b0 = blocks[x].a, blocks[x].b
                a1, b1 = blocks[y].a + blocks[y].size, blocks[y].b + blocks[y].size
                if b1 - b0 > len(old) + 3:
                    break
                hit = sum(blocks[z].size for z in range(x, y + 1))
                if best is None or hit > best[0]:
                    best = (hit, a0, a1, b0, b1)
        if not best or best[0] * 2 < len(old):
            return None
        hit, a0, a1, b0, b1 = best
        b0 = max(0, b0 - a0)
        b1 = min(len(text), b1 + len(old) - a1)
        return text[b0:b1]

    keep = []
    for k in plan.get("keywords", []):
        best = max(subs, key=lambda x: overlap(k, x), default=None)
        if best is None or overlap(k, best) <= 0:
            keep.append(k)
            continue
        line = best["text"]
        if k["style"] == "inline":
            if "".join(p[0] for p in k["parts"]).replace(" ", "") == line.replace(" ", ""):
                keep.append(k)
                continue
            keys = [p[0] for p in k["parts"] if p[1]]
            if keys and all(x in line for x in keys):
                parts, rest = [], line
                for x in keys:
                    a = rest.index(x)
                    if a:
                        parts.append([rest[:a], False])
                    parts.append([x, True])
                    rest = rest[a + len(x):]
                if rest:
                    parts.append([rest, False])
                k["parts"] = parts
                keep.append(k)
                notes.append(f"关键词「{'、'.join(keys)}」跟着新字幕「{line}」重新对齐")
            else:
                notes.append(f"关键词「{'、'.join(keys)}」在新字幕「{line}」里没有了，去掉")
        elif k["style"] == "two_lines" and k.get("key") and k["key"] not in line and                 k.get("lead", "") + k["key"] != line:
            notes.append(f"两行关键词「{k['key']}」在新字幕「{line}」里没有了，去掉")
        else:
            keep.append(k)
    if "keywords" in plan:
        plan["keywords"] = keep
    for c in plan.get("cutouts", []):
        heard = said(c["s"], c["e"])
        for f in ("lead", "key", "bottom"):
            if c.get(f) and n(c[f]["text"]) not in heard:
                new = closest(n(c[f]["text"]), heard)
                if new:
                    notes.append(f"圆形窗口的字「{c[f]['text']}」改成「{new}」（跟着新台词）")
                    c[f]["text"] = new
                else:
                    notes.append(f"圆形窗口的字「{c[f]['text']}」和新台词对不上，去掉（台词：{heard}）")
                    c.pop(f)
    bs = []
    allsaid = "".join(n(x["text"]) for x in subs)
    for b in plan.get("behind", []):
        # 身后大字常常提前出现（开头先亮出主题词"新大陆"，台词几秒后才说到）：整条里说过就算对得上
        
        if n(b.get("text", "")) and n(b["text"]) not in allsaid:
            new = closest(n(b["text"]), said(b["s"], b["e"]))
            if new:
                notes.append(f"身后大字「{b['text']}」改成「{new}」（跟着新台词）")
                b["text"] = new
                bs.append(b)
            else:
                notes.append(f"身后大字「{b['text']}」和新台词对不上，去掉")
        else:
            bs.append(b)
    if "behind" in plan:
        plan["behind"] = bs
    return plan, notes
