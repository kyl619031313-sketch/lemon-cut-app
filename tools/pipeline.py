"""一键成片流水线：原始口播 → 样片。

用法：python pipeline.py 原始视频.mp4 工作目录 [--words "领域词，逗号分隔"] [--from 步骤] [--ai deepseek]

每一步的产物都存在工作目录里；已经有产物的步骤自动跳过（删掉对应文件就会重做）。
需要 AI 判断的两步（剪辑决定、效果计划）：
- 如果工作目录里还没有 edit.json / plan.json，流水线会写出一份"AI 任务单"（ai_task_edit.md / ai_task_plan.md），
  里面有数据、规则、要求的输出格式，然后停下来。AI 按任务单写好 json 后，再运行同一条命令就会接着往下跑。
- 加 --ai deepseek：这两步由 llm_decide.py 调用大模型自动完成（需要 .env 里的密钥），不会停下。

步骤：audio → chunks → [AI: edit.json] → cut → faces → matte → analyze → [AI: plan.json] → qa → render → mix
产物：样片（带 BGM）+ 只有人声和音效的版本（方便在抖音 App 里自己加热门歌）。
"""
import argparse
import contextlib
from pathlib import Path
import json
import os
import subprocess
import sys

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
from render import FFMPEG, FFPROBE  # noqa: E402
import resume
import asr_model  # noqa: E402
import delivery  # noqa: E402
import glossary  # noqa: E402
import script_ref  # noqa: E402

PY = sys.executable
STEPS = ["audio", "chunks", "edit", "cut", "verify", "faces", "matte", "analyze", "plan", "qa", "render", "mix"]


def run(args, log, cwd=None):
    print("  $", " ".join(os.path.basename(a) if os.path.isabs(a) else a for a in args[:4]), "...", flush=True)
    with open(log, "a", encoding="utf-8", errors="ignore") as f:
        offset = f.tell()
        r = subprocess.run(args, stdout=f, stderr=subprocess.STDOUT, cwd=cwd)
    if r.returncode != 0:
        if os.path.basename(args[1]) == "mix.py":
            with open(log, "rb") as current:
                current.seek(offset)
                if any(line.startswith(b"FileNotFoundError: BGM_MISSING:") for line in current):
                    print("BGM_MISSING: " + resume.BGM_MESSAGE, file=sys.stderr)
                    raise SystemExit(resume.BGM_EXIT)
        raise SystemExit(f"步骤失败，详见 {log}")


def _norm(t):
    return "".join(ch for ch in t if ch.isalnum())


def write_edit_task(wd, words):
    import glossary
    chunks = json.load(open(os.path.join(wd, "chunks.json"), encoding="utf-8"))
    lines = [f"#{c['i']:02d} [{c['s']:.2f}-{c['e']:.2f}] {c['text']}" for c in chunks["chunks"]]
    # 客户词库：纠正过的词写"不是 ……"（和以前一样）；从公司资料里确认的词没有错误写法，只列正确写法
    gl = [f"- {e['right']}：不是 {'、'.join(e['wrong'])}。{e.get('note', '')}" if e.get("wrong") else
          f"- {e['right']}" + (f"（{e['note']}）" if e.get("note") else "") for e in glossary.entries(wd)]
    task = f"""# AI 任务单：剪辑决定（写 edit.json）

## 输入：语音识别结果（按停顿分段，时间是原片秒数）
{chr(10).join(lines)}

领域词：{words or "（未提供）"}

## 专有名词（这个客户的词库，照这个写；没列的专有名词拿不准就照识别原文写、记进 uncertain，不要自己猜着改）
{chr(10).join(gl) or "（这个项目没有客户专名表）"}

{glossary.task_section(wd, "".join(c["text"] for c in chunks["chunks"]))}
{script_ref.task_section(wd) or "（用户没有提供参考文案）"}

## 你只负责字幕（重说、改口、半截话、碎片、识别编出来的套话由程序另外判断，你不用管）
- keep 里**列出所有段**，每段写字幕。程序会按它自己的判断剪掉废话，你写的字幕会跟着保留下来的字走。
- 只有和视频内容无关的话（对拍摄的人说"好了吗""再来一遍"之类）可以不列，在 note 里写明删了哪段、为什么。
- 停顿会自动压到约 0.3 秒（cut.py 处理），不用管。
- 程序会把剪辑真剪出来、重新听一遍复核；复核发现问题会发回给你改。
- 字幕只改识别错的字，不改说法；拿不准的写进 uncertain，留给用户核对。
- 去掉口头词必须同时剪掉对应原声。段内实际裁声用 keep_text 写那一段里连续保留的原话；剪段中时，左右两截各写一条，段号相同。
- 整段保留、没有逐字时间或切点拿不准时，把口头词照说的写进 text，包括段首、段尾和段中。只改 text 或在 fix 里写“去掉”都不会剪声。
- 每段字幕用 "|" 分成单行，每行尽量 ≤ 8 个字，不在词中间断开（B04）。

## 输出：edit.json
{{
  "video": "{os.path.relpath(os.path.join(wd, 'source.mp4'), wd).replace(os.sep, '/')}",
  "note": "一句话说明",
  "keep": [{{"i": 段号, "text": "第一行|第二行", "fix": "可选：改了哪个错字", "uncertain": "可选：拿不准的字"}}]
}}

"""
    open(os.path.join(wd, "ai_task_edit.md"), "w", encoding="utf-8").write(task)


def write_plan_task(wd):
    subs = json.load(open(os.path.join(wd, "subs.json"), encoding="utf-8"))
    ana = json.load(open(os.path.join(wd, "analysis.json"), encoding="utf-8"))
    lib = {"tracks":[]}
    dur = subs[-1]["e"]
    
    rel_lib = os.path.relpath(os.path.join(ROOT, "work", "audio", "bgm_lib"), wd).replace("\\", "/")
    task = f"""# AI 任务单：效果计划（写 plan.json）

**严格按 `导演规则.md` 的 7 个步骤做**，每个效果都要写 why。

## 素材体检结果（analysis.json）
{json.dumps(ana["constraints"], ensure_ascii=False, indent=1)}
头顶 p10 = {ana["headroom"]["top_p10"]}，下巴 p50 = {ana["face"]["chin_p50"]}，字幕区亮度 p90 = {ana["sub_zone"]["luma_p90"]}

## 字幕（剪后时间线，共 {dur:.1f} 秒）
{chr(10).join(f"{s['s']:.2f}-{s['e']:.2f} {s['text']}" for s in subs)}

## 无预装配乐，audio.bgm_off 设为 true
{chr(10).join(f"- {rel_lib}/{t['file']}（{t['name']}，{t['genre']}，{t['dur']} 秒，适合 {'/'.join(t['scenes'])}）" for t in lib["tracks"])}

## 可用的音效：见 tools/mix.py 的 SFX 表（含 ding_idea / ding_sparkle / ding_cash）

## 输出：plan.json
格式见 tools/render.py 开头的说明
必须包含：video="cut.mp4"、faces="faces.json"、matte="matte.mkv"、style、subtitle_contrast（体检要求时为 heavy）、
subtitles（直接用 subs.json）、keywords、zooms、chapters（可选）、behind/cutouts（可选）、audio、sfx。
用圆形窗口（cutouts）时必须给黑底配重点词：`"lead": {{"text": "铺垫", "s": 秒}}, "key": {{"text": "重点词", "s": 秒}}`，
文字从这段时间的字幕里原样摘（连续的一截，不自己编），s 填说到这几个字的时刻；key 不超过 8 个字。
写好后运行同一条 pipeline 命令，会先自动质检（qa），有问题会列出来。
"""
    open(os.path.join(wd, "ai_task_plan.md"), "w", encoding="utf-8").write(task)


def main():
    
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("workdir")
    ap.add_argument("--words", default="", help="领域词，提高识别准确率")
    ap.add_argument("--from", dest="start", default=None, choices=STEPS, help="从某一步强制重做")
    ap.add_argument("--model", help="本地语音模型目录（默认使用工作台配置）")
    ap.add_argument("--stabilize", default="auto", choices=["auto", "on", "off"],
                    help="镜头防抖：auto = 画面抖才处理（默认）；on = 一定处理；off = 不处理")
    ap.add_argument("--ai", default="auto",
                    help="AI 判断两步用哪个模型接口：auto = models.json 里的默认接口（初始是 DeepSeek）；"
                         "也可以写接口名；none = 写任务单后停下")
    ap.add_argument("--studio-progress", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--studio-lock", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--template", choices=("auto", "A", "B", "C", "D"), default="auto")
    args = ap.parse_args()
    if args.model is None:
        try:
            args.model = asr_model.default_path()
        except (OSError, ValueError) as error:
            ap.error(str(error))
    if args.ai == "auto":
        sys.path.insert(0, TOOLS)
        from llm_decide import load_models
        args.ai = load_models()["default"]
    wd = os.path.abspath(args.workdir)
    os.makedirs(wd, exist_ok=True)
    lock = resume.lease(Path(wd) / resume.LEASE) if args.studio_progress or args.studio_lock else contextlib.nullcontext()
    with lock:
        produce(args, wd, resume.Progress(Path(wd), args.studio_progress))


def produce(args, wd, progress):
    log = os.path.join(wd, "pipeline.log")
    p = lambda name: os.path.join(wd, name)  # noqa: E731
    force = set(STEPS[STEPS.index(args.start):]) if args.start else set()

    def need(step, out):
        return step in force or not os.path.exists(p(out))

    # 客户工程（project.json 写了 client）：剪后复核重新识别时，也把客户词库里的词当提示（words.txt，每次按最新词库重写）。
    # 有 --words 的照旧用 --words（下面复核那一步写）。
    if glossary.client_of(wd) and not args.words:
        cw = glossary.hint_words(wd)
        if cw:
            open(p("words.txt"), "w", encoding="utf-8").write(cw)

    src = p("source.mp4")
    if not os.path.exists(src):
        # 不复制大文件：在工作目录里放一个硬链接，失败再复制
        try:
            os.link(os.path.abspath(args.video), src)
        except OSError:
            import shutil
            shutil.copy(args.video, src)

    print("[0/11] 镜头防抖（自动判断：画面抖才处理）")
    if args.stabilize != "off" and not os.path.exists(p("stabilize.json")):
        progress.start("stabilize")
        run([PY, os.path.join(TOOLS, "stabilize.py"), wd, "--mode", args.stabilize], log)
    print("[1/11] 提取音频")
    if need("audio", "audio16k.wav"):
        progress.start("audio")
        # first_pts=0：声音如果比画面晚开始（淘集测试1 的 MOV 声音从 0.699 秒才开始），开头补静音，
        # 让识别出来的时间和画面时间一致；否则所有剪切点都会整体偏移，吞字、音画不同步
        run([FFMPEG, "-v", "error", "-y", "-i", src, "-af", "aresample=async=1:first_pts=0",
             "-ac", "1", "-ar", "16000", p("audio16k.wav")], log)
    print("[2/11] 分段识别")
    if need("chunks", "chunks.json"):
        progress.start("chunks")
        run([PY, os.path.join(TOOLS, "chunks.py"), p("audio16k.wav"), p("chunks.json"), args.model,
             glossary.hint(wd, args.words, script_ref.words(wd))], log)   # 太长时按优先级删词（glossary.hint_words）
    print("[2b/11] 废话判断（说了一半重来、改口、碎片、识别编造：程序找候选，AI 逐条判）")
    if need("chunks", "restarts.json") or not os.path.exists(p("restarts.json")):
        progress.start("restarts")
        run([PY, os.path.join(TOOLS, "restarts.py"), wd], log)
    print("[3/11] 剪辑决定（AI）")
    if need("edit", "edit.json"):
        progress.start("edit")
        write_edit_task(wd, args.words)
        if args.ai != "none":
            run([PY, os.path.join(TOOLS, "llm_decide.py"), "edit", wd, "--provider", args.ai, "--template", args.template], log)
        else:
            print(f"\n需要 AI 完成剪辑决定：按 {p('ai_task_edit.md')} 写 {p('edit.json')}，然后重新运行本命令。")
            return
    # 专名纠错表 + 参考文案改字：写字幕的模型改不出来的（"乐会中心"→"乐荟中心"、"陶吉"→"淘集"），程序直接改。
    # 正常在剪辑决定复核前已经改过（llm_decide），这里兜底（手写的剪辑决定、旧工程重跑）。
    if os.path.exists(p("edit.json")):
        edit = json.load(open(p("edit.json"), encoding="utf-8"))
        text_changed, changed, nf, nh = script_ref.fix_edit(edit, wd)
        if changed:
            json.dump(edit, open(p("edit.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        if nf or nh:
            print(f"  参考文案：按读音改了 {nf} 处，{nh} 处和文案不一样、交给用户核对")
        if text_changed and os.path.exists(p("cut.mp4")):
            # 剪辑决定复核时已经剪过一遍、出过字幕：字改了就重新剪、重新复核。
            
            if progress.budget is not None and os.path.exists(p("plan.json")):
                progress.start("cut")
                raise SystemExit(resume.MODEL_CHANGE)
            force.update({"cut", "verify"})
    print("[4/11] 剪辑")
    if need("cut", "cut.mp4"):
        progress.start("cut")
        edit = json.load(open(p("edit.json"), encoding="utf-8"))
        if "auto_fixed" not in edit:   # 剪辑决定是手写的（--ai none）：废话判断还没用上
            sys.path.insert(0, TOOLS)
            import restarts
            chunks_doc = json.load(open(p("chunks.json"), encoding="utf-8"))["chunks"]
            edit = restarts.apply(edit, chunks_doc, json.load(open(p("restarts.json"), encoding="utf-8")))
            json.dump(edit, open(p("edit.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        run([PY, os.path.join(TOOLS, "cut.py"), p("edit.json"), p("chunks.json"), p("audio16k.wav"),
             p("cut.mp4"), p("subs.json")], log)
    print("[4b/11] 剪辑复核（把剪好的视频重新识别一遍，查音画同步、字幕快慢、没剪干净的口误和重说）")
    if need("verify", "verify.json") or os.path.getmtime(p("verify.json")) < os.path.getmtime(p("cut.mp4")):
        progress.start("verify")
        words_file = p("words.txt")
        if args.words and not os.path.exists(words_file):
            open(words_file, "w", encoding="utf-8").write(args.words)
        # 只给将按新字幕做效果计划的自动剪辑补词，已有成片/手工文稿的独立复核仍只检查。
        restore_args = ["--restore-kept", p("edit.json")] if need("plan", "plan.json") else []
        run([PY, os.path.join(TOOLS, "verify_cut.py"), p("cut.mp4"), p("subs.json"), p("verify.json"),
             "--words", words_file, "--model", args.model, "--fix-timing", *restore_args], log)
    vr = json.load(open(p("verify.json"), encoding="utf-8"))
    # 只在首次出片、下一步会从新字幕生成效果计划时返修，避免动到已有成片及手工重剪。
    directory = Path(wd)
    if (args.ai != "none" and not os.path.exists(p("plan.json"))
            and not any(directory.glob("*-样片.mp4"))
            and not any(directory.glob("*-只有人声和音效.mp4"))):
        import post_cut_repair

        progress.start("verify")
        vr, repaired = post_cut_repair.repair(directory, vr, lambda cmd: run(cmd, log),
                                              Path(TOOLS), PY, args.model)
        if repaired:
            force.update(STEPS[STEPS.index("faces"):])
    for item in vr["fixed_timing"]:
        print("  已校正字幕时间：", item)
    for item in vr["problems"]:
        print("  ✗", item["msg"])
    if vr["problems"]:
        print("\n剪辑复核没通过：改 edit.json（或在工作台里改剪辑）后用 --from cut 重新运行。")
        raise SystemExit(delivery.VERIFY_REJECTED)
    print("[5/11] 人脸轨迹")
    if need("faces", "faces.json"):
        progress.start("faces")
        run([PY, os.path.join(TOOLS, "faces.py"), p("cut.mp4"), p("faces.json")], log)
    print("[6/11] 抠像（较慢：每分钟素材约 3 分钟）")
    if need("matte", "matte.mkv"):
        progress.start("matte")
        run([PY, os.path.join(TOOLS, "matte.py"), p("cut.mp4"), p("matte.mkv")], log)
    print("[7/11] 素材体检")
    if need("analyze", "analysis.json"):
        progress.start("analyze")
        run([PY, os.path.join(TOOLS, "analyze.py"), p("cut.mp4"), p("matte.mkv"), p("faces.json"),
             p("analysis.json")], log)
    print("[8/11] 效果计划（AI）")
    if need("plan", "plan.json"):
        progress.start("plan")
        write_plan_task(wd)
        if args.ai != "none":
            run([PY, os.path.join(TOOLS, "llm_decide.py"), "plan", wd, "--provider", args.ai, "--template", args.template], log)
        else:
            print(f"\n需要 AI 完成效果计划：按 {p('ai_task_plan.md')} 写 {p('plan.json')}，然后重新运行本命令。")
            return
    print("[9/11] 质检")
    progress.start("qa")
    # 同一入口也覆盖手写计划/断点续跑；已修过的计划再次运行不会重复记标注。
    sys.path.insert(0, TOOLS)
    import case_rules
    import qa as qa_mod

    def log_rule_warning(message):
        print(message)
        with open(log, "a", encoding="utf-8") as f:
            print(message, file=f)

    disabled_rules = case_rules.disabled_program_rules(log_rule_warning)
    plan_now = json.load(open(p("plan.json"), encoding="utf-8"))
    if plan_now.get("template", "auto") != args.template:
        raise SystemExit("现有效果计划与所选模板不一致，请重新生成效果计划")
    if resume.missing_bgm(plan_now, wd):
        print("BGM_MISSING: " + resume.BGM_MESSAGE, file=sys.stderr)
        raise SystemExit(resume.BGM_EXIT)
    if qa_mod.apply_case_rules(plan_now, wd, disabled_rules=disabled_rules):
        json.dump(plan_now, open(p("plan.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    run([PY, os.path.join(TOOLS, "qa.py"), p("plan.json")], log)
    qa = json.load(open(p("qa.json"), encoding="utf-8"))
    for item in qa["problems"]:
        print("  ✗", item)
    for item in qa["warnings"]:
        print("  !", item)
    if qa["problems"]:
        plan_now = json.load(open(p("plan.json"), encoding="utf-8"))
        fixed, notes = qa_mod.autofix(plan_now, disabled_rules=disabled_rules)
        if notes and not qa_mod.check(fixed, wd)[0]:
            json.dump(fixed, open(p("plan.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            for line in notes:
                print("  已自动处理：", line)
        else:
            print("\n质检没通过：改 plan.json 后重新运行。")
            raise SystemExit(delivery.QA_REJECTED)
    print("[10/11] 渲染画面（较慢：每分钟素材约 5 分钟）")
    # A revised cut/plan cannot reuse a previously finished render merely because it exists.
    render_changed = (os.path.exists(p("render.mp4")) and
                      any(os.path.getmtime(p(n)) > os.path.getmtime(p("render.mp4"))
                          for n in ("cut.mp4", "plan.json")))
    if need("render", "render.mp4") or render_changed:
        progress.start("render")
        delivery.render_staged(wd, p("render.mp4"),
                               lambda output: run([PY, os.path.join(TOOLS, "render.py"),
                                                   "plan.json", output, "--template", args.template], log, cwd=wd), FFPROBE)
    print("[11/11] 混音")
    progress.start("mix")
    name = os.path.splitext(os.path.basename(args.video))[0].removeprefix("原始-")
    out = os.path.join(wd, f"{name}-样片.mp4")
    out_nobgm = os.path.join(wd, f"{name}-只有人声和音效.mp4")
    delivery.mix_pair(wd, p("plan.json"), p("render.mp4"), out, out_nobgm,
                      lambda plan, video, output: run([PY, os.path.join(TOOLS, "mix.py"),
                                                       plan, video, output, "--template", args.template], log, cwd=wd), FFPROBE)
    # Record only a pair that finished publication. A failed diagnostic write must not undo delivery.
    try:
        resume.write(Path(wd) / ".studio-last-pair.json",
                     {Path(file).name: Path(file).stat().st_mtime_ns for file in (out, out_nobgm)})
    except OSError as exc:
        print(f"无法保存出片时间记录：{exc}", file=sys.stderr)
    print(f"\n完成：\n  {out}\n  {out_nobgm}")


if __name__ == "__main__":
    main()
