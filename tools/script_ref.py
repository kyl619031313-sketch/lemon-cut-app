"""原文案参考（2026-11-16 用户："在工具里把我原本的文案加进去作为参考让ai理解我的表达从而更好地修改我的字幕，以及知道哪里是重复说的"）。

文案只当参考，不改用户实际说的话：
- 识别前：从文案里挑专有词，给识别模型当提示（words）；
- 剪辑决定：文案一起给写字幕的模型看，只用来改识别错字、判断重说（task_section）；
- 剪完：字幕和文案逐字对齐，**读音一样（或很近）、字数一样**的地方按文案改字（"陶吉"→"淘集"、"最性"→"最信"），
  字数不一样的不自动改，写成"文案里是……"给用户核对（correct）；
- 复核：读音一样就算对上，不再因为识别把"信"听成"性"就说字幕错了（same_sound）；
- 量准确度：字幕和文案差多少字、其中多少是读音一样的错字（report）。
临场换了说法、文案里没有的话：字幕照说的写，不删、不补。

文案放在工程目录的 文案.txt（导入时贴的，或者之后放进去）。"标题：""标签：""置顶评论："开头的行不是口播，不参与对齐。
用法：python script_ref.py report 工程目录        （字幕 subs.json 和文案的差异）
"""
import difflib
import json
import os
import re
import sys

FILE = "文案.txt"
META = ("标题", "标签", "置顶评论", "话题", "封面", "简介")
_NUM = re.compile(r"[0-9零〇一二两三四五六七八九十百千万]+")
_HAN = re.compile(r"[一-鿿]")


def load(wd):
    p = os.path.join(wd, FILE)
    return open(p, encoding="utf-8").read() if wd and os.path.exists(p) else ""


def spoken(text):
    """去掉不是口播的行（标题、标签、置顶评论……）。"""
    keep = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or any(s.startswith(m + "：") or s.startswith(m + ":") for m in META) or s.startswith("#"):
            continue
        keep.append(s)
    return "\n".join(keep)


def norm(t):
    """只留汉字、字母、数字（标点、空格、换行符"|"都不比）。"""
    return "".join(ch for ch in (t or "") if ch.isalnum())


# ---------------------------------------------------------------- 读音
_SYL = {}


def _fuzzy(py):
    """把常见的听错合并：平翘舌、n/l、前后鼻音。"""
    py = re.sub(r"^(zh|ch|sh)", lambda m: m.group(1)[0], py)
    py = re.sub(r"^n(?=[aeiou])", "l", py)
    return re.sub(r"(in|en|an)g$", r"\1", py)


def syl(ch):
    """一个字所有可能的读音（多音字都算），去掉声调、合并常见听错。"""
    if ch not in _SYL:
        if _HAN.match(ch):
            from pypinyin import Style, pinyin
            _SYL[ch] = {_fuzzy(p) for p in pinyin(ch, style=Style.NORMAL, heteronym=True)[0]}
        else:
            _SYL[ch] = {ch.lower()}
    return _SYL[ch]


def same_sound(a, b):
    return a == b or bool(syl(a) & syl(b))


_KEY = {}


def key(ch):
    """复核比对用：一个字按最常用的读音（合并常见听错）。读音一样的字 key 一样。"""
    if ch not in _KEY:
        if _HAN.match(ch):
            from pypinyin import Style, lazy_pinyin
            _KEY[ch] = _fuzzy(lazy_pinyin(ch, style=Style.NORMAL)[0])
        else:
            _KEY[ch] = ch.lower()
    return _KEY[ch]


# ---------------------------------------------------------------- 词
def words(wd, top=24):
    """文案里的专有词（给识别模型当提示）：jieba 关键词 + 字母数字词，最多 top 个。"""
    text = spoken(load(wd))
    if not text:
        return ""
    import jieba.analyse
    out = []
    for w in re.findall(r"[A-Za-z0-9Ѐ-ӿ]{2,}", text) + jieba.analyse.extract_tags(text, topK=top * 2):
        if len(w) >= 2 and w not in out:
            out.append(w)
    return "、".join(out[:top])


def task_section(wd):
    """给写字幕的模型看的文案段落（剪辑任务单里用）。"""
    text = spoken(load(wd))
    if not text:
        return ""
    return ("## 参考文案（用户提供的原稿。只用来改识别错的字、判断哪段是说了两遍的重说；"
            "用户临场换了说法就照说的写，文案里有、用户没说的话不要补）\n" + text + "\n")


# ---------------------------------------------------------------- 对齐和改字
def correct(texts, script):
    """texts：按顺序的字幕（可以带 "|"）。和文案逐字对齐：
    读音一样、字数一样（≤ 6 个字）的地方按文案改；字数不一样的只给建议。
    返回 (新字幕列表, 改了的 [(第几条, 原来, 改成)], 建议 [(第几条, 听到的, 文案里是)])。"""
    script = norm(spoken(script))
    if not script:
        return list(texts), [], []
    pos = [(k, j) for k, t in enumerate(texts) for j, ch in enumerate(t) if ch.isalnum()]
    a = "".join(texts[k][j] for k, j in pos)
    out = [list(t) for t in texts]
    fixed, hints = [], []
    for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, a, script, autojunk=False).get_opcodes():
        if op != "replace":
            continue
        seg, ref = a[a0:a1], script[b0:b1]
        k0 = pos[a0][0]
        # 字数不一样、但短的那截和文案开头（或结尾）读音逐字一样：只改这几个字（字幕停在文案中间、少念了后面几句时会这样）
        
        if len(seg) <= 6 and len(ref) - len(seg) > 2:
            for cand in (ref[:len(seg)], ref[-len(seg):]):
                if cand != seg and all(same_sound(x, y) for x, y in zip(seg, cand)):
                    ref = cand
                    break
        if len(seg) == len(ref) <= 6 and all(same_sound(x, y) for x, y in zip(seg, ref)):
            for x in range(a1 - a0):
                k, j = pos[a0 + x]
                out[k][j] = ref[x]
            fixed.append((k0, seg, ref))
        elif _NUM.fullmatch(seg) and _NUM.fullmatch(ref):
            continue   # "50" 和 "五十"：只是数字写法不同
        elif (len(seg) == len(ref) <= 4 or
              max(len(seg), len(ref)) <= 6 and sum(1 for x in seg if any(same_sound(x, y) for y in ref)) >= max(1, len(seg) // 2)):
            hints.append((k0, seg, ref))
    return ["".join(t) for t in out], fixed, hints


def _add_fix(k, note):
    k["fix"] = (k.get("fix", "") + "｜" if k.get("fix") else "") + note


def _add_unc(k, note):
    if note in k.get("uncertain", ""):
        return False
    k["uncertain"] = (k.get("uncertain", "") + "；" if k.get("uncertain") else "") + note
    return True


def fix_edit(edit, wd):
    """剪辑决定写好之后改字（直接改 edit）：先按这个客户的专名纠错表（登记过的错误写法），再按参考文案
    （读音一样、字数一样的），最后按客户词库比读音（读音一样、又不是常用词的直接改，见 glossary.sound_fix；
    文案里原样有的字不动——那是真的这么说的）；对不上又拿不准的写进 uncertain。
    返回 (字幕字改了没有, edit 有没有变, 按文案改了几处, 和文案不一样交给用户核对几处)。
    llm_decide 复核前调用（第一次剪就是改好的字），流水线里再兜一层。"""
    import glossary
    text_changed = noted = False
    for k in edit["keep"]:
        new = glossary.apply(k["text"], wd)
        if new != k["text"]:
            _add_fix(k, f"专名纠错表：{k['text']} → {new}")
            k["text"], text_changed = new, True
    script = load(wd)
    nf = nh = 0
    if script:
        new, fixed, hints = correct([k["text"] for k in edit["keep"]], script)
        for n, old, ref in fixed:
            _add_fix(edit["keep"][n], f"按文案：{old} → {ref}")
        for n, heard, ref in hints:
            noted = _add_unc(edit["keep"][n], f"文案里是「{ref}」，听到的是「{heard}」") or noted
        for k, t in zip(edit["keep"], new):
            if t != k["text"]:
                k["text"], text_changed = t, True
        nf, nh = len(fixed), len(hints)
    
    new, fixed, hints = glossary.sound_fix([k["text"] for k in edit["keep"]], wd, protect=norm(spoken(script)))
    for n, old, term in fixed:
        _add_fix(edit["keep"][n], f"专名或领域词（读音一样）：{old} → {term}")
    for n, heard, term, why in hints:
        noted = _add_unc(edit["keep"][n], f"专名或领域词里有「{term}」，这里是「{heard}」（{why}）") or noted
    for k, t in zip(edit["keep"], new):
        if t != k["text"]:
            k["text"], text_changed = t, True
    return text_changed, text_changed or noted, nf, nh


def report(subs_text, script):
    """字幕和文案差多少字：总差异（含临场换说法）和其中读音一样的错字。"""
    a, b = norm(subs_text), norm(spoken(script))
    if not b:
        return None
    diff = homo = 0
    for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        diff += max(a1 - a0, b1 - b0)
        if op == "replace" and a1 - a0 == b1 - b0:
            homo += sum(1 for x, y in zip(a[a0:a1], b[b0:b1]) if same_sound(x, y))
    return {"字幕字数": len(a), "文案字数": len(b), "不一致的字": diff, "其中读音一样的错字": homo,
            "不一致率": round(diff / max(1, len(b)), 3)}


def main():
    if len(sys.argv) < 3 or sys.argv[1] != "report":
        sys.exit(__doc__)
    wd = sys.argv[2]
    subs = json.load(open(os.path.join(wd, "subs.json"), encoding="utf-8"))
    r = report("".join(s["text"] for s in subs), load(wd))
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False) if r else "这个工程没有文案.txt")


if __name__ == "__main__":
    main()
