"""客户档案（2026-11-16 用户："能不能构建两个知识库……另一种则是客户自己的知识库，对应每个不同的账户自己可以存一个案例库，
比如他有一些公司名或者专业词汇会在文案里经常出现，但是很容易搞混……那想到这里能不能说公司的一些资料直接放进来，
然后ai就能根据原有资料里的信息来去规避剪辑错误呢"）。

每个客户一个文件夹 clients/客户名/（以后客户自己登录，就是一个账户一份）：
- 专名纠错.json  客户词库：正确写法 right、常听错成 wrong[]、来源 source、备注 note（老格式照旧能读，见 glossary.py）
- 资料/          公司资料：原文件 + 抽出来的文字（index.json 记标题、字数、时间）。客户的私有资料，不进 git
- 候选词.json    从资料里挑出来、等人确认的词（pending）和点过"不要"的词（ignored）
- 简介.txt       一段话介绍这个客户（做什么、主要产品服务、常提的地名平台），剪辑时给 AI 看

资料里的词要人勾选确认才进词库（2026-11-05 规则：专有名词不按猜测改）；没确认的候选词只用来给 AI 摘资料，不自动改字。
只对 project.json 里写了 "client" 的工程生效；哪些字算错因客户而异，不进通用规则（2026-11-05 用户）。

用法：python clients.py candidates 资料.txt      （试试从一份资料里能挑出哪些词，不写任何文件）
"""
import difflib
import html
import io
import json
import os
import re
import sys
import time
import zipfile
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import glossary  # noqa: E402

GLOSSARY_NOTE = ("{name} 这个客户的词库（专名纠错表）。只对 project.json 里写了 \"client\": \"{name}\" 的工程生效，"
                 "不是所有客户、所有任务的默认规则（2026-11-05 用户：\"具体哪些字是错的这个对不同客户需求不同，不要上升到所有用户所有任务当中\"）。"
                 "right 是正确写法（识别时提示给模型）；wrong 是常听错成的写法（剪完自动改成 right）。")
MAX_MATERIAL = 300_000     # 一份资料最多存多少字
MAX_UPLOAD = 30 << 20      # 上传文件最大 30 MB
MAX_PROFILE = 2000
EXTS = (".txt", ".md", ".docx", ".pptx", ".pdf")
_HAN = re.compile(r"[一-鿿]")
# 不当候选词的常见虚词、泛词
STOP = set("""我们 你们 他们 她们 它们 自己 大家 这个 那个 这些 那些 一个 一些 没有 可以 就是 还是 因为 所以 如果 但是 而且 然后
什么 怎么 为什么 这样 那样 已经 现在 时候 问题 客户 公司 产品 服务 需要 进行 通过 提供 我们的 东西 事情 方面 情况 工作 时间 方式
目前 其中 以及 或者 包括 很多 非常 更加 不是 只是 不会 能够 一定 直接 之后 之前 这里 那里 所有 每个 一下 一样 不同""".split())
FUNC = set("的了和是在把给你我他她它这那就也都还又很被让跟与及或而并从对向往为以于之吗呢吧啊呀哦嘛着过个来去到说要会能")
META = {"标题", "标签", "置顶评论", "置顶", "评论", "话题", "封面", "简介", "文案", "评论区"}   # 文案里的栏目名，不是词


# ---------------------------------------------------------------- 文件夹
def valid_name(name):
    name = (name or "").strip()
    if not name or len(name) > 30 or re.search(r'[\\/:*?"<>|\x00-\x1f]', name) or name.startswith("."):
        raise ValueError("客户名要 1～30 个字，不能有 / \\ : * ? \" < > | 这些符号")
    return name


def cdir(name):
    d = os.path.join(glossary.CLIENTS, valid_name(name))
    if not os.path.isdir(d):
        raise ValueError(f"没有「{name}」这个客户")
    return d


def _load(path, default):
    return json.load(open(path, encoding="utf-8")) if os.path.exists(path) else default


def _save(path, data):
    """存 JSON。原文件是 Windows 换行（CRLF，比如从 Windows 搬来的示例词库）就照样用 CRLF，
    免得改一个词 git 里整份文件都算改过（2026-11-16 发现）。"""
    crlf = os.path.exists(path) and b"\r\n" in open(path, "rb").read(65536)
    text = json.dumps(data, ensure_ascii=False, indent=1)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write(text.replace("\n", "\r\n") if crlf else text)
    os.replace(tmp, path)


def list_clients():
    out = []
    if os.path.isdir(glossary.CLIENTS):
        for n in sorted(os.listdir(glossary.CLIENTS)):
            d = os.path.join(glossary.CLIENTS, n)
            if os.path.isdir(d) and not n.startswith("."):
                out.append({"name": n, "terms": len(glossary.entries_of(n)), "materials": len(materials(n)),
                            "has_profile": bool(profile(n)), "pending": len(candidates(n))})
    return out


def create(name):
    name = valid_name(name)
    d = os.path.join(glossary.CLIENTS, name)
    if os.path.exists(d):
        raise ValueError(f"已经有「{name}」这个客户了")
    os.makedirs(d)
    _save(os.path.join(d, glossary.FILE), {"说明": GLOSSARY_NOTE.format(name=name), "entries": []})
    return name


def summary(name):
    d = cdir(name)
    return {"name": name, "entries": glossary.entries_of(name), "materials": materials(name),
            "candidates": candidates(name), "profile": profile(name),
            "ignored": len(_load(os.path.join(d, "候选词.json"), {}).get("ignored", []))}


# ---------------------------------------------------------------- 词库
def _gloss(name):
    p = os.path.join(cdir(name), glossary.FILE)
    g = _load(p, {"说明": GLOSSARY_NOTE.format(name=name), "entries": []})
    g.setdefault("entries", [])
    return p, g


def add_term(name, right, wrong=(), note="", source="手工添加"):
    """加一个词（已经有这个词就只补新的错误写法）。返回这一条。"""
    right = (right or "").strip()
    wrong = [w.strip() for w in wrong if w and w.strip() and w.strip() != right]
    if not right or len(right) > 20 or "|" in right:
        raise ValueError("正确写法要 1～20 个字")
    if any(len(w) > 20 for w in wrong):
        raise ValueError("常听错成的写法每个最多 20 个字")
    p, g = _gloss(name)
    for e in g["entries"]:   # 不能把别的词的正确写法登记成错误写法（会把对的字改错）
        if e["right"] != right and e["right"] in wrong:
            raise ValueError(f"「{e['right']}」在词库里是正确写法，不能再登记成「{right}」的错误写法")
        if e["right"] != right and right in e.get("wrong", []):
            raise ValueError(f"「{right}」在词库里登记成了「{e['right']}」的错误写法，先删掉那一条")
    e = next((e for e in g["entries"] if e["right"] == right), None)
    if e is None:
        e = {"right": right, "wrong": [], "note": note, "source": source, "added": time.strftime("%Y-%m-%d")}
        g["entries"].append(e)
    elif note and note not in e.get("note", ""):
        e["note"] = (e.get("note", "") + "；" if e.get("note") else "") + note
    e.setdefault("wrong", [])
    e["wrong"] += [w for w in wrong if w not in e["wrong"]]
    _save(p, g)
    _drop_candidates(name, [right])
    return e


def del_term(name, right):
    p, g = _gloss(name)
    n = len(g["entries"])
    g["entries"] = [e for e in g["entries"] if e["right"] != right]
    if len(g["entries"]) == n:
        raise ValueError(f"词库里没有「{right}」")
    _save(p, g)


def learn(name, wrong, right, project=""):
    """文稿里改了字，一键记进客户词库：以后这个客户的视频里，wrong 自动改成 right。"""
    note = time.strftime("%Y-%m-%d") + " 在文稿里改字" + (f"（工程 {project}）" if project else "")
    return add_term(name, right, [wrong], note=note, source="文稿改字")


# ---------------------------------------------------------------- 简介
def profile(name):
    p = os.path.join(glossary.CLIENTS, name or "", "简介.txt")
    return open(p, encoding="utf-8").read().strip() if name and os.path.exists(p) else ""


def save_profile(name, text):
    p = os.path.join(cdir(name), "简介.txt")
    text = (text or "").strip()[:MAX_PROFILE]
    if text:
        open(p, "w", encoding="utf-8").write(text + "\n")
    elif os.path.exists(p):
        os.remove(p)
    return text


# ---------------------------------------------------------------- 公司资料
def mdir(name):
    return os.path.join(cdir(name), "资料")


def materials(name):
    p = os.path.join(glossary.CLIENTS, name or "", "资料", "index.json")
    return _load(p, []) if name else []


def material_text(name):
    if not name:
        return ""
    d = os.path.join(glossary.CLIENTS, name, "资料")
    return "\n".join(open(os.path.join(d, m["id"] + ".txt"), encoding="utf-8").read()
                     for m in materials(name) if os.path.exists(os.path.join(d, m["id"] + ".txt")))


def extract_text(filename, data):
    """上传的资料抽成文字：txt / md / docx（Word）/ pptx（PPT）/ pdf。抽不出来就说清楚原因（大白话）。"""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in EXTS:
        raise ValueError("暂时只支持 txt、md、docx（Word）、pptx（PPT）、pdf；别的格式可以把文字复制出来粘贴进来")
    if ext in (".txt", ".md"):
        for enc in ("utf-8-sig", "gb18030"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                pass
        raise ValueError("文字文件的编码认不出来：另存成 UTF-8 再传，或者把文字复制出来粘贴进来")
    if ext == ".pdf":
        try:
            import pypdf
        except ImportError:
            raise ValueError("这台电脑还没装读 PDF 的小插件（pypdf）：可以先把文字复制出来粘贴进来") from None
        try:
            return "\n".join((pg.extract_text() or "") for pg in pypdf.PdfReader(io.BytesIO(data)).pages)
        except Exception:  # noqa: BLE001
            raise ValueError("这个 PDF 读不出文字（可能加了密码或者文件坏了）：可以把文字复制出来粘贴进来") from None
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("文件打不开：可能不是新版 Word / PPT（.docx / .pptx），或者文件坏了。老的 .doc / .ppt 请先另存为新版") from None
    names = set(z.namelist())
    if ext == ".docx":
        parts = ["word/document.xml"] + sorted(n for n in names if re.match(r"word/(header|footer)\d*\.xml$", n))
        para, tag = "w:p", "w:t"
    else:
        parts = sorted((n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
        para, tag = "a:p", "a:t"
    out = []
    for n in parts:
        if n not in names:
            continue
        xml = z.read(n).decode("utf-8", "ignore")
        for p in re.findall(rf"<{para}[ >].*?</{para}>", xml, re.S):
            t = "".join(re.findall(rf"<{tag}(?: [^>]*)?>([^<]*)</{tag}>", p))
            if t.strip():
                out.append(html.unescape(t))
    return "\n".join(out)


def add_material(name, title, text, filename=None, data=None):
    """存一份资料（粘贴的文字，或者上传的文件 + 抽出来的文字），然后重新挑候选词。"""
    d = mdir(name)
    text = re.sub(r"[ \t　]+", " ", (text or "")).strip()
    if len(re.findall(r"[一-鿿A-Za-z0-9]", text)) < 10:
        raise ValueError("这份资料里没读出什么文字" + ("（可能是扫描的图片版 PDF）" if (filename or "").lower().endswith(".pdf") else "") +
                         "：可以把文字复制出来粘贴进来")
    os.makedirs(d, exist_ok=True)
    mid = time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
    item = {"id": mid, "title": (title or "").strip()[:60] or (os.path.basename(filename) if filename else "粘贴的资料"),
            "chars": min(len(text), MAX_MATERIAL), "added": time.strftime("%Y-%m-%d %H:%M"),
            "file": None, "truncated": len(text) > MAX_MATERIAL}
    open(os.path.join(d, mid + ".txt"), "w", encoding="utf-8").write(text[:MAX_MATERIAL])
    if filename and data is not None:
        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", os.path.basename(filename))[-80:]
        item["file"] = mid + "-" + safe
        open(os.path.join(d, item["file"]), "wb").write(data)
    idx = materials(name)
    idx.append(item)
    _save(os.path.join(d, "index.json"), idx)
    refresh_candidates(name)
    return item


def add_upload(name, filename, data):
    if len(data) > MAX_UPLOAD:
        raise ValueError("文件太大（最多 30 MB）：可以只把有用的几页文字复制出来粘贴进来")
    return add_material(name, os.path.basename(filename), extract_text(filename, data), filename, data)


def del_material(name, mid):
    d = mdir(name)
    idx = materials(name)
    item = next((m for m in idx if m["id"] == mid), None)
    if not item:
        raise ValueError("没有这份资料")
    for f in (mid + ".txt", item.get("file")):
        if f and os.path.exists(os.path.join(d, f)):
            os.remove(os.path.join(d, f))
    _save(os.path.join(d, "index.json"), [m for m in idx if m["id"] != mid])
    refresh_candidates(name)


# ---------------------------------------------------------------- 候选词（从资料里挑，等人确认）
def _cpath(name):
    return os.path.join(cdir(name), "候选词.json")


def candidates(name):
    p = os.path.join(glossary.CLIENTS, name or "", "候选词.json")
    return _load(p, {}).get("pending", []) if name else []


def refresh_candidates(name):
    """资料变了：重新挑候选词。词库里已经有的、点过"不要"的不再出现。"""
    c = _load(_cpath(name), {})
    ignored = c.get("ignored", [])
    have = {e["right"] for e in glossary.entries_of(name)}
    pend = extract_candidates(material_text(name), exclude=have | set(ignored))
    _save(_cpath(name), {"pending": pend, "ignored": ignored})
    return pend


def _drop_candidates(name, terms):
    p = os.path.join(glossary.CLIENTS, name, "候选词.json")
    if os.path.exists(p):
        c = _load(p, {})
        c["pending"] = [x for x in c.get("pending", []) if x["term"] not in terms]
        _save(p, c)


def accept(name, terms):
    """勾选的候选词进词库（来源：公司资料）。"""
    added = []
    for t in terms:
        added.append(add_term(name, t, note=time.strftime("%Y-%m-%d") + " 从公司资料里挑的", source="公司资料")["right"])
    return added


def ignore(name, terms):
    c = _load(_cpath(name), {})
    c["ignored"] = sorted(set(c.get("ignored", [])) | set(terms))
    c["pending"] = [x for x in c.get("pending", []) if x["term"] not in terms]
    _save(_cpath(name), c)


def _example(text, w, width=24):
    j = text.find(w)
    if j < 0:
        return ""
    a, b = max(0, j - width), min(len(text), j + len(w) + width)
    s = text[a:b].replace("\n", " ").strip()
    return ("…" if a > 0 else "") + s + ("…" if b < len(text) else "")


def extract_candidates(text, exclude=(), top=50):
    """从资料里挑可能要进词库的词：名词类关键词（TF-IDF）、英文和数字词（Ozon、1688）、引号书名号里的名字、
    词典里没有又出现两次以上的词（多半是品牌名、行业黑话）、反复一起出现的两段（"货运"+"险"→"货运险"）。
    返回 [{"term", "count", "example"}]，按分数排，最多 top 个。只是候选，要人勾选才进词库。"""
    text = (text or "")[:MAX_MATERIAL]
    if not text.strip():
        return []
    jieba = glossary._jieba()
    import jieba.analyse
    ex = set(exclude)
    score, why = Counter(), {}

    def add(w, s, how):
        w = w.strip()
        if not (2 <= len(w) <= 12) or w in ex or w in STOP or w in META or re.fullmatch(r"[\d\W_]+", w):
            return
        if _HAN.search(w) and (w[0] in FUNC or w[-1] in "的了着过吗呢吧啊"):
            return
        score[w] += s
        why.setdefault(w, set()).add(how)

    for w, wt in jieba.analyse.extract_tags(text, topK=top * 3, withWeight=True,
                                             allowPOS=("n", "nr", "ns", "nt", "nz", "nrt", "vn", "eng", "j")):
        add(w, wt * 10, "关键词")
    for w in re.findall(r"(?<![A-Za-z0-9])(?:[A-Za-z][A-Za-z0-9+\-]{1,19}|\d+[A-Za-z][A-Za-z0-9]*|\d{4})(?![A-Za-z0-9])", text):
        add(w, 1.5, "英文/数字")
    for w in re.findall(r"[「“《【『]([^」”》】』\n]{2,12})[」”》】』]", text):
        add(w, 2.0, "引号里")
    toks = [t for t in jieba.lcut(text, HMM=True)]
    unknown = Counter(t for t in toks if 2 <= len(t) <= 6 and _HAN.fullmatch(t[0]) and t not in jieba.dt.FREQ)
    for w, n in unknown.items():
        if n >= 2:
            add(w, 1.0 + 0.4 * n, "生词")
    pairs = Counter()
    for a, b in zip(toks, toks[1:]):
        if (a and b and _HAN.match(a) and _HAN.match(b) and 3 <= len(a) + len(b) <= 6
                and a not in STOP and b not in STOP and a not in FUNC and b not in FUNC):
            pairs[a + b] += 1
    for w, n in pairs.items():
        if n >= 2 and w not in jieba.dt.FREQ:
            add(w, 0.8 + 0.4 * n, "组合词")
    for w in list(score):
        # 很常用的词（"老板""商业""密度"）识别一般不会错，往后排（不删：像"中亚"这种也常用，但会被听成"中央"）
        if jieba.dt.FREQ.get(w, 0) >= 1000 and not why[w] & {"英文/数字", "引号里"}:
            score[w] *= 0.4
    counted = {w: text.count(w) for w in score}
    ranked = sorted(score, key=lambda w: (-score[w] - 0.2 * counted[w], w))
    out = []
    for w in ranked:
        
        if any(w != o and w in o and counted[o] >= counted[w] for o in out):
            continue
        out.append(w)
        if len(out) >= top:
            break
    return [{"term": w, "count": counted[w], "example": _example(text, w)} for w in out]


# ---------------------------------------------------------------- 文稿里改字 → 建议记进词库的写法
def suggest_learn(old, new, limit=3):
    """文稿里把字幕 old 改成 new：找出改了哪几处，各扩成一个词，返回 [(错的写法, 对的写法)]。
    改动扩到所在的词（按改好的字分词）；扩出来的错误写法是常用词、或者只有一个字，就再带上旁边的词
    （"中央"→"中亚"太泛，会把"中央空调"也改掉，记成"中央外贸"→"中亚外贸"）。纯删字、纯加字不算。"""
    def strip(t):
        """只留汉字字母数字；cuts 记下原来哪两个字中间隔着标点、空格或换行符"|"（扩词不能跨过去）。"""
        chars, cuts = [], set()
        for c in t or "":
            if c.isalnum():
                chars.append(c)
            elif chars:
                cuts.add(len(chars))
        return "".join(chars), cuts
    A, cutA = strip(old)
    B, cutB = strip(new)
    if not A or not B or A == B:
        return []
    sp = glossary.spans(B)
    out = []
    for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, A, B, autojunk=False).get_opcodes():
        if op != "replace":
            continue
        k0 = next(k for k, (s, e, w) in enumerate(sp) if s <= b0 < e)
        k1 = next(k for k, (s, e, w) in enumerate(sp) if s < b1 <= e)

        def pair(k0, k1):
            """扩到第 k0～k1 个词。扩进来的部分改前改后必须一样（同一句里别处也改了字，就不往那边扩），中间不能隔着标点。"""
            B0, B1 = sp[k0][0], sp[k1][1]
            L, R = b0 - B0, B1 - b1
            if a0 - L < 0 or a1 + R > len(A) or A[a0 - L:a0] != B[B0:b0] or A[a1:a1 + R] != B[b1:B1]:
                return None
            if any(B0 < x < B1 for x in cutB) or any(a0 - L < x < a1 + R for x in cutA):
                return None
            return A[a0 - L: a1 + R], B[B0:B1]
        got = pair(k0, k1)
        if not got:   # 改的地方本身跨了标点，或者同一个词里别处也改了：不建议
            continue
        w, r = got
        while (len(w) < 2 or glossary.is_common(w)) and len(r) < 10:
            def side(k, step):
                """往一边扩：下一个词是虚词（的、和……）就连它后面那个词一起带上，不让记下来的写法以虚词开头或结尾。"""
                n = k + step
                if not 0 <= n < len(sp):
                    return None
                if sp[n][2] in FUNC:
                    n += step
                    return n if 0 <= n < len(sp) and sp[n][2] not in FUNC else None
                return n
            lft, rgt = side(k0, -1), side(k1, 1)
            # 只改了一个字：两边都带上（"商业性保单"）；改的是常用词：先带右边、再左边（"中央"→"中央外贸"）
            tries = [(lft, rgt), (lft, k1), (k0, rgt)] if len(w) < 2 else [(k0, rgt), (lft, k1), (lft, rgt)]
            grow = next(((n0, n1) for n0, n1 in tries if n0 is not None and n1 is not None and pair(n0, n1)), None)
            if not grow:
                break
            k0, k1 = grow
            w, r = pair(k0, k1)
        if len(w) < 2 or glossary.is_common(w):   # 扩不开，还是单字或常用词：记下来会误改别处，不建议
            continue
        if w != r and len(w) <= 12 and len(r) <= 12 and (w, r) not in out:
            out.append((w, r))
        if len(out) >= limit:
            break
    return out


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "candidates":
        sys.stdout.reconfigure(encoding="utf-8")
        data = open(sys.argv[2], "rb").read()
        for x in extract_candidates(extract_text(sys.argv[2], data)):
            print(f"{x['term']}\t{x['count']}\t{x['example']}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
