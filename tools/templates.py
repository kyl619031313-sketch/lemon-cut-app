"""模板接口元数据与计划规则。"""

TEMPLATES = (
    {"id": "auto", "name": "AI 自动", "desc": "按口播内容自动搭配风格"},
    {"id": "A", "name": "清爽网感", "desc": "轻快推近、白边圆窗、重点词弹出"},
    {"id": "B", "name": "干货商务", "desc": "暗网格圆窗、玻璃拟态观点卡、人前资料墙"},
    {"id": "C", "name": "金字错落", "desc": "胸前最多两行字、头顶金色大字，人物完整不缩放"},
    {"id": "D", "name": "杂志拼贴", "desc": "纸张拼贴、相框贴纸，人物一步步进场"},
)
DEFAULT_TEMPLATE = "auto"


def template_list():
    return {"templates": [dict(item) for item in TEMPLATES], "default": DEFAULT_TEMPLATE}


def validate_template(value):
    if value not in {item["id"] for item in TEMPLATES}:
        raise ValueError("template 必须为 auto、A、B、C 或 D")
    return value

# 定义通用时间轴协议；在画面实现和完整链路验证之前不开放 A/B 导入。
# 每个片段只描述语义和视频自身的时间，不带特定样片的文字或秒数。
TEMPLATE_PLAN_RULES = {
    "A": (
        "根据本片字幕提取少量结论、观点或完整对比词组，关键词必须逐字出现在同句字幕中。"
        "两点不要编号；三点以上才可编号。按台词时间安排重点词、相近重点合并推近，"
        "并在适合的位置安排至多一个圆窗。不得遗漏字幕或编造口播内容。"
    ),
    "B": (
        "按本片字幕语义和节奏安排圆窗开场、胸口重点字、玻璃观点卡、资料墙；"
        "每个事件用本片的 s/e 秒和原话提炼的短词，避免重叠。玻璃卡先出现再让位，"
        "先退场再回正；资料墙多张逐次进入。没有足够空间或素材时应省略效果。"
    ),
    "C": (
        "竖屏克制风格：人物全程完整，不缩放、不分屏、不用圆窗/玻璃卡/资料墙，zooms 填空数组。"
        "只在 scenes 里安排 type=behind 的人身后大字事件：按文案取完整词或短语（每次 words 合计总字数不超过 5 个字），"
        "每约 20 秒只出 2 到 3 次（开场钩子、转折、结果），每次至少停 2.5 秒且不重叠；"
        "后排大字只能横向一行（如 [\"外贸工厂\"]，不换行、不出画）；"
        "前景字幕一律不带标点，分句以换行呈现；只有一行时水平居中，两行时必须左右错落（上行偏左、下行偏右），任何时刻最多两行。"
        "同时在 keywords 里标出每句的重点短词（必须逐字来自对应字幕），用于胸前宋体字幕金色高亮。"
    ),
    "D": (
        "杂志拼贴：纸张底板按句意更换，人物剪纸白边，字幕两行错落。版式、走位、贴纸、音效都由程序按字幕自动安排，你只做两件事。"
        "一、在 scenes 里给人身后大字的候选：type=word，words 只放 1 个短词，2 到 5 个字，必须逐字取自这段时间的字幕，"
        "是完整的词或短语，最好在一句的开头或结尾；挑结果、数字、反差、痛点这类一眼能懂的词，全片每 7 秒左右 1 个。"
        "二、在 scenes 里标出话题转折：type=turn，s 是转折那句字幕的开始时间，words 填空数组；只标真正换话题或抛出问题的地方，全片 1 到 3 处，相隔至少 12 秒。"
        "同时在 keywords 里标出每句的重点短词（必须逐字来自对应字幕），用于字幕黄字。不要标点，不要编造原话之外的字。"
    ),
}


def validate_scene_plan(template, scenes, duration):
    """校验模板事件的相对时间与文字；只验证数据结构，不代表视觉效果已实现。"""
    import math
    validate_template(template)
    if template == "auto":
        if scenes:
            raise ValueError("自动模式不接受 A/B 模板事件")
        return []
    if not isinstance(duration, (float, int)) or isinstance(duration, bool) or not math.isfinite(duration) or duration <= 0:
        raise ValueError("视频时长必须是正数")
    if not isinstance(scenes, list):
        raise ValueError("模板事件必须是列表")
    if template == "D":
        import template_d
        problem = template_d.valid(scenes, duration)
        if problem:
            raise ValueError(problem)
        return [{"type": x["type"], "s": float(x["s"]), "e": float(x["e"]), "words": list(x.get("words", []))} for x in scenes]
    allowed = {"A": {"circle"}, "B": {"circle", "headline", "glass", "papers"}, "C": {"behind"}}[template]
    out = []
    for item in scenes:
        if not isinstance(item, dict) or item.get("type") not in allowed:
            raise ValueError("模板事件类型无效")
        s, e = item.get("s"), item.get("e")
        if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (s, e)):
            raise ValueError("事件时间必须为有限数字")
        if s < 0 or e <= s or e > duration:
            raise ValueError("模板事件不在视频时间范围内")
        words = item.get("words", [])
        if not isinstance(words, list) or len(words) > 4 or any(not isinstance(w, str) or not w.strip() or len(w) > 24 for w in words):
            raise ValueError("事件短词必须为不超过四条的短文本")
        if item["type"] in {"headline", "glass", "behind"} and not words:
            raise ValueError("重点字、玻璃观点卡和身后大字需要短词")
        if item["type"] == "behind" and sum(len(w.strip()) for w in words) > 5:
            raise ValueError("身后大字每次总字数不能超过 5 个字")
        out.append({"type": item["type"], "s": float(s), "e": float(e), "words": list(words)})
    out.sort(key=lambda item: item["s"])
    if any(a["e"] > b["s"] for a, b in zip(out, out[1:])):
        raise ValueError("模板事件不能重叠")
    if template == "A" and sum(x["type"] == "circle" for x in out) > 1:
        raise ValueError("A 组最多一个圆窗")
    return out
