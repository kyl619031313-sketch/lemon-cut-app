"""把识别结果（字级时间戳）切成单行字幕。

用法：python make_subs.py transcript.json subs.json [每行最多字数]

规则：
- 优先在标点处断行，其次在词边界断，不在词内部断（B04）。
- 每行不超过 max_chars 个字；显示时去掉逗号、句号，保留问号、感叹号。
- 相邻两条间隔小于 0.4 秒时，前一条延长到下一条开始，避免字幕闪烁。
"""
import json
import re
import sys

BREAK_PUNCT = "，。！？、；：,.!?;:"
KEEP_PUNCT = "？！?!"


def clean(text):
    text = "".join(ch for ch in text if ch not in BREAK_PUNCT or ch in KEEP_PUNCT)
    return re.sub(r"\s+", "", text).replace("?", "？").replace("!", "！")


def visible_len(text):
    return len(clean(text))


def split_segment(words, max_chars):
    lines, cur = [], []
    for w in words:
        token = w["w"].strip()
        if not token:
            continue
        if cur and visible_len("".join(x["w"] for x in cur) + token) > max_chars:
            lines.append(cur)
            cur = []
        cur.append(w)
        if token[-1] in BREAK_PUNCT and visible_len("".join(x["w"] for x in cur)) >= 4:
            lines.append(cur)
            cur = []
    if cur:
        # 末尾只剩 1～2 个字时并到上一行（不超限的话），避免孤字
        if lines and visible_len("".join(x["w"] for x in cur)) <= 2 and\
                visible_len("".join(x["w"] for x in lines[-1] + cur)) <= max_chars + 1:
            lines[-1] += cur
        else:
            lines.append(cur)
    return [{"s": l[0]["s"], "e": l[-1]["e"], "text": clean("".join(x["w"] for x in l))} for l in lines]


def main():
    src, out = sys.argv[1], sys.argv[2]
    max_chars = int(sys.argv[3]) if len(sys.argv) > 3 else 10
    segs = json.load(open(src, encoding="utf-8"))
    subs = []
    for seg in segs:
        subs += split_segment(seg["words"], max_chars)
    subs = [s for s in subs if s["text"]]
    for a, b in zip(subs, subs[1:]):
        if b["s"] - a["e"] < 0.4:
            a["e"] = b["s"]
        else:
            a["e"] += 0.2  # 句尾多留一点阅读时间
    json.dump(subs, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for s in subs:
        print(f"[{s['s']:6.2f}-{s['e']:6.2f}] {s['text']}")


if __name__ == "__main__":
    main()
