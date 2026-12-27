"""按音量把口播切成语音段，每段单独识别。

用法：python chunks.py audio16k.wav chunks.json [模型目录] [提示词]
      python chunks.py --fill-gaps audio16k.wav chunks.json [模型目录]   （给已有的识别结果补听漏掉的话）

提示词：这条口播的领域词（比如"Ozon、炮灰店、精品店、上品"），识别模型不认识行业词时
会写成同音错字（"炮灰店"→"泡位店"），给了提示词能少错很多。

整段识别会把"说了一半重来"的两遍合成一句、时间戳也会漂；
按停顿切开逐段识别，文字更准，时间被限制在段内。
"""
import json
import sys
import wave

import numpy as np

HOP = 0.01  # 10ms


def load(path):
    with wave.open(path, "rb") as wf:
        x = np.frombuffer(wf.readframes(wf.getnframes()), np.int16).astype(np.float32) / 32768.0
    return x, 16000


def envelope_db(x, sr):
    hop = int(sr * HOP)
    n = len(x) // hop
    frames = x[: n * hop].reshape(n, hop)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    db = 20 * np.log10(rms + 1e-6)
    # 50ms 平滑，避免辅音间的瞬间低谷被当成停顿
    k = 5
    return np.convolve(db, np.ones(k) / k, mode="same")


def speech_chunks(db, min_gap=0.3, min_len=0.15, margin_db=14):
    floor = np.percentile(db, 10)
    voiced = db > floor + margin_db
    chunks, start = [], None
    for i, v in enumerate(voiced):
        if v and start is None:
            start = i
        elif not v and start is not None:
            chunks.append([start, i])
            start = None
    if start is not None:
        chunks.append([start, len(voiced)])
    merged = []
    for c in chunks:
        if merged and (c[0] - merged[-1][1]) * HOP < min_gap:
            merged[-1][1] = c[1]
        else:
            merged.append(c)
    return [(a * HOP, b * HOP) for a, b in merged if (b - a) * HOP >= min_len], floor


def _norm(t):
    return "".join(ch for ch in t if ch.isalnum())


def fill_gaps(model, x, sr, db, floor, chunk, prompt):
    """段中间"有声音、却没识别出字"的空档单独再听一遍，补进 words 和 text。
    2026-10-30 淘集测试1 #00：「美国取消小包裹免税」说了两遍，识别只给了一遍，第二遍的 1.6 秒
    被一个逗号吞掉了；后面的重说检测、剪辑决定都看不到它，成片里就留下了重复。
    判断：相邻两个字的开口间隔 > 0.95 秒，且前一个字开口 0.45 秒之后还有 ≥ 0.5 秒的声音。"""
    words, voiced, added = chunk["words"], db > floor + 14, []
    k = 0
    while k + 1 < len(words):
        a, b = words[k], words[k + 1]
        g0, g1 = a["s"] + 0.45, b["s"]
        if g1 - g0 > 0.5 and voiced[int(g0 / HOP):int(g1 / HOP)].sum() * HOP >= 0.5:
            s0 = a["e"] if a["e"] < g1 - 0.5 and _norm(a["w"]) else a["s"]   # 被吞掉的字（逗号、拖长的字）从它开口算起
            segs, _ = model.transcribe(x[int((s0 - 0.05) * sr): int(g1 * sr)], language="zh", beam_size=5,
                                       initial_prompt=prompt, word_timestamps=True)
            new = [{"w": w.word, "s": round(s0 - 0.05 + w.start, 3), "e": round(s0 - 0.05 + w.end, 3)}
                   for seg in segs for w in (seg.words or []) if _norm(w.word)]
            if new:
                keep_a = [a] if _norm(a["w"]) and s0 == a["e"] else []
                if keep_a:
                    words[k:k + 1] = keep_a + new
                else:
                    words[k:k + 1] = new
                added.append((round(s0, 2), "".join(w["w"] for w in new)))
                k += len(new)
                continue
        k += 1
    if added:
        chunk["text"] = "".join(w["w"] for w in words)
        chunk["filled"] = [f"{t:.2f} 秒补听到「{w}」" for t, w in added]
    return added


def fill_existing(audio, path, model_dir):
    import asr_model
    d = json.load(open(path, encoding="utf-8"))
    x, sr = load(audio)
    db = envelope_db(x, sr)
    model = asr_model.load(model_dir, device="cpu", compute_type="int8")
    for c in d["chunks"]:
        for t, w in fill_gaps(model, x, sr, db, d["noise_floor_db"], c, "以下是普通话口播，使用简体中文。"):
            print(f"#{c['i']:02d} {t:.2f} 秒补听到：{w}", flush=True)
    json.dump(d, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def main():
    if sys.argv[1] == "--fill-gaps":
        return fill_existing(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "models/faster-whisper-small")
    audio, out = sys.argv[1], sys.argv[2]
    model_dir = sys.argv[3] if len(sys.argv) > 3 else "models/faster-whisper-small"
    prompt = "以下是普通话口播，使用简体中文。" + (sys.argv[4] if len(sys.argv) > 4 else "")
    x, sr = load(audio)
    db = envelope_db(x, sr)
    spans, floor = speech_chunks(db)

    import asr_model
    model = asr_model.load(model_dir, device="cpu", compute_type="int8")
    result = []
    for i, (s, e) in enumerate(spans):
        a, b = max(0, s - 0.1), min(len(x) / sr, e + 0.1)
        segs, _ = model.transcribe(x[int(a * sr): int(b * sr)], language="zh", beam_size=5,
                                   initial_prompt=prompt, word_timestamps=True)
        segs = list(segs)
        text = "".join(seg.text.strip() for seg in segs)
        # 每个词的时间（原片秒数）：一段里有"说了一半重来"时，剪辑可以只保留其中一部分（cut.py 的 keep_text）
        words = [{"w": w.word, "s": round(a + w.start, 3), "e": round(a + w.end, 3)}
                 for seg in segs for w in (seg.words or [])]
        result.append({"i": i, "s": round(s, 2), "e": round(e, 2), "text": text, "words": words})
        fill_gaps(model, x, sr, db, floor, result[-1], prompt)
        text = result[-1]["text"]
        print(f"#{i:02d} [{s:6.2f}-{e:6.2f}] {text}", flush=True)
    json.dump({"noise_floor_db": round(float(floor), 1), "chunks": result},
              open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
