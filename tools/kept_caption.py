"""按保留的原话和本次剪后音轨的逐字听写，把 AI 只从字幕里删掉的词放回。"""
import re
from collections import defaultdict
from difflib import SequenceMatcher

import cut
import script_ref
from review_rules import HEADER as PROMPT_HEADER


# 分段听写也漏了时，只补行首常用的口头连接词。实词、数字和姓名必须有原段依据。
CONNECTORS = {"那么", "然后"}
EDGE_SLOP = 0.6  # 分段与整片听写的行边界可差约半秒


def alignment(caption, spoken):
    return SequenceMatcher(None, [script_ref.key(c) for c in caption],
                           [script_ref.key(c) for c in spoken], autojunk=False).get_opcodes()


def letter_positions(lines):
    return [(li, offset) for li, line in enumerate(lines) for offset, ch in enumerate(line) if ch.isalnum()]


def source_omissions(kept, by_i):
    """缺词属于哪个保留项，按段内原话定位，不能把下一段的开头补到上一段末尾。"""
    gaps = defaultdict(list)
    sources = []
    base, first_line = 0, 0
    for entry in kept:
        lines = entry["text"].split("|")
        positions = letter_positions(lines)
        caption = script_ref.norm(entry["text"])
        chunk = by_i[entry["i"]]
        original = cut.heard_text(chunk)
        if entry.get("keep_text"):
            start, size = cut.find_span(original, entry["keep_text"], entry.get("keep_at"))
            if start < 0:
                raise ValueError(f"保留项 #{entry['i']:02d} 的裁声范围与分段听写不同，请从剪辑步骤重新生成")
            original = original[start:start + size]
        spoken = script_ref.norm(original)
        sources.append(spoken)
        ops = alignment(caption, spoken)
        # 只有原段作依据时，要求是单纯删词，且每个字有落在保留段内的时长。
        # 老格式没有逐字时间，或段内明确裁过声时，须经剪后听写印证。
        timed = [w["e"] > w["s"] and w["s"] < chunk["e"] and w["e"] > chunk["s"]
                 for w in chunk.get("words") or [] for ch in w["w"] if ch.isalnum()]
        clean = (not entry.get("keep_text") and not PROMPT_HEADER.search(chunk.get("text", ""))
                 and all(op in ("equal", "insert") for op, *_ in ops))
        for op, pos, _, start, end in ops:
            if op != "insert":
                continue
            if pos < len(positions):
                li, offset = positions[pos]
            elif positions:
                li, last = positions[-1]
                offset = last + 1  # 在末尾标点前插入
            else:
                li, offset = 0, 0
            word = spoken[start:end]
            plausible = clean and end <= len(timed) and all(timed[start:end])
            gaps[base + pos].append((first_line + li, offset, word, plausible))
        base += len(caption)
        first_line += len(lines)
    return sources, gaps


def connector_at_break(word, pos, start, end, caption, hearing, times, right_start, source_context):
    """分段漏听的连接词，须有两侧一致且唯一的原话、可信的时间和相邻字幕行。"""
    if word not in CONNECTORS or pos < 2 or start < 2 or len(caption) - pos < 2:
        return False
    left, right = caption[pos - 2:pos], caption[pos:pos + 2]
    return (hearing[start - 2:start] == left and hearing[end:end + 2] == right
            and left + right in source_context and caption.count(left + right) == 1
            and 0 < times[end] - times[start] <= 0.8
            and 0 <= times[start] - times[start - 1] <= 0.8
            and abs(times[start] - right_start) <= EDGE_SLOP)


def prompt_fragment(raw, word):
    for header in PROMPT_HEADER.finditer(raw):
        phrase = script_ref.norm(re.split(r"[。！？.!?\n]", raw[header.start():], maxsplit=1)[0])
        if word in phrase or phrase in word:
            return True
    return False


def script_at_break(script, word, left, right, caption, local_hearing):
    """补分段漏听的行首短词。文案要唯一，剪后听写和两侧保留原话也要对上。"""
    width = 4
    if (not script or not 2 <= len(word) <= 4 or len(left) != width or len(right) < width + 1
            or not all("\u4e00" <= ch <= "\u9fff" for ch in word)
            or caption.count(left + right) != 1 or local_hearing != left + word + right):
        return False
    # 文案可能省略一句里顺口加的「就」。只拿它两侧作定位，补回原声真实听到的字。
    anchors = {left + word + right[:width]}
    if right.startswith("就"):
        anchors.add(left + word + right[1:width + 1])
    return sum(script.count(anchor) for anchor in anchors) == 1


def is_manual(entry):
    # 两个手改入口都在 fix 开头留标记，文案/词库后续可能追加说明。
    return ((entry.get("fix") or "").startswith(("用户改字幕", "用户在文稿里改了字幕"))
            or entry.get("why") in ("用户要求加回", "用户在文稿里加回"))


def restore(edit, chunks, subs, heard, *, script="", only_confirmed=False):
    """同时更新两份内存对象的文字，返回逐词证据和需要回听的分歧。"""
    kept = edit["keep"]
    owners = [n for n, k in enumerate(kept) for _ in k["text"].split("|")]
    lines = [line for k in kept for line in k["text"].split("|")]
    if lines != [s["text"] for s in subs]:
        raise ValueError("剪辑决定与剪出的字幕不是同一版，请从剪辑步骤重新生成")
    by_i = {c["i"]: c for c in chunks}
    sources, gaps = source_omissions(kept, by_i)
    locations = letter_positions(lines)
    caption = "".join(lines[li][offset] for li, offset in locations)
    heard = [(ch, t) for ch, t in heard if ch.isalnum()]
    hearing = "".join(ch for ch, _ in heard)
    times = [t for _, t in heard]
    ops = alignment(caption, hearing)
    changes, warnings = [], []
    manual = [is_manual(k) for k in kept]

    for op, pos, _, start, end in ops:
        if op != "insert":
            continue
        word = hearing[start:end]
        candidates = gaps.pop(pos, [])
        # 明确的连续重说仍交由原复核，不能给漏剪的一遍补上字幕就放行。
        if caption[:pos].endswith(word) or caption[pos:].startswith(word):
            continue
        sound = [script_ref.key(ch) for ch in word]
        matched = [row for row in candidates if [script_ref.key(ch) for ch in row[2]] == sound]
        evidence = "两遍听写"
        if len(matched) == 1:
            li, offset, word, _ = matched[0]
        elif not candidates and 0 < pos < len(locations):
            left, _ = locations[pos - 1]
            li, offset = locations[pos]
            a, b = owners[left], owners[li]
            if left == li or manual[a] or kept[b].get("keep_text"):
                continue
            if a != b and kept[b]["i"] != kept[a]["i"] + 1:
                continue
            context = sources[b] if a == b else sources[a][-2:] + sources[b][:2]
            if not kept[a].get("keep_text") and connector_at_break(
                    word, pos, start, end, caption, hearing, times, subs[li]["s"], context):
                evidence = "剪后连接词"
            else:
                before, after = caption[max(0, pos - 4):pos], caption[pos:pos + 5]
                if (a == b or start < 4 or end >= len(times)
                        or not sources[a].endswith(before) or not sources[b].startswith(after)
                        or not 0 < times[end] - times[start] <= .8
                        or not 0 < times[start] - times[start - 1] <= .8
                        or not script_at_break(script, word, before, after, caption, hearing[start - 4:end + 5])):
                    continue
                evidence = "文案与剪后听写"
        else:
            continue
        if manual[owners[li]] or prompt_fragment(by_i[kept[owners[li]]["i"]].get("text", ""), word):
            continue
        if not (subs[li]["s"] - EDGE_SLOP <= times[start] <= times[end - 1] <= subs[li]["e"] + EDGE_SLOP):
            continue
        changes.append({"line": li, "offset": offset, "i": kept[owners[li]]["i"], "word": word,
                        "t": round(times[start], 3), "evidence": evidence})

    for pos, candidates in (gaps.items() if not only_confirmed else ()):
        if len(candidates) != 1:
            continue
        li, offset, word, plausible = candidates[0]
        if not plausible or manual[owners[li]]:
            continue
        row = {"line": li, "offset": offset, "i": kept[owners[li]]["i"], "word": word}
        # 剪后把两侧的话连贯听出来，唯独没有该词：保留分歧，给出回听位置。
        # 若连相邻字幕也漏听，保留有时长的原词，原复核仍会检查字幕是否有声。
        for op, a, b, start, _ in ops:
            if (op == "equal" and a <= max(pos - 2, 0) and b >= min(pos + 2, len(caption)) and a < b):
                t = times[start + min(pos, b - 1) - a]
                if subs[li]["s"] - EDGE_SLOP <= t <= subs[li]["e"] + EDGE_SLOP:
                    warnings.append({"kind": "kept_word_uncertain", "t": round(t, 2),
                                     "msg": f"{t:.1f} 秒 #{row['i']:02d} 分段识别有「{word}」，剪后听写未听到，请回听"})
                break
            if op == "delete" and a <= pos <= b:
                changes.append({**row, "t": round(subs[li]["s"], 3), "evidence": "原段有逐字时间，剪后缺听"})
                break

    # 从后向前插入，原有改字、标点和分行不因前面补字而错位。
    changes.sort(key=lambda c: (c["line"], c["offset"]))
    for change in reversed(changes):
        li, offset = change["line"], change["offset"]
        line = subs[li]["text"]
        subs[li]["text"] = line[:offset] + change["word"] + line[offset:]
    first = 0
    for k in kept:
        count = len(k["text"].split("|"))
        k["text"] = "|".join(s["text"] for s in subs[first:first + count])
        first += count
    for change in changes:
        k = kept[owners[change["line"]]]
        note = f"{change['evidence']}，字幕补回「{change['word']}」"
        k["fix"] = "；".join(filter(None, [k.get("fix"), note]))
    return changes, warnings
