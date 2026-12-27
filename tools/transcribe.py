"""语音识别：输出带字级时间戳的 JSON（work/transcript.json）。"""
import json
import sys

from faster_whisper import WhisperModel

audio = sys.argv[1]
out = sys.argv[2]
model_size = sys.argv[3] if len(sys.argv) > 3 else "medium"

import wave

import numpy as np

# 输入须是 16k 单声道 wav；自己读入，绕开 PyAV 版本不兼容
with wave.open(audio, "rb") as wf:
    samples = np.frombuffer(wf.readframes(wf.getnframes()), np.int16).astype(np.float32) / 32768.0

model = WhisperModel(model_size, device="cpu", compute_type="int8")
segments, info = model.transcribe(
    samples,
    language="zh",
    word_timestamps=True,
    vad_filter=True,
    initial_prompt="以下是普通话口播，使用简体中文和标点。",
)

result = []
for seg in segments:
    words = [{"w": w.word, "s": round(w.start, 3), "e": round(w.end, 3)} for w in seg.words]
    result.append({"s": round(seg.start, 3), "e": round(seg.end, 3), "text": seg.text.strip(), "words": words})
    print(f"[{seg.start:7.2f}-{seg.end:7.2f}] {seg.text.strip()}", flush=True)

with open(out, "w", encoding="utf-8") as f:
    json.dump(result, f, ensure_ascii=False, indent=1)
