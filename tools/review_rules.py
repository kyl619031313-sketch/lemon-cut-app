"""Read-only checks on caption text, recorded edits and a single cut's timed ASR."""
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from operator import itemgetter
import math
import re


EDIT = "subtitle_edit_unapplied"
HINT = "subtitle_prompt_echo"
REPEAT = "speech_repeat_interrupted"
LABELS = {EDIT: "字幕改字落实", HINT: "识别提示混入字幕", REPEAT: "中断后重说"}
HINT_MESSAGE = "这段字幕混入了识别提示词，剪后听写未听到这串提示。"
REPEAT_MESSAGE = "疑似重说，请听一下"

# Only affirmative, explicit replacements. Generated fixes also use bare X → Y.
QUOTED_FIX = re.compile(
    r'[“「"]([^”」"\n]+)[”」"]\s*[，,]?\s*(?:按上下文)?\s*'
    r'(?:改(?:为|成)?|应(?:为|作)|换(?:成|为)|更正为|纠正为|[→⇒])\s*[“「"]([^”」"\n]+)[”」"]')
GENERATED_FIX = re.compile(r"(?:按文案|专名纠错表|客户词库（读音一样）)[:：]\s*([^→⇒]+)[→⇒]([^→⇒]+)")
HEADER = re.compile(r"(?:关键词|提示词|术语表|词汇表)\s*[:：]")
NATIVE_LEAD = re.compile(r"以下是普通话口播[，,|\s]*使用简体中文[。.！!|\s]*$")
TERM = re.compile(r"[、，,；;|\s]*([\w-]+)")
TRAILER = re.compile(r"(?:使用|请用|请以|输出|采用)(?:简体中文|普通话|标准中文)")
OPEN_END = re.compile(r"(?:的|在|把|向|给|以及|需要|取决于|意味着)$")
BREAK = re.compile(r"(?:…+|\.{2,}|—{2,}|-{2,})\s*$")
EMPHASIS = re.compile(r"^(?:再次|再说一遍|重复一遍|重要的是|不仅|不只|不但|不是|一方面)")


@dataclass(frozen=True)
class Caption:
    s: float
    e: float
    text: str


@dataclass(frozen=True)
class Finding:
    message: str
    output: tuple
    source: tuple | None = None
    later: tuple | None = None


@dataclass
class Result:
    total: int = 0
    checked: int = 0
    findings: list = field(default_factory=list)


def chars(text):
    return "".join(c.casefold() for c in text if c.isalnum())


def seconds(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def interval(row):
    if isinstance(row, dict) and seconds(row.get("s")) and seconds(row.get("e")) and row["s"] < row["e"]:
        return row["s"], row["e"]
    return None


def replacements(note):
    pairs = []
    if not isinstance(note, str):
        return pairs
    for clause in re.split("[｜；;。\n]", note):
        if re.search(r"不要|不用改|不应|不改|无需|不必|别把|未决定|保留原|建议|可能|疑似|是否|[?？]", clause):
            continue
        generated = GENERATED_FIX.fullmatch(clause.strip())
        for match in ([generated] if generated else QUOTED_FIX.finditer(clause)):
            old, new = (s.strip() for s in match.groups())
            if chars(old) and chars(new) and chars(old) != chars(new) and (old, new) not in pairs:
                pairs.append((old, new))
    return pairs


def forms(old, new):
    # Prefer the longer spelling when one is a prefix of the other.
    return "|".join(re.escape(word) for word in sorted((chars(old), chars(new)), key=len, reverse=True))


def edited_text(text, pairs):
    value = chars(text)
    for old, new in pairs:
        value = re.sub(forms(old, new), chars(new), value)
    return value


def caption_list(rows):
    if not isinstance(rows, list) or not rows:
        return []
    caps = []
    for row in rows:
        span = interval(row)
        if not span or not isinstance(row.get("text"), str) or (caps and span[0] < caps[-1].s):
            return []
        caps.append(Caption(*span, row["text"]))
    return caps


def visible_lines(captions, keywords):
    """Match render.build's snapped keyword window and extended-caption midpoint.
    Use only unambiguous visible text, since a keyword may replace a caption.
    """
    windows = []
    for kw in keywords:
        span = interval(kw)
        if not span:
            return [None] * len(captions)
        if kw.get("snap", True):
            overlap, best = max(((min(span[1], c.e) - max(span[0], c.s), c) for c in captions),
                                key=lambda pair: pair[0])
            if overlap > 0:
                span = best.s, best.e
        if kw.get("style") == "two_lines":
            # The key replaces the current line. The lead may repeat a previous one.
            text = kw.get("key")
        else:
            parts = kw.get("parts")
            text = "".join(p[0] for p in parts) if isinstance(parts, list) and all(
                isinstance(p, list) and p and isinstance(p[0], str) for p in parts) else None
        windows.append((span, text))

    result = []
    for i, cap in enumerate(captions):
        end = cap.e
        if i + 1 < len(captions) and 0 < captions[i + 1].s - end < .6:
            end = captions[i + 1].s
        mid = (cap.s + end) / 2
        active = [(span, text) for span, text in windows if span[0] <= mid <= span[1]]
        if not active:
            result.append(cap)
        elif len(active) == 1 and isinstance(active[0][1], str) and active[0][1]:
            (s, e), text = active[0]
            lo, hi = max(s, cap.s), min(e, cap.e)
            result.append(Caption(lo, hi, text) if lo < hi else None)
        else:
            result.append(None)
    return result


def timed_hearing(rows):
    """Reject missing, reversed or malformed ASR instead of aligning to another cut."""
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if (not isinstance(row, (list, tuple)) or len(row) != 2 or not isinstance(row[0], str)
                or not seconds(row[1]) or (out and row[1] < out[-1][1])):
            return []
        word = chars(row[0])
        if word:
            out.append((word, row[1]))
    return out


def hearing_window(heard, start, end):
    lo = bisect_left(heard, start, key=itemgetter(1))
    hi = bisect_left(heard, end, lo=lo, key=itemgetter(1))
    return heard[lo:hi]


def hint_templates(text, terms):
    """Recognize the archived instruction frame or the original chunks.py prompt."""
    for head in HEADER.finditer(text):
        limit = min(len(text), head.end() + 180)
        pos = head.end()
        entries = set()
        last = pos
        while match := TERM.match(text, pos, limit):
            literal = chars(match[1])
            if literal not in terms:
                break
            entries.add(literal)
            last = pos = match.end()
        native = NATIVE_LEAD.search(text, max(0, head.start() - 32), head.start())
        if native and len(entries) >= 2:
            yield native.start(), last, entries
            continue
        tail = TRAILER.search(text, head.end(), limit)
        if tail and not HEADER.search(text, head.end(), tail.start()):
            entries = {chars(w) for w in re.split(r"[|、，,；;。\s]+", text[head.end():tail.start()])} & terms
            if len(entries) >= 2:
                yield head.start(), tail.end(), entries


def unheard_hint(entries, heard):
    # A spoken glossary, a single missed term or missing hearing cannot establish leakage.
    spoken = chars(heard)
    return bool(spoken) and sum(entry not in spoken for entry in entries) >= 2


def hint_terms(text):
    return {chars(w) for w in re.split(r"[、，,；;\s]+", text) if len(chars(w)) >= 2}


def source_phrase(chunk, phrase, edge=None):
    """Anchor a unique phrase. ASR can assign zero duration to individual characters."""
    if not interval(chunk):
        return None
    phrase = chars(phrase)
    timeline = []
    words = chunk.get("words")
    if isinstance(words, list) and words:
        for word in words:
            if (not isinstance(word, dict) or not isinstance(word.get("w"), str)
                    or not seconds(word.get("s")) or not seconds(word.get("e")) or word["s"] > word["e"]):
                return None
            timeline.extend((c, word["s"], word["e"]) for c in chars(word["w"]))
        full = "".join(c for c, _, _ in timeline)
    else:
        full = chars(chunk["text"])
    if not phrase or full.count(phrase) != 1:
        return None
    if (edge == "start" and not full.startswith(phrase)) or (edge == "end" and not full.endswith(phrase)):
        return None
    if not timeline:
        return interval(chunk)
    offset = full.index(phrase)
    start, end = timeline[offset][1], timeline[offset + len(phrase) - 1][2]
    return (start, end) if start < end else None


def check_fixes(pairs, lines, chunk, staged):
    # Check a replacement only within this retained segment, in its delivered captions.
    found = []
    text = "".join(chars(c.text) for c in lines)
    for old, new in pairs:
        a, b = chars(old), chars(new)
        if a not in staged and b not in staged:
            continue
        matches = list(re.finditer(forms(old, new), text))
        if not matches or any(m[0] == b for m in matches):
            continue
        start, stop = matches[0].span()
        offset = 0
        matched = []
        for cap in lines:
            end = offset + len(chars(cap.text))
            if offset < stop and start < end:
                matched.append(cap)
            offset = end
        excerpt = "｜".join(c.text for c in matched)
        message = f"剪辑决定要求把「{old}」改为「{new}」，这段字幕仍为「{excerpt}」。"
        found.append(Finding(message, (matched[0].s, matched[-1].e), source_phrase(chunk, old)))
    return found


def inspect_hints(captions, heard, terms, chunks):
    result = Result(total=len(captions))
    runs = []
    run = []
    for cap in captions:
        if cap is None or not terms or not hearing_window(heard, cap.s - 1.5, cap.e + 1.5):
            run = []
            continue
        result.checked += 1
        if not run or cap.s - run[-1].e > .6:
            run = []
            runs.append(run)
        run.append(cap)

    for run in runs:
        text = "|".join(c.text for c in run)
        ends = []
        offset = 0
        for cap in run:
            offset += len(cap.text)
            ends.append(offset)
            offset += 1
        for start, end, entries in hint_templates(text, terms):
            first, last = run[bisect_right(ends, start)], run[bisect_left(ends, end)]
            nearby = hearing_window(heard, first.s - 1.5, last.e + 1.5)
            if not unheard_hint(entries, "".join(w for w, _ in nearby)):
                continue
            anchors = [anchor for row in chunks if (anchor := source_phrase(row, text[start:end]))]
            source = anchors[0] if len(anchors) == 1 else None
            result.findings.append(Finding(HINT_MESSAGE, (first.s, last.e), source))
    return result


def prefix_completion(first, second):
    if not 6 <= len(first) <= 24 or len(second) < len(first) + 4:
        return False
    head = second[:len(first)]
    return (head == first or (len(first) >= 10 and head[:3] == first[:3] and head[-3:] == first[-3:]
                              and sum(a != b for a, b in zip(first, head)) == 1))


def heard_span(cap, expected, heard):
    take = hearing_window(heard, cap.s, cap.e)
    if len(take) < 2 or "".join(w for w, _ in take) != expected:
        return None
    first, last = take[0][1], take[-1][1]
    if last <= first or first - cap.s > .65:
        return None
    return first, cap.e


def interrupted_repeat(left, right, first, second, heard):
    if not 0 <= second.s - first.e <= .6 or not 0 <= right["s"] - left["e"] <= 5:
        return None
    raw = first.text.strip()
    a, b = chars(raw), chars(second.text)
    unfinished = BREAK.search(raw) or (not re.search(r"[。！？.!?；;]$", raw) and OPEN_END.search(a))
    if (not unfinished or EMPHASIS.search(a) or not prefix_completion(a, b)
            or BREAK.search(second.text.strip()) or OPEN_END.search(b)):
        return None
    source = source_phrase(left, a, "end")
    if not source or not source_phrase(right, b, "start"):
        return None
    early, late = heard_span(first, a, heard), heard_span(second, b, heard)
    if not early or not late or not 0 <= late[0] - early[1] <= .8:
        return None
    return Finding(REPEAT_MESSAGE, early, source, late)


def evaluate(edit, plan, subtitles, chunks, heard, terms):
    """One version per call. Never read old attempts, calibration answers or another project."""
    results = {key: Result() for key in LABELS}
    raw = caption_list(plan.get("subtitles")) if isinstance(plan, dict) else []
    if not raw:
        return results
    keywords = plan.get("keywords", [])
    if not isinstance(keywords, list):
        return results
    visible = visible_lines(raw, keywords)
    chunk_rows = chunks.get("chunks") if isinstance(chunks, dict) else None
    if not isinstance(chunk_rows, list):
        chunk_rows = []
    source = {row["i"]: row for row in chunk_rows if interval(row) and type(row.get("i")) is int
              and isinstance(row.get("text"), str)}
    heard = timed_hearing(heard)
    results[HINT] = inspect_hints(visible, heard, terms, source.values())

    keep = edit.get("keep") if isinstance(edit, dict) else None
    timeline = caption_list(subtitles) if subtitles is not None else raw
    if (not timeline or not isinstance(keep, list) or not keep
            or not all(isinstance(k, dict) and type(k.get("i")) is int
                       and isinstance(k.get("text"), str) for k in keep)):
        return results
    line_counts = [len(k["text"].split("|")) for k in keep]
    kept = {k["i"] for k in keep}
    if sum(line_counts) != len(timeline) or len(kept) != len(keep):
        return results
    # A removed, duplicated or shifted render-plan line must never borrow the adjacent line's time.
    by_window = {}
    for cap, line in zip(raw, visible):
        window = cap.s, cap.e
        by_window[window] = None if window in by_window else line
    groups = {}
    pos = 0
    for item, count in zip(keep, line_counts):
        cut_lines = timeline[pos:pos + count]
        pos += count
        pairs = replacements(item.get("fix"))
        comparable = all(edited_text(a, pairs) == edited_text(b.text, pairs)
                         for a, b in zip(item["text"].split("|"), cut_lines))
        lines = [by_window.get((c.s, c.e)) for c in cut_lines]
        results[EDIT].total += 1
        if not comparable or not all(lines):
            continue
        idx = item["i"]
        chunk = source.get(idx)
        results[EDIT].checked += 1
        for finding in check_fixes(pairs, lines, chunk, chars(item["text"])):
            # Do not echo a private glossary as a side effect of quoting a bad subtitle.
            if any(finding.output[0] < f.output[1] and f.output[0] < finding.output[1]
                   for f in results[HINT].findings):
                finding = Finding("剪辑决定的改字未落实；本段字幕含识别提示词。", finding.output, finding.source)
            results[EDIT].findings.append(finding)
        groups[idx] = cut_lines

    repeat = results[REPEAT]
    for left, right in zip(chunk_rows, chunk_rows[1:]):
        if not isinstance(left, dict) or not isinstance(right, dict):
            continue
        i, j = left.get("i"), right.get("i")
        if type(i) is not int or type(j) is not int or i == j or i not in kept or j not in kept:
            continue
        repeat.total += 1
        if not heard or i not in source or j not in source or i not in groups or j not in groups:
            continue
        first, second = groups[i][-1], groups[j][0]
        if not all(hearing_window(heard, c.s, c.e) for c in (first, second)):
            continue
        repeat.checked += 1
        finding = interrupted_repeat(left, right, first, second, heard)
        if finding:
            repeat.findings.append(finding)
    return results
