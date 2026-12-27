"""模板 D「杂志拼贴」：纸张底板从人身后升起，人物剪纸白边，两行错落字幕，少量身后大字和手绘贴纸。

分两半：
- 编排（纯函数，不碰画面）：arrange() 按字幕语义分段、选版式、挑大字；layout() 再排出字幕行、贴纸、走位；
  sfx_cues() 给出跟画面对得上的音效点。结果写进 plan["scenes"]，质检、混音、渲染共用。
- 渲染：Painter 逐帧合成。人物每次移动或缩放都是 0.45~0.5 秒缓入缓出；原片剪口先接住前一帧的头，再缓回。

plan["scenes"] 里 D 的段落首尾相接，type 见 TYPES，words 至多 1 个原话短词（第一段是气泡，其余是身后大字）。
"""
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

from template_c import _clean_subs_no_overlap, _find_highlight, _safe_cut, _strip_punct, _word_cut

W, H, FPS = 1080, 1920, 30
BOARDS = ("grid", "photo", "paper", "rays")
PLAIN = ("turn", "rest")          # turn：硬切闪白，只用在话题转折；rest：不闪白的喘息段
TYPES = BOARDS + PLAIN
WORD_MAX = 5
SLIDE, LAG, FLASH = 0.43, 0.12, (.80, .42, .15)
FUNC = set("的了吗呢吧啊呀嘛和与或在把被是就也都又还很太更最这那你我他她它们给对从到向跟让而但且若如才只再不没有个些一")
TURN = [(3, r"为什么|怎么办|怎么回事|到底|究竟"), (2.4, r"但是|但|可是|然而|其实|没想到|直到"), (2.1, r"关键|问题|根源|本质|真相"),
        (1.9, r"所以|因此|记住|别慌|那么"), (1.6, r"后来|第[一二三四五]|首先|最后|如果你|结果(?!的)")]
CONN = r"但|可是|所以|因为|而且|不仅|其实|结果|如果|一旦|只要|然后|后来|关键|问题|为什么|第[一二三四五]|现在|那|而|比如|国内|直接|真正"
STRONG = r"扣|没收|罚|失联|亏|丢|赔|退运|爆|涨|跌|免费|破|值钱|勤奋|累|焦虑|陷阱|踩坑|省|赚|安全|合规|风险|限|没了|失败|成功|秘密|真相|浪费|体力|取消|严|找我|避坑|实战|干货"
KIND = [("phone", r"失联|电话|手机|微信|消息|打给|拉黑"), ("container", r"集装箱|整柜|柜子|货柜|海运|外贸|口岸|港口"),
        ("truck", r"卡车|货车|车队|运输|物流|专线|拉货|发车|装车|上了车|陆运|尾程|车厢"), ("coins", r"关税|省钱|运费|费用|成本|利润|赚|罚款|多少钱|几万块|值钱|赔偿|冤枉钱|补贴"),
        ("pricetag", r"价格|定价|低价|比价|报价|便宜|价"), ("parcel", r"包裹|货物|的货|发货|商品|产品|快递|纸箱|选品|物资|小单|工厂|上品|搬"),
        ("doc", r"单据|合同|报关|报官|资料|条款|申报|证书|文件|政策|退税|信息|代码|运单"), ("shop", r"店铺|门店|开店|商家|平台|跨境|亚马逊|卖家"),
        ("chip", r"AI|人工智能|机器|自动|算法|系统"), ("clock", r"时间|分钟|小时|每天|等待|熬夜|效率|一天|加班|催"),
        ("calendar", r"月\d+[日号]|\d+月|星期|周[一二三四五六日末]|日期|明年|今年"), ("lens", r"搜|检查|被查|严查|机检|查[一出到]|找到|找找|看清"),
        ("up", r"增长|上涨|涨价|提高|提升|爆单|优化|红利"), ("down", r"下降|下跌|亏|减少|降本|下滑"), ("warn", r"注意|风险|小心|危险|千万别|警告|踩坑|避坑|陷阱|冲关"),
        ("question", r"为什么|怎么|什么问题|到底|到哪里|吗$"), ("pin", r"现场|会场|深圳|广州|义乌|地点|来找|中亚|俄罗斯|海外仓"), ("chat", r"回复|沟通|聊|客服|客户|问一|商量"),
        ("horn", r"告诉|通知|宣布|听到|记住|大会"), ("bulb", r"想清楚|想明白|思考|办法|方法|思路|秘密|灵感"), ("scissors", r"剪|砍"), ("battery", r"累|没电|精力|体力"),
        ("gear", r"设置|流程|操作|重复"), ("cup", r"咖啡|奶茶|休息|放松"), ("cross", r"错误|不行|不能|无法|没有正规|不合规"), ("check", r"合规|正规|正确|搞定|安排|可以|放心|解决|如实")]
STAMP = r"[扣罚赔](?!偿)|没收"
LOW = {"container": .92, "truck": 1.0, "phone": .8, "doc": .9}


def io(p):
    p = min(1.0, max(0.0, p))
    return p * p * (3 - 2 * p)


def ease(p):
    return 1 - (1 - min(1.0, max(0.0, p))) ** 3


def back(p):
    p = min(1.0, max(0.0, p))
    return 1 + 2.4 * (p - 1) ** 3 + 1.4 * (p - 1) ** 2


def tokens(text):
    import jieba
    return list(jieba.cut(text))


# ================================================================ 编排
def _said(sub, k):
    """第 k 个字说到的大概时刻（按字数均分）。"""
    return sub["s"] + (sub["e"] - sub["s"]) * k / max(1, len(sub["text"]))


def _turns(subs, dur, hints):
    c = []
    for i, x in enumerate(subs):
        if x["s"] < 5 or x["s"] > dur - 5:
            continue
        w = next((v for v, r in TURN if re.match(r, x["text"])), 0)
        w += 2.5 * any(h["type"] == "turn" and abs(h["s"] - x["s"]) < .35 for h in hints)
        if w:
            c.append((w + min(.6, x["s"] - subs[i - 1]["e"] if i else 0), i))
    out = []
    for w, i in sorted(c, key=lambda v: (-v[0], v[1])):
        if all(abs(subs[i]["s"] - subs[j]["s"]) >= 12 for j in out):
            out.append(i)
    return sorted(out)


def _sections(subs, dur, must):
    """动态规划选换版位置：只在字幕交界处换，每段目标 4.3 秒。"""
    n = len(subs)
    start = [0.0] + [x["s"] for x in subs[1:]] + [dur]

    def edge(i):
        if i in (0, n):
            return 0
        t, p = subs[i]["text"], subs[i - 1]["text"]
        v = -1.3 * bool(re.match(CONN, t)) - min(.8, 2 * (subs[i]["s"] - subs[i - 1]["e"]))
        return v + 1.8 * bool(re.search(r"[的和在把是从到与被得比及]$|因为$|如果$|根据$|就是$", p)) + 1.5 * bool(re.match(r"的|了|得|也|来|还要", t))

    best = {0: (0.0, None)}
    for j in range(1, n + 1):
        opt = []
        for i in range(j - 1, -1, -1):
            if any(i < m < j for m in must):
                break
            d = start[j] - start[i]
            if i in best:
                opt.append((best[i][0] + abs(d - 4.3) ** 1.6 * .5 + 6 * max(0, 2.4 - d) + 3 * max(0, d - 7) + (edge(i) if i not in must else 0), i))
            if d > 16 and opt:
                break
        best[j] = min(opt)
    cut, j = [n], n
    while j:
        j = best[j][1]
        cut.append(j)
    return cut[::-1]


def _word_options(sub, keywords, hints):
    """一条字幕里能当大字的短词：整句、句首或句尾的完整词组，不拆词、不改字。返回 (分数, 起字位置, 短词)。"""
    text, tk = sub["text"], tokens(sub["text"])
    pos = np.cumsum([0] + [len(t) for t in tk])
    hl = _find_highlight(text, keywords, sub["s"], sub["e"]) or ""
    want = {w for h in hints for w in h["words"] if h["s"] < sub["e"] + .4 and h["e"] > sub["s"] - .4}
    out = []
    for i in range(len(tk)):
        for j in range(i + 1, len(tk) + 1):
            a, b = int(pos[i]), int(pos[j])
            w = text[a:b]
            if not 2 <= len(w) <= WORD_MAX or (a and b < len(text)):
                continue
            rest = text[:a] or text[b:]
            whole = not rest
            asked = w in want
            if len(rest) == 1 or re.match(r"的|了|得|来|吗", rest if a == 0 and rest else "x"):
                continue
            if not (whole and re.match(TURN[0][1], w)):
                if w[0] in FUNC - set("不没最") or w[-1] in FUNC - set("了我") or re.search(r"[的和是]", w[1:-1]) or re.match(r"因为|所以|但是|而且|如果|什么|我们|他们|就是|真的|直接$|全部$", w):
                    continue
                if re.search(r"[a-zA-Z\d]$", text[:a]) and re.match(r"[a-zA-Z\d]", w) or re.search(r"\d$", w) and b < len(text):
                    continue
            v = 5 * asked + 2.2 * (bool(hl) and (w in hl or hl in w)) + 1.6 * bool(re.search(STRONG, w)) + .5 * whole
            v += {2: -.6, 3: .2, 4: .8, 5: .1}[len(w)] + .5 * (a > 0) + 2.4 * bool(re.match(TURN[0][1], w))
            if a and len(tk[i]) == 1 and w[0] not in "省赔罚没不扣退免最全":
                v -= 1.4                                   # 单字打头多半是把一个词组切断了（仓|大会、复|明天）
            out.append((v, a, w))
    return sorted(out, reverse=True)


def _bubble(subs, keywords):
    """第一段气泡：开头几句里最像主题的原话短词。"""
    best = []
    for k, x in enumerate(subs[:4]):
        if x["s"] > 6:
            break
        hl = _find_highlight(x["text"], keywords, x["s"], x["e"]) or ""
        tk = tokens(x["text"])
        for i in range(len(tk)):
            for j in range(i + 1, min(len(tk), i + 3) + 1):
                w = "".join(tk[i:j])
                if 2 <= len(w) <= WORD_MAX and not any(c in FUNC for c in (w[0], w[-1])) and not re.search(r"[的和了是一样这]", w) and not re.match(CONN, w):
                    best.append((3 * (w == hl) + 1.5 * (bool(hl) and w in hl) + {2: 0, 3: .3, 4: 1, 5: .6}[len(w)] + .8 * bool(re.search("|".join(r for _, r in KIND), w)) - .3 * k - .4 * (j - i - 1), w))
    return max(best)[1] if best else None


def hints_of(raw):
    """AI 给的 scenes 可能缺字段或类型不对：能用的留下，其余当没给。"""
    ok = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)
    return [{"type": h.get("type"), "s": float(h["s"]), "e": float(h["e"]) if ok(h.get("e")) else float(h["s"]) + 2, "words": [w for w in h.get("words") or [] if isinstance(w, str)] if isinstance(h.get("words"), list) else []}
            for h in (raw if isinstance(raw, list) else []) if isinstance(h, dict) and ok(h.get("s"))]


def arrange(subs, keywords, dur, hints=()):
    """按字幕自动编排，返回首尾相接的段落。hints 是 AI 给的大字候选和转折点（可空）。"""
    subs = _clean_subs_no_overlap(subs)
    hints = [{**h, "words": [_strip_punct(w) for w in h["words"]]} for h in hints_of(list(hints))]
    if not subs:
        return [{"type": "grid", "s": 0.0, "e": round(dur, 3), "words": []}]
    must = _turns(subs, dur, hints)
    cut = _sections(subs, dur, must)
    sec = [{"i": a, "j": b, "type": "turn" if a in must else "", "s": 0.0 if a == 0 else subs[a]["s"]} for a, b in zip(cut, cut[1:])]
    for a, b in zip(sec, sec[1:] + [None]):
        a["e"] = b["s"] if b else dur
    # 每隔二十来秒必有一段真实画面让眼睛歇一歇
    while True:
        p = [0.0] + [x["s"] for x in sec if x["type"]] + [dur]
        g = max(range(len(p) - 1), key=lambda k: p[k + 1] - p[k])
        mid = (p[g] + p[g + 1]) / 2
        c = [x for x in sec[1:-1] if not x["type"] and p[g] + 6 < x["s"] < p[g + 1] - 5]
        if p[g + 1] - p[g] <= 26 or not c:
            break
        min(c, key=lambda x: abs(x["s"] - mid))["type"] = "rest"
    k = 0
    for x in sec:
        if not x["type"]:
            x["type"] = BOARDS[k % 4]
            k += 1
        x["words"] = []
    bub = _bubble(subs, keywords)
    if bub:
        sec[0]["words"] = [bub]
    cand = []
    for x in sec[1:]:
        if x["type"] == "rest":
            continue
        for i in range(x["i"], x["j"] if x["type"] != "turn" else x["i"] + 1):
            for v, a, w in _word_options(subs[i], keywords, hints)[:2]:
                at = _said(subs[i], a) - .1
                at = max(x["s"] + .1, min(at, max(at - .5, x["e"] - 1.25)))    # 段尾的词可以早出半秒，保证看得清
                if x["e"] - at >= 1.0 and w != bub:
                    cand.append((v, at, w, x))
    cap, used = min(7, max(1, round(dur / 7))), []
    for v, at, w, x in sorted(cand, key=lambda c: (-c[0], c[1])):
        if len(used) < cap and v > 1.2 and not x["words"] and all(abs(at - t) >= 2.5 and w != u for t, u in used):
            x["words"] = [w]
            used.append((at, w))
    return [{"type": x["type"], "s": round(x["s"], 3), "e": round(x["e"], 3), "words": x["words"]} for x in sec]


def valid(scenes, dur=None):
    """D 的段落表是否可用；返回问题说明，空串表示可用。"""
    if not isinstance(scenes, list) or not scenes:
        return "模板 D 没有段落"
    last = 0.0
    for x in scenes:
        if not isinstance(x, dict) or x.get("type") not in TYPES:
            return "模板 D 的段落类型必须是 " + "、".join(TYPES)
        s, e, w = x.get("s"), x.get("e"), x.get("words", [])
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v) for v in (s, e)) or s < 0 or e <= s:
            return "模板 D 的段落时间无效"
        if s < last - .02:
            return "模板 D 的段落时间重叠"
        if not isinstance(w, list) or len(w) > 1 or not all(isinstance(v, str) and 1 <= len(v) <= WORD_MAX for v in w):
            return f"模板 D 每段最多 1 个大字，且不超过 {WORD_MAX} 个字"
        last = e
    if dur is not None and last > dur + .6:
        return "模板 D 的段落超出成片时长"
    return ""


def scenes_of(plan, dur):
    """渲染、混音、质检共用：计划里有能用的段落就用，没有就现排。大字对不上当前字幕的去掉。"""
    raw = plan.get("scenes") or []
    if valid(raw, dur):
        return arrange(plan.get("subtitles", []), plan.get("keywords", []), dur, raw)
    subs = _clean_subs_no_overlap(plan.get("subtitles", []))
    out = []
    for k, x in enumerate(raw):
        near = [y for y in subs if y["e"] > x["s"] + .02 and y["s"] < x["e"] - .02]
        near = near if k else [y for y in subs if y["s"] < max(6, x["e"])]
        out.append({"type": x["type"], "s": float(x["s"]) if k else 0.0, "e": float(x["e"]), "words": [w for w in x.get("words", []) if any(w in y["text"] for y in near)]})
    out = [x for x in out if x["s"] < dur - .3]
    for a, b in zip(out, out[1:]):
        a["e"] = b["s"]
    out[-1]["e"] = dur
    return out


def _split_row(text, lo, hi):
    """长句按词切成一行放得下的几截。"""
    if len(text) <= hi:
        return [text]
    n = -(-len(text) // hi)
    cut = _word_cut(text, round(len(text) / n), max(2, len(text) - (n - 1) * hi), min(hi, len(text) - 2))
    return [text[:cut]] + _split_row(text[cut:], lo, hi)


def layout(plan, scenes, dur, lift=None):
    """由段落和当前字幕排出：big 大字、rows 字幕行、stickers 贴纸、cam 走位。全是数据，不含图。

    lift(sec, word) 返回 False 表示头顶放不下这个大字，文字退回字幕行。
    """
    subs = _clean_subs_no_overlap(plan.get("subtitles", []))
    keywords = plan.get("keywords", [])
    big, rows, stick, cam = [], [], [], []
    side = 0
    for k, x in enumerate(scenes):
        T, E, kind = x["s"], x["e"], x["type"]
        plain, last = kind in PLAIN, k == len(scenes) - 1
        flash_out = not last and scenes[k + 1]["type"] == "turn"
        mine = [y for y in subs if (T - .02 <= y["s"] < E - .02 or (k == 0 and y["s"] < E - .02))]
        w = x["words"][0] if x["words"] else None
        if k == 0:
            hit = None
        else:
            hit = next((y for y in mine if w and w in y["text"]), None)
            if hit and lift and not lift(x, w):
                hit = None
        lines, bt = [], None
        for y in mine:
            parts = [(0, y["text"])]
            if y is hit:
                a = y["text"].index(w)
                bt = _said(y, a) - .08
                end = E if last or flash_out else E - .04
                bt = max(T + (0 if kind == "turn" and a == 0 else .28), min(bt, max(bt - .5, end - 1.25)))
                be = end if last else min(end, max(y["e"], bt + 1.3))
                if be - bt < .7:                      # 换过字幕后时间不够看清，就不上大字
                    bt = None
                else:
                    big.append({"s": bt, "e": be, "text": w, "sec": k, "how": "punch" if kind == "turn" else "up", "out": "" if last or be > E - .05 and flash_out else "up"})
                    parts = [(0, y["text"][:a]), (a + len(w), y["text"][a + len(w):])]
            stops = np.cumsum([0] + [len(c) for c in y["clauses"]]).tolist()
            parts = [(m, y["text"][m:n]) for off, t in parts for m, n in zip(stops, stops[1:]) for m, n in [(max(m, off), min(n, off + len(t)))] if n > m]
            for off, t in parts:
                for c in _split_row(t, 2, 10 if plain else 8):
                    s = y["s"] if off == 0 else _said(y, off)
                    lines.append({"s": s, "e": y["e"], "text": c, "src": y, "solo": y is hit})
                    off += len(c)
        # 两截并成一屏：上行先出，下行跟着出，一起走
        i = 0
        while i < len(lines):
            a = lines[i]
            b = lines[i + 1] if i + 1 < len(lines) else None
            if b and (a["solo"] or b["solo"] or b["src"] is not a["src"] and (b["s"] - a["src"]["e"] > .35 or b["e"] - a["s"] > 4.2
                      or i + 2 < len(lines) and lines[i + 2]["src"] is b["src"])):
                b = None
            nxt = lines[i + (2 if b else 1)]["s"] if i + (2 if b else 1) < len(lines) else E
            end = min((b or a)["e"], max(nxt, a["s"] + .3))
            for r, c in ((0, a), (1, b)) if b else ((2, a),):
                y = c["src"]
                rows.append({"s": c["s"], "e": end, "text": c["text"], "row": (3 if r == 0 else 4 if r == 1 else 5) if plain else r, "pair": bool(b),
                             "hl": _find_highlight(y["text"], keywords, y["s"], y["e"]), "sub": (y["s"], y["e"]), "cut": abs(end - E) < .03 and flash_out})
            i += 2 if b else 1
        # 走位：底板先动，人晚 0.12 秒跟上
        at = (T + LAG) if k else 0.0
        starts = [r["s"] for r in rows if r["s"] > T + 1.7 and r["row"] not in (1, 4)]
        lim = E - (1.25 if flash_out else .9)
        mv = min((s for s in starts if s < lim), key=lambda s: abs(s - T - (E - T) * .52), default=None)
        if mv is None and E - T > 5 and T + (E - T) * .5 < lim:
            mv = T + (E - T) * .5
        if plain:
            cam.append((T - .5, .5, 1.08, 540, 885, 1) if kind == "turn" else (at, .5, 1.08, 540, 885, 1))
        elif kind == "paper":
            x0 = 440 if side % 2 == 0 else 640
            cam.append((at, .5, .86, x0, 905, 0))
            if E - T > 3.4 and mv:
                cam.append((mv, .5, .95, 1080 - x0, 850, 0))
            side += 1
        else:
            z, yy = {"grid": (.90, 900), "photo": (.94, 885), "rays": (1.06, 880)}[kind]
            cam.append((at, .45, z, 540, yy, 0))
            if E - T > 4.4 and mv:
                cam.append((mv, .5, z * 1.09, 540, yy - 12, 0))
        # 贴纸：真实画面段不放；一次只出一个，避开大字进场
        if plain:
            continue
        n = 0
        for y in mine:
            hits = [(m.start(), "stamp:" + m.group()[-1]) for m in re.finditer(STAMP, y["text"])] + [(m.start(), g) for g, r in KIND for m in [re.search(r, y["text"])] if m]
            for p, g in sorted(hits, key=lambda h: (not h[1].startswith("stamp"), h[0] // 3, [q for q, _ in KIND].index(h[1]) if ":" not in h[1] else -1)):
                s = max(_said(y, p), T + (.62 if k else .5))
                if bt is not None and bt - .5 < s < bt + .6:
                    s = bt + .6
                e = min(max(y["e"], s + 1.4), s + 2.4, E if last or flash_out else E - .06)
                if last and E - e < .6:
                    e = E
                stop = next((c[0] for c in cam if c[0] > s + .05), E) if kind == "paper" else E
                if kind == "paper" and mv and any(c[0] - .1 < s < c[0] + .4 for c in cam[1:]):
                    s = next(c[0] for c in cam if c[0] - .1 < s < c[0] + .4) + .4
                e = min(e, stop + .1)
                if e - s < .85 or n >= 2 or any(q["e"] > s - .15 or q["kind"] == g and s - q["s"] < 14 for q in stick):
                    continue
                cx = next((c[3] for c in reversed(cam) if c[0] <= s), 540)
                if kind == "paper":
                    pos = (880, 900) if cx < 540 else (195, 880)
                else:
                    pos = (850, 1640) if len(stick) % 2 == 0 else (225, 1640)
                how = "stamp" if ":" in g else "side" if g in ("container", "truck") else "up" if g in ("phone", "doc") else "pop"
                stick.append({"s": s, "e": e, "kind": g, "x": pos[0], "y": pos[1], "rot": (7, -9, 5, -6)[len(stick) % 4], "how": how,
                              "out": "" if last and e >= E - .01 or e >= E - .01 and flash_out else "side" if how == "side" else "pop", "side": kind == "paper"})
                n += 1
                break
    # 走位互不打架：后一个要等前一个走完；转折前的推近优先保留
    ok = []
    for c in cam:
        while ok and c[0] < ok[-1][0] + ok[-1][1] + .15 and len(ok) > 1:
            ok.pop()
        ok.append(c)
    return {"big": big, "rows": rows, "stickers": stick, "cam": ok}


def sfx_cues(plan, scenes, dur):
    """音效点跟着画面走：换版=翻页，闪白=呼啸，滑入=滑动，弹出和盖章=点击。总数守质检的密度上限。"""
    L = layout(plan, scenes, dur)
    c = [(0, x["s"], "ab_swoosh", "话题转折闪白") if x["type"] == "turn" else (1, x["s"] + .02, "ab_page", "换底板") for x in scenes[1:]]
    c += [(2, q["s"], "ab_slide" if q["how"] in ("side", "up") else "ab_click", "贴纸进场") for q in L["stickers"]]
    out = []
    for _, t, snd, why in sorted(c):
        if len(out) < int(dur / 4) and .2 < t < dur - .3 and all(abs(t - o["t"]) >= 1.0 for o in out):
            out.append({"t": round(t, 3), "sound": snd, "why": why})
    return sorted(out, key=lambda o: o["t"])


# ================================================================ 原片分析
def _read(cmd, size):
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    try:
        while True:
            b = p.stdout.read(size)
            if len(b) < size:
                break
            yield np.frombuffer(b, np.uint8)
    finally:
        p.stdout.close()
        p.kill()
        p.wait()


def _decomp(M):
    return np.log(np.hypot(M[0, 0], M[1, 0])), np.arctan2(M[1, 0], M[0, 0])


def head_motion(a, b, box):
    """前一帧的头 → 后一帧的头（相似变换，1080 坐标）；a、b 是 540x960 灰度图。估不准返回 None。"""
    x0, y0, x1, y1 = [int(v / 2) for v in box]
    m = np.zeros(a.shape, np.uint8)
    pad = (x1 - x0) // 5
    m[max(0, y0 - pad):y1, max(0, x0 - pad):x1 + pad] = 255
    p = cv2.goodFeaturesToTrack(a, 300, .008, 5, mask=m)
    if p is None or len(p) < 15:
        return None
    k = dict(winSize=(41, 41), maxLevel=4)
    q, st, _ = cv2.calcOpticalFlowPyrLK(a, b, p, None, **k)
    r, s2, _ = cv2.calcOpticalFlowPyrLK(b, a, q, None, **k)
    ok = (st[:, 0] > 0) & (s2[:, 0] > 0) & (np.abs(p - r).max(axis=(1, 2)) < 1.5)
    if ok.sum() < 12:
        return None
    M, inl = cv2.estimateAffinePartial2D(p[ok], q[ok], ransacReprojThreshold=2.5)
    if M is None or inl.sum() < max(12, .35 * ok.sum()):
        return None
    ls, th = _decomp(M)
    if abs(ls) > .35 or abs(th) > .35:
        return None
    M[:, 2] *= 2
    return M


def scan(ffmpeg, video, vf, track):
    """过一遍低清画面，找原片剪口和剪口前后头的位移。返回 (总帧数, [(帧号, 2x3)])。"""
    w, h = 540, 960
    vf = vf.replace(f"scale={W}:{H}", f"scale={w}:{h}").replace("format=rgb24", "format=gray")
    prev, d, keep, cand, n = None, [], {}, [], 0
    for n, b in enumerate(_read([ffmpeg, "-v", "error", "-i", video, "-vf", vf, "-f", "rawvideo", "-pix_fmt", "gray", "-"], w * h)):
        g = b.reshape(h, w)
        s = cv2.resize(g, (135, 240), interpolation=cv2.INTER_AREA).astype(np.float32)
        d.append(0.0 if prev is None else float(np.abs(s - prev).mean()))
        prev = s
        keep[n] = g
        keep.pop(n - 9, None)
        k = n - 5                                 # 等后面几帧到了再判断第 k 帧是不是剪口
        if k > 0:
            near = [d[j] for j in range(max(1, k - 5), k + 6) if j != k and j < len(d)]
            if d[k] > 2.0 and d[k] > 2.4 * np.median(near) and d[k] >= 1.35 * max(near):
                cand.append((k, keep[k - 1].copy(), keep[k].copy()))
    cuts = []
    for k, a, b in cand:
        f0, f1 = track(k / FPS - .1), track(k / FPS + .1)
        M = head_motion(a, b, (f0["x0"], f0["top"], f0["x1"], f0["chin"])) if f0 else None
        if M is None and f0 and f1:
            s = np.clip((f1["x1"] - f1["x0"]) / (f0["x1"] - f0["x0"]), .75, 1.33)
            M = np.array([[s, 0, (f1["x0"] + f1["x1"] - s * (f0["x0"] + f0["x1"])) / 2], [0, s, f1["eyes"] - s * f0["eyes"]]])
        if M is not None:
            cuts.append((k, M))
    return n + 1, cuts


def _sim(ls, th, src, dst):
    a, b = np.exp(ls) * np.cos(th), np.exp(ls) * np.sin(th)
    return np.array([[a, -b, dst[0] - a * src[0] + b * src[1]], [b, a, dst[1] - b * src[0] - a * src[1]]])


def _mul(A, B):
    return A[:, :2] @ np.c_[B[:, :2], B[:, 2]] + np.c_[np.zeros((2, 2)), A[:, 2]]


def _inv(A):
    return cv2.invertAffineTransform(A)


class Motion:
    """每一帧把原片摆到画面上的变换。先整条算好，--start 从中间渲染也一致。"""

    def __init__(self, cam, scenes, dur, frames, cuts, faces, hair):
        n = frames
        edge = [0] + [k for k, _ in cuts if 0 < k < n] + [n]
        self.eye, wid, chin = np.zeros((n, 2)), [], []
        t = np.arange(n) / FPS
        good = [(r["t"], max(r["faces"], key=lambda f: f["x1"] - f["x0"])) for r in faces if r.get("faces")]
        for a, b in zip(edge, edge[1:]):
            v = [(q, (f["x0"] + f["x1"]) / 2, f["eyes"]) for q, f in good if a / FPS - .001 <= q < b / FPS]
            if not v:
                v = [(q, (f["x0"] + f["x1"]) / 2, f["eyes"]) for q, f in sorted(good, key=lambda g: abs(g[0] - (a + b) / 2 / FPS))[:1]] or [(0, 540, 800)]
            v = np.array(v, float)
            for c in (0, 1):                      # 人在镜头里的自然晃动只取慢的部分
                y = np.interp(t[a:b], v[:, 0], cv2.medianBlur(v[:, c + 1].astype(np.float32).reshape(-1, 1), 3)[:, 0] if len(v) > 2 else v[:, c + 1])
                self.eye[a:b, c] = cv2.GaussianBlur(y.astype(np.float32).reshape(-1, 1), (1, 181), 1, sigmaY=30, borderType=cv2.BORDER_REPLICATE)[:, 0]
        wid = np.median([f["x1"] - f["x0"] for _, f in good]) if good else 400
        self.chin = float(np.median([f["chin"] - f["eyes"] for _, f in good])) if good else 313.0
        self.hair = hair
        self.norm = float(np.clip(400 / wid, .75, 1.3))
        zs = [self.fit(z, y, p) for s, d, z, x, y, p in cam]
        for _ in range(2):                         # 相邻两次景别差太多时把小的那次放大些，半秒内才缓得过来
            for i in range(1, len(zs)):
                zs[i], zs[i - 1] = max(zs[i], zs[i - 1] * .77), max(zs[i - 1], zs[i] * .77)
        self.cam = [(s, d, z, x, min(y, 1212 - z * self.chin), p) for (s, d, _, x, y, p), z in zip(cam, zs)]    # 下巴不碰字幕
        self.end = [c[0] for c in self.cam[1:]] + [dur]
        self.M, last, q0, R, span = [], None, None, None, .5
        cutm = dict(cuts)
        for i in range(n):
            C = self.at(i)
            if i in cutm and last is not None:
                R = _mul(_mul(_inv(C), last), _inv(np.asarray(cutm[i], float)))
                q0, (ls, th) = i, _decomp(R)
                f = self.eye[i]
                off = R[:, :2] @ f + R[:, 2] - f
                span = float(np.clip(max(1.5 * np.hypot(*off) * np.hypot(C[0, 0], C[1, 0]) / 21, 1.5 * abs(ls) / .006) / FPS, .5, .9))
            if R is not None:
                q = 1 - io((i - q0) / FPS / span)
                f = self.eye[i]
                if q <= 0:
                    R = None
                else:
                    C = _mul(C, _sim(ls * q, th * q, f, f + off * q))
            self.M.append(C)
            last = C

    def fit(self, z, y, plain):
        z = max(1.06, z * self.norm) if plain else z * self.norm
        z = min(z, 1.45)
        ey = float(np.median(self.eye[:, 1]))
        if not plain:
            z = max(z, (H - y) / (H + 250 - ey))      # 身体要铺到画面底边
        return z

    def at(self, i):
        t, cur, pl = i / FPS, None, 0.0
        for (s, d, z, x, y, p), e in zip(self.cam, self.end):
            if t < s and cur is not None:
                break
            new = np.array([z * (1 + .022 * min(1.2, max(0, t - s) / max(.1, e - s))), x, y])
            q = io((t - s) / d) if cur is not None else 1
            cur, pl = (new, float(p)) if q >= 1 or cur is None else (cur * (1 - q) + new * q, pl * (1 - q) + p * q)
        z, x, y = cur
        fx, fy = self.eye[i]
        if pl > 0:                                     # 真实画面段：四边必须铺满，不露原片边
            cx, cy = np.clip(x, W - z * (W - fx), z * fx), np.clip(y, H - z * (H - fy), z * fy)
            x, y = x + (cx - x) * pl, y + (cy - y) * pl
        return np.array([[z, 0, x - z * fx], [0, z, y - z * fy]])


# ================================================================ 渲染
def _clip(v, a=0.0, b=1.0):
    return np.clip(v, a, b)


class Painter:
    PAD, MORPH = 260, 7

    def __init__(self, plan, scenes, video, matte, faces, dur, R):
        import template_d_art as A
        self.A, self.plan, self.scenes, self.dur, self.R = A, plan, scenes, dur, R
        track = faces.get("track", []) if isinstance(faces, dict) else []

        def near(t):
            v = [r for r in track if r.get("faces") and abs(r["t"] - t) < .5]
            v = min(v, key=lambda r: abs(r["t"] - t), default=None)
            return max(v["faces"], key=lambda f: f["x1"] - f["x0"]) if v else None
        self.nscan, self.cuts = scan(R.FFMPEG, video, R.source_vf(video), near)
        print(f"[拼贴] {len(scenes)} 段；原片剪口 {len(self.cuts)} 处：" + "、".join(f"{k / FPS:.2f}s" for k, _ in self.cuts))
        n = max(self.nscan, int(np.ceil(dur * FPS))) + 2
        hair = self._hair(R.FFMPEG, matte, near)
        probe = Motion(layout(plan, scenes, dur)["cam"], scenes, dur, n, self.cuts, track, hair)

        def lift(sec, w):
            return self._fit_word(w, probe, sec) is not None
        self.L = L = layout(plan, scenes, dur, lift)
        self.mo = Motion(L["cam"], scenes, dur, n, self.cuts, track, hair)
        self.items_big = [(b["s"], b["e"], *self._fit_word(b["text"], self.mo, scenes[b["sec"]], b), b["how"], b["out"]) for b in L["big"]]
        self.front = self._front()
        self.rows = self._rows()
        self.alt, seen = [], {}
        for x in scenes:
            self.alt.append(seen.get(x["type"], 0) % 2)
            seen[x["type"]] = seen.get(x["type"], 0) + 1
        self.prev = self.last = self.pc = self.cutm = None
        self.pool = ThreadPoolExecutor(4)
        self.GX = np.arange(W, dtype=np.float32)[None]
        self.YY = np.arange(H, dtype=np.float32)[:, None]
        j = cv2.GaussianBlur(np.random.default_rng(3).normal(0, 1, (1, W)).astype(np.float32), (0, 0), 7)[0]
        self.JAG = (j - j.min()) / np.ptp(j) * 46
        self.cutm_at = dict(self.cuts)
        self.window = {}

    # ---- 素材准备 ----
    def _hair(self, ffmpeg, matte, near):
        """眼睛到头发顶的距离：从抠像里量，按中位数取。"""
        out = []
        for k, b in enumerate(_read([ffmpeg, "-v", "error", "-i", matte, "-vf", "fps=2,scale=270:480", "-f", "rawvideo", "-pix_fmt", "gray", "-"], 270 * 480)):
            f = near(k / 2 + .25)
            if f:
                m = b.reshape(480, 270)[:, int(max(0, f["x0"]) / 4):int(min(W, f["x1"]) / 4) + 1]
                r = np.where((m > 128).mean(1) > .22)[0]
                if len(r):
                    out.append(f["eyes"] - r[0] * 4)
        return float(np.median(out)) if out else 385.0

    def _top(self, mo, t):
        i = min(len(mo.M) - 1, max(0, round(t * FPS)))
        M = mo.M[i]
        return float(M[1, 1] * (mo.eye[i][1] - mo.hair) + M[1, 2])

    def _fit_word(self, w, mo, sec, item=None):
        """身后大字：横向尽量撑满，下沿被头发压住一点点；头顶放不下返回 None。"""
        t0 = item["s"] if item else sec["s"]
        t1 = item["e"] if item else min(sec["e"], sec["s"] + 2.5)
        top = min(self._top(mo, t) for t in np.linspace(t0 + (.3 if sec["type"] != "turn" else 0), max(t0 + .35, t1 - .2), 6))
        st = 1.2 if len(w) < 5 else 1.42
        L = self.A.word(w, 330, self.A.YEL, stretch=st, stroke=8)
        r = min(1, 1000 / L.shape[1], (top - 118) / .78 / L.shape[0])
        if r * 330 * st < 170:
            return None
        L = self.A.resize(L, r)
        rot = -3 if sec["type"] != "turn" else -4
        return L, 540, top + .22 * L.shape[0] - L.shape[0] / 2, rot

    def _front(self):
        A, out, sc = self.A, [], self.scenes
        if sc[0]["words"]:
            top = min(self._top(self.mo, t) for t in np.linspace(0, max(.1, sc[0]["e"] - .3), 6))
            L = A.bubble(sc[0]["words"][0])
            r = min(1, (top + 10 - 96) / (L.shape[0] - 80))
            if r > .5:
                L = A.resize(L, r)
                out.append((0, sc[0]["e"] if len(sc) > 1 else 1e9, L, 545, 96 + (L.shape[0] - 80 * r) / 2, -3, "none", "top" if len(sc) > 1 and sc[1]["type"] != "turn" else ""))
        alt = 0
        for k, x in enumerate(sc):
            if x["type"] == "paper":
                nx = sc[k + 1] if k + 1 < len(sc) else None
                e, bye = (1e9, "") if nx is None else (nx["s"], "") if nx["type"] == "turn" else (nx["s"] + SLIDE, "under")
                out.append((x["s"], e, A.strip(alt % 2), 540, 1925, -2, "board" if k else "none", bye))
                alt += 1
        for q in self.L["stickers"]:
            L = A.make(q["kind"])
            lim = (300, 300) if q["side"] else (400, 250)
            r = min(LOW.get(q["kind"], 1), lim[0] / (L.shape[1] - 80), lim[1] / (L.shape[0] - 80), 1)
            L = A.resize(L, r)
            x, y = q["x"], q["y"]
            if q["side"] and self._hits_face(L, x, y, q):
                continue
            hw = L.shape[1] / 2 - 40 * r
            x = min(max(x, 48 + hw), W - 48 - hw)
            out.append((q["s"], 1e9 if q["e"] >= self.dur - .01 else q["e"], L, x, y, q["rot"], q["how"], q["out"]))
        return out

    def _hits_face(self, L, x, y, q):
        """脸部禁区：发际线到嘴，左右含整张脸。"""
        for t in np.linspace(q["s"], q["e"], 8):
            i = min(len(self.mo.M) - 1, round(t * FPS))
            M, (fx, fy) = self.mo.M[i], self.mo.eye[i]
            z, r = M[0, 0], 200 / self.mo.norm
            cx, cy = M @ np.array([fx, fy, 1])
            if abs(x - cx) < L.shape[1] / 2 - 30 + z * r and y + L.shape[0] / 2 > cy - z * 120 and y - L.shape[0] / 2 < cy + z * self.mo.chin * .8:
                return True
        return False

    def _rows(self):
        A, out = self.A, []
        for r in self.L["rows"]:
            row, text = r["row"], r["text"]
            hl = r["hl"] or ""
            col = [A.WHT] * len(text)
            full = text.find(hl) if hl else -1
            if full < 0 and hl:                       # 重点词跨了两行：各行标各自那半截
                y = max((hl[i:j] for i in range(len(hl)) for j in range(i + 2, len(hl) + 1) if text.startswith(hl[i:j]) or text.endswith(hl[i:j])), key=len, default="")
                hl, full = y, text.find(y) if y else -1
            if full >= 0:
                col[full:full + len(hl)] = [A.YEL] * len(hl)
            k = float(self.R.subtitle_scale(self.plan, *r["sub"]))
            big = row < 3
            size = {0: 92, 1: 122, 2: 112, 3: 62, 4: 62, 5: 70}[row] * min(k, (1.15 if r["pair"] else 1.35) if big else 1.6)
            L = A.word(text, size, col, slant=.06 if big else 0, stroke=9 if big else 5, off=(5, 7) if big else (2, 3))
            L = A.resize(L, min(1, (800 if row != 2 else 940) / L.shape[1]))
            hw = L.shape[1] / 2
            cx = [90 + hw, 990 - hw, W / 2, min(300 + hw, 1010 - hw), max(780 - hw, 70 + hw), W / 2][row]
            cy = [1266, 1408, 1320, 1340, 1424, 1370][row]
            out.append((r["s"], r["e"], L, cx, cy, r["cut"] or r["e"] >= self.dur - .05))
        return out

    # ---- 每帧 ----
    def _bands(self, fn):
        s = [(k * 480, (k + 1) * 480) for k in range(4)]
        list(self.pool.map(lambda b: fn(slice(*b)), s))

    def _draw(self, f, it, t, boff):
        s, e, L, x, y, rot, how, bye = it
        if not s <= t < e:
            return
        p, sc, dx, dy, op, side = (t - s) / .28, 1, 0, 0, 1, -1 if x < 540 else 1
        if how == "pop":
            sc = max(.02, back(p))
        elif how == "up":
            dy = 230 * (1 - ease(p))
            op = min(1, p * 2.5)
        elif how == "side":
            dx = side * 520 * (1 - ease(p))
        elif how == "stamp":
            sc = 1 + .9 * (1 - ease(p * 1.6))
            op = min(1, p * 3)
        elif how == "punch":
            sc = 1 + .16 * (1 - ease(p))
        elif how == "board":
            dy = boff if t < s + SLIDE else 0
        if how in ("pop", "side", "stamp") and p > 1:
            rot += .5 * (1 if int((t - s) * 3) % 2 else -1)
        q = (t - (e - .20)) / .20 if bye else 0
        if q > 0:
            q = min(1, q) ** 2
            if bye == "up":
                dy += 260 * q
                op *= 1 - q
            elif bye == "top":
                dy -= 560 * q
            elif bye == "under":
                dy += 260 * q
            elif bye == "side":
                dx += side * 620 * q
            elif bye == "pop":
                sc *= max(.02, 1 - q)
        self.A.blit(f, L, self.A.mat(L, x + dx, y + dy, sc, rot), op)

    def _flow(self, a, b):
        k = 3
        g = [cv2.GaussianBlur(cv2.resize(cv2.cvtColor(x, cv2.COLOR_RGB2GRAY), (W // k, H // k), interpolation=cv2.INTER_AREA), (0, 0), 1) for x in (a, b)]
        d = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        d.setFinestScale(1)
        return cv2.resize(cv2.GaussianBlur(d.calc(g[0], g[1], None), (0, 0), 3), (W, H)) * k

    def _morph(self, fb, ab, w):
        """剪口前最后一帧 → 剪口后当前帧，沿光流走 w，遮住表情和手的突变。"""
        fa, aa = self.last
        ga, gb = [(x * y[..., None] + 128 * (1 - y[..., None])).astype(np.uint8) for x, y in ((fa, aa), (fb, ab))]
        u, v = self._flow(ga, gb), self._flow(gb, ga)
        gx, gy = np.broadcast_to(self.GX, (H, W)), np.broadcast_to(self.YY, (H, W))

        def go(x, f, k):
            return cv2.remap(x, gx - k * f[..., 0], gy - k * f[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        m = float(io((w - .25) / .5))
        return cv2.addWeighted(go(fa, u, w), 1 - m, go(fb, v, 1 - w), m, 0), go(aa, u, w) * np.float32(1 - m) + go(ab, v, 1 - w) * np.float32(m)

    def _poly(self, c):
        a = np.float32([[0, 0], [1080, 0], [1080, 1230], [1080, 2200], [0, 2200], [0, 1230]])
        b = np.float32([[60, 0], [1010, 0], [1040, 1230], [1070, 2200], [10, 2200], [30, 1230]])
        m = np.zeros((H + self.PAD, W), np.float32)
        if c <= 0:
            return m + 1
        cv2.fillPoly(m, [np.int32(np.round(a * (1 - c) + b * c))], 1.)
        return cv2.GaussianBlur(m, (0, 0), 1.2)

    def _outline(self, a):
        """剪纸白边（半分辨率算）：去发丝、外扩、磨圆，填掉一闪而过的小洞。"""
        EL = self.A.EL
        m = cv2.GaussianBlur(cv2.resize(a, (W // 2, H // 2), interpolation=cv2.INTER_AREA), (0, 0), 1.5)
        m = (m > .45).astype(np.uint8)
        m = cv2.morphologyEx(cv2.morphologyEx(m, cv2.MORPH_OPEN, EL(2)), cv2.MORPH_CLOSE, EL(8))
        n, lb, st, _ = cv2.connectedComponentsWithStats(m)
        if n > 2:
            m = np.isin(lb, [i for i in range(1, n) if st[i, 4] > 2250]).astype(np.uint8)
        m = cv2.dilate(m, EL(7))
        n, lb, st, _ = cv2.connectedComponentsWithStats(1 - m)
        for i in range(1, n):
            if st[i, 4] < 1250:
                m[lb == i] = 1
        m = cv2.resize(cv2.GaussianBlur(m.astype(np.float32), (0, 0), 3), (W, H), interpolation=cv2.INTER_LINEAR)
        return np.clip((m - .5) * 5 + .5, 0, 1)

    def _window(self, kind, alt, grow=0.0):
        """相框允许人物出现的范围；转折前人从相框里走出来，范围跟着张开。"""
        key = (kind, alt)
        if grow <= 0 and key in self.window:
            return self.window[key]
        x0, y0, x1, y1, r = self.A.WINDOW[kind]
        box = (x0 - 220 * grow, y0, x1 + 220 * grow, y1 + 460 * grow)
        m = self.A.rrect(*box, r) if kind == "grid" else self.A.poly_mask(self.A.quad(*box, r if alt else -r))
        m = self.A.upward(m, 720)
        if grow <= 0:
            self.window[key] = m
        return m

    def frame(self, fg, a, t):
        """fg: uint8 RGB；a: float32 抠像。返回 uint8 RGB。"""
        A, i = self.A, int(round(t * FPS))
        i = min(i, len(self.mo.M) - 1)
        t = i / FPS + 1e-6
        M = self.mo.M[i]
        cut = self.cutm_at.get(i)
        if cut is not None and self.prev is not None:
            C = np.float32(cut)
            self.prev = cv2.warpAffine(self.prev, C, (W, H), borderMode=cv2.BORDER_REPLICATE)
            fa, aa = [cv2.warpAffine(x, C, (W, H), borderMode=cv2.BORDER_REPLICATE) for x in self.raw]
            m = cv2.resize(np.minimum(aa, a), (270, 480), interpolation=cv2.INTER_AREA)
            q = [cv2.GaussianBlur(cv2.resize(cv2.cvtColor(x, cv2.COLOR_RGB2GRAY), (270, 480), interpolation=cv2.INTER_AREA).astype(np.float32), (0, 0), 2) for x in (fa, fg)]
            ok = (np.abs(q[0] - q[1]) * m).sum() / max(1, m.sum()) < 24      # 差得太多时光流会糊，直接接
            self.last, self.cut_i = (fa, aa) if ok else None, i
        self.raw = (fg, a)
        o = fg
        if self.last is not None:
            k = i - self.cut_i
            if 0 <= k < self.MORPH:
                fg, a = self._morph(fg, a, float(io((k + 1) / (self.MORPH + 1))))
                o = fg
            else:
                self.last = None
        sa = a if self.prev is None else .55 * a + .45 * self.prev
        self.prev = sa
        sc = self.scenes
        k = max(j for j in range(len(sc)) if j == 0 or t >= sc[j]["s"])
        S, nx = sc[k], sc[k + 1] if k + 1 < len(sc) else None
        T, kind = S["s"], S["type"]
        p = 1.0 if k == 0 or kind == "turn" else io((t - T) / SLIDE)
        off = H * (1 - p)
        # g：1=剪纸拼贴（白边、投影），0=普通真实画面；进出各 0.45 秒
        g, ton = 1.0, 0.0
        if kind in PLAIN:
            w = next((b for b in self.L["big"] if b["sec"] == k), None)
            t0 = T + .2 if kind == "rest" else max(T + .65, (w["e"] - .17) if w else 0)
            g = 1 - io((t - t0) / .45)
            ton = g if kind == "turn" else 0.0
            if nx and nx["type"] not in PLAIN and nx["s"] - .45 > t0 + .3:
                g = max(g, io((t - nx["s"] + .45) / .45))
        z = float(np.hypot(M[0, 0], M[1, 0]))
        inset = max(M[0, 2], W - (z * W + M[0, 2]))
        c = round(io(inset / 26), 3)                 # 原片左右边露进画面时，把肩膀斜着剪开，不留直边
        if c != self.pc:
            self.cutm, self.pc = self._poly(c), c
        ap, sp = [cv2.copyMakeBorder(x, 0, self.PAD, 0, 0, cv2.BORDER_REPLICATE) * self.cutm for x in (a, sa)]
        P = cv2.warpAffine(fg, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        A0 = cv2.warpAffine(ap, M, (W, H), flags=cv2.INTER_LINEAR)

        def board(j):
            b = sc[j]
            if b["type"] in PLAIN:
                q = cv2.warpAffine(o, M, (W, H), borderMode=cv2.BORDER_REFLECT)
                if ton > 0 and j == k:
                    lum = cv2.GaussianBlur(cv2.resize(cv2.cvtColor(q, cv2.COLOR_RGB2GRAY), (W // 4, H // 4), interpolation=cv2.INTER_AREA), (0, 0), 1.8)
                    lut = np.arange(256, dtype=np.float32)[:, None] / 255
                    lut = (np.float32([30, 36, 84]) * (1 - lut) + np.float32([150, 172, 226]) * lut + .5).astype(np.uint8)
                    q = cv2.addWeighted(q, 1 - ton, lut[cv2.resize(lum, (W, H))], ton, 0)
                return q, None
            grow = io((t - nx["s"] + .45) / .45) if j == k and nx and nx["type"] == "turn" else 0.0
            return A.board(b["type"], self.alt[j]), self._window(b["type"], self.alt[j], grow) if b["type"] in A.WINDOW else None

        if p >= 1:
            bg, clip = board(k)
            f = bg.copy()
        else:
            (b0, c0), (b1, c1) = board(k - 1), board(k)
            y0 = int(round(off))
            lim = min(1, off / 120)
            jag = (self.JAG * lim)[None]
            nb = np.empty_like(b1)
            nb[y0:] = b1[:H - y0]
            nb[:y0] = b1[0]
            f = np.empty_like(b1)
            m = np.empty((H, W), np.float32)

            def mix(r):
                d = self.YY[r] - y0 - jag
                m[r] = _clip(d)
                rim, shd = _clip(d + 9), _clip(1 - np.abs(np.minimum(self.YY[r] - y0, 0)) / 60) * .35 * lim
                e = m[r][..., None]
                v = b0[r] * ((1 - shd) * (1 - rim))[..., None] + (250 * rim)[..., None]
                f[r] = (v * (1 - e) + nb[r] * e + .5).astype(np.uint8)
            self._bands(mix)
            one = np.ones((H, W), np.float32)
            cc = one.copy()
            if c1 is not None:       # 相框还没升到位：身体两侧斜着收到相框内宽，底板刚露头时先不露身体
                c1 = c1.copy()
                xs = np.where(c1[721] > .5)[0]
                q = np.linspace(0, 1, 721, dtype=np.float32)[:, None]
                c1[:721] = _clip(self.GX - (80 * (1 - q) + xs[0] * q) + .5) * _clip((1000 * (1 - q) + xs[-1] * q) - self.GX + .5)
                cc[y0:] = c1[:H - y0] * _clip((y0 + io((1800 - y0) / 500) * (H - y0) - self.YY[y0:]) / 2)
            clip = (one if c0 is None else c0) * (1 - m) + cc * m
        for it in self.items_big:
            self._draw(f, it, t, off)
        if g <= 0 and p >= 1:         # 完全是真实画面：人就在原位，不用再抠
            for it in self.items_big:
                if it[0] <= t < it[1]:
                    f[:] = cv2.blendLinear(f, P, 1 - A0, A0)
        else:
            O = self._outline(cv2.warpAffine(sp, M, (W, H), flags=cv2.INTER_LINEAR))
            lum = cv2.cvtColor(P, cv2.COLOR_RGB2GRAY).astype(np.float32)
            core = cv2.erode((A0 > .97).astype(np.uint8), A.EL(4)).astype(np.float32)
            core = cv2.GaussianBlur(core, (0, 0), 2)
            ey = M[1] @ np.array([*self.mo.eye[i], 1])
            low = cv2.resize(cv2.warpAffine(O, np.float32([[1, 0, 12], [0, 1, 14]]), (W, H)), (W // 4, H // 4), interpolation=cv2.INTER_AREA)
            sh = cv2.resize(cv2.GaussianBlur(low, (0, 0), 3.5), (W, H))

            def comp(r):
                a0, o1 = A0[r], O[r]
                soft = _clip((a0 - .08) / .84)
                rim = (1 - core[r]) * _clip((ey + 40 - self.YY[r]) / 60)     # 头发边缘的亮背景残留
                q = soft * (1 - _clip((lum[r] - 62) / 70) * _clip((.97 - a0) * 4) * rim)
                s = sh[r] * .42
                if clip is not None:
                    o1, q, s = o1 * clip[r], q * clip[r], s * clip[r]
                q = q * o1
                base, per = f[r].astype(np.float32), P[r].astype(np.float32)
                v = base * ((1 - s) * (1 - o1) * (1 - q))[..., None] + (253 * o1 * (1 - q))[..., None] + per * q[..., None]
                if g < 1:
                    q = soft[..., None]
                    v = (base * (1 - q) + per * q) * (1 - g) + v * g
                f[r] = _clip(v + .5, 0, 255).astype(np.uint8)
            self._bands(comp)
        for it in self.front:
            self._draw(f, it, t, off)
        for s, e, L, cx, cy, hard in self.rows:
            if s <= t < e:
                q = ease((t - s) / .18)
                A.blit(f, L, A.mat(L, cx, cy + 26 * (1 - q), .9 + .1 * q), q * (1 if hard else min(1, (e - t) / .10)))
        d = i - round(T * FPS)
        if kind == "turn" and 0 <= d < 3:
            f = cv2.addWeighted(f, 1 - FLASH[d], np.full_like(f, 255), FLASH[d], 0)
        return f
