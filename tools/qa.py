"""效果计划自动质检：把 导演规则.md 里能量化的条款变成检查，渲染之前先查一遍。

用法：python qa.py plan.json      （结果打印出来，并写到同目录的 qa.json）

problems（必须改）：会直接出错或违反用户定下的规则。
warnings（提醒）：可能不好，需要人或 AI 再看一眼。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import case_rules  # noqa: E402
from mix import SFX, SFX_DIR  # noqa: E402

ZOOM_GAP, ZOOM_MAX = 15.0, 4


def fix_keyword_spans(plan):
    """关键词跨了两行字幕：改到放着重点词的那一行（直接改 plan，返回改了哪些）。
    质检打回三轮模型都没改对。只在"按现在的时间对不上、换到重点词那一行就对得上"时改；别的情况照旧交给质检。"""
    if "R1" in case_rules.disabled_program_rules():
        return []
    return _fix_keyword_spans(plan)


def _fix_keyword_spans(plan):
    subs = plan.get("subtitles") or []
    fixes = []
    for k in plan.get("keywords", []):
        lines = [x for x in subs if overlap(k, x) > 0]
        if len(lines) < 2:
            continue
        best = max(lines, key=lambda x: overlap(k, x))
        home, was, parts = None, "", None
        if k.get("style") == "two_lines" and k.get("key"):
            fine = k["key"] in best["text"] or k.get("lead", "") + k["key"] == best["text"]
            cand = [x for x in lines if x["text"].count(k["key"]) == 1]
            if not fine and len(cand) == 1:
                home, was = cand[0], f"两行关键词「{k.get('lead', '')}｜{k['key']}」{k['s']:.2f}-{k['e']:.2f} 跨了两行字幕"
        elif k.get("style") == "inline" and k.get("parts"):
            hl = [p[0] for p in k["parts"] if p[1]]
            fine = "".join(p[0] for p in k["parts"]).replace(" ", "") == best["text"].replace(" ", "")
            cand = [x for x in lines if hl and all(h in x["text"] for h in hl)]
            if not fine and len(cand) == 1:
                parts = _split_parts(cand[0]["text"], hl)
                if parts:
                    home, was = cand[0], f"行内关键词「{''.join(p[0] for p in k['parts'])}」{k['s']:.2f}-{k['e']:.2f} 跨了两行字幕"
        if not home:
            continue
        if parts:
            k["parts"] = parts
        k["s"], k["e"] = home["s"], home["e"]
        k["why"] = k.get("why", "") + f"（程序改：原来跨了两行字幕，改到「{home['text']}」这一行）"
        fixes.append({"wrong": was, "right": f"改到「{home['text']}」{k['s']:.2f}-{k['e']:.2f}"})
    return fixes


def _word_matches(word, text):
    """只找连续、等字数、逐字读音相符的原话；不猜数字，不做语义改写。"""
    import script_ref
    needle = script_ref.norm(word)
    positions = [i for i, ch in enumerate(text) if ch.isalnum()]
    source = "".join(text[i] for i in positions)
    if not needle:
        return []
    out = []
    for i in range(len(source) - len(needle) + 1):
        candidate = source[i:i + len(needle)]
        exact = candidate == needle
        phonetic = (len(needle) >= 2 and all(
            a == b or ("\u4e00" <= a <= "\u9fff" and "\u4e00" <= b <= "\u9fff"
                       and script_ref.same_sound(a, b)) for a, b in zip(needle, candidate)))
        if exact or phonetic:
            a, b = positions[i], positions[i + len(needle) - 1] + 1
            out.append((a, b, text[a:b]))
    return out


def _aligned_parts(parts, text):
    highlights = [p[0] for p in parts if p[1]]
    if not highlights:
        return None
    spans = []
    for h in highlights:
        candidates = _word_matches(h, text)
        if len(candidates) != 1:
            return None
        spans.append(candidates[0])
    if any(b[0] < a[1] for a, b in zip(spans, spans[1:])):
        return None
    result, pos = [], 0
    for a, b, word in spans:
        if a > pos:
            result.append([text[pos:a], False])
        result.append([word, True])
        pos = b
    if pos < len(text):
        result.append([text[pos:], False])
    return result


def apply_case_rules(plan, project=None, *, round_number=None, disabled_rules=None):
    """P1-A: R1 唯一执行入口。原地修效果，不改字幕、原声和其他效果。

    纯回放省略 project，不落训练记录；正式执行时只记录本次变化，重复运行幂等。
    """
    import copy
    if disabled_rules is None:
        disabled_rules = case_rules.disabled_program_rules()
    if "R1" in disabled_rules:
        return []
    fixes = []

    def changed(location, before, after, why):
        fix = {"rule": "R1", "location": location, "before": copy.deepcopy(before),
               "after": copy.deepcopy(after), "reason": why,
               "wrong": json.dumps(before, ensure_ascii=False),
               "right": json.dumps(after, ensure_ascii=False) if after is not None else "去掉该效果"}
        fixes.append(fix)

    # 先保留原跨行定位能力，再处理单行的同音错词或包装文字。
    before_spans = copy.deepcopy(plan.get("keywords", []))
    _fix_keyword_spans(plan)  # 本轮开关在入口取一次快照，避免中途切换造成半套修正。
    for i, (a, b) in enumerate(zip(before_spans, plan.get("keywords", []))):
        if a != b:
            changed(f"keywords[{i}]", a, b, "关键词跨行，移到重点词所在字幕")
    subs = plan.get("subtitles") or []
    kept = []
    for i, keyword in enumerate(plan.get("keywords", [])):
        lines = [s for s in subs if overlap(keyword, s) > 0]
        if not lines:
            kept.append(keyword)  # 时间/结构错误仍交给 qa，不靠删效果隐藏。
            continue
        best = max(lines, key=lambda s: overlap(keyword, s))
        before = copy.deepcopy(keyword)
        style = keyword.get("style")
        success = True
        if style == "two_lines" and keyword.get("key"):
            if keyword["key"] not in best["text"]:
                candidates = [(s, m) for s in lines for m in _word_matches(keyword["key"], s["text"])]
                if len(candidates) != 1:
                    success = False
                else:
                    home, match = candidates[0]
                    keyword["key"] = match[2]
                    if home is not best:
                        keyword["s"], keyword["e"] = home["s"], home["e"]
        elif style == "inline" and keyword.get("parts"):
            joined = "".join(p[0] for p in keyword["parts"])
            if joined.replace(" ", "") != best["text"].replace(" ", ""):
                candidates = [(s, _aligned_parts(keyword["parts"], s["text"])) for s in lines]
                candidates = [(s, parts) for s, parts in candidates if parts is not None]
                if len(candidates) != 1:
                    success = False
                else:
                    home, parts = candidates[0]
                    keyword["parts"] = parts
                    if home is not best:
                        keyword["s"], keyword["e"] = home["s"], home["e"]
        if not success:
            changed(f"keywords[{i}]", before, None, "原话中没有唯一对应，去掉关键词效果")
            continue
        if before != keyword:
            changed(f"keywords[{i}]", before, keyword, "按对应字幕原话对齐关键词")
        kept.append(keyword)
    if "keywords" in plan:
        plan["keywords"] = kept

    kept = []
    for i, cutout in enumerate(plan.get("cutouts", [])):
        lines = [s for s in subs if s["e"] > cutout["s"] - .3 and s["s"] < cutout["e"] + .3]
        if not lines:
            kept.append(cutout)
            continue
        import script_ref
        said = "".join(script_ref.norm(s["text"]) for s in lines)
        before = copy.deepcopy(cutout)
        success = True
        for field in ("lead", "key", "bottom"):
            label = cutout.get(field)
            if not label or not label.get("text") or script_ref.norm(label["text"]) in said:
                continue
            matches = [m for s in lines for m in _word_matches(label["text"], s["text"])]
            if len(matches) != 1:
                success = False
                break
            label["text"] = matches[0][2]
        if not success:
            changed(f"cutouts[{i}]", before, None, "台词窗口内没有唯一原话，去掉圆形窗口效果")
            continue
        if before != cutout:
            changed(f"cutouts[{i}]", before, cutout, "按窗口内原话对齐圆形窗口文字")
        kept.append(cutout)
    if "cutouts" in plan:
        plan["cutouts"] = kept
    if fixes:
        plan.setdefault("case_fixes", []).extend(copy.deepcopy(fixes))
    return fixes


def _split_parts(text, hl):
    """把一行字幕按要强调的词切成行内关键词的 parts；强调的词按顺序找不到就返回 None。"""
    parts, rest = [], text
    for h in hl:
        if not h or text.count(h) != 1:
            return None
        at = rest.find(h)
        if at < 0:
            return None
        if at:
            parts.append([rest[:at], False])
        parts.append([h, True])
        rest = rest[at + len(h):]
    if rest:
        parts.append([rest, False])
    return parts


def overlap(a, b):
    return min(a["e"], b["e"]) - max(a["s"], b["s"])


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _bad_field(group, it):
    """一条效果缺了哪个必需字段（或类型不对）；没问题返回 None。只查会让质检或渲染直接出错的字段。"""
    if not isinstance(it, dict):
        return "内容"
    nums = {"zooms": ("s",), "sfx": ("t",)}.get(group, ("s", "e"))
    for f in nums:
        if not _is_num(it.get(f)):
            return f
    texts = {"subtitles": ("text",), "chapters": ("title",), "behind": ("text",), "sfx": ("sound",)}.get(group, ())
    for f in texts:
        if not isinstance(it.get(f), str):
            return f
    if group == "keywords":
        for f in ("key", "lead"):
            if it.get(f) is not None and not isinstance(it[f], str):
                return f
        parts = it.get("parts")
        if parts is None:
            return "parts" if it.get("style") == "inline" else None
        if not isinstance(parts, list) or not all(
                isinstance(p, (list, tuple)) and len(p) >= 2 and isinstance(p[0], str) for p in parts):
            return "parts"
    if group == "cutouts":
        for f in ("lead", "key", "bottom"):
            w = it.get(f)
            if w and not (isinstance(w, dict) and isinstance(w.get("text"), str) and _is_num(w.get("s", -1))):
                return f
    return None


def _checkable(plan, P):
    """缺字段的条目记进 P 并从后面的检查里拿掉，其余照常检查。返回副本，不改原计划。"""
    plan = dict(plan)
    for group in ("subtitles", "keywords", "zooms", "chapters", "behind", "cutouts", "sfx", "scenes"):
        if group not in plan:
            continue
        rows = plan[group]
        if not isinstance(rows, list):
            P.append(f"{group} 必须是列表")
            plan[group] = []
            continue
        good = []
        for i, it in enumerate(rows):
            if group == "scenes":  # 场景另有 validate_scene_plan 把关，这里只避免读字段时出错
                if isinstance(it, dict) and _is_num(it.get("s", 999)):
                    good.append(it)
                continue
            bad = _bad_field(group, it)
            if bad:
                P.append(f"{group}[{i}] 缺少 {bad} 或格式不对")
                continue
            if group == "keywords" and not it.get("style"):
                # 渲染要靠 style 选写法，缺了会直接出错；这里按已有内容推断一种，好让其余检查照常做
                P.append(f"关键词 {it['s']:.2f}-{it['e']:.2f} 缺少 style（two_lines 或 inline）")
                it = {**it, "style": "inline" if it.get("parts") else "two_lines"}
            good.append(it)
        plan[group] = good
    for field in ("title", "audio"):
        if plan.get(field) and not isinstance(plan[field], dict):
            P.append(f"{field} 格式不对")
            plan[field] = {}
    if plan.get("title") and not _is_num(plan["title"].get("s", 0)):
        P.append("title 缺少 s 或格式不对")
        plan["title"] = {}
    if (plan.get("audio") or {}).get("bgm") and not isinstance(plan["audio"]["bgm"], str):
        P.append("audio.bgm 格式不对")
        plan["audio"] = {**plan["audio"], "bgm": None}
    for f in ("video", "faces", "matte"):
        if plan.get(f) and not isinstance(plan[f], str):
            P.append(f"{f} 格式不对")
            plan[f] = None
    return plan


def check(plan, plan_dir):
    P, W = [], []
    for group in ("keywords", "chapters", "behind", "cutouts", "sfx"):  # 每个效果都要写 why（导演规则：每个效果都要有任务）
        rows = plan.get(group)
        for i, it in enumerate(rows if isinstance(rows, list) else []):
            if isinstance(it, dict) and not it.get("why"):
                P.append(f"{group}[{i}]（{it.get('s', it.get('t'))} 秒）没写 why")
    plan = _checkable(plan, P)
    subs = plan.get("subtitles", [])
    kws = plan.get("keywords", [])
    dur = subs[-1]["e"] if subs else 0

    # 关键词要能对上一句字幕（render 会自动对齐到重叠最多的那句）
    snapped = []
    for k in kws:
        best = max(subs, key=lambda x: overlap(k, x), default=None)
        if best is None or overlap(k, best) <= 0:
            P.append(f"关键词 {k['s']:.2f}-{k['e']:.2f} 对不上任何一句字幕")
            continue
        snapped.append({**k, "s": best["s"], "e": best["e"], "sub": best["text"]})
        if k["style"] == "two_lines" and k.get("key") and k["key"] not in best["text"] and\
                k.get("lead", "") + k["key"] != best["text"]:
            P.append(f"两行关键词「{k['key']}」不是这句字幕「{best['text']}」里的原话（字幕必须用原话）")
        if k["style"] == "inline":
            joined = "".join(p[0] for p in k["parts"])
            if joined.replace(" ", "") != best["text"].replace(" ", ""):
                
                P.append(f"行内关键词拼起来是「{joined}」，和字幕「{best['text']}」不一致")
    snapped.sort(key=lambda k: k["s"])
    for a, b in zip(snapped, snapped[1:]):
        if overlap(a, b) > 0.01:
            P.append(f"两个关键词时间重叠：{a['s']:.2f} 和 {b['s']:.2f}")

    # 章节卡要在下一个关键词出现前收掉（同一时间不能有两个强效果）
    for c in plan.get("chapters", []):
        for k in snapped:
            if overlap(c, k) > 0.05:
                P.append(f"章节卡「{c['title']}」{c['s']:.1f}-{c['e']:.1f} 和关键词 {k['s']:.1f} 同时出现（章节卡要在关键词前收掉）")
        if len(c.get("title", "")) > 6:
            W.append(f"章节卡标题「{c['title']}」超过 6 个字")
        
        for b in plan.get("behind", []):
            if overlap(c, b) > 0.05:
                P.append(f"章节卡「{c['title']}」{c['s']:.1f}-{c['e']:.1f} 和身后大字「{b.get('text', '')}」"
                         f"{b['s']:.1f}-{b['e']:.1f} 同时出现，头顶会叠字")

    # 本客户专名纠错表里登记过的错误写法（只对 project.json 写了 client 的项目生效，见 glossary.py）
    import glossary
    texts = [("字幕", x["text"]) for x in subs] +         [("关键词", k.get("key") or "".join(p[0] for p in k.get("parts", []))) for k in kws] +         [("关键词铺垫", k["lead"]) for k in kws if k.get("lead")] +         [("圆形窗口", c[f]["text"]) for c in plan.get("cutouts", []) for f in ("lead", "key", "bottom") if c.get(f)] +         [("身后大字", b.get("text", "")) for b in plan.get("behind", [])] +         [("章节卡", c.get("title", "")) for c in plan.get("chapters", [])]
    for where, t in texts:
        for w, r in glossary.wrong_in(t, plan_dir):
            P.append(f"{where}「{t}」里的「{w}」应为「{r}」（本客户专名纠错表）")

    
    def _n(t):
        return "".join(ch for ch in t if ch.isalnum())
    for c in plan.get("cutouts", []):
        if not c.get("key"):
            W.append(f"圆形窗口 {c['s']:.1f}-{c['e']:.1f} 黑底里没有重点词（加 key，可选 lead / bottom）")
        said = "".join(_n(x["text"]) for x in subs if x["e"] > c["s"] - 0.3 and x["s"] < c["e"] + 0.3)
        for f in ("lead", "key", "bottom"):
            w = c.get(f)
            if not w:
                continue
            if _n(w["text"]) not in said:
                P.append(f"圆形窗口的 {f}「{w['text']}」不是这段台词里的原话（台词：{said}）")
            if not (c["s"] <= w.get("s", -1) < c["e"] - 0.5):
                P.append(f"圆形窗口的 {f}「{w['text']}」出现时刻 {w.get('s')} 不在 {c['s']:.1f}-{c['e'] - 0.5:.1f} 内")
            if f == "key" and len(_n(w["text"])) > 8:
                W.append(f"圆形窗口的重点词「{w['text']}」超过 8 个字，会缩得很小")

    # 强度上限
    for group, cap in (("behind", 1), ("cutouts", 1)):
        if len(plan.get(group, [])) > cap:
            P.append(f"{group} 有 {len(plan[group])} 个，全片最多 {cap} 个")
    zooms = sorted(plan.get("zooms", []), key=lambda z: z["s"])
    if len(zooms) > ZOOM_MAX:
        P.append(f"推近有 {len(zooms)} 次，全片最多 {ZOOM_MAX} 次")
    for a, b in zip(zooms, zooms[1:]):
        if b["s"] - a["s"] < ZOOM_GAP:
            W.append(f"推近 {a['s']:.1f} 和 {b['s']:.1f} 只隔 {b['s'] - a['s']:.1f} 秒（建议 ≥ {ZOOM_GAP:.0f}）")

    # 开头 3 秒要有钩子（最强或强效果）
    hook = [x for x in plan.get("behind", []) + plan.get("cutouts", []) + snapped if x["s"] <= 3.0] +\
        [k for k in kws if k.get("style") == "two_lines" and k["s"] <= 3.0]
    hook += [scene for scene in plan.get("scenes", []) if (scene.get("type") in ("circle", "headline") or plan.get("template") == "D" and scene.get("words")) and scene.get("s", 999) <= 3.0]
    if not hook and not (plan.get("title") and plan["title"].get("s", 0) <= 0.5):
        W.append("开头 3 秒没有钩子（身后大字、圆形窗口、两行关键词或开场标题）")

    
    inl = [k for k in snapped if k["style"] == "inline"]
    for a, b in zip(inl, inl[1:]):
        if b["s"] - a["s"] < 6:
            W.append(f"行内关键词 {a['s']:.1f} 和 {b['s']:.1f} 只隔 {b['s'] - a['s']:.1f} 秒（建议 ≥ 6）")
    texts = [k.get("key") or "".join(p[0] for p in k.get("parts", []) if p[1]) for k in kws]
    dup = {t for t in texts if texts.count(t) > 1}
    for t in dup:
        W.append(f"关键词「{t}」强调了不止一次")

    sfx = sorted(plan.get("sfx", []), key=lambda c: c["t"])
    if dur and len(sfx) > dur / 4 + 1:
        
        P.append(f"音效 {len(sfx)} 个 / {dur:.0f} 秒，太密：最多 {int(dur / 4 + 1)} 个（平均每 4 秒最多 1 个），"
                 f"只留跟着强效果和关键台词的")
    for a, b in zip(sfx, sfx[1:]):
        if b["t"] - a["t"] < 0.3:
            W.append(f"音效 {a['sound']}@{a['t']:.2f} 和 {b['sound']}@{b['t']:.2f} 挤在一起")
    for c in sfx:
        if c["sound"] not in SFX:
            P.append(f"音效名「{c['sound']}」不在 mix.py 的 SFX 表里")
    # BGM 文件、风格、字幕对比度
    import resume
    audio = plan.get("audio") or {}
    for key in ("voice_fx", "bgm_off"):
        if key in audio and type(audio[key]) is not bool:
            P.append(f"audio.{key} 必须是布尔值")
    if resume.missing_bgm(plan, plan_dir):
        P.append(resume.BGM_MESSAGE)
    if plan.get("style", "bold") not in ("bold", "elegant"):
        P.append(f"style 只能是 bold / elegant，现在是 {plan.get('style')}")
    ana_path = os.path.join(plan_dir, "analysis.json")
    if os.path.exists(ana_path):
        try:
            with open(ana_path, encoding="utf-8") as fh:
                limits = json.load(fh)["constraints"]
            limits.get
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            W.append("素材体检结果读不出来，跳过字幕背景和头顶空间两项检查")
            limits = {"behind_text_ok": True}
        if limits.get("subtitle_needs_heavy_shadow") and plan.get("subtitle_contrast") != "heavy":
            P.append("体检显示字幕背景亮，但没开 subtitle_contrast: heavy")
        if plan.get("behind") and not limits.get("behind_text_ok"):
            W.append("体检显示头顶空间不够，身后大字可能放不下（render 会在日志里报告实际位置，记得抽帧看）")
    for f in ("video", "faces", "matte"):
        if plan.get(f) and not os.path.exists(os.path.join(plan_dir, plan[f])):
            P.append(f"{f} 文件不存在：{plan[f]}")
    return P, W


def main():
    path = sys.argv[1]
    plan = json.load(open(path, encoding="utf-8"))
    P, W = check(plan, os.path.dirname(os.path.abspath(path)))
    json.dump({"problems": P, "warnings": W}, open(os.path.join(os.path.dirname(os.path.abspath(path)), "qa.json"),
                                                   "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    sys.stdout.reconfigure(encoding="utf-8")
    print(f"必须改 {len(P)} 项，提醒 {len(W)} 项")
    for x in P:
        print("  ✗", x)
    for x in W:
        print("  !", x)


if __name__ == "__main__":
    main()


def autofix(plan, *, disabled_rules=None):
    """DeepSeek 改了几轮还剩下的、处理方法很明确的问题，程序直接改。返回 (新计划, 说明)。
    章节卡和关键词同时出现 → 去掉这个关键词（章节卡已经把这一段的意思点出来了）；
    章节卡和身后大字同时出现 → 去掉身后大字（11-05 示例5 头顶叠字）。
    （2026-11-05 示例2：DeepSeek 改一处冒一处，3 轮都没改干净，流程停住。）"""
    import copy
    plan = copy.deepcopy(plan)
    if disabled_rules is None:
        disabled_rules = case_rules.disabled_program_rules()
    if "R3" in disabled_rules:
        return plan, []  
    notes, keep = [], []
    for k in plan.get("keywords", []):
        clash = next((c for c in plan.get("chapters", []) if overlap(c, k) > 0.05), None)
        if clash:
            notes.append(f"关键词 {k['s']:.1f} 秒和章节卡「{clash['title']}」撞了，去掉关键词")
        else:
            keep.append(k)
    plan["keywords"] = keep
    # 章节卡和身后大字撞了 → 去掉身后大字（章节卡标题一般已经包含那个词："跨境焦虑" / "焦虑"）
    bs = []
    for b in plan.get("behind", []):
        clash = next((c for c in plan.get("chapters", []) if overlap(c, b) > 0.05), None)
        if clash:
            notes.append(f"身后大字「{b.get('text', '')}」和章节卡「{clash['title']}」撞了，去掉身后大字")
        else:
            bs.append(b)
    if "behind" in plan:
        plan["behind"] = bs
    return plan, notes
