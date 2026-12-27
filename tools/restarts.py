"""废话判断：说了一半重来、说错改口、碎片、识别编出来的话。一个标准、一个流程（2026-11-04 用户：
"规则补丁打得太多，感觉会堆成屎山代码，我想结合前面的规则和补丁重新定一个判断标准"）。

标准：成片里只留每个意思最后一次完整说出来的版本；中途放弃的半截话、识别编出来的话删掉。

流程：
1. candidates()：程序只找可疑的地方，不做决定，宁可多找。每条带证据和"要删的那截"：
     repeat_tail   前一段结尾和后一段开头一样（≥4 字，确凿；2～3 字的交给 AI）
     repeat_inner  同一段里一串话说了两遍（一字不差 ≥5 字确凿；大体一样的交给 AI）
     fragment      ≤0.8 秒、≤2 个汉字的碎片（确凿）
     noise         识别编出来的：时长装不下这么多字、没有汉字、或者是识别模型常编的套话（确凿）
     restart_like  很短的一截，后面马上用相近的字重新起头（"去测试 / 去帮我们快速测"）（交给 AI）
     correction    有改口的词（"不对""说错了""应该是"……）（交给 AI）
     unfinished    一段结尾不是句号、问号、感叹号（话可能没说完），或者带省略号（交给 AI，逐条判比通读全文准）
2. judge()：确凿的程序直接定；其余一次性问 AI，每条只回答"是不是说到一半放弃了 / 编出来的"：删 / 留 / 拿不准。
3. 拿不准的默认保留，记进 review，文稿里标黄、一键可剪。

位置都用"这一段识别原话（cut.heard_text）的第几个字"表示，和文稿编辑（doc_edit）的保留表一致，
所以删除 = doc_edit 的 mask 操作。

判例库：cases/重说判例.json，改这里的任何规则或给 AI 的说明，都要 tools/test_restarts.py 全部通过。

用法：python restarts.py 工作目录      （读 chunks.json，写 restarts.json）
"""
import difflib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cut  # noqa: E402

CORRECTION = re.compile(r"不对|说错了?|说反了|我重新说|重新说|重来|应该是|应该说|准确地?说|哦不|呃不|不不")
HAN = re.compile(r"[一-鿿]")
# 识别模型在没声音、或者片尾常凭空编的话（淘集、n1、02 实测出现过的）
HALLUCINATION = re.compile(r"谢谢(大家|您|你)?的?(收看|观看)|多谢(您|你)?的?观看|请不吝点赞|点赞.{0,4}订阅|订阅.{0,4}转发|"
                           r"字幕(由|提供)|以下是普通话|使用简体中文|明镜与点点|No ?word", re.I)


def _h(c):
    return cut.heard_text(c)


def _overlap(t1, t2):
    """t1 结尾和 t2 开头最长的一样的一截：返回 (t1 里的起点, 长度, t2 里的起点)。"""
    tail, head = t1[-16:], t2[:20]
    m = difflib.SequenceMatcher(None, tail, head, autojunk=False).find_longest_match(0, len(tail), 0, len(head))
    return len(t1) - len(tail) + m.a, m.size, m.b


def _clause_start(c, pos):
    """原话第 pos 个字所在的半句从第几个字开始（看识别结果里的逗号、句号）。"""
    start, n = 0, 0
    for w in c.get("words") or []:
        n += len(cut.norm(w["w"]))
        if n > pos:
            break
        if re.search(r"[，。！？、,.!?；;﹐]\s*$", w["w"]):
            start = n
    return start


def _han_hits(a, b):
    """两串话里按顺序对上的汉字有几个（数字、字母不算）。"""
    return sum(sum(1 for ch in a[m.a:m.a + m.size] if HAN.match(ch))
               for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks())


def _script_span(h, script):
    """这段话对应文案的哪一截（文案里的起止位置）；对不上返回 None。"""
    import difflib
    blocks = [m for m in difflib.SequenceMatcher(None, h, script, autojunk=False).get_matching_blocks() if m.size >= 2]
    if not blocks or sum(m.size for m in blocks) < len(h) * 0.5:
        return None
    anchor = max(blocks, key=lambda m: m.size)
    near = [m for m in blocks if abs(m.b - anchor.b) <= len(h) * 1.5]
    return min(m.b for m in near), max(m.b + m.size for m in near)


def candidates(chunks, script=""):
    cs = [c for c in chunks if c["e"] > c["s"]]
    out = []

    def add(kind, c, a, b, sure, evidence):
        out.append({"id": len(out), "kind": kind, "i": c["i"], "a": a, "b": b, "text": _h(c)[a:b],
                    "sure": sure, "evidence": evidence})

    for n, c in enumerate(cs):
        h, dur = _h(c), c["e"] - c["s"]
        han = len(HAN.findall(c["text"]))
        # 识别编出来的 / 碎片
        if han == 0 or (dur < 1.5 and len(h) > 9 * dur + 2):
            add("noise", c, 0, len(h), True, f"{dur:.1f} 秒识别出 {len(h)} 个字，装不下，是识别编出来的")
            continue
        if HALLUCINATION.search(c["text"]) and dur < 3:
            add("noise", c, 0, len(h), True, "识别模型常编的套话")
            continue
        if dur < 0.8 and han <= 2:
            add("fragment", c, 0, len(h), True, f"只有 {dur:.1f} 秒、{han} 个字")
            continue
        # 和后一段：结尾接开头
        nxt = cs[n + 1] if n + 1 < len(cs) else None
        if nxt:
            t2 = _h(nxt)
            a, size, b0 = _overlap(h, t2)
            tail_left = len(h) - (a + size)
            if size >= 2 and tail_left <= 3 and b0 <= 2:
                cut_from = a if a >= 2 else 0
                # ≥4 个字一样；或者整段（≥2 字）在下一段开头原样又说了一遍（淘集 #09「操盘手」→「圆周操盘手」）
                sure = size >= 4 or size == len(h)
                if not sure:   # 交给 AI 的：框到这半句开头（上一个标点之后），AI 才能把整个被放弃的半句剪掉
                    cut_from = min(cut_from, _clause_start(c, a))   
                add("repeat_tail", c, cut_from, len(h), sure,
                    f"结尾「{h[a:a + size]}」在下一段开头又说了一遍（下一段：{t2[:20]}）")
                continue
        # 同一段里说了两遍
        L, i, found = 6, 0, False
        while i + 2 * L <= len(h):
            hit = None
            for j in range(i + L, min(i + L + 12, len(h) - L + 1)):
                r = difflib.SequenceMatcher(None, h[i:i + L], h[j:j + L], autojunk=False).ratio()
                if r >= 0.66 and _han_hits(h[i:i + L], h[j:j + L]) >= 3:
                    hit = (j, r)
                    break
            if not hit:
                i += 1
                continue
            j, r = hit
            # 找到的位置可能差一两个字（"定美国取消小包" / "税美国取向小儿"）：前后挪一挪，挑对得最齐的
            k = max(range(-2, 3), key=lambda k: (difflib.SequenceMatcher(None, h[max(0, i + k):i + k + L],
                                                                          h[j + k:j + k + L], autojunk=False).ratio(),
                                                 h[max(0, i + k):i + k + 1] == h[j + k:j + k + 1], -abs(k)))
            i, j = max(0, i + k), j + k
            r = difflib.SequenceMatcher(None, h[i:i + L], h[j:j + L], autojunk=False).ratio()
            # 一字不差的 6 个字；或者整串（≥6 字）大体一样（"美国取消小包裹免税 / 美国取向小儿八国免税"，两遍识别得不一样）
            whole = max(difflib.SequenceMatcher(None, h[i:j], h[j:j + m], autojunk=False).ratio()
                        for m in range(max(1, j - i - 2), j - i + 3))   # 第二遍可能多一两个字、少一两个字
            
            # 相似度 0.67，其实只对上一个汉字，被当成重复剪掉了——剪辑复核拦下）
            han = max(_han_hits(h[i:j], h[j:j + m]) for m in range(max(1, j - i - 2), j - i + 3))
            if han < 4:
                i += 1
                continue
            exact = r == 1.0 or (j - i >= 6 and whole >= 0.6 and han >= 5)
            add("repeat_inner", c, i, j, exact, f"「{h[i:j]}」后面又说了「{h[j:j + (j - i)]}」")
            found = True
            break
        if found:
            continue
        # 很短的一截，后面马上用相近的字重新起头
        if nxt and dur < 1.6 and len(h) <= 6 and nxt["s"] - c["e"] < 1.5:
            t2 = _h(nxt)[:len(h) + 6]
            same = sum(1 for ch in set(h) if ch in t2)
            if same >= max(2, (len(set(h)) + 1) // 2):
                add("restart_like", c, 0, len(h), False, f"很短，后面马上用相近的字重新起头（下一段：{_h(nxt)[:20]}）")
                continue
        # 改口
        m = CORRECTION.search(h)
        if m:
            add("correction", c, 0, m.end(), False, f"有改口的词「{m.group()}」")
            if m.start() <= 2 and n > 0:   # 改口的词在段首：被推翻的话在前一段
                p = cs[n - 1]
                if not any(x["i"] == p["i"] for x in out):
                    add("correction", p, 0, len(_h(p)), False, f"下一段开头改口「{m.group()}」，这段可能被推翻了")
            continue
        # 话没说完就停了很久 / 识别带省略号
        gap = (nxt["s"] - c["e"]) if nxt else 0
        if nxt and not re.search(r"[。！？!?]\s*$", c["text"]):
            add("unfinished", c, 0, len(h), False, f"结尾不是句号，话可能没说完（后面停了 {gap:.1f} 秒）")
    
    ref = "".join(ch for ch in (script or "") if ch.isalnum())
    if ref:
        import script_ref
        ref = script_ref.norm(script_ref.spoken(script))
        spans = [_script_span(_h(c), ref) for c in cs]
        for n in range(len(cs) - 1):
            s1, s2 = spans[n], spans[n + 1]
            if not s1 or not s2 or any(x["i"] == cs[n]["i"] for x in out):
                continue
            ov = min(s1[1], s2[1]) - max(s1[0], s2[0])
            if ov >= 0.6 * min(s1[1] - s1[0], s2[1] - s2[0]):
                add("script_repeat", cs[n], 0, len(_h(cs[n])), False, "文案里这句只有一遍：这段和下一段对上文案的同一句，可能是换了说法重说")
    return out


# ---------------------------------------------------------------- AI 判断

PROMPT = """你是抖音口播的剪辑助手。下面是程序从口播识别稿里找出的可疑片段，请逐条判断。
你只回答一个问题：**这一截是不是"说到一半放弃了、后面又重新说"的废话（包括说错改口、重复的半句），或者识别凭空编出来的话？**

判断方法：**把"可疑片段"和"后文"连起来读一遍。**
- 连起来是一句通顺的话 → 留。口播常把一句话分成两段说，中间停一下（"那我这个｜创业创得有什么意思呢""带你去｜进行……的过程""这种店就是我们常说的炮灰店｜炮灰店顾名思义……"）。
- 连起来读不通、话断在半截，而且后文换了个说法或者同样的说法重新开始 → 删。
- **注意停顿**：话没说完就停了 1 秒以上、再另起一句，多半是卡住了、放弃了前面那半句
  （"然后我们再看这个……（停 2 秒）我们来看第二个功能""对于这种……（停 7 秒）像批量上架这一种"）→ 删。
  一句话自然地分两段说，中间一般只停零点几秒。

判断标准：
- 删：这一截被后面的话推翻或重说了（换了说法也算，比如"能帮你省一半的时……其实最重要的是它不容易出错"），留着会让人觉得说重复了或说错了。
- 留：有意的排比、强调和对仗（"说变就变，说没就没""对的人、对的仓、对的平台"）；"不是A而是B"这种正常的否定句；说完整了、后面接着往下讲的话。
- 拿不准：你没法确定的，就说拿不准，不要猜。程序会保留它，让人来看。
- 识别稿有错别字（同音字）很正常，按读音理解。

要删的时候，"remove" 写这一截里要删掉的原话（必须是"可疑片段"里连续的一截，照抄识别稿的字）：
- 整截都是废话就照抄整截；
- 改口的情况只删被推翻的部分和改口词本身，保留改过以后的说法；尽量让剩下的话连得上。
- **删多少，看后文是"接着往下说"还是"整句重说"**：删完以后，把剩下的前文和后文连起来读，要通顺。
  - 后文接着前面的话说完（"我们的价格是九十｜九十九块"）→ 只删重复的那几个字（删"九十"，剩"我们的价格是九十九块"）；
  - 后文把整个半句重新说了一遍（"……扩大一倍，点击左下角棒｜左下角点击报名"）→ 删整个半句（删"点击左下角棒"）。

只输出 JSON：{"results": [{"id": 编号, "verdict": "删" 或 "留" 或 "拿不准", "remove": "要删的原话（verdict 是删时填）", "why": "一句话理由"}]}
"""


def ask_ai(items, chunks, provider=None, gone=(), script=""):
    """items：不确凿的候选；gone：确凿要删的整段（给 AI 看前后文时跳过，免得它看到的"后文"是个本来就要删的碎片）。
    返回 {id: {"verdict", "remove", "why"}}。"""
    if not items:
        return {}
    import llm_decide
    live = [c for c in chunks if c["i"] not in gone and _h(c)]
    by_i = {c["i"]: n for n, c in enumerate(live)}
    blocks = []
    for it in items:
        n = by_i[it["i"]]
        h = _h(live[n])
        before = (_h(live[n - 1])[-25:] if n else "") + "｜" + h[:it["a"]]
        nxt = live[n + 1] if n + 1 < len(live) else None
        after = h[it["b"]:] + "｜" + (_h(nxt)[:30] if nxt else "")
        # 停顿时长 AI 看不到，人一听就知道：话没说完停很久，多半是卡住放弃了
        pause = f"（说完停了 {nxt['s'] - live[n]['e']:.1f} 秒）" if nxt and it["b"] == len(h) else ""
        blocks.append(f"#{it['id']}（{it['evidence']}）\n前文：…{before}\n可疑片段：【{it['text']}】{pause}\n后文：{after}…")
    user = PROMPT + "\n\n" + "\n\n".join(blocks)
    if script:   # 参考文案：只作参考，临场发挥的话不能只因为文案里没有就删
        import script_ref
        user += ("\n\n参考文案（用户的原稿，只作参考）：\n" + script_ref.spoken(script) +
                 "\n用法：文案里只有一遍、口播说了两遍的，多半前一遍是重说；文案里没有的话可能是临场发挥，不能只因为文案没有就删。")
    text, _, _ = llm_decide.chat(provider, None, [{"role": "system", "content": "只输出一个 JSON 对象。"},
                                                  {"role": "user", "content": user}], temperature=0)   # 同一个问题每次答得一样
    data = llm_decide.parse_json(text)
    return {int(r["id"]): r for r in data.get("results", [])}


def judge(chunks, provider=None, ai=None, script=""):
    """返回 {"candidates": [...], "remove": [...], "review": [...]}。ai：测试时可以传入固定答案。
    （2026-11-04 试过先让 AI 通读全文找候选：识别错字多的 n2 上误判了两句完整的话，又没多找到什么，去掉了。）"""
    cands = candidates(chunks, script)
    pending = [c for c in cands if not c["sure"]]
    gone = {c["i"] for c in cands if c["sure"] and c["a"] == 0 and c["b"] == len(_h(next(x for x in chunks if x["i"] == c["i"])))}
    answers = ai if ai is not None else ask_ai(pending, chunks, provider, gone, script)
    by_i = {c["i"]: c for c in chunks}
    remove, review = [], []
    for c in cands:
        if c["sure"]:
            c["verdict"], c["by"] = "删", "程序"
            remove.append({**c, "why": c["evidence"]})
            continue
        r = answers.get(c["id"], {"verdict": "拿不准", "why": "AI 没有回答"})
        c["verdict"], c["by"], c["why"] = r.get("verdict", "拿不准"), "AI", r.get("why", "")
        if c["verdict"] == "删":
            h = _h(by_i[c["i"]])
            seg = h[c["a"]:c["b"]]
            p, n = cut.find_span(seg, r.get("remove") or seg)
            if p < 0:   # AI 写的字在片段里找不到：不敢删，交给人
                review.append({**c, "why": f"AI 说要删「{r.get('remove')}」，但在原话里找不到，没剪"})
                continue
            remove.append({**c, "a": c["a"] + p, "b": c["a"] + p + n, "text": seg[p:p + n], "why": c["why"]})
        elif c["verdict"] == "拿不准":
            review.append(c)
    return {"candidates": cands, "remove": remove, "review": review}


def apply(edit, chunks, result):
    """把判断结果用到剪辑决定上：要删的字用文稿编辑的 mask 操作删掉；拿不准的记进 edit["review"]。"""
    import doc_edit
    ops = [{"op": "mask", "i": r["i"], "a": r["a"], "b": r["b"], "keep": False} for r in result["remove"]]
    has_words = {c["i"] for c in chunks if c.get("words")}
    by_i = {c["i"]: c for c in chunks}
    review = list(result["review"])
    keep_ops = []
    for op, r in zip(ops, result["remove"]):
        if op["i"] in has_words:
            keep_ops.append(op)
        elif (op["a"], op["b"]) == (0, len(_h(by_i[op["i"]]))):
            keep_ops.append({"op": "delete", "i": op["i"]})
        else:   # 没有逐字时间，只能整段删；只想删其中几个字的，不敢删，交给人
            review.append({**r, "why": r["why"] + "（这段没有逐字时间，没法只剪这几个字）"})
    removed = [r for op, r in zip(ops, result["remove"]) if op in keep_ops or {"op": "delete", "i": op["i"]} in keep_ops]
    new, _ = doc_edit.apply_ops(edit, {}, chunks, keep_ops)
    new = realign_text(new, edit, chunks, {op["i"] for op in keep_ops})
    new["auto_fixed"] = [f"#{r['i']:02d}「{r['text']}」：{r['why']}（{r['by']}）" for r in removed]
    new["review"] = [{"i": r["i"], "a": r["a"], "b": r["b"], "text": r["text"], "why": r.get("why") or r["evidence"]}
                     for r in review]
    return new


def realign_text(new, old, chunks, touched):
    """剪掉废话以后，字幕重新对到"剩下的声音"上。
    写字幕的模型看到一句说了两遍，常常只写一遍（淘集 #00 "美国取消小包裹免税"）；按原话对齐会对到第一遍，
    第一遍被剪掉，字幕就跟着没了。所以先对剩下的字；只有字幕明显写了被剪掉的那部分（比剩下的声音多 3 个字以上），
    才按原话对齐、把被剪掉那部分的字幕去掉。"""
    import doc_edit
    by_i = {c["i"]: c for c in chunks}
    m_new = doc_edit.masks(new, chunks)
    for i in touched:
        if i not in m_new:
            continue
        h = _h(by_i[i])
        mask = m_new[i]["mask"]
        pos = [x for x, on in enumerate(mask) if on]
        kept = "".join(h[x] for x in pos)
        sub = "|".join(k["text"] for k in old["keep"] if k["i"] == i)
        if not cut.norm(sub):
            continue
        plain = cut.norm(sub.replace("|", ""))
        # 比长短，不比对上几个字：两遍识别得不一样（第二遍"美国取向小儿八国免税"），按字比会以为字幕写的是第一遍
        if len(plain) >= len(kept) + 3:
            continue   # 字幕比剩下的声音长：写了被剪掉的话，apply_ops 按原话对齐已经去掉了，不用再对
        chars = [(ch, pos[min(p, len(pos) - 1)]) for ch, p in doc_edit.char_map(sub, kept, 0)]
        for k in [k for k in new["keep"] if k["i"] == i]:
            a, b = doc_edit.entry_span(k, by_i[i])
            text = "".join(ch for ch, p in chars if a <= p < b)
            text = "|".join(l for l in text.split("|") if cut.norm(l))
            if text:
                k["text"] = text
    return new


def main():
    wd = sys.argv[1]
    sys.stdout.reconfigure(encoding="utf-8")
    chunks = json.load(open(os.path.join(wd, "chunks.json"), encoding="utf-8"))["chunks"]
    import script_ref
    res = judge(chunks, script=script_ref.load(wd))
    json.dump(res, open(os.path.join(wd, "restarts.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for c in res["candidates"]:
        print(f"#{c['i']:02d} {c['kind']:12s} {c['verdict']}（{c['by']}）「{c['text']}」 {c.get('why') or c['evidence']}")


if __name__ == "__main__":
    main()
