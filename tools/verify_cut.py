"""剪辑成片复核：把剪好的视频重新识别一遍（带逐字时间），和字幕逐字对照，找出明显错误。

用法：python verify_cut.py cut.mp4 subs.json [verify.json] [--words words.txt] [--model 模型目录] [--fix-timing] [--restore-kept edit.json]

--fix-timing：字幕快慢超标的行，按这次重新识别听到的开口时刻改 subs.json（只改时间，不改字），
再复查一遍。两次识别各有误差，但同一个字两边差 0.3 秒以上时，整段重新识别的时间更可信
（淘集 17.9 秒：分段识别把"年"拉长、"很多"时长为 0，字幕晚了 0.6 秒）。

--restore-kept：自动剪辑专用，按保留原话和本次剪后听写补字幕。独立检查和人工修改不会启用。

查四件事（都是用户在样片里挑出来过的毛病）：
1. 音画同步：音轨和画面是不是同一刻开始、一样长（淘集：声音晚 0.7 秒开始 → 每一刀都错）。
2. 字幕快慢：每行字幕出现的时刻和这行第一个字真正开口的时刻差多少（淘集 25 秒：字幕慢了）。
3. 多出来的话：听到了、字幕里没有的字 → 口误、半截话没剪干净（淘集 30 秒）。
   字幕里有、却没听到的字 → 可能把字剪掉了。
4. 重说：成片里同一串字在几秒内出现两遍 → 说了一半重来没剪掉。

problems（必须改）写进 verify.json，pipeline 交付前要求为空。识别本身有误差：
单字的出入、0.3 秒以内的快慢不报。
"""
import argparse
import difflib
import hashlib
import json
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from render import FFMPEG, FFPROBE  # noqa: E402
import asr_model  # noqa: E402
PUNCT = set("，。！？、；：,.!?;:\"'“”‘’（）()《》 \t\n|…—-·")

LATE = 0.30       # 字幕比开口晚/早超过这么多就报
EXTRA_MIN = 2     # 连续多出来/少了几个字才报
REPEAT_N = 5      # 几个字一样算重说（4 个字会把"说变就变 / 说没就没"这种对仗句误报）
REPEAT_WIN = 6.0  # 几秒内出现两遍


CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
CN_UNIT = {"十": 10, "百": 100, "千": 1000}


def cn2num(m):
    """"一千五百"→1500、"二零二六"→2026。单个字（"一个""十分"）不动。"""
    t = m.group()
    # "万一出问题"的"万"不是数；"千万别""百万"这种只有单位、没有数字字的，多半是副词，原样留着。
    
    lead = ""
    while t.startswith("万"):
        lead, t = lead + "万", t[1:]
    if len(t) <= 1 or not any(ch in CN_DIGIT for ch in t):
        return lead + t
    if not any(ch in CN_UNIT or ch == "万" for ch in t):
        return "".join(str(CN_DIGIT[ch]) for ch in t)
    total, section, num = 0, 0, 0
    for ch in t:
        if ch in CN_DIGIT:
            num = CN_DIGIT[ch]
        elif ch in CN_UNIT:
            section += (num or 1) * CN_UNIT[ch]
            num = 0
        elif ch == "万":
            total += (section + num) * 10000
            section, num = 0, 0
    return str(total + section + num)


def norm(t):
    """去标点、繁体转简体、汉字数字转阿拉伯数字再比（示例4：字幕"一千家"、重新听写成"1000家"，被当成多了一段话）。"""
    import re
    t = "".join(ch for ch in t if ch not in PUNCT)
    if os.name == "nt":
        from win_compat import simplified
        t = simplified(t)
    else:
        import ctypes
        from pathlib import Path
        convert = ctypes.CDLL(str(Path(__file__).resolve().parents[1]/"bin/vision.dylib")).simplifiedText
        convert.argtypes = (ctypes.c_char_p,ctypes.c_char_p,ctypes.c_size_t)
        result = ctypes.create_string_buffer(len(t)*8+16)
        if convert(t.encode(),result,len(result)):
            t = result.value.decode()
    return re.sub(r"[零〇一二两三四五六七八九十百千万]+", cn2num, t)


def probe(path):
    out = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "stream=codec_type,start_time,duration",
                          "-of", "json", path], capture_output=True, text=True, encoding="utf-8").stdout
    return {s["codec_type"]: s for s in json.loads(out)["streams"]}


def check_sync(path, P, W):
    st = probe(path)
    if "audio" not in st or "video" not in st:
        P.append({"kind": "sync", "msg": "成片缺音轨或画面"})
        return
    a, v = st["audio"], st["video"]
    d0 = float(a.get("start_time", 0)) - float(v.get("start_time", 0))
    if abs(d0) > 0.04:
        P.append({"kind": "sync", "msg": f"声音比画面{'晚' if d0 > 0 else '早'} {abs(d0):.2f} 秒开始"})
    if "duration" in a and "duration" in v:
        d1 = float(a["duration"]) - float(v["duration"])
        if abs(d1) > 0.1:
            W.append({"kind": "sync", "msg": f"声音比画面{'长' if d1 > 0 else '短'} {abs(d1):.2f} 秒"})


def speech_pcm(path):
    """16 kHz mono PCM with the same zero point for transcription and version checks."""
    return subprocess.check_output([FFMPEG, "-nostdin", "-v", "error", "-i", str(path), "-af",
                                    "aresample=async=1:first_pts=0", "-ac", "1", "-ar", "16000",
                                    "-f", "s16le", "pipe:1"])


def recognize(path, model_dir, prompt, *, provenance=None):
    pcm = speech_pcm(path)
    if provenance is not None:
        provenance["heard_pcm_sha256"] = hashlib.sha256(pcm).hexdigest()
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    del pcm
    model = asr_model.load(model_dir, device="cpu", compute_type="int8")
    segs, _ = model.transcribe(x, language="zh", beam_size=5, word_timestamps=True,
                               condition_on_previous_text=False, initial_prompt="以下是普通话口播，使用简体中文。" + prompt)
    chars = []  # (字, 开口时刻)
    for s in segs:
        for w in s.words or []:
            t = norm(w.word)
            for k, ch in enumerate(t):
                chars.append((ch, w.start + (w.end - w.start) * k / len(t)))
    return chars, onsets(x)


def onsets(x, sr=16000):
    """声音"静音 ≥ 0.2 秒后刚响起"的时刻。字幕正好卡在这种时刻上，说明它是对的：
    识别的时间会被音效、BGM 带偏（2026-10-31：带音效的成片上报了 3 处"字幕晚 0.4 秒"，波形上字幕都正卡在开口处）。"""
    hop = sr // 100
    n = len(x) // hop
    db = 20 * np.log10(np.sqrt((x[:n * hop].reshape(n, hop) ** 2).mean(axis=1)) + 1e-6)
    db = np.convolve(db, np.ones(5) / 5, mode="same")
    v = db > np.percentile(db, 10) + 14
    out, quiet = [], 0
    for i, on in enumerate(v):
        if on and quiet >= 20:
            out.append(i / 100)
        quiet = 0 if on else quiet + 1
    return np.array(out)


def check_text(subs, chars, P, W, ons=None):
    # 字幕逐字展开：(字, 第几行)
    tgt = [(ch, li, k) for li, s in enumerate(subs) for k, ch in enumerate(norm(s["text"]))]
    A = "".join(t[0] for t in tgt)
    B = "".join(ch for ch, _ in chars)
    
    # 不再报"没听到"，免得写字幕的模型为了过复核把对的字改回识别错字。漏剪、多出来的话照样能查出来。
    import script_ref
    KA, KB = [script_ref.key(c) for c in A], [script_ref.key(c) for c in B]
    first_heard = {}  # 行号 → 这行开口时刻（只认这行头两个字对上的）
    for op, a0, a1, b0, b1 in difflib.SequenceMatcher(None, KA, KB, autojunk=False).get_opcodes():
        if op == "equal":
            for k in range(a1 - a0):
                _, li, pos = tgt[a0 + k]
                if li not in first_heard and pos <= 1:
                    first_heard[li] = chars[b0 + k][1] - (0.18 if pos else 0)  # 第二个字对上就往前估一个字
            continue
        if b1 - b0 >= EXTRA_MIN and (op == "insert" or b1 - b0 > (a1 - a0) + 1):
            t = chars[b0][1]
            P.append({"kind": "extra", "t": round(t, 2),
                      "msg": f"{t:.1f} 秒听到字幕里没有的「{B[b0:b1]}」（口误、半截话没剪干净？）"})
        if a1 - a0 >= EXTRA_MIN and (op == "delete" or a1 - a0 > (b1 - b0) + 1):
            li = tgt[a0][1]
            P.append({"kind": "missing", "t": subs[li]["s"],
                      "msg": f"{subs[li]['s']:.1f} 秒字幕里的「{A[a0:a1]}」没听到（字被剪掉了？）"})
    for li, s in enumerate(subs):
        if li not in first_heard:
            continue
        d = s["s"] - first_heard[li]
        if ons is not None and len(ons) and np.min(np.abs(ons - s["s"])) <= 0.12:
            continue   # 字幕正卡在静音后的开口处，以波形为准
        if abs(d) > LATE:
            P.append({"kind": "timing", "t": round(s["s"], 2), "line": li, "heard": round(first_heard[li], 3),
                      "msg": f"{s['s']:.1f} 秒「{s['text']}」字幕比开口{'晚' if d > 0 else '早'} {abs(d):.2f} 秒"})


def check_repeat(chars, P):
    B = "".join(ch for ch, _ in chars)
    reported = -1
    for i in range(len(B) - REPEAT_N + 1):
        g = B[i:i + REPEAT_N]
        j = B.find(g, i + REPEAT_N)
        if j > 0 and chars[j][1] - chars[i][1] <= REPEAT_WIN and i > reported:
            P.append({"kind": "repeat", "t": round(chars[i][1], 2),
                      "msg": f"{chars[i][1]:.1f} 秒和 {chars[j][1]:.1f} 秒都说了「{g}」（重说没剪掉？）"})
            reported = j + REPEAT_N


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("subs")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--words", help="领域词文件，识别时当提示")
    ap.add_argument("--model", help="本地语音模型目录（默认使用工作台配置）")
    ap.add_argument("--fix-timing", action="store_true")
    ap.add_argument("--restore-kept", metavar="EDIT", help="自动剪辑时把留在原声里的漏词补回该剪辑决定和字幕")
    a = ap.parse_args()
    if a.model is None:
        try:
            a.model = asr_model.default_path()
        except (OSError, ValueError) as error:
            ap.error(str(error))
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    versions = {}
    if a.restore_kept:
        from review import fingerprint
        chunks_path = os.path.join(os.path.dirname(a.subs), "chunks.json")
        versions = {p: fingerprint(os.stat(p)) for p in (a.video, a.subs, a.restore_kept, chunks_path)}
    with open(a.subs, encoding="utf-8") as f:
        subs = json.load(f)
    prompt = open(a.words, encoding="utf-8").read().strip() if a.words and os.path.exists(a.words) else ""
    P, W = [], []
    check_sync(a.video, P, W)
    provenance = {}
    chars, ons = recognize(a.video, a.model, prompt, provenance=provenance)
    restored = []
    if a.restore_kept and not P:
        import kept_caption
        with open(a.restore_kept, encoding="utf-8") as f:
            edit = json.load(f)
        if edit.get("made_by"):  # 手写剪辑、工作台里直接改字幕都沿用原复核
            with open(chunks_path, encoding="utf-8") as f:
                restored, disputes = kept_caption.restore(edit, json.load(f)["chunks"], subs, chars)
                W.extend(disputes)
    check_text(subs, chars, P, W, ons)
    fixed = []
    if a.fix_timing and any(p["kind"] == "timing" for p in P):
        for p in P:
            if p["kind"] != "timing":
                continue
            li, t = p["line"], p["heard"]
            lo = subs[li - 1]["s"] + 0.2 if li else 0.0
            hi = subs[li]["e"] - 0.2
            t = round(min(max(t, lo), hi), 3)
            if li and abs(subs[li - 1]["e"] - subs[li]["s"]) < 0.01:
                subs[li - 1]["e"] = t
            fixed.append(f"{subs[li]['s']:.2f} → {t:.2f} 秒「{subs[li]['text']}」")
            subs[li]["s"] = t
        P = [p for p in P if p["kind"] == "sync"]
        check_text(subs, chars, P, W, ons)   # 改完复查
    check_repeat(chars, P)
    P.sort(key=lambda p: p.get("t", -1))
    res = {**provenance, "problems": P, "warnings": W, "fixed_timing": fixed, "heard": "".join(c for c, _ in chars),
           "heard_t": [(c, round(t, 2)) for c, t in chars]}
    out = a.out or os.path.join(os.path.dirname(os.path.abspath(a.subs)), "verify.json")
    if versions and any(fingerprint(os.stat(p)) != stamp for p, stamp in versions.items()):
        raise RuntimeError("复核期间剪辑文件已变动，请从剪辑步骤重新生成")
    if restored:
        import delivery
        res["restored_words"] = restored
        delivery.publish_verified_json(os.path.dirname(os.path.abspath(a.subs)),
                                       [(a.restore_kept, edit), (a.subs, subs), (out, res)])
        for change in restored:
            print(f"  #{change['i']:02d} {change['t']:.2f} 秒：字幕补回「{change['word']}」")
    else:
        if fixed:
            with open(a.subs, "w", encoding="utf-8") as f:
                json.dump(subs, f, ensure_ascii=False, indent=1)
        with open(out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=1)
    print(f"剪辑复核：{len(P)} 项必须改，{len(W)} 项提醒 → {out}")
    for f in fixed:
        print("  已校正字幕时间：", f)
    for p in P:
        print("  ✗", p["msg"])
    for w in W:
        print("  !", w["msg"])


if __name__ == "__main__":
    main()
