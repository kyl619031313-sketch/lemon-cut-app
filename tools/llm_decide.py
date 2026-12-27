"""让大模型完成流水线里的两步 AI 判断（剪辑决定 / 效果计划），不需要人在对话里操作。

用法：python llm_decide.py edit|plan 工作目录 [--provider deepseek] [--model deepseek-v4-flash] [--out 文件名]

- 输入：pipeline.py 写出的 AI 任务单（ai_task_edit.md / ai_task_plan.md），加上规则文件
  （效果计划会附上 导演规则.md 全文、render.py 的计划格式说明、mix.py 的音效表）。
- 输出：edit.json / plan.json，里面记下 made_by（哪家哪个模型），方便对比实验。
- 效果计划写完会自动跑 qa.py；有"必须改"的问题就把问题清单发回给模型修改，最多 2 轮。
- 剪辑决定写完会真剪一遍（cut.py）再复核（verify_cut.py：重新识别成片，查没剪干净的口误、重说、
  被剪掉的字）；有问题就把"哪一段、哪几个字"发回给模型修改，最多 2 轮。
  （2026-10-31：淘集测试1 里 DeepSeek 留下半截话、重说没剪干净，提示词叮嘱不够，要程序验收。）
- 密钥：环境变量或项目根目录的 .env（DEEPSEEK_API_KEY=...），.env 不进 git。
- DeepSeek 的接口和 OpenAI 格式兼容：POST https://api.deepseek.com/chat/completions。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

import case_rules
import templates
import bgm_policy as bgmp

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
# 模型接口配置：项目根目录的 models.json（不进 git，里面可能有密钥），工作台的"模型设置"会读写它。
# 支持所有 OpenAI 兼容接口（DeepSeek、Kimi、通义千问、智谱、豆包、OpenAI 等）：POST {base_url}/chat/completions
MODELS_FILE = os.path.join(ROOT, "models.json")
BUILTIN = {"default": "deepseek",
           "providers": {"deepseek": {"name": "DeepSeek", "base_url": "https://api.deepseek.com",
                                      "model": "deepseek-v4-flash", "key_env": "DEEPSEEK_API_KEY"}}}


def load_models():
    port = os.environ.get("LOCAL_TEST_COMPLETIONS_PORT", "")
    if port.isdigit() and 0 < int(port) < 65536:
        return {"default":"offline","providers":{"offline":{"base_url":"http://127.0.0.1:"+port,"model":"fixture","key":"offline"}}}
    if os.path.exists(MODELS_FILE):
        cfg = json.load(open(MODELS_FILE, encoding="utf-8"))
        cfg.setdefault("providers", {})
        for k, v in BUILTIN["providers"].items():
            cfg["providers"].setdefault(k, v)
        cfg.setdefault("default", "deepseek")
        return cfg
    return json.loads(json.dumps(BUILTIN))


def save_models(cfg):
    json.dump(cfg, open(MODELS_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def load_key(name):
    if os.name == "nt" and os.environ.get("LEMON_WINDOWS_BUNDLE") == "1" and name == "DEEPSEEK_API_KEY":
        from win_compat import deepseek_key
        key = deepseek_key()
        if not key:
            raise SystemExit("没有找到 AI 密钥，请在 Windows 凭据管理器中添加 Lemon.DeepSeek")
        return key
    if os.environ.get(name):
        return os.environ[name]
    if sys.platform == "darwin" and name == "DEEPSEEK_API_KEY":
        from pathlib import Path
        folder = Path.home()/"Library/Application Support/com.lemon.desktop.community"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        file = folder/"deepseek.key"
        if not file.exists():
            dialog = 'text returned of (display dialog "柠剪会将口播文字发给 DeepSeek，费用由本人承担。请输入自己的 API 密钥" default answer "" with hidden answer buttons {"取消","保存"} default button "保存" cancel button "取消")'
            answer = subprocess.run(["/usr/bin/osascript","-e",dialog], capture_output=True,text=True)
            if answer.returncode or not answer.stdout.strip():
                raise SystemExit("未配置 DeepSeek 密钥")
            with os.fdopen(os.open(file, os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as stream:
                stream.write(answer.stdout.strip())
        return file.read_text().strip()
    env = os.path.join(ROOT, ".env")
    if os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            k, _, v = line.strip().partition("=")
            if k == name and v:
                return v.strip().strip('"')
    raise SystemExit(f"没有找到 {name}：在项目根目录建 .env，写一行 {name}=你的密钥")


def provider_key(p):
    return p["key"] if p.get("key") else load_key(p.get("key_env", ""))


def chat(provider, model, messages, json_mode=True, temperature=0.3, *, timeout=600, max_tokens=8000):
    cfg = load_models()
    provider = provider or cfg["default"]
    if provider not in cfg["providers"]:
        raise SystemExit(f"没有这个模型接口：{provider}（在工作台的\"模型设置\"里添加）")
    p = cfg["providers"][provider]
    url = p["base_url"].rstrip("/") + "/chat/completions"
    body = {"model": model or p["model"], "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
    if os.environ.get("KOUBO_RESUME_BUDGET"):
        from resume import check_charge
        check_charge(provider, body["model"], p["base_url"])
    if url == "https://api.deepseek.com/chat/completions" and body["model"] == "deepseek-v4-flash":
        body["thinking"] = {"type": "disabled"}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    t0 = time.time()
    for attempt in range(2):
        req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": f"Bearer {provider_key(p)}"})
        try:
            import ssl, truststore
            context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT) if url.startswith("https:") else None
            with urllib.request.urlopen(req, timeout=timeout,context=context) as r:
                resp = json.loads(r.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            # 有的接口不支持 response_format（强制 JSON），去掉再试一次
            if attempt == 0 and e.code == 400 and "response_format" in body:
                body.pop("response_format")
                continue
            raise RuntimeError(f"{p.get('name', provider)} 接口报错 {e.code}：{e.read().decode('utf-8', 'ignore')[:300]}")
    msg = resp["choices"][0]["message"]["content"]
    usage = resp.get("usage", {})
    return msg, usage, time.time() - t0


def docstring(path):
    s = open(path, encoding="utf-8").read()
    m = re.search(r'"""(.*?)"""', s, re.S)
    return m.group(1) if m else ""


def sfx_table():
    sys.path.insert(0, TOOLS)
    from mix import SFX
    return "\n".join(f"- {k}：{v['use']}" for k, v in SFX.items())


def same_video(example_texts, current_texts):
    """范例和当前视频是不是同一条：字幕（或识别段）重合超过三成就算。"""
    a = set(t.replace("|", "") for t in example_texts)
    b = set(t.replace("|", "") for t in current_texts)
    return len(a & b) > 0.3 * max(1, len(b))


def parse_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(json)?|```$", "", text, flags=re.M).strip()
    return json.loads(text)


KEYWORD_MIN_GAP = 6.0   # 关键词高亮之间至少间隔这么多秒（质检测试用到同一阈值）


def enforce_keyword_spacing(keywords, min_gap=KEYWORD_MIN_GAP):
    """编排阶段就合并/去掉过密的关键词：与上一个开始时间不足 min_gap 秒的，直接去掉。

    质检后面仍然会看，但这里让计划本身不再带告警；被去掉的会在日志里列出来。
    """
    if not isinstance(keywords, list):
        return []
    kept, dropped = [], []
    for kw in keywords:
        start = kw.get("s") if isinstance(kw, dict) else None
        if not isinstance(start, (int, float)) or isinstance(start, bool):
            kept.append(kw)
            continue
        prev = kept[-1] if kept else None
        prev_start = prev.get("s") if isinstance(prev, dict) else None
        if isinstance(prev_start, (int, float)) and 0 <= start - prev_start < min_gap:
            dropped.append((float(start), prev.get("key") or prev.get("parts") or "",
                            kw.get("key") or kw.get("parts") or ""))
            continue
        kept.append(kw)
    for start, prev, cur in dropped:
        print(f"[关键词] {start:.1f} 秒距上一个不足 {min_gap:.0f} 秒，已去掉：{cur}")
    return kept


def near(heard_t, t, span=4.0):
    return "".join(ch for ch, x in heard_t if t - span <= x <= t + span)


def _cover(text, heard):
    """text 里有多少比例的字能在 heard 里按顺序找到（0～1）。只看字，不看标点和换行符。"""
    import difflib
    import re
    a, b = re.sub(r"[\W_]+", "", text), re.sub(r"[\W_]+", "", heard)
    if not a:
        return 1.0
    return sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()) / len(a)


def keep_number_problems(edit, chunks):
    """保留项的文字要是它段号那一段的原话（只许改识别错字）。
    2026-11-16 示例：模型把第 6 段拆成两条，第二条标成第 7 段，后面每条的段号都往后错一位，
    最后一条还把第 11、12 段合在一起。段号都"存在"，程序照着错的段号取时间，字幕整体晚了 2～3 秒，复核三轮也没改对。
    判断很保守：这一条的字在它那一段里能找到 60% 以上就不管（改错字、只留半句都没事）。"""
    heard = {c["i"]: cut_heard(c) for c in chunks}
    out = []
    for n, k in enumerate(edit.get("keep", []), 1):
        text, i = k.get("text", ""), k.get("i")
        if _cover(text, heard[i]) >= 0.6:
            continue
        best = max((j for j in heard if j != i), key=lambda j: _cover(text, heard[j]))
        pair = [j for j in (i - 1, i + 1) if j in heard]
        two = max(pair, key=lambda j: _cover(text, heard[i] + heard[j]) if j > i else _cover(text, heard[j] + heard[i]), default=None)
        own = _cover(text, heard[i])
        if _cover(text, heard[best]) >= 0.8 and _cover(text, heard[best]) - own >= 0.3:
            out.append(f"第 {n} 条保留项「{text.replace('|', '')[:24]}」是第 {best} 段的原话，段号却写成了 {i}。"
                       "每条保留项的 i 必须是这句话所在的那一段；同一段拆成几条时，几条都写同一个 i，后面的段号不要跟着往后挪。")
        elif two is not None and _cover(text, heard[min(i, two)] + heard[max(i, two)]) >= 0.85:
            out.append(f"第 {n} 条保留项「{text.replace('|', '')[:24]}」把第 {min(i, two)}、{max(i, two)} 段的话合在了一条里。"
                       "每条保留项只能放一段的话：拆成两条，各写自己那一段的 i。")
        elif own < 0.3:   # 差得很远才报；只是有点对不上（识别很乱、改了不少错字）不打回
            out.append(f"第 {n} 条保留项「{text.replace('|', '')[:24]}」和第 {i} 段的原话对不上（只许改识别错字，不能换成别的话）。"
                       "检查段号写对没有。")
    return out


def cut_heard(c):
    sys.path.insert(0, TOOLS)
    import cut
    return cut.heard_text(c)


def verify_edit(wd, edit_path):
    """剪辑决定的验收：真剪一遍 + 复核。返回发给模型的问题清单（空 = 通过）；字幕快慢由复核自动校正，不发给模型。"""
    p = lambda n: os.path.join(wd, n)  # noqa: E731
    sys.path.insert(0, TOOLS)
    import cut
    edit = json.load(open(edit_path, encoding="utf-8"))
    chunks = json.load(open(p("chunks.json"), encoding="utf-8"))["chunks"]
    
    valid = sorted(c["i"] for c in chunks)
    bad = sorted({str(k.get("i")) for k in edit.get("keep", []) if k.get("i") not in valid})
    if bad:
        return [f"保留项里的段号 {'、'.join(bad)} 在原话里不存在（原话段号是 {valid[0]}～{valid[-1]}）。"
                "同一段要拆成几行字幕时，每一行都写原来那一段的 i，不要自己往后编号。"]
    misnum = keep_number_problems(edit, chunks)
    if misnum:
        return misnum
    try:
        # 废话（重说、改口、半截话、碎片、识别编造）按 restarts.json 的判断剪，不靠写剪辑决定的模型
        import restarts
        rp = p("restarts.json")
        if not os.path.exists(rp):
            import script_ref
            json.dump(restarts.judge(chunks, script=script_ref.load(wd)), open(rp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        edit = restarts.apply(edit, chunks, json.load(open(rp, encoding="utf-8")))
        import script_ref   # 专名表 + 参考文案改字，在第一次剪之前（剪出来、复核的就是改好的字）
        script_ref.fix_edit(edit, wd)
        json.dump(edit, open(edit_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        pre = cut.lint(edit, chunks)
    except SystemExit as e:   # keep_text 找不到之类
        return [str(e)]
    if pre:
        return ["（剪之前的检查）" + x for x in pre]
    try:
        subprocess.run([sys.executable, os.path.join(TOOLS, "cut.py"), edit_path, p("chunks.json"), p("audio16k.wav"),
                        p("cut.mp4"), p("subs.json")], check=True, capture_output=True)
    except subprocess.CalledProcessError as e:
        return ["剪辑程序报错：" + e.stdout.decode("utf-8", "ignore")[-400:] + e.stderr.decode("utf-8", "ignore")[-400:]]
    subprocess.run([sys.executable, os.path.join(TOOLS, "verify_cut.py"), p("cut.mp4"), p("subs.json"), p("verify.json"),
                    "--words", p("words.txt"), "--fix-timing", "--restore-kept", edit_path], check=True, capture_output=True)
    vr = json.load(open(p("verify.json"), encoding="utf-8"))
    edit = json.load(open(edit_path, encoding="utf-8"))
    subs = json.load(open(p("subs.json"), encoding="utf-8"))
    owner = []   # 每行字幕属于第几个保留项
    for n, k in enumerate(edit["keep"]):
        owner += [n] * len(k["text"].split("|"))
    out = []
    for item in vr["problems"]:
        if item["kind"] == "sync":
            out.append(item["msg"] + "（程序问题，不用你改）")
            continue
        t = item.get("t", 0)
        li = max([i for i, x in enumerate(subs) if x["s"] <= t + 0.05] or [0])
        k = edit["keep"][owner[li]] if li < len(owner) else {}
        out.append(f"{item['msg']} —— 在保留项 #{k.get('i', '?'):02d}（字幕「{k.get('text', '')}」）附近。"
                   "成片重新听写的这一带是：「" + near(vr["heard_t"], t) + "」")
    return out


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("task", choices=["edit", "plan"])
    ap.add_argument("workdir")
    ap.add_argument("--provider", default=None, help="models.json 里的接口名；不填用默认接口")
    ap.add_argument("--model", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--template", choices=("auto", "A", "B", "C", "D"), default="auto")
    args = ap.parse_args()
    wd = os.path.abspath(args.workdir)
    out = os.path.join(wd, args.out or f"{args.task}.json")
    task = open(os.path.join(wd, f"ai_task_{args.task}.md"), encoding="utf-8").read()
    cfg = load_models()
    args.provider = args.provider or cfg["default"]
    model = args.model or cfg["providers"][args.provider]["model"]

    system = ("你是抖音口播视频的剪辑导演。严格按给定规则和格式工作，只输出一个 JSON 对象，不要输出其他文字。"
              "字幕必须用原话（只改识别错字）；新增文案只允许章节卡标题（≤6 字，只概括这一段）。")
    
    skipped = []
    if args.task == "edit":
        chunks = [c["text"] for c in json.load(open(os.path.join(wd, "chunks.json"), encoding="utf-8"))["chunks"]]
        user = task
    else:
        rules = open(os.path.join(ROOT, "导演规则.md"), encoding="utf-8").read()
        fmt = docstring(os.path.join(TOOLS, "render.py"))
        subs_now = [x["text"] for x in json.load(open(os.path.join(wd, "subs.json"), encoding="utf-8"))]
        examples = []
        user = (task + "\n\n# 导演规则（必须遵守）\n" + rules + "\n\n# 计划格式说明（render.py）\n" + fmt +
                "\n\n# 音效表（sound 只能用这些名字）\n" + sfx_table() + "".join(examples) +
                "\n\n注意：关键词必须和字幕原文逐字对应（inline 的 parts 拼起来要等于那一句字幕；"
                "two_lines 的 key 要来自那一句字幕），字幕断行以上面给出的为准。")
        if args.template == "D":
            user += ("\n\n# 本次模板编排规则（优先于旧范例的风格）\n" + templates.TEMPLATE_PLAN_RULES["D"] +
                     "\n必须输出 template=D。scenes 每项为 "
                     '{"type":"word|turn","s":数字,"e":数字,"words":["原话短词"]}，时间用剪后字幕的时间。'
                     "zooms、sfx、chapters、behind、cutouts 填空数组，由程序处理。")
        elif args.template != "auto":
            user += ("\n\n# 本次模板编排规则（优先于旧范例的风格）\n" +
                     templates.TEMPLATE_PLAN_RULES[args.template] +
                     "\n必须输出 template=" + args.template +
                     "；scenes 是按时间排列、互不重叠的数组，每项为 "
                     '{"type":"circle|headline|glass|papers","s":数字,"e":数字,"words":["原话短词"]}。'
                     "A 只允许 circle，最多一次，且单段不超过 2 秒（渲染会截到 1.8 秒，只做重点处短闪）；"
                     "B 可用四种类型，headline 和 glass 必须带短词。"
                     "同一时刻只能存在一种主要效果：圆窗、推近、艺术字、玻璃卡、资料墙不得同时出现，圆窗期间不要安排推近，也不要同时叠艺术字和底字幕。"
                     "时间使用剪后视频的实际字幕时间；不编造字幕。关键词使用 keywords，key 或 parts 中的亮字必须来自对应字幕。"
                     "A 的 zooms 使用 1.08 至 1.12 的 scale，相近重点合并，采用 0.30 秒进出；"
                     "B 使用 matte.mkv 与 faces.json，圆窗须包含人脸。同一句字幕最多安排一种场景特效，事件尽量对齐字幕边界；全程保留原话字幕。资料墙要及时进入。不能容纳时省略效果。"
                     "模板音效由程序按事件自动添加，sfx 可填空数组。")
    user += "\n本版不带配乐，audio.bgm_off 必须为 true，不指定文件。"
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    record = {"provider": args.provider, "model": model, "rounds": [], "skipped_examples": skipped}
    if args.task == "plan":
        import qa as qa_mod
        disabled_rules = case_rules.disabled_program_rules()
    for rnd in range(3):
        text, usage, secs = chat(args.provider, args.model, messages)
        record["rounds"].append({"usage": usage, "seconds": round(secs, 1)})
        try:
            data = parse_json(text)
        except json.JSONDecodeError as e:
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"输出不是合法 JSON（{e}）。请只输出 JSON 对象。"}]
            continue
        data["made_by"] = f"{args.provider}/{model}"
        if args.task == "plan" and isinstance(data.get("audio"), dict):
            data["audio"].pop("relinked_bgm_name", None)   
        if args.task == "edit":
            data.setdefault("video", "source.mp4")   
        if args.task == "plan":
            data.update(video="cut.mp4",faces="faces.json",matte="matte.mkv")
            if not isinstance(data.get("audio"),dict): data["audio"]={}
            data["audio"].pop("bgm",None)
            data["audio"]["bgm_off"]=True
            # 字幕直接用 subs.json，避免模型抄错
            data["subtitles"] = json.load(open(os.path.join(wd, "subs.json"), encoding="utf-8"))
            data.pop("case_fixes", None)  # 模型不能自报程序修正记录
            # 字幕背景亮就加重投影：质检的硬要求，模型漏写时程序补上，不为它重问、也不让整条停住
            try:
                with open(os.path.join(wd, "analysis.json"), encoding="utf-8") as fh:
                    if json.load(fh)["constraints"].get("subtitle_needs_heavy_shadow"):
                        data["subtitle_contrast"] = "heavy"
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass  # 体检结果读不出来，质检那步会提醒
            if args.template not in ("C", "D"):
                data["keywords"] = enforce_keyword_spacing(data.get("keywords", []))
            if args.template != "auto":
                import render
                data['template'] = args.template
                data.setdefault('video', 'cut.mp4')
                data.setdefault('faces', 'faces.json')
                if args.template in ('B', 'C', 'D'):
                    data.setdefault('matte', 'matte.mkv')
                try:
                    source = os.path.join(wd, data['video'])
                    probe = subprocess.run([render.FFPROBE, '-v', 'error', '-show_entries', 'format=duration',
                                            '-of', 'csv=p=0', source], capture_output=True, text=True, check=True)
                    if args.template == 'D':           # AI 只给大字候选和转折点，段落由程序按字幕排
                        import template_d
                        seconds = float(probe.stdout.strip())
                        data['scenes'] = template_d.arrange(data['subtitles'], data['keywords'], seconds, template_d.hints_of(data.get('scenes')))
                    data['scenes'] = templates.validate_scene_plan(args.template, data.get('scenes', []), float(probe.stdout.strip()))                    # 同一时间只允许一种主要效果：模板场景占用的时段不再排推近。
                    if args.template in ('C', 'D'):
                        data['zooms'] = []
                    elif data.get('zooms'):
                        def clashes(z):
                            zs, ze = float(z.get('s', 0)), float(z.get('e', 0))
                            return any(scene['s'] <= ze and zs <= scene['e'] for scene in data['scenes'])
                        data['zooms'] = [z for z in data['zooms'] if not clashes(z)]
                    if args.template == 'D':
                        data['sfx'] = template_d.sfx_cues(data, data['scenes'], seconds)
                    elif args.template == 'C':
                        behind_sounds = ('ab_swoosh', 'ab_slide', 'ab_swoosh')
                        cues = []
                        for idx, scene in enumerate(data['scenes']):
                            if scene.get('type') == 'behind':
                                cues.append({'t': scene['s'], 'sound': behind_sounds[idx % len(behind_sounds)], 'why': '背后大字进场'})
                        cues.sort(key=lambda c: c['t'])
                        data['sfx'] = cues
                    else:
                        cue_names = {'circle': 'ab_swoosh', 'headline': 'ab_click', 'glass': 'ab_slide', 'papers': 'ab_page'}
                        cues = []
                        for scene in data['scenes']:
                            sound = cue_names.get(scene['type'])
                            if sound and (not cues or scene['s'] - cues[-1]['t'] >= 4):
                                cues.append({'t': scene['s'], 'sound': sound, 'why': '配合画面转场'})
                        data['sfx'] = cues
                    audio = data.setdefault('audio', {})
                    audio['sfx'] = True
                except (ValueError, KeyError, subprocess.CalledProcessError) as exc:
                    if rnd == 2:
                        raise ValueError('模板编排校验失败：' + str(exc)) from exc
                    messages += [{'role': 'assistant', 'content': text},
                                 {'role': 'user', 'content': '模板事件校验失败：' + str(exc) + '。请输出完整修正 JSON。'}]
                    continue
            record["rounds"][-1]["auto_fixed"] = qa_mod.apply_case_rules(
                data, wd, round_number=rnd + 1, disabled_rules=disabled_rules)
        json.dump(data, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        if args.task == "edit":
            problems = verify_edit(wd, out)
            record["rounds"][-1]["verify"] = problems
            if not problems or rnd == 2:
                break
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": "程序按你的剪辑真剪了一遍，再重新听写成片，发现这些问题：\n" +
                          "\n".join(problems) + "\n按听写前后文定位。口头词要删就必须实际剪声；保留原声时把词写进字幕。"
                          "请修改后输出完整的 JSON（还是 edit.json 的格式）。"}]
            continue
        if args.task == "plan" and bgm_missing(data, out):
            
            record["rounds"][-1]["bgm_missing"] = os.path.basename(str(data["audio"]["bgm"]))
            print("[配乐] 配乐文件找不到：" + record["rounds"][-1]["bgm_missing"] + "，停止模型返修，等用户重新关联")
            break
        subprocess.run([sys.executable, os.path.join(TOOLS, "qa.py"), out], capture_output=True)
        qa = json.load(open(os.path.join(wd, "qa.json"), encoding="utf-8"))
        record["rounds"][-1]["qa"] = qa
        if not qa["problems"] or rnd == 2:
            break
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content": "质检发现必须改的问题：\n" + "\n".join(qa["problems"]) +
                      "\n请修改后输出完整的 JSON。"}]
    record["time"] = time.strftime(case_rules.LOG_TIME_FORMAT)
    log_path = os.path.splitext(out)[0] + ".llm-log.json"
    case_rules.write_json_atomic(log_path, record, prefix=".llm-log-")
    print(f"{model}：{len(record['rounds'])} 轮，写入 {out}")


def bgm_missing(plan, plan_path):
    """计划里填了配乐、没关配乐，但文件不存在（路径相对计划所在目录，和 mix.py 一致）。"""
    audio = plan.get("audio") or {}
    bgm = audio.get("bgm")
    if not bgm or audio.get("bgm_off"):
        return False
    return not os.path.isfile(os.path.join(os.path.dirname(os.path.abspath(plan_path)), str(bgm)))


if __name__ == "__main__":
    main()
