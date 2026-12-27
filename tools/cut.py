"""按剪辑决定剪出新视频，并生成新时间线上的字幕。

用法：python cut.py edit.json chunks.json audio16k.wav 输出视频.mp4 输出字幕.json

- 保留段 = 语音段前后各留一点余量，保护字头字尾（B02）。
- 停顿统一压到约 0.32 秒（PAD_TAIL + PAD_HEAD），不判断是刻意留白还是想词（2026-11-04 用户同意"口播没有留白，
  所有停顿都当气口"）；原本就短于这个的原样保留。
- 字幕行在语音段内按"有声时长"均分字数定时，比按总时长均分更贴口型。
- 保留项可以带 keep_text：一段里有"说了一半重来"时，只保留这部分原话（按逐字时间切，切点在字与字的空隙里）。
"""
import difflib
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from chunks import envelope_db, load  # noqa: E402
from render import FFMPEG  # noqa: E402

PAD_HEAD, PAD_TAIL = 0.12, 0.20
MAX_GAP = 0.32   
HOP = 0.01


PUNCT = set("，。、；：？！,.;:?!…·\"'“”‘’（）()《》 　﹐﹔")


def norm(t):
    return "".join(ch for ch in t if ch not in PUNCT)


def heard_text(c):
    """这一段识别出的原话（去掉标点），逐字时间拼起来；文稿编辑里"选中几个字剪掉"按这串字的位置算。"""
    return norm("".join(w["w"] for w in c["words"])) if c.get("words") else norm(c["text"])


def find_span(joined, keep_text, at=None):
    """keep_text 在原话 joined 里的位置，返回 (起点, 长度)，找不到返回 (-1, 0)。
    at：文稿编辑给的确切起点（同一段里有重复的字时，按文字找会找到第一处）。"""
    target = norm(keep_text)
    n = len(target)
    if at is not None and joined[at:at + n] == target:
        return at, n
    pos = joined.find(target)
    if pos < 0 and target:
        # AI 写 keep_text 时常顺手改了错字（"圆周"写成"圆桌"），识别也可能多一个字少一个字：
        # 在原文里找最像的一截（长短可以差 3 个字），七成以上对得上就算
        best, best_r = None, 0.0
        for p in range(len(joined)):
            for m in range(max(1, n - 3), n + 4):
                if p + m > len(joined):
                    break
                r = difflib.SequenceMatcher(None, joined[p:p + m], target, autojunk=False).ratio()
                if r > best_r:
                    best, best_r = (p, m), r
        if best and best_r >= 0.7:
            pos, n = best
    return pos, n


def trim_chunk(c, keep_text, at=None):
    """一段里有"说了一半重来"时，只保留 keep_text 这部分（按识别出的原话写，标点不要紧）。
    用逐字时间找到这部分的第一个字和最后一个字，切点放在前后两个字之间空隙的中点，不切到字。
    返回改过 s/e 的段，并带 hard_s / hard_e（keep_ranges 不再往外留余量，免得把删掉的字带回来）。"""
    words = c.get("words") or []
    if not words:
        raise SystemExit(f"#{c['i']:02d} 没有逐字时间，不能用 keep_text（重新跑 chunks.py）")
    chars = [(ch, wi) for wi, w in enumerate(words) for ch in norm(w["w"])]
    joined = "".join(ch for ch, _ in chars)
    pos, n = find_span(joined, keep_text, at)
    if pos < 0:
        raise SystemExit(f"#{c['i']:02d} 里找不到 keep_text「{keep_text}」（识别原文：{c['text']}）")
    w0, w1 = chars[pos][1], chars[pos + n - 1][1]
    t = dict(c)
    t["s"] = round(words[w0]["s"], 3)
    t["e"] = round(words[w1]["e"], 3)
    t["hard_s"] = round((words[w0 - 1]["e"] + words[w0]["s"]) / 2, 3) if w0 > 0 else None
    t["hard_e"] = round((words[w1]["e"] + words[w1 + 1]["s"]) / 2, 3) if w1 + 1 < len(words) else None
    t["words"] = words[w0:w1 + 1]
    return t


def effective_chunks(kept, all_chunks):
    """每个保留项对应的段（有 keep_text 的换成裁过的段），和 kept 一一对应。
    同一段可以出现在多个保留项里：一段中间有一遍重复（没有停顿，没法拆段），就写两个保留项，
    各带 keep_text，中间那遍重复不写（淘集 #00「美国取消小包裹免税」说了两遍）。"""
    by_i = {c["i"]: c for c in all_chunks}
    return [trim_chunk(by_i[k["i"]], k["keep_text"], k.get("keep_at")) if k.get("keep_text") else dict(by_i[k["i"]])
            for k in kept]


def lint(edit, all_chunks):
    """剪之前就能查出的错：字幕写了这一截声音里没说的话（2026-10-31 DeepSeek 复测：#13 字幕写了
    「在不确定的一年」，这句的声音在 #12、被裁掉了）。返回问题清单。重说、碎片由 restarts.py 判断。"""
    out = []
    eff = effective_chunks(edit["keep"], all_chunks)
    for k, c in zip(edit["keep"], eff):
        heard = norm("".join(w["w"] for w in c["words"])) if c.get("words") else norm(c["text"])
        sub = norm(k["text"]).replace("|", "")
        # 识别会漏字（n1 #08 只识别出"用来测评"，实际说的是"其实它就是用来帮我们测品"）：
        # 这截声音的时长装得下这么多字（每秒 ≤ 7 字；n1 #08 实测 6.6 字/秒，淘集 DS 版 #13 是 7.7）就当是识别漏了，不报
        if len(sub) <= 7.0 * (c["e"] - c["s"]):
            sub = heard
        for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, sub, heard, autojunk=False).get_opcodes():
            if op in ("insert", "replace") and a1 - a0 >= 3 and (a1 - a0) > (b1 - b0) + 1 or\
                    op == "delete" and a1 - a0 >= 3:
                out.append(f"保留项 #{k['i']:02d}：字幕里的「{sub[a0:a1]}」在这一截声音里没有（这截识别原文：{heard}）。"
                           f"要么删掉这几个字，要么把说这句的那一段保留下来")
    return out


def keep_ranges(kept, eff, all_chunks):
    ranges = []
    for n, (k, c) in enumerate(zip(kept, eff)):
        prev_end = max([x["e"] for x in all_chunks if x["e"] <= c["s"] and x["i"] != c["i"]], default=0.0)
        next_start = min([x["s"] for x in all_chunks if x["s"] >= c["e"] and x["i"] != c["i"]], default=c["e"] + 1)
        s = max(c["s"] - PAD_HEAD, (prev_end + c["s"]) / 2)  # 不吃到被删段的声音
        e = min(c["e"] + PAD_TAIL, (c["e"] + next_start) / 2)
        # 段内裁剪：切点固定在字与字的空隙里（不越过去，免得带回删掉的字）；
        
        if c.get("hard_s") is not None:
            s = max(c["hard_s"], c["s"] - PAD_HEAD)
        if c.get("hard_e") is not None:
            e = min(c["hard_e"], c["e"] + PAD_TAIL)
        prev = eff[n - 1] if n else {}
        joinable = c.get("hard_s") is None and prev.get("hard_e") is None   # 裁过的边不能合并，否则会把删掉的字带回来
        if ranges and joinable and prev.get("i") == k["i"] - 1 and c["s"] - prev["e"] <= MAX_GAP:
            ranges[-1]["e"] = e  # 原本就连着说，整段保留
            ranges[-1]["chunks"].append(k["i"])
        else:
            ranges.append({"s": round(s, 3), "e": round(e, 3), "chunks": [k["i"]]})
    return ranges


def trim_unheard(c, db, floor):
    """段尾（段头）在最后（第一）个识别出的字之外、隔着一段静音还有声音：那是识别漏掉的半截话
    （淘集 #03 结尾"当面聊清……11月"，"11月"说了一半重来，识别没听出来）。在静音最轻处切掉。"""
    words = c.get("words") or []
    if not words:
        return []
    voiced = db > floor + 14
    cuts = []
    last_e = words[-1]["e"]
    i, end = int(last_e / HOP), int(c["e"] / HOP)
    while i < end and voiced[i]:                    # 最后一个字的余音
        i += 1
    j = i
    while j < end and not voiced[j]:
        j += 1
    if j - i >= 15 and voiced[j:end].sum() >= 20:   # 静音 ≥0.15 秒，之后还有 ≥0.2 秒的声音
        t = round((i + int(np.argmin(db[i:j]))) * HOP, 3)
        if c.get("hard_e") is None or t < c["hard_e"]:
            c["hard_e"], c["e"] = t, min(c["e"], t)
            cuts.append(f"#{c['i']:02d} 结尾 {t:.2f} 之后有识别漏掉的声音，切掉")
    first_s = words[0]["s"]
    i, beg = int(first_s / HOP), int(c["s"] / HOP)
    while i > beg and voiced[i]:
        i -= 1
    j = i
    while j > beg and not voiced[j]:
        j -= 1
    if i - j >= 15 and voiced[beg:j].sum() >= 20:
        t = round((j + int(np.argmin(db[j:i]))) * HOP, 3)
        if c.get("hard_s") is None or t > c["hard_s"]:
            c["hard_s"], c["s"] = t, max(c["s"], t)
            cuts.append(f"#{c['i']:02d} 开头 {t:.2f} 之前有识别漏掉的声音，切掉")
    return cuts


def line_times_words(chunk, lines):
    """有逐字时间时：按字数比例把每行对到识别出的字上，行从它第一个字开口时开始。
    字幕文字和识别原文可能有个别错字改动，按比例对齐不受影响。没有逐字时间返回 None。"""
    chars = []
    for w in chunk.get("words") or []:
        t = norm(w["w"])
        for k in range(len(t)):
            chars.append((t[k], w["s"] + (w["e"] - w["s"]) * k / len(t)))
    chars = [(ch, t) for ch, t in chars if chunk["s"] - 0.05 <= t <= chunk["e"]]
    rec = "".join(ch for ch, _ in chars)
    target = "".join(norm(l) for l in lines)
    if not rec or not target or abs(len(rec) - len(target)) > 0.3 * len(target):
        return None
    # 字幕的第 n 个字 → 识别原文的第几个字（相同的字直接对上，改过的字按位置对上）
    to_rec = [0] * (len(target) + 1)
    for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, target, rec, autojunk=False).get_opcodes():
        for k in range(a0, a1):
            to_rec[k] = min(b0 + (k - a0) * max(b1 - b0, 1) // max(a1 - a0, 1), len(rec) - 1)
    bounds, acc = [chunk["s"]], 0
    for l in lines[:-1]:
        acc += len(norm(l))
        bounds.append(min(max(chars[to_rec[min(acc, len(target) - 1)]][1], bounds[-1]), chunk["e"]))
    bounds.append(chunk["e"])
    return list(zip(bounds[:-1], bounds[1:]))


def line_times(chunk, lines, db, floor):
    """在语音段内按有声帧均分字数，返回每行 (开始, 结束)，原片时间。有逐字时间就按字对齐。"""
    by_words = line_times_words(chunk, lines)
    if by_words:
        return by_words
    a, b = int(chunk["s"] / HOP), int(chunk["e"] / HOP)
    voiced = (db[a:b] > floor + 14).astype(float) + 0.15  # 无声帧也给一点权重
    cum = np.concatenate([[0], np.cumsum(voiced)])
    total = cum[-1]
    lens = [len(l) for l in lines]
    if not any(lens):  # AI 只删空字幕却保留了声音：先给空行留时间，剪后还能按原声补词。
        lens = [1] * len(lines)
    bounds, acc = [chunk["s"]], 0
    for n in lens:
        acc += n
        idx = np.searchsorted(cum, total * acc / sum(lens))
        bounds.append(min(chunk["s"] + min(idx, b - a) * HOP, chunk["e"]))   # 帧取整可能超出段尾 0.01 秒
    return list(zip(bounds[:-1], bounds[1:]))


def plan_cut(edit, chunks, db, log=print):
    """算出保留哪几段原片（ranges，原片时间）和新时间线上的字幕（subs）。剪辑和文稿编辑的秒出预览共用，
    保证预览看到的就是成片的剪法。返回 (ranges, subs, owner)，owner[n] = 第 n 行字幕属于第几个保留项。"""
    floor = chunks["noise_floor_db"]
    all_chunks = chunks["chunks"]
    eff = effective_chunks(edit["keep"], all_chunks)   # keep_text：段内只保留一部分
    # 段内切点：识别给的字时间有误差，在 ±0.12 秒里找声音最轻的那一刻下刀，免得切掉半个字
    for c in eff:
        for key in ("hard_s", "hard_e"):
            if c.get(key) is not None:
                a, b = int((c[key] - 0.12) / HOP), int((c[key] + 0.12) / HOP)
                c[key] = round((a + int(np.argmin(db[a:b]))) * HOP, 3)
        # 切点挪动后，段的起止要落在切点以内，否则字幕时间会超出保留范围
        if c.get("hard_s") is not None and c["s"] < c["hard_s"]:
            c["s"] = c["hard_s"]
        if c.get("hard_e") is not None and c["e"] > c["hard_e"]:
            c["e"] = c["hard_e"]
    for c in eff:
        for msg in trim_unheard(c, db, floor):
            log(msg)

    ranges = keep_ranges(edit["keep"], eff, all_chunks)

    # 原片时间 → 新时间线
    def remap(t):
        acc, best = 0.0, None
        for r in ranges:
            if r["s"] <= t <= r["e"]:
                return acc + t - r["s"]
            # 不在任何保留段里（字幕时间比切点多出一点）：贴到最近的那一段边上
            for edge, v in ((r["s"], acc), (r["e"], acc + r["e"] - r["s"])):
                if best is None or abs(t - edge) < best[0]:
                    best = (abs(t - edge), v)
            acc += r["e"] - r["s"]
        return best[1]

    subs, owner = [], []
    for n, (k, c) in enumerate(zip(edit["keep"], eff)):
        lines = k["text"].split("|")
        for line, (s, e) in zip(lines, line_times(c, lines, db, floor)):
            subs.append({"s": round(remap(s), 3), "e": round(remap(e), 3), "text": line})
            owner.append(n)
    for a_, b_ in zip(subs, subs[1:]):
        a_["e"] = b_["s"] if b_["s"] - a_["e"] < 0.5 else a_["e"] + 0.15
    if subs:
        subs[-1]["e"] += 0.2
    return ranges, subs, owner


def main():
    edit_path, chunks_path, wav, out_video, out_subs = sys.argv[1:6]
    edit = json.load(open(edit_path, encoding="utf-8"))
    chunks = json.load(open(chunks_path, encoding="utf-8"))
    all_chunks = chunks["chunks"]
    x, sr = load(wav)
    db = envelope_db(x, sr)
    ranges, subs, _ = plan_cut(edit, chunks, db)

    # FFmpeg 剪接：每段音频首尾 8ms 淡入淡出，防止接缝爆音
    video = os.path.join(os.path.dirname(os.path.abspath(edit_path)), edit["video"])
    parts, labels = [], []
    for j, r in enumerate(ranges):
        d = r["e"] - r["s"]
        parts.append(f"[0:v]trim={r['s']}:{r['e']},setpts=PTS-STARTPTS[v{j}];"
                     # first_pts=0：声音比画面晚开始时补静音，保证按同一个时间轴剪（见 pipeline 的提取音频）
                     f"[0:a]aresample=async=1:first_pts=0,atrim={r['s']}:{r['e']},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d=0.008,afade=t=out:st={d - 0.008:.3f}:d=0.008[a{j}];")
        labels.append(f"[v{j}][a{j}]")
    graph = "".join(parts) + "".join(labels) + f"concat=n={len(ranges)}:v=1:a=1[v][a]"
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", video, "-filter_complex", graph,
                    "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "14", "-preset", "fast",
                    "-c:a", "aac", "-b:a", "256k", out_video], check=True)

    json.dump(subs, open(out_subs, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    total = sum(r["e"] - r["s"] for r in ranges)
    print(f"{len(ranges)} 段，原片 {all_chunks[-1]['e']:.1f}s → 剪后 {total:.1f}s")
    for r in ranges:
        print(f"  保留 {r['s']:7.2f}-{r['e']:7.2f}  语音段 {r['chunks']}")
    for s in subs:
        print(f"[{s['s']:6.2f}-{s['e']:6.2f}] {s['text']}")


if __name__ == "__main__":
    main()
