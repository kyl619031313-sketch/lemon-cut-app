"""F 音效 + BGM：给渲染好的视频重新混音，视频流直接复制，不用重渲染画面。

用法：python mix.py 计划.json 输入.mp4 输出.mp4 [--bgm 曲目.mp3] [--start 秒]

计划里的配置（都可省略）：
  "audio": {"bgm": "audio/bgm/853.mp3", "bgm_offset": 0, "bgm_under": 5, "sfx": true}

做法（用户要求：口播不做频段上的精修，原声，只调音量）：
- 人声：原声，只整体调音量；成片 -11 LUFS（参考视频 ref-01/03 约 -11～-12；2026-10-29 用户反馈"人声有点太小"，从 -12 调到 -11），限幅器只削最尖的峰。
- BGM：原曲不做 EQ，按整体响度比人声低 bgm_under dB（默认 5；用户反馈"bgm 可以稍微小一点点"，从 3 调到 5），全程恒定音量，头尾淡入淡出。
- 音效：按计划里的 "sfx" 清单挂（{"t": 秒, "sound": SFX 里的名字, "rel"/"dur"/"align" 可选}），
  音量按"最响的 0.1 秒"和人声对齐，默认只比人声低 2～5 dB——抖音口播的音效是要听得见的。
"""
import argparse
import json
import os
import re
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
from render import FFMPEG, FFPROBE, FPS, voice_fx_frames  # noqa: E402
import bgm_policy as bgmp  # noqa: E402

SR = 48000
TARGET_LUFS, TARGET_TP = -11.0, -1.0
BGM_UNDER = 18   
SFX_GAIN_DB = -1  


VOICE_DUCK_DB = 5.5          # 有人声时 BGM 再自动压低这么多 dB（规范 4–6；12-20 实测 5.5 时 BGM 比人声低约 18 dB 全频）
TEMPLATE_BGM_FADE = (0.5, 1.0)   # 头淡入 / 尾淡出秒数
# 圆窗期间的扩音器/电话感变声：只留 400–3200 Hz，压缩后轻微软削波，跟画面逐帧硬切进出。
VOICE_FX_AF = ("highpass=f=400,highpass=f=400,lowpass=f=3200,lowpass=f=3200,"
               "acompressor=threshold=-24dB:ratio=4:attack=5:release=60,asoftclip=type=tanh")


def decode(path, start=0.0, dur=None, af=None):
    cmd = [FFMPEG, "-v", "error", "-ss", str(start), "-i", path] + (["-t", str(dur)] if dur else []) +\
          (["-af", af] if af else []) + ["-vn", "-ac", "2", "-ar", str(SR), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True).stdout, np.float32).reshape(-1, 2).copy()


# "听得见的响度"：只用来**测量**，不改声音。手机、笔记本喇叭基本放不出 200 Hz 以下，
# 按全频响度对齐的话，低音多的曲子实际听起来偏小，钢琴吉他这类中频多的曲子偏大

HEAR = "highpass=f=200:poles=2,highpass=f=200:poles=2"


def lufs(x, af=None):
    """用 ffmpeg ebur128 测整段响度；af 先过一道滤镜再测（只影响测量）。"""
    chain = (af + "," if af else "") + "ebur128"
    p = subprocess.run([FFMPEG, "-hide_banner", "-nostats", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                        "-af", chain, "-f", "null", "-"], input=x.astype(np.float32).tobytes(),
                       capture_output=True)
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", p.stderr.decode("utf-8", "ignore"))[-1])


def db(v):
    return 10 ** (v / 20)


# ---------------------------------------------------------------- 音效库

# 抖音口播常见的音效类型 → Mixkit 免费音效（可商用、免署名）。
# rel：音效最响的 0.1 秒比人声最响处低多少 dB；align：按声音开头还是最响处对齐到 cue 时间。
SFX_DIR = os.path.join(os.path.dirname(__file__), "..", "work", "audio", "sfx")
SFX = {
    "impact":  {"id": 2655, "rel": -4, "align": "start", "use": "砸字、开场钩子"},
    "swoosh":  {"id": 3115, "rel": -3, "align": "peak", "use": "文字切换、轻转场"},
    "whoosh":  {"id": 1490, "rel": -2, "align": "peak", "use": "画面收缩、大转场"},
    "swipe":   {"id": 2627, "rel": -3, "align": "peak", "use": "画面放大回来"},
    "fail":    {"id": 2876, "rel": -4, "align": "start", "use": "吐槽、痛点（滑稽的失败音）"},
    "buzz":    {"id": 950, "rel": -5, "align": "start", "use": "否定、别这么做（答错蜂鸣）"},
    "correct": {"id": 952, "rel": -4, "align": "start", "use": "肯定、结论（答对音）"},
    "sparkle": {"id": 3082, "rel": -3, "align": "start", "use": "产品亮相、揭晓"},
    "click":   {"id": 275, "rel": -5, "align": "start", "use": "鼠标操作"},
    "typing":  {"id": 1386, "rel": -9, "align": "start", "offset": 13.5, "use": "打字、填表"},
    "check":   {"id": 1120, "rel": -5, "align": "start", "use": "步骤完成、打勾"},
    "crickets": {"id": 1927, "rel": -4, "align": "start", "use": "冷场、尴尬（综艺虫鸣）"},
    "pop":     {"id": 3005, "rel": -4, "align": "start", "use": "关键词弹出"},
    
    "ding_idea":    {"id": "fs407258", "rel": -3, "align": "start",
                     "use": "灵光一闪：揭晓答案、方法或观点出场（Ding! idea，Saya13）"},
    "ding_sparkle": {"id": "fs511485", "rel": -3, "align": "start",
                     "use": "轻亮点：关键词、亮点弹出（cartoon wink magic sparkle，MLaudio）"},
    "ding_cash":    {"id": "fs184438", "rel": -3, "align": "start",
                     "use": "提到钱：赚钱、收益、成交、省钱（Cash Register Fake，CapsLok）"},
}


def speech_envelope(x, win=0.02, attack=0.05, release=0.30):
    """人声有无的 0–1 包络：20 ms 能量比整段第 95 百分位低 30 dB 以内算在说话，再按起落时间平滑。"""
    hop = int(win * SR)
    m = len(x) // hop
    if m == 0:
        return np.zeros(len(x))
    rms = np.sqrt(np.mean(x[:m * hop].mean(axis=1).reshape(m, hop) ** 2, axis=1) + 1e-12)
    level = 20 * np.log10(rms)
    on = (level > np.percentile(level, 95) - 30).astype(np.float64)
    a_up, a_dn = np.exp(-win / attack), np.exp(-win / release)
    env, cur = np.empty(m), 0.0
    for i, v in enumerate(on):
        cur = v + (cur - v) * (a_up if v > cur else a_dn)
        env[i] = cur
    out = np.repeat(env, hop)
    return np.concatenate([out, np.full(len(x) - len(out), env[-1])])


def voice_fx_mask(plan, plan_dir, template, t0, n):
    """圆窗在画面上的帧 → 采样级 0/1 遮罩（两端 5 ms 斜坡防爆音，仍是 1 帧内硬切）。"""
    video = os.path.join(plan_dir, plan.get("video", ""))
    info = subprocess.run([FFPROBE, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                          capture_output=True, text=True)
    try:
        duration = float(info.stdout.strip())
    except ValueError:
        return None
    frames = voice_fx_frames(plan, template, duration, start=t0, frames=int(np.ceil(n / SR * FPS)))
    if not frames:
        return None
    mask = np.zeros(n)
    for f in frames:
        mask[int(f * SR / FPS):int((f + 1) * SR / FPS)] = 1.0
    ramp = int(0.005 * SR)
    return np.convolve(mask, np.ones(ramp) / ramp, mode="same")


def win_peak_db(x, win=0.1):
    """最响的 win 秒的 RMS（dB）：短音效和人声用同一把尺子比。"""
    m = x.mean(1) if x.ndim == 2 else x
    w = int(win * SR)
    c = np.cumsum(np.concatenate([[0], m.astype(np.float64) ** 2]))
    r = (c[w:] - c[:-w]) / w
    return 10 * np.log10(r.max() + 1e-12), int(np.argmax(r) + w // 2)


def register_template_sfx():
    for name in ("ab_swoosh","ab_click","ab_slide","ab_page"):
        SFX[name] = {"rel": -3, "align":"start", "use":"模板音效"}


register_template_sfx()


def load_sfx(name, dur=None):
    d = SFX[name]
    # 无采样的短音效。保留原事件时点和混音增益。
    length = min(float(dur or .32), .32)
    t = np.arange(max(1,round(SR*length)))/SR
    seed = sum((i+1)*ord(c) for i,c in enumerate(name))
    noise = np.random.default_rng(seed).standard_normal(len(t))
    if name in ("ab_slide","ab_swoosh","ab_page"):
        width = {"ab_page":3,"ab_slide":12,"ab_swoosh":27}[name]
        y = np.convolve(noise,np.ones(width)/width,"full")[:len(t)]*np.sin(np.pi*t/length)**2
    else:
        y = (np.sin(2*np.pi*(420+seed%900)*t)+noise*.16)*np.exp(-t*(66 if name=="ab_click" else 23))
    return np.column_stack((y,y)).astype(np.float32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan")
    ap.add_argument("inp")
    ap.add_argument("out")
    ap.add_argument("--bgm", default=None)
    ap.add_argument("--start", type=float, default=0.0, help="输入视频在计划时间轴上的起点（测试片段用）")
    ap.add_argument("--template", choices=("auto", "A", "B", "C", "D"), default="auto")
    args = ap.parse_args()
    if args.template in ("A", "B", "C", "D"):
        register_template_sfx()
    plan_dir = os.path.dirname(os.path.abspath(args.plan))
    plan = json.load(open(args.plan, encoding="utf-8"))
    cfg = plan.get("audio", {})
    t0 = args.start
    cues = plan.get("sfx", []) if cfg.get("sfx", True) else []
    if args.template in ("A", "B", "C", "D") and any(c.get("sound") not in ("ab_swoosh", "ab_click", "ab_slide", "ab_page") for c in cues):
        raise ValueError("A/B 音效仅支持已准备的本地候选；请先修正计划")

    voice = decode(args.inp)
    n = len(voice)
    v_lufs = lufs(voice)
    voice *= db(TARGET_LUFS - 1 - v_lufs)          # 先放到 -15，留 1 dB 给 BGM 和音效
    mix = voice.copy()
    log = [f"人声 {v_lufs:.1f} LUFS → {TARGET_LUFS - 1:.0f}"]
    
    if args.template in ("A", "B") and not cfg.get("voice_fx", True):
        log.append("圆窗变声：已关闭（audio.voice_fx=false）")
    elif args.template in ("A", "B", "C", "D"):
        fx_mask = voice_fx_mask(plan, plan_dir, args.template, t0, n)
        if fx_mask is not None:
            fx = decode(args.inp, af=VOICE_FX_AF)[:n] * db(TARGET_LUFS - 1 - v_lufs)
            if len(fx) < n:
                fx = np.concatenate([fx, np.zeros((n - len(fx), 2), np.float32)])
            on = fx_mask > 0.5
            # 变声前后响度一致：按圆窗这几段的均方根对齐，不让变声段忽大忽小
            fx *= np.sqrt(np.mean(voice[on] ** 2) / max(np.mean(fx[on] ** 2), 1e-12))
            mix = voice * (1 - fx_mask[:, None]) + fx * fx_mask[:, None]
            log.append(f"圆窗变声 {on.sum() / SR:.2f} 秒（{VOICE_FX_AF.split(',')[0]}…{VOICE_FX_AF.split(',')[3]}，跟画面逐帧切）")

    
    
    
    bgm_path = None if cfg.get("bgm_off") else (   # 关闭优先，--bgm 也不覆盖
        args.bgm or (os.path.join(plan_dir, cfg["bgm"]) if cfg.get("bgm") else None))
    if bgm_path and not os.path.isfile(bgm_path):
        raise FileNotFoundError(f"BGM_MISSING: 配乐文件找不到：{os.path.basename(bgm_path)}（{bgm_path}）。"
                                "请在界面里重新关联这首曲子，或说「不要配乐」；不会自动换成别的曲子。")
    if bgm_path:
        off = cfg.get("bgm_offset", 0.0) + t0
        dur = n / SR
        # 硬规则：B 组干货商务只能用沉稳/商务曲，可爱俏皮曲一律换掉。
        
        # 显式 --bgm，或计划里是绝对路径且文件名与标记一致才豁免；其余（含自动选曲）照旧走 B 组过滤。
        bgm_cfg = str(cfg.get("bgm") or "")
        relinked = bool(args.bgm) or (os.path.isabs(bgm_cfg) and bool(cfg.get("relinked_bgm_name"))
                                      and os.path.basename(bgm_cfg) == cfg.get("relinked_bgm_name"))
        if relinked and args.template == "B" and not bgmp.is_business(bgm_path):
            log.append(f"B 组配乐 {os.path.basename(bgm_path)} 为用户指定或重新关联的原曲，保留（不做商务曲过滤）")
        elif args.template == "B" and not bgmp.is_business(bgm_path):
            fallback = bgmp.pick_business(dur)
            if fallback:
                log.append(f"B 组配乐风格不符，已从 {os.path.basename(bgm_path)} 换为 {os.path.basename(fallback)}")
                bgm_path = fallback
        bgm_filter = "highpass=f=200" if args.template in ("A", "B", "C", "D") else None
        bgm = decode(bgm_path, off, dur + 0.1, af=bgm_filter)[:n]
        if len(bgm) < n:   # 曲子比视频短：从头再接一遍，接口处交叉淡化 2 秒，避免硬切
            full = decode(bgm_path, af=bgm_filter)
            xf = int(2.0 * SR)
            out = full.copy()
            while len(out) < n + SR:
                ramp_in = np.linspace(0, 1, xf)[:, None]
                head = full.copy()
                out[-xf:] = out[-xf:] * (1 - ramp_in) + head[:xf] * ramp_in
                out = np.concatenate([out, head[xf:]])
            off_i = int(cfg.get("bgm_offset", 0.0) * SR + t0 * SR)
            bgm = out[off_i:off_i + n]
        under = 13 if args.template in ("A", "B", "C", "D") else cfg.get("bgm_under", BGM_UNDER)
        b_lufs, b_hear, v_hear = lufs(bgm), lufs(bgm, HEAR), lufs(voice, HEAR)
        ref = v_hear - b_hear          # BGM 放到和人声"听起来一样响"要加多少 dB
        gain = np.full(n, db(ref - under))
        # 试音用：bgm_under_steps = [[起始秒, under], ...]，分段换音量，让人耳挑档
        for st, uu in cfg.get("bgm_under_steps", []):
            gain[int(max(0, st - t0) * SR):] = db(ref - uu)
        # 头 0.4 秒淡入，尾 1.5 秒淡出；A/B 模板按字体规范 §2.1 头 0.5 / 尾 1.0，有人声再压 4 dB
        idx = np.arange(n)
        fade_in, fade_out = TEMPLATE_BGM_FADE if args.template in ("A", "B", "C", "D") else (0.4, 1.5)
        gain *= np.minimum(1, idx / (fade_in * SR)) * np.minimum(1, (n - idx) / (fade_out * SR))
        if args.template in ("A", "B", "C", "D"):
            gain *= db(-VOICE_DUCK_DB * speech_envelope(voice))
            # 按实际音效时长避让，结束后 0.2 秒回到原音量；重叠音效取较低音量。
            duck = np.ones(n, dtype=np.float64)
            for cue in cues:
                if cue.get("sound") not in SFX:
                    raise ValueError("未知音效: " + str(cue.get("sound")))
                sound = load_sfx(cue["sound"], cue.get("dur"))
                _, peak = win_peak_db(sound)
                start = int((float(cue["t"]) - t0) * SR)
                if cue.get("align", SFX[cue["sound"]]["align"]) == "peak":
                    start -= peak
                end = start + len(sound)
                lo, hi = max(0, start), min(n, end)
                if hi > lo:
                    duck[lo:hi] = np.minimum(duck[lo:hi], db(-7))
                lo, hi = max(0, end), min(n, end + int(0.2 * SR))
                if hi > lo:
                    ramp = db(-7) + (1 - db(-7)) * (np.arange(lo, hi) - end) / (0.2 * SR)
                    duck[lo:hi] = np.minimum(duck[lo:hi], ramp)
            gain *= duck
        mix += bgm * gain[:, None]
        if args.template in ("A", "B", "C", "D"):
            # 实测值写进日志，供实机校准：成片里 BGM 比人声低多少（全频 / 听得见的）
            bgm_out = bgm * gain[:, None]
            log.append(f"实测 BGM 比人声低：全频 {TARGET_LUFS - 1 - lufs(bgm_out):.1f} dB，"
                       f"听得见的 {v_hear - lufs(bgm_out, HEAR):.1f} dB（含人声时压低 {VOICE_DUCK_DB:.1f} dB）")
        log.append(f"BGM {os.path.basename(bgm_path)}：全频 {b_lufs:.1f} / 听得见的 {b_hear:.1f} LUFS，"
                   f"按听得见的响度比人声低 {under} dB，" +
                   ("配乐已高通 200 Hz" if bgm_filter else "原曲不做 EQ") +
                   ("，音效时避让 7 dB" if args.template in ("A", "B", "C", "D") else "、不避让"))

    sfx_bus = np.zeros_like(mix)
    if cues:
        v_ref, _ = win_peak_db(voice)
        cnt = 0
        for c in cues:
            y = load_sfx(c["sound"], c.get("dur"))
            d = SFX[c["sound"]]
            pk_db, pk_i = win_peak_db(y)
            
            
            y = y * db(v_ref + c.get("rel", d["rel"]) - pk_db + cfg.get("sfx_gain_db", SFX_GAIN_DB))
            i = int((c["t"] - t0) * SR) - (pk_i if c.get("align", d["align"]) == "peak" else 0)
            if i >= n or i + len(y) <= 0:
                continue
            if i < 0:
                y, i = y[-i:], 0
            y = y[: n - i]
            mix[i:i + len(y)] += y
            sfx_bus[i:i + len(y)] += y
            cnt += 1
        log.append(f"音效 {cnt} 个")

    # 按"人声 + BGM"推到目标响度，音效不算在里面，再用限幅器把峰压在 -2.9 dBFS 以下
    # （音效的高频瞬态经 AAC 编码会冒出 2～3 dB，留足余量）。
    
    
    # 限幅会吃掉一点人声响度，所以把"人声 + BGM"单独过一遍限幅、测响度、补上差值（两轮就收敛）。
    # 不能用"限幅后的成片 - 音效"来估：音效的尖峰被削过，减出来全是杂音，会把人声估得太响（11-04 第一次就这样，人声反而更小）
    ln = "alimiter=limit=0.72:attack=1:release=80:level=false"
    base = mix - sfx_bus
    gain = TARGET_LUFS - lufs(base)

    def limit(x):
        return np.frombuffer(subprocess.run(
            [FFMPEG, "-v", "error", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-", "-af", ln,
             "-f", "f32le", "-"], input=x.astype(np.float32).tobytes(), capture_output=True).stdout,
            np.float32).reshape(-1, 2)
    for _ in range(2):
        gain += TARGET_LUFS - lufs(limit(base * db(gain)))
    mix *= db(gain)
    log.append(f"人声 + BGM 推到 {TARGET_LUFS:.0f} LUFS（音效不参与，免得音效多了把人声压小）")
    raw = mix.astype(np.float32).tobytes()
    subprocess.run([FFMPEG, "-v", "error", "-y", "-i", args.inp, "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-af", f"{ln},aresample={SR}",
                    "-c:a", "aac", "-b:a", "256k", "-movflags", "+faststart", args.out],
                   input=raw, check=True)
    for line in log:
        print("[混音]", line)
    print("done ->", args.out)


if __name__ == "__main__":
    main()
