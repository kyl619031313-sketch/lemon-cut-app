"""客户的专名纠错表（客户词库）：识别常错、这个客户纠正过的专有名词和易混字。

**只对本客户的项目生效**：项目目录的 project.json 写 "client": "客户名"，表在 clients/客户名/专名纠错.json。
没写客户的项目，这里什么都不做。哪些字算错，每个客户要求不同，不能做成所有用户、所有任务的默认规则
（2026-11-05 用户："具体哪些字是错的这个对不同客户需求不同，不要上升到所有用户所有任务当中"）。
客户档案的增删改（公司资料、候选词、简介、文稿里改字一键记入）在 clients.py。

- words(wd)：给识别模型的提示词（正确写法）
- hint_words(wd, extra, script_words)：识别提示里的词；太长时按优先级删词，不让识别模型自己悄悄截掉
- apply(text, wd)：错误写法换成正确写法（有 context 的，只在出现 context 的那句里换）
- wrong_in(text, wd)：这段字里还有哪些登记过的错误写法（质检、复核改字时拦截）
- sound_fix(texts, wd)：读音和词库里的词一样、字不一样的（"陶级"→"淘集"、"充关"→"冲关"）直接改；
  这几个字本身是常用词（"义务"之于"义乌"）、或者读音只是接近（"货运行"之于"货运险"）的，只标出来给人核对
- task_section(wd, heard)：剪辑任务单里给 AI 看的客户简介 + 和这条视频有关的资料摘录
"""
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 测试用：STUDIO_CLIENTS_DIR 指到隔离目录（界面测试不往真实的客户档案里写）
CLIENTS = os.path.abspath(os.environ.get("STUDIO_CLIENTS_DIR") or os.path.join(ROOT, "clients"))
FILE = "专名纠错.json"
COMMON = 50          # jieba 词频 ≥ 这个数算常用词（"中央" 15954、"义务" 2059、"三倍" 124；"货代" 4、"冲关" 3、"陶级" 没有）
HINT_TOKENS = 180    # 识别提示最多多少 token：faster-whisper 只看最后 223 个，超了会把前面的悄悄截掉
_HAN = re.compile(r"[一-鿿]")


def client_of(wd):
    p = os.path.join(wd or "", "project.json")
    return json.load(open(p, encoding="utf-8")).get("client") if wd and os.path.exists(p) else None


def path_of(client):
    return os.path.join(CLIENTS, client, FILE)


def entries_of(client):
    p = path_of(client) if client else None
    return json.load(open(p, encoding="utf-8")).get("entries", []) if p and os.path.exists(p) else []


def entries(wd):
    return entries_of(client_of(wd))


def words(wd):
    return "、".join(e["right"] for e in entries(wd))


# ---------------------------------------------------------------- 识别提示
_TOK = []


def tokens(text):
    """识别模型眼里这段字有多少 token（用模型自带的分词表；没有模型文件就按字数估）。"""
    if not _TOK:
        tok = None
        try:
            import glob
            import tokenizers
            files = sorted(glob.glob(os.path.join(ROOT, "models", "faster-whisper-*", "tokenizer.json")))
            tok = tokenizers.Tokenizer.from_file(files[0]) if files else None
        except Exception:  # noqa: BLE001  分词表读不了就估算
            tok = None
        _TOK.append(tok)
    return len(_TOK[0].encode(" " + text).ids) if _TOK[0] else int(len(text) * 1.5) + 1


def hint_words(wd, extra="", script_words=""):
    """识别提示里的词（顿号隔开）：和以前一样按 领域词、客户词库、文案专有词 的顺序拼；
    超过 HINT_TOKENS 时从最不要紧的删起：设置里的通用领域词 → 客户词库里没纠正过的词（后加的先删）→
    客户纠正过的词 → 文案专有词（这条视频自己的词，最后才删）。没超就和以前一字不差。"""
    full = "、".join(x for x in (extra, words(wd), script_words) if x)
    if tokens("关键词：" + full + "。") <= HINT_TOKENS:
        return full
    ex = [w for w in re.split(r"[、，,；;\s]+", extra or "") if w]
    ent = entries(wd)
    gl = [e["right"] for e in ent]
    sw = [w for w in (script_words or "").split("、") if w]
    order = ([("ex", w) for w in reversed(ex)] + [("gl", e["right"]) for e in reversed(ent) if not e.get("wrong")] +
             [("gl", e["right"]) for e in reversed(ent) if e.get("wrong")] + [("sw", w) for w in reversed(sw)])
    drop = {"ex": set(), "gl": set(), "sw": set()}

    def build():
        return "、".join(x for x in ("、".join(w for w in ex if w not in drop["ex"]),
                                    "、".join(w for w in gl if w not in drop["gl"]),
                                    "、".join(w for w in sw if w not in drop["sw"])) if x)
    s = build()
    for kind, w in order:
        if tokens("关键词：" + s + "。") <= HINT_TOKENS:
            break
        drop[kind].add(w)
        s = build()
    return s


def hint(wd, extra="", script_words=""):
    return "关键词：" + hint_words(wd, extra, script_words) + "。"


# ---------------------------------------------------------------- 登记过的错误写法
def _hit(e, w, text):
    if w not in text:
        return False
    ctx = e.get("context")
    # 有上下文的（"会展中心"只有在"深圳…"这句里才是错的）：这句里要出现上下文，或者整串就是错误写法本身
    return not ctx or ctx in text or text.strip() == w


def apply(text, wd):
    for e in entries(wd):
        for w in e.get("wrong", []):
            if _hit(e, w, text):
                text = text.replace(w, e["right"])
    return text


def wrong_in(text, wd):
    return [(w, e["right"]) for e in entries(wd) for w in e.get("wrong", []) if _hit(e, w, text)]


# ---------------------------------------------------------------- 读音一样的错字
def _jieba():
    import logging
    import jieba
    jieba.setLogLevel(logging.WARNING)
    jieba.dt.initialize()
    return jieba


def is_common(w):
    """常用词（jieba 词典里词频 ≥ COMMON）：这种词写在字幕里多半是真的说了，不能因为读音像就改。"""
    return _jieba().dt.FREQ.get(w, 0) >= COMMON


def spans(s):
    """只用词典分词（不猜新词），返回 [(起, 止, 词)]。"""
    out, i = [], 0
    for w in _jieba().lcut(s, HMM=False):
        out.append((i, i + len(w), w))
        i += len(w)
    return out


def _han(s):
    return bool(s) and all(_HAN.match(c) for c in s)


def _initial(ch):
    """一个字可能的声母（多音字都算；合并平翘舌、n/l）。"""
    from pypinyin import Style, pinyin
    return {re.sub(r"^(zh|ch|sh)", lambda m: m.group(1)[0], p).replace("n", "l")
            for p in pinyin(ch, style=Style.INITIALS, heteronym=True, strict=False)[0]}


def _cuts_word(sp, i, j):
    """[i, j) 这一截有没有把一个常用词切成两半（"这批货带来了"里的"货带"切开了"带来"）。"""
    return any((a < i < b or a < j < b) and len(w) >= 2 and is_common(w) for a, b, w in sp)


def _match(s, sp, T, i):
    """s[i:i+len(T)] 和词库里的词 T 比读音。返回 "fix"（读音一样、可以直接改）、"common"（读音一样，但这几个字本身是常用词）、
    "close"（三个字以上、只有一个字读音不同、声母还一样）或 None。"""
    import script_ref
    n = len(T)
    W = s[i:i + n]
    if W == T or not _han(W) or _cuts_word(sp, i, i + n):
        return None
    same = [script_ref.same_sound(a, b) for a, b in zip(W, T)]
    if all(same):
        return "common" if is_common(W) else "fix"
    if n >= 3 and sum(same) == n - 1 and not is_common(W):
        a, b = next((a, b) for a, b, ok in zip(W, T, same) if not ok)
        if _initial(a) & _initial(b):
            return "close"
    return None


def sound_fix(texts, wd, protect=""):
    """texts：按顺序的字幕（可以带 "|"）。和客户词库里的词比读音：
    读音一样、这几个字又不是常用词的，直接改成词库里的写法；读音一样但本身是常用词、或者读音只是接近的，交给人核对。
    protect：参考文案（只留字）；字幕里那几个字在文案里原样出现过，就是真的这么说的，不改也不标。
    返回 (新字幕列表, 改了的 [(第几条, 原来, 改成)], 要核对的 [(第几条, 字幕里的, 词库里的, 怎么回事)])。"""
    candidates = [e["right"] for e in entries(wd)]
    meta = os.path.join(wd or "", "project.json")
    if wd and os.path.isfile(meta):
        with open(meta, encoding="utf-8") as stream:
            candidates += json.load(stream).get("domainWords", "").split("、")
    terms = sorted(dict.fromkeys(t for t in candidates if _han(t) and 2 <= len(t) <= 8),
                   key=len, reverse=True)
    out, fixed, hints = [], [], []
    for k, t in enumerate(texts):
        if not terms:
            out.append(t)
            continue
        pos = [j for j, ch in enumerate(t) if ch.isalnum()]
        s = "".join(t[j] for j in pos)
        chars, taken = list(t), [False] * len(s)
        for T in terms:   # 已经写对的词先占住位置
            for m in re.finditer(re.escape(T), s):
                taken[m.start():m.end()] = [True] * len(T)
        sp = spans(s) if s else []
        for T in terms:
            n, i = len(T), 0
            while i + n <= len(s):
                kind = None if any(taken[i:i + n]) or (protect and s[i:i + n] in protect) else _match(s, sp, T, i)
                if not kind:
                    i += 1
                    continue
                if kind == "fix":
                    for x in range(n):
                        chars[pos[i + x]] = T[x]
                    fixed.append((k, s[i:i + n], T))
                else:
                    why = f"读音一样，但「{s[i:i + n]}」也是常用词，没自动改" if kind == "common" else "读音接近"
                    hints.append((k, s[i:i + n], T, why))
                taken[i:i + n] = [True] * n
                i += n
        out.append("".join(chars))
    return out, fixed, hints


# ---------------------------------------------------------------- 给剪辑 AI 看的客户简介和资料摘录
def snippets(wd, heard, limit=1200):
    """公司资料里和这条视频有关的句子：词库里的词（和还没确认的候选词）在识别结果里出现了、或者读音对得上的，
    把资料里提到这个词的句子摘出来（每个词最多 2 句，总共不超过 limit 字）。"""
    import clients
    import script_ref
    c = client_of(wd)
    text = clients.material_text(c) if c else ""
    h = "".join(ch for ch in heard or "" if ch.isalnum())
    if not text or not h:
        return []
    keys = " ".join(script_ref.key(ch) for ch in h) + " "
    hit = []
    for T in dict.fromkeys([e["right"] for e in entries_of(c)] + [x["term"] for x in clients.candidates(c)]):
        if len(T) >= 2 and (T in h or (_han(T) and " ".join(script_ref.key(ch) for ch in T) + " " in keys)):
            hit.append(T)
    sents = [x.strip() for x in re.split(r"[。！？!?\n；;]+", text) if x.strip()]
    out, total = [], 0
    for T in hit[:12]:
        for x in [x for x in sents if T in x][:2]:
            if len(x) > 80:   # 太长的句子只取词附近一截
                j = x.index(T)
                x = "…" + x[max(0, j - 30): j + len(T) + 30] + "…"
            if x in out:
                continue
            if total + len(x) > limit:
                return out
            out.append(x)
            total += len(x)
    return out


def task_section(wd, heard=""):
    """剪辑任务单里给 AI 看的客户部分：简介 + 资料摘录。没有客户、没有简介和资料就是空的。"""
    c = client_of(wd)
    if not c:
        return ""
    import clients
    parts = []
    prof = clients.profile(c)
    if prof:
        parts.append(f"## 客户简介（{c}；只用来理解这条视频在说什么、专有名词怎么写，不要把简介里的话加进字幕）\n" + prof)
    snip = snippets(wd, heard)
    if snip:
        parts.append("## 客户资料摘录（客户自己的公司资料里、和这条视频听到的词对得上的句子。"
                     "读音一样的专有名词可以照资料写，并在 fix 里写「按客户资料」；读音不一样的不要改，写进 uncertain）\n" +
                     "\n".join("- " + x for x in snip))
    return "\n\n".join(parts) + ("\n" if parts else "")
