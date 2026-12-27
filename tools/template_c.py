"""模板 C（金字错落）：
- 竖屏 9:16，人物全程完整（不缩放、不分屏、不圆窗、不卡片）。
- 胸前字幕：思源宋体（NotoSerifSC-Variable.ttf，OFL 1.1），同屏小字 94 Bold、单独引子 118 Bold、大字 148 Black、单一金色。
- 出字密度规则：
  1) 大字保持原字号（148）、原词句（不压缩关键词、不删虚词）、原两行错位排版。
  2) 任何时刻画面主字幕严格最多 2 行：
     - 本身是「1 行小字 + 1 行大字」的句子，保留原两行错位排版（共 2 行）。
     - 会产生 3 行以上的长句或「问句引子 + 大字句」（如「为什么？因为」+「很多低价 / 的包税」），
       将引子句与大字分时出场、不同屏：先出引子小字，退场后再出最多 2 行大字。
     - 严格单组主字幕，前一句退场后下一句再进（零重叠）。
  3) 胸前出现两行大字（148 + 148）时，身后金色标题必须隐藏：在两行大字出场前淡完，绝不半透明叠着。
  4) 两行前景字幕硬规则：任何两行前景字幕必须左右错落（上行偏左、下行偏右），不允许居中堆叠或同侧对齐。
  5) 无标点与单行居中硬规则：字幕一律不带标点，分句以换行呈现（两行左右错落，三句以上或太长就分屏先后出）；数字、单位和英文里的符号（3.5、1,000、8:30、3-5、50%、T-shirt）不算标点，保留；画面只有一行字幕时必须水平居中，不得偏在一侧角落。
- 人身后大字：马善政楷书（MaShanZheng-Regular.ttf，OFL 1.1），每次总共 <= 5 字，只能横向一行（放不下自动缩字号，不换行、不出画），相邻进场样式不重复（rise / push / fade 轮换），慢进场，自动避开头发。
"""
import os
import re
import unicodedata
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SONG = os.path.join(ROOT, "fonts", "NotoSerifSC-Variable.ttf")
MSZ = os.path.join(ROOT, "fonts", "MaShanZheng-Regular.ttf")

# 版式网格（12-25 打磨）：一切以「一个大字宽 = 148」为单位，6 个大字正好占满左右 96 的安全区。
SUB_SMALL_SIZE = 94    # 与大字同屏的小字行
SUB_LEAD_SIZE = 118    # 单独成屏的引子（没有大字陪衬，用中号，避免偏小偏挤）
SUB_BIG_SIZE = 148     
SAFE = 96              # 左右安全边距
SAFE_MIN = 56          # 两行都接近满宽时，为保住错落允许放宽到的最小边距
STEP = SUB_BIG_SIZE    # 错落幅度：整整错开一个大字
STEP_MIN = 72          # 错落最少也要有半个大字
AXIS = 1385            # 所有字幕围绕同一条水平轴，换句时不上下跳
ROWS_BIG = (AXIS - 88, AXIS + 88)     # 大字 + 大字
ROWS_MIX = (AXIS - 82, AXIS + 62)     # 小字 + 大字（小字贴近大字，读成一组）
ROWS_LEAD = (AXIS - 74, AXIS + 74)    # 引子 + 引子
WHITE = (255, 255, 255)
ROW_MAX = 10           # 小字一行最多字数，再长就分屏
GOLD = (250, 200, 92)          # 前景重点词：比 v4 亮、饱和，在浅色衣服上与白字拉开
GOLD_BIG = (224, 172, 76)      # 身后大字：比 v4 深，在白墙和浅色背景上站得住
BIG_ALPHA = 1.0

_QUESTION_LEADS = ("为什么", "怎么办", "怎么回事")
_CONN_PREFIX = ("因为", "所以", "但是", "而且", "其实", "就是")


def _art(parts, size, face=None, font_path=SONG, shadow=200, blur=7, pad=50, Layer=None, gold=GOLD):
    font = ImageFont.truetype(font_path, size)
    if face:
        font.set_variation_by_name(face)
    text = "".join(p for p, _ in parts)
    bbox = font.getbbox(text)
    tw = max(int(font.getlength(text)), bbox[2] - bbox[0])
    th = max(int(size * 1.45), bbox[3] - bbox[1] + 20)
    w, h = tw + pad * 2, th + pad * 2
    ox = pad - min(0, bbox[0])
    oy = pad - min(0, bbox[1])
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sh = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(sh).text((ox, oy + 5), text, font=font, fill=(20, 14, 6, shadow))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(blur)))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(2)))
    d, x = ImageDraw.Draw(img), ox
    for p, is_gold in parts:
        d.text((x, oy), p, font=font, fill=(gold if is_gold else WHITE) + (255,))
        x += font.getlength(p)
    lay = Layer(img)
    lay.em_cy = oy + font.getmetrics()[0] - 0.38 * size   # 字框中线：按它对齐，「一」「的」等扁字不会让整行上下漂
    return lay


_NO_BREAK = set("\"'`´^¨·‧∙･・*#\\_<>")      # 去掉但不断句（引号、书名号、括号按字符类别判断）
_EXTRA_MARKS = set("~|<>⋯∶−")                       # Unicode 归在「数学符号」里、实际当标点用的
_DASHES = set("-‐‑‒–—―−")
_CN_NUM = set("一二两三四五六七八九十百千万亿半几")
_BREAK = "\n"
_TOKEN_RE = re.compile(r"[A-Za-z0-9０-９]+(?:[.,:/~'_&@*·-][A-Za-z0-9０-９]+)*[%‰]?")


def _keep_mark(text, i, c):
    """数字、单位、英文里的符号不是标点：返回要显示的写法；真标点返回空串。c 是 text[i] 的常规写法。"""
    p = unicodedata.normalize("NFKC", text[i - 1])[-1:] if i else ""
    q = unicodedata.normalize("NFKC", text[i + 1])[:1] if i + 1 < len(text) else ""
    word = lambda x: x.isascii() and x.isalnum()
    num = lambda x: x.isascii() and x.isdigit()
    if c in "%‰&@":
        return c
    if c in _DASHES or c == "~":
        if c in "-‐‑" and word(p) and word(q):
            return "-"
        head = unicodedata.normalize("NFKC", text[:i])
        if num(q) and re.search(r"\d[%‰℃°A-Za-z万千百亿元块天年月日号点度个]{0,2}$", head):
            return "~" if c == "~" else "-"                    # 3-5 天、10%~20%、3元—5元
        if p in _CN_NUM and q in _CN_NUM:
            return "~" if c == "~" else "-"                    # 三-五天
        return "-" if c in "-−" and num(q) and not word(p) and (not p or "\u4e00" <= p <= "\u9fff") else ""   # 负数
    if c == "." or c == "_":
        return c if word(p) and word(q) else ""
    if c == ",":     # 只认千分位；中文全角逗号两边都是数字时是「200，300」这种分句
        ok = text[i] == "," and re.search(r"(?<![\d.,])[1-9]\d{0,2}(,\d{3})*$", text[:i]) and re.match(r"\d{3}(?!\d)", text[i + 1:])
        return c if ok else ""
    if c in ":∶*·":
        return (":" if c == "∶" else c) if num(p) and num(q) else ""
    if c == "/":
        price = re.search(r"\d[万千百亿]?[元块角分]$", unicodedata.normalize("NFKC", text[:i]))      # 5元/公斤
        return c if (p + q).isalnum() and p and q and (word(p) or word(q) or price) else ""
    if c == "#":
        return c if word(p) or word(q) else ""
    if c in "'’":
        return "'" if word(p) and word(q) and not (num(p) or num(q)) else ""
    return ""


def _split_clauses(raw_text):
    """去掉所有标点（全角、半角、小写形、竖排形都算），按标点和换行断成分句。

    按 Unicode 字符类别认标点，不靠逐个列举；引号、括号、书名号、间隔号只去掉，不断句。
    """
    text, out = str(raw_text or "").strip(), []
    for i, ch in enumerate(text):
        if ch in "\r\n\u2028\u2029":
            out.append(_BREAK)
            continue
        cat = unicodedata.category(ch)
        if ch.isspace() or cat in ("Cf", "Cc"):
            continue
        c = unicodedata.normalize("NFKC", ch).strip()[:1] or ch
        if cat[0] != "P" and cat != "Sk" and ch not in _EXTRA_MARKS and c not in _EXTRA_MARKS:
            out.append(ch)
            continue
        keep = _keep_mark(text, i, c)
        if keep:
            out.append(keep)
        elif cat not in ("Ps", "Pe", "Pi", "Pf", "Sk") and c not in _NO_BREAK:
            out.append(_BREAK)
    return [p for p in "".join(out).split(_BREAK) if p]


def _strip_punct(text):
    """字幕一律不带标点。"""
    return "".join(_split_clauses(text))


def _safe_cut(text, cut):
    """折行不落在数字或英文单词中间（3.5% 不拆成 3. 和 5%）。"""
    for m in _TOKEN_RE.finditer(text):
        if m.start() < cut < m.end():
            near = sorted((m.start(), m.end()), key=lambda x: abs(x - cut))
            return next((x for x in near if 0 < x < len(text)), cut)
    return cut


def _stagger_x(W, w0, w1):
    """两行左右错落：上行靠左、下行靠右，两行合成一组后整组居中。

    错开一个大字宽；接近满宽时先守安全边距，再保证最少错开 STEP_MIN。
    """
    wide = max(w0, w1)
    span = max(min(wide + STEP, W - 2 * SAFE), wide + STEP_MIN)
    span = min(span, W - 2 * SAFE_MIN)
    return (W - span) / 2 + w0 / 2, (W + span) / 2 - w1 / 2


def _ink_w(lay):
    return lay.ink[2] - lay.ink[0]


def _cy(lay, cy, sc=1.0):
    """draw() 按墨迹中心定位，这里换算成按字框中线对齐。"""
    em = getattr(lay, "em_cy", None)
    return cy if em is None else cy + ((lay.ink[1] + lay.ink[3]) / 2 - em) * sc


def _lead_size(text, W):
    """单独成屏的引子用中号；字多时缩到安全区内，但不小于小字行。"""
    return max(SUB_SMALL_SIZE, min(SUB_LEAD_SIZE, int((W - 2 * SAFE) / max(1, len(text)))))


def _word_cut(text, target, lo, hi):
    """在 lo~hi 之间找离 target 最近的词边界，不把一个词拆到两行；分不出来就用 target。"""
    lo, hi = max(1, lo), min(len(text) - 1, hi)
    target = min(max(target, lo), hi)
    try:
        import jieba
        pos, cuts = 0, []
        for w in jieba.cut(text):
            pos += len(w)
            if lo <= pos <= hi and text[pos] not in "的了吗呢吧啊":
                cuts.append(pos)
    except Exception:
        cuts = []
    return _safe_cut(text, min(cuts, key=lambda c: (abs(c - target), -c)) if cuts else target)


def _place(lines, s, e, rows, W):
    """把 1~2 行 [(图层, 是否大字)] 放进画面：一行居中，两行错落。"""
    scs = [min(1.0, (W - 2 * SAFE_MIN) / max(1, _ink_w(l))) for l, _ in rows]
    if len(rows) == 1:
        xs, ys = [W / 2], [AXIS]
    else:
        xs = _stagger_x(W, *[_ink_w(l) * k for (l, _), k in zip(rows, scs)])
        bigs = [b for _, b in rows]
        ys = ROWS_BIG if all(bigs) else (ROWS_MIX if any(bigs) else ROWS_LEAD)
    for (lay, is_big), k, x, y in zip(rows, scs, xs, ys):
        lines.append((s, e, x, _cy(lay, y, k), lay, k, is_big))


def _clean_subs_no_overlap(subs):
    """清洗字幕（一律去标点、保留分句线索）并保证前一句退场后下一句再进（零重叠）。"""
    out = []
    for s in subs:
        raw = s.get("text", "")
        clauses = _split_clauses(raw)
        t = "".join(clauses)
        if not t:
            continue
        st, ed = float(s["s"]), float(s["e"])
        if ed <= st:
            continue
        if out and out[-1]["e"] > st:
            out[-1]["e"] = st
        out.append({"s": st, "e": ed, "text": t, "clauses": clauses})
    return [x for x in out if x["e"] > x["s"] + 0.02]


def _by_clause(sub):
    """分句处一律换行：一屏最多两句；三句以上或太长就按字数分时间、先后出场。

    时间太短分不开时退回一屏两行，在最靠中间的分句处换行，其余分句处留一个空格，不让两句粘在一起。
    """
    cl = sub["clauses"]
    if len(cl) == 1 or (len(cl) == 2 and max(map(len, cl)) <= ROW_MAX):
        return [sub]
    screens, i = [], 0
    while i < len(cl):
        n = 2 if len(cl) - i >= 2 and len(cl[i]) <= ROW_MAX and len(cl[i + 1]) <= ROW_MAX else 1
        screens.append(cl[i:i + n])
        i += n
    s, dur, total = sub["s"], sub["e"] - sub["s"], len(sub["text"])
    need = [1.0 if max(map(len, x)) > ROW_MAX else 0.6 for x in screens]
    lens = [dur * sum(map(len, x)) / total for x in screens]
    if dur < sum(need):
        cuts = [sum(map(len, cl[:k])) for k in range(1, len(cl))]
        k = min(range(len(cuts)), key=lambda j: abs(cuts[j] - total / 2)) + 1
        return [{**sub, "clauses": [" ".join(cl[:k]), " ".join(cl[k:])], "tight": True}]
    if any(a < b for a, b in zip(lens, need)):     # 先保证每屏看得清，剩下的时间再按字数分
        lens = [b + (dur - sum(need)) * sum(map(len, x)) / total for x, b in zip(screens, need)]
    out = []
    for k, (x, d) in enumerate(zip(screens, lens)):
        e = sub["e"] if k == len(screens) - 1 else s + d
        out.append({"s": s, "e": e, "text": "".join(x), "clauses": x})
        s = e
    return out


def _find_highlight(text, keywords, s, e):
    """在同时间窗内的 keywords 里找逐字出现在 text 中的高亮词。"""
    cands = []
    for kw in keywords or []:
        ks = float(kw.get("s", -1))
        ke = float(kw.get("e", ks + 1.0))
        if ke >= s - 0.3 and ks <= e + 0.3:
            for k in (kw.get("key"), kw.get("text")):
                k = _strip_punct(k) if isinstance(k, str) else ""
                if k and k in text:
                    cands.append(k)
            for part in kw.get("parts") or []:
                if isinstance(part, dict) and part.get("hl"):
                    pt = _strip_punct(part.get("text", ""))
                    if pt and pt in text:
                        cands.append(pt)
                elif isinstance(part, (list, tuple)) and len(part) >= 2 and part[1]:
                    pt = _strip_punct(part[0])
                    if pt and pt in text:
                        cands.append(pt)
    if not cands:
        return None
    cands.sort(key=lambda x: (abs(len(x) - 4), -len(x)))
    for c in cands:
        if len(c) < len(text) or len(text) <= 5:
            return c
    return cands[0]


def _make_parts(text, hl):
    if not hl or hl not in text:
        return [(text, False)]
    idx = text.index(hl)
    out = []
    if idx > 0:
        out.append((text[:idx], False))
    out.append((hl, True))
    if idx + len(hl) < len(text):
        out.append((text[idx + len(hl):], False))
    return out


def _wrap_big_line(text, hl, max_chars=6):
    """原词句自然折成最多 2 行（每行最多 max_chars 字），不删虚词。"""
    if len(text) <= max_chars:
        return [_make_parts(text, hl)]
    # 若刚好 7~8 字且中间有「的」，按「很多低价 / 的包税」自然在「的」前折行
    if len(text) <= 9 and "的" in text[2:-1]:
        cut = text.index("的", 2)
        if cut <= max_chars and len(text) - cut <= max_chars:
            p1, p2 = text[:cut], text[cut:]
            return [_make_parts(p1, hl if hl and hl in p1 else None),
                    _make_parts(p2, hl if hl and hl in p2 else None)]
    if hl and hl in text:
        idx = text.index(hl)
        end = idx + len(hl)
        if _safe_cut(text, idx) != idx or _safe_cut(text, end) != end:
            pass                       # 重点词只占数字的一部分，不能从这里折行
        elif end <= max_chars and len(text) - end <= max_chars:
            return [_make_parts(text[:end], hl), [(text[end:], False)]]
        elif idx > 0 and idx <= max_chars and len(text) - idx <= max_chars:
            return [[(text[:idx], False)], _make_parts(text[idx:], hl)]
    half = min(max_chars, max(2, (len(text) + 1) // 2))
    cut = _word_cut(text, half, max(2, len(text) - max_chars), min(max_chars, len(text) - 2))
    p1, p2 = text[:cut], text[cut:]
    return [_make_parts(p1, hl if hl and hl in p1 else None),
            _make_parts(p2, hl if hl and hl in p2 else None)]


def build_subtitles(plan, W, Layer):
    """生成互不重叠的主字幕：每条 (s, e, cx, cy, lay, scale, is_big_sub)。
    - 保持原版 94/148 字号、原词句、原两行错位排版；
    - 任何时刻画面最多 2 行：会出现 3 行的长句或「问句引子+大字」，改为分时出场（引子退场后再进两行大字）。
    """
    subs = [x for sub in _clean_subs_no_overlap(plan.get("subtitles", [])) for x in _by_clause(sub)]
    keywords = plan.get("keywords", [])
    lines = []

    def small(text, hl=None):
        return _art(_make_parts(text, hl), SUB_SMALL_SIZE, face="Bold", font_path=SONG, Layer=Layer), False

    def lead(text, size=None):
        return _art([(text, False)], size or _lead_size(text, W), face="Bold", font_path=SONG, Layer=Layer), False

    def big(parts):
        return _art(parts, SUB_BIG_SIZE, face="Black", font_path=SONG, Layer=Layer), True

    i = 0
    while i < len(subs):
        sub = subs[i]
        s, e, text = sub["s"], sub["e"], sub["text"]
        hl = _find_highlight(text, keywords, s, e)

        # 情况1：独立问句（「为什么」）紧接「因为…」长句：引子两行先出、退场，再出剩余原词句的大字
        if text in _QUESTION_LEADS and i + 1 < len(subs) and subs[i + 1]["s"] - e <= 0.35:
            nxt = subs[i + 1]
            conn = next((p for p in _CONN_PREFIX if nxt["text"].startswith(p) and len(nxt["text"]) > len(p) + 2), None)
            if conn:
                rest = nxt["text"][len(conn):]
                tail = [c for c in [nxt["clauses"][0][len(conn):], *nxt["clauses"][1:]] if c]
                two = len(tail) == 2 and max(map(len, tail)) <= 6
                lead_end = min(nxt["e"] - 0.60, nxt["s"] + max(0.35, (nxt["e"] - nxt["s"]) * 0.22))
                if (len(tail) == 1 or two) and lead_end > s + 0.30 and nxt["e"] - lead_end >= 0.55:
                    _place(lines, s, lead_end, [lead(text), lead(conn)], W)
                    hl2 = _find_highlight(rest, keywords, nxt["s"], nxt["e"])
                    _place(lines, lead_end, nxt["e"], [big(p) for p in ([_make_parts(c, hl2) for c in tail] if two else _wrap_big_line(rest, hl2)[:2])], W)
                    i += 2
                    continue
        i += 1

        # 情况1b：一条字幕由标点分成两句，拆成两行错落
        clauses = sub.get("clauses") or [text]
        if len(clauses) == 2:
            if sub.get("tight") or min(map(len, clauses)) > 6:
                _place(lines, s, e, [small(c, hl) for c in clauses], W)
            elif max(map(len, clauses)) > 6:       # 一长一短：长的小字、短的大字
                _place(lines, s, e, [small(c, hl) if len(c) > 6 else big(_make_parts(c, hl)) for c in clauses], W)
            elif clauses[0] in _QUESTION_LEADS:
                _place(lines, s, e, [lead(c, SUB_LEAD_SIZE) for c in clauses], W)
            else:
                _place(lines, s, e, [big(_make_parts(c, hl)) for c in clauses], W)
            continue

        # 情况2：短句一行居中
        if len(text) <= 6:
            _place(lines, s, e, [lead(text) if text in _QUESTION_LEADS else big(_make_parts(text, hl))], W)
            continue

        # 情况3：长句拆成「小字行 + 大字行」；大字还要折行时，小字单独先出，任何时刻不超过两行
        half = max(2, min(len(text) - 3, len(text) // 2))
        idx = text.index(hl) if hl and hl in text else -1
        cut = idx if idx >= 2 and _safe_cut(text, idx) == idx else _word_cut(text, half, max(2, len(text) - 6), min(9, len(text) - 2))
        if cut > 9:
            cut = _word_cut(text, 9, 5, 9)
        small_txt, big_txt = text[:cut], text[cut:]
        rows = [big(p) for p in _wrap_big_line(big_txt, hl)[:2]]
        if len(rows) == 1:
            _place(lines, s, e, [small(small_txt), rows[0]], W)
        else:
            dur, ratio = e - s, len(small_txt) / len(text)
            mid = s + max(0.45, min(dur - 0.55, dur * max(0.32, min(0.45, ratio))))
            _place(lines, s, mid, [lead(small_txt)], W)
            _place(lines, mid, e, rows, W)

    return lines


def build_behind(scenes, matte, W, H, R):
    """根据 scenes 里的 behind 事件构建人身后马善政楷书大字：统一横向单行（放不下缩字号、不换行、不出画），相邻动效不重复。"""
    big = []
    styles = ("rise", "push", "fade")
    max_w = W - 2 * 84  # 与前景字幕的安全区对齐（书法笔画外放，多留 12px 视觉余量）

    def gold_single_line(text, init_size):
        sz = init_size
        lay = _art([(text, True)], sz, face=None, font_path=MSZ, shadow=210, blur=12, pad=80, gold=GOLD_BIG, Layer=R.Layer)
        ink_w = lay.ink[2] - lay.ink[0]
        if ink_w > max_w:
            sz = max(96, int(sz * max_w / max(1, ink_w)))
            lay = _art([(text, True)], sz, face=None, font_path=MSZ, shadow=210, blur=12, pad=80, gold=GOLD_BIG, Layer=R.Layer)
            while (lay.ink[2] - lay.ink[0]) > max_w and sz > 80:
                sz -= 8
                lay = _art([(text, True)], sz, face=None, font_path=MSZ, shadow=210, blur=12, pad=80, gold=GOLD_BIG, Layer=R.Layer)
        return lay, sz

    for idx, sc in enumerate(scenes):
        if sc.get("type") != "behind":
            continue
        s, e = float(sc["s"]), float(sc["e"])
        words = [w for w in map(_strip_punct, sc.get("words", [])) if w]
        if not words:
            continue
        full = "".join(words)
        if len(full) > 5:
            full = _strip_punct(full[:5])

        kind = styles[idx % len(styles)]
        profs = R.matte_profiles(matte, s, e, 0.25)
        init_sz = 275 if len(full) <= 3 else (255 if len(full) == 4 else 210)
        w, used_sz = gold_single_line(full, init_sz)
        cy, info = R.place_behind(w, profs, target=0.03, top_limit=145, max_char=0.14)
        print(f"[模板C][身后大字] {full} ({kind}, 单行 sz={used_sz}) {s:.2f}-{e:.2f}s y={cy:.0f} {info}", flush=True)
        big.append((s, e, kind, [(w, W / 2, cy, 0.0)]))

    return big


def two_big_spans(lines):
    """胸前同时有两行大字的时间段。"""
    spans = [(max(a[0], b[0]), min(a[1], b[1])) for i, a in enumerate(lines) for b in lines[i + 1:] if a[6] and b[6]]
    return sorted((s, e) for s, e in spans if e > s)


def fit_title(s, e, spans):
    """身后标题避开两行大字，返回 (开始, 结束)；没有够看清的空档返回 None。

    优先保留从原进场点开始的一段（进场音效对得上），短于 0.8 秒才用后面最早的、不少于 1.2 秒的空档。
    """
    free, cur = [], s
    for a, b in spans:
        if b <= cur or a >= e:
            continue
        if a > cur:
            free.append((cur, a))
        cur = max(cur, b)
    if cur < e:
        free.append((cur, e))
    return next((x for x in free if x[1] - x[0] >= (0.8 if x[0] == s else 1.2)), None)


def prepare(plan, scenes, matte, W, H, R):
    lines = build_subtitles(plan, W, R.Layer)
    big, spans = [], two_big_spans(lines)
    for s, e, kind, parts in (build_behind(scenes, matte, W, H, R) if matte else []):
        fit = fit_title(s, e, spans)
        if fit != (s, e):
            print(f"[模板C][身后大字] {s:.2f}-{e:.2f}s 避开两行大字 -> " + (f"{fit[0]:.2f}-{fit[1]:.2f}s" if fit else "不显示"), flush=True)
        if fit:
            big.append((*fit, kind, parts))
    return lines, big


def draw_frame(f, frame_orig, a, t, big, lines, R):
    # 时间段已在 prepare() 里避开两行大字；显示时间短的，进退场按比例加快，保证中间有看清的时间
    active = [x for x in big if x[0] <= t <= x[1]]
    if active and a is not None:
        for s, e, kind, parts in active:
            fade_in, fade_out = min(0.9, (e - s) * 0.45), min(0.6, (e - s) * 0.22)
            for lay, cx, cy, delay in parts:
                p = min(1.0, max(0.0, (t - s - delay) / fade_in))
                op = BIG_ALPHA * p * min(1.0, (e - t) / fade_out)
                q = R.ease_out(p)
                dx = 130 * (1 - q) if kind == "push" else 0
                dy = 60 * (1 - q) if kind == "rise" else 0
                R.draw(f, lay, cx + dx, cy + dy, opacity=op, scale=0.96 + 0.04 * q if kind == "fade" else 1.0)
        a3 = a[..., None] if a.ndim == 2 else a
        f[:] = f * (1.0 - a3) + frame_orig * a3

    for s, e, cx, cy, lay, sc, _ in lines:
        if s <= t < e:
            k = min(1.0, (t - s) / 0.25)
            R.draw(f, lay, cx, cy + 14 * (1 - R.ease_out(k)), scale=sc, opacity=k)
