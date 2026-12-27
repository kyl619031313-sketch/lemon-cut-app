"""文字图层：按规格画出带描边、投影的中文文字，返回 RGBA 图。

所有尺寸都按 1080x1920 画布设计。
"""
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import os as _os
import warnings as _warnings


def _sys_font(name, fallbacks):
    """Windows 用 C:/Windows/Fonts；Mac 找用户/系统字体目录；都没有 Noto 可变字体时退到系统中文字体（样子会不同）。"""
    dirs = ["C:/Windows/Fonts/", _os.path.expanduser("~/Library/Fonts/"), "/Library/Fonts/",
            "/System/Library/Fonts/", "/System/Library/Fonts/Supplemental/"]
    for n in [name] + fallbacks:
        for d in dirs:
            if _os.path.exists(d + n):
                return d + n
    return "C:/Windows/Fonts/" + name


_BUNDLED_SANS = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "fonts", "NotoSansSC-Variable.ttf")
SANS = _BUNDLED_SANS if _os.path.isfile(_BUNDLED_SANS) else _sys_font("NotoSansSC-VF.ttf", ["msyhbd.ttc", "STHeiti Medium.ttc", "Hiragino Sans GB.ttc"])
# 宋体只用随包的思源宋体 Noto Serif SC（OFL，fonts/NotoSerifSC-OFL.txt）。不再退到 Mac 的 Songti.ttc：

_BUNDLED_SERIF = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "fonts", "NotoSerifSC-Variable.ttf")
SERIF = _BUNDLED_SERIF if _os.path.isfile(_BUNDLED_SERIF) else _sys_font("NotoSerifSC-VF.ttf", [])

W, H = 1080, 1920

# 安全区（规格第 0 节）
ZONES = {
    "top_ban": (0, 0, W, 140),
    "title": (0, 160, W, 470),  # 底边须在眉毛以上，后续按人脸检测自动算
    "subtitle": (0, 1000, W, 1200),
    "bottom_ban": (0, 1440, W, H),
    "right_ban": (950, 0, W, H),
}

ACCENT = {
    "orange": (240, 138, 60),
    "red": (184, 37, 45),
    "blue": (47, 93, 184),
}
WHITE = (255, 255, 255)

FONTS_DIR = __file__.replace("\\", "/").rsplit("/tools/", 1)[0] + "/fonts/"
SCRIPT = FONTS_DIR + "MaShanZheng-Regular.ttf"      # 手写体（毛笔行书，认得出）
CURSIVE = FONTS_DIR + "MaShanZheng-Regular.ttf"   # 草书，只做装饰

# 风格包：一条视频只用一套字体 + 一个强调色（审美观察第 2 条）
STYLES = {
    # 默认：粗黑体字幕 + 橙色，弹出动画（对应 ref-user-01 / 截图 ref-01～07）
    "bold": {"sub_font": SANS, "sub_size": 84, "sub_weight": 900, "key_font": SANS, "stroke": 3,
             "accent": "orange", "title_color": None, "enter": "pop"},
    # 高级感：宋体字幕、红色关键词、模糊入场、手写体点缀（对应 ref-user-03）
    "elegant": {"sub_font": SERIF, "sub_size": 76, "sub_weight": 700, "key_font": SERIF, "stroke": 0,
                "accent": "red", "title_color": "red", "enter": "blur"},
}
STYLE = dict(STYLES["bold"])


def set_style(name, contrast="normal"):
    """contrast="heavy"：字幕背后是亮色（白墙、浅色衣服）时用。白字靠和背景的亮度差才看得清，
    所以加深、收紧投影，并加一圈深色描边，保证字的边缘一圈一定是暗的。"""
    STYLE.clear()
    STYLE.update(STYLES[name])
    STYLE["contrast"] = contrast

_font_cache = {}


def font(path, size, weight=900):
    key = (path, size, weight)
    if key not in _font_cache:
        if path == SERIF and not _os.path.isfile(path):
            raise FileNotFoundError("缺少随包宋体 fonts/NotoSerifSC-Variable.ttf（思源宋体，OFL），不再用系统宋体代替")
        f = ImageFont.truetype(path, size)
        try:
            f.set_variation_by_axes([weight])
        except (OSError, ValueError, AttributeError):
            if path == SANS:
                _warnings.warn("黑体无法设置字重，已使用系统字体兜底，粗细可能不同: " + str(path), RuntimeWarning, stacklevel=2)
            elif path == SERIF and not any(x in f.getname()[1].lower() for x in ("bold", "black", "heavy")):
                _warnings.warn("宋体无法设置粗体字重，请安装粗宋体或可变宋体: " + str(path), RuntimeWarning, stacklevel=2)
        _font_cache[key] = f
    return _font_cache[key]


def render_runs(runs, stroke=0, stroke_color=(30, 30, 30),
                shadow_alpha=150, shadow_blur=12, shadow_dy=4, pad=40, hide=()):
    """画一行文字。runs 是 [(文字, 字体, 颜色), ...]，各段底部对齐。

    hide 里的段只占位不画，用来把一行拆成"静止部分"和"动画部分"两张对齐的图。
    返回 (RGBA 图, 文字基线在图中的 y)。
    """
    widths, ascents, descents = [], [], []
    for text, f, _ in runs:
        l, t, r, b = f.getbbox(text, anchor="ls", stroke_width=stroke)
        widths.append(f.getlength(text) + stroke * 2)
        ascents.append(-t)
        descents.append(b)
    asc, desc = max(ascents), max(descents)
    w = int(sum(widths)) + pad * 2
    h = int(asc + desc) + pad * 2
    base_y = pad + asc

    text_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(text_layer)
    x = pad
    for i, ((text, f, color), tw) in enumerate(zip(runs, widths)):
        if i not in hide:
            d.text((x + stroke, base_y), text, font=f, fill=color + (255,), anchor="ls",
                   stroke_width=stroke, stroke_fill=stroke_color + (255,))
        x += tw

    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if shadow_alpha:
        a = text_layer.getchannel("A").point(lambda v: v * shadow_alpha // 255)
        shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        shadow.putalpha(a)
        shadow = shadow.filter(ImageFilter.GaussianBlur(shadow_blur))
        out.alpha_composite(shadow, (0, shadow_dy))
    out.alpha_composite(text_layer)
    return out, base_y


def subtitle(text, size=84, max_width=820):
    """B 普通字幕：白色粗黑体 + 柔和投影 + 细描边兜底。

    居中放置时右边不能进点赞栏（x > 950），所以文字宽度上限 820，超了就缩小字号。
    """
    size = STYLE["sub_size"] if size == 84 else size
    while True:
        heavy = STYLE.get("contrast") == "heavy"
        img = render_runs([(text, font(STYLE["sub_font"], size, STYLE["sub_weight"]), WHITE)],
                          stroke=max(STYLE["stroke"], 4) if heavy else STYLE["stroke"],
                          stroke_color=(25, 25, 25) if heavy else (40, 40, 40),
                          shadow_alpha=235 if heavy else 170, shadow_blur=7 if heavy else 12,
                          shadow_dy=3 if heavy else 4)[0]
        if img.width - 80 <= max_width or size <= 56:
            return img
        size -= 4


def template_subtitle(text, highlights=(), max_width=920, serif=False):
    """A/B 常规字幕：按 720p 的 52px 换算至 1080p，整句一次画完。

    serif=True 给 B 干货商务：按参考视频 06 改用思源宋体 700（2026-12-20 用户拍板）；
    字号、颜色、描边、投影和 A 一样不变。A 仍是思源黑体 900。
    """
    words = sorted((w for w in highlights if isinstance(w, str) and w and w in text),
                   key=len, reverse=True)
    parts, i = [], 0
    while i < len(text):
        hit = next((w for w in words if text.startswith(w, i)), None)
        if hit:
            parts.append((hit, True))
            i += len(hit)
        else:
            if parts and not parts[-1][1]:
                parts[-1] = (parts[-1][0] + text[i], False)
            else:
                parts.append((text[i], False))
            i += 1
    if not parts:
        parts = [(" ", False)]
    size = 78
    while True:
        f = font(SERIF, size, 700) if serif else font(SANS, size, 900)
        runs = [(v, f, (255, 214, 104) if hot else WHITE) for v, hot in parts]
        img = render_runs(runs, stroke=1, stroke_color=(38, 38, 38),
                          shadow_alpha=125, shadow_blur=7, shadow_dy=3)[0]
        if img.width - 80 <= max_width or size <= 36:
            return img
        size -= 3


def template_art(text, color=(255, 214, 104), size=112, max_width=850):
    """站酷快乐体，细描边与轻阴影；超宽短词自动缩小。"""
    path = _os.path.join(FONTS_DIR, "ZCOOLKuaiLe-Regular.ttf")
    if not _os.path.isfile(path):
        raise FileNotFoundError("缺少站酷快乐体: " + path)
    while True:
        img = render_runs([(text, font(path, size), color)], stroke=2,
                          stroke_color=(74, 53, 37), shadow_alpha=85,
                          shadow_blur=8, shadow_dy=4)[0]
        if img.width - 80 <= max_width or size <= 36:
            return img
        size -= 4


def title(text, color=WHITE, size=150, max_width=int(W * 0.88), shadow_alpha=128, shadow_blur=20):
    """C 顶部大标题：宋体 Heavy，宽度超过屏宽 88% 时自动缩小。浅色背景上可加深投影。"""
    while True:
        img = render_runs([(text, font(SERIF, size, 900), color)],
                          shadow_alpha=shadow_alpha, shadow_blur=shadow_blur, shadow_dy=6)[0]
        if img.width - 80 <= max_width or size <= 60:
            return img
        size -= 6


def _fit(make, max_width=820):
    """按比例缩小字号直到宽度不超过 max_width（留白 80 不计）。"""
    k = 1.0
    while True:
        img = make(k)
        if img.width - 80 <= max_width or k <= 0.55:
            return img
        k -= 0.05


def keyword_two_lines(lead, key, accent="orange", lead_size=72, key_size=120):
    """D 写法 1：上行小白字铺垫，下行大号彩色关键词。"""
    return _fit(lambda k: _two_lines(lead, key, accent, int(lead_size * k), int(key_size * k)))


def _two_lines(lead, key, accent, lead_size, key_size):
    kf, st = STYLE["key_font"], STYLE["stroke"]
    top = render_runs([(lead, font(kf, lead_size, 900), WHITE)], stroke=st, stroke_color=(40, 40, 40))[0]
    bot = render_runs([(key, font(kf, key_size, 900), ACCENT[accent])], stroke=st, stroke_color=(40, 30, 25))[0]
    overlap = 60  # 两张图都有 40 的留白，叠一点让行距紧凑
    w = max(top.width, bot.width)
    img = Image.new("RGBA", (w, top.height + bot.height - overlap), (0, 0, 0, 0))
    img.alpha_composite(top, ((w - top.width) // 2, 0))
    img.alpha_composite(bot, ((w - bot.width) // 2, top.height - overlap))
    return img


def keyword_inline(parts, accent="orange", size=84, key_scale=1.45):
    """D 写法 2：行内变色。parts 是 [(文字, 是否关键词), ...]。"""
    return keyword_inline_layers(parts, accent, size, key_scale)[0]


def keyword_inline_layers(parts, accent="orange", size=84, key_scale=1.45, max_width=820):
    """行内变色拆成三张对齐的图：(整行, 只有白字, 只有关键词)。

    渲染时白字静止、关键词单独弹出，看起来是"这一行里的词跳出来"。
    """
    def runs_at(k):
        runs = []
        for text, is_key in parts:
            if is_key:
                runs.append((text, font(STYLE["key_font"], int(size * key_scale * k), 900), ACCENT[accent]))
            else:
                runs.append((text, font(STYLE["sub_font"], int(size * k), STYLE["sub_weight"]), WHITE))
        return runs

    st = max(STYLE["stroke"], 4) if STYLE.get("contrast") == "heavy" else STYLE["stroke"]
    k = 1.0
    while True:
        full = render_runs(runs_at(k), stroke=st, stroke_color=(40, 40, 40))[0]
        if full.width - 80 <= max_width or k <= 0.55:
            break
        k -= 0.05
    keys = {i for i, (_, is_key) in enumerate(parts) if is_key}
    plain = {i for i in range(len(parts)) if i not in keys}
    base = render_runs(runs_at(k), stroke=st, stroke_color=(40, 40, 40), hide=keys)[0]
    key = render_runs(runs_at(k), stroke=st, stroke_color=(40, 40, 40), hide=plain)[0]
    return full, base, key


def keyword_key_line(key, accent="orange", key_size=120, max_width=820):
    """两行对比里的下行关键词（单独一张图，供"把上一句顶上去"动画用）。"""
    return _fit(lambda k: render_runs([(key, font(STYLE["key_font"], int(key_size * k), 900), ACCENT[accent])],
                                      stroke=STYLE["stroke"], stroke_color=(40, 30, 25))[0], max_width)


def script_text(text, color=WHITE, size=78, cursive=False, angle=-6):
    """手写体点缀：毛笔行书（或草书）小字，略微倾斜，配在大号关键词旁边。"""
    path = CURSIVE if cursive else SCRIPT
    f = ImageFont.truetype(path, size)
    img = render_runs([(text, f, color)], shadow_alpha=150, shadow_blur=8, shadow_dy=3)[0]
    return img.rotate(angle, resample=Image.BICUBIC, expand=True) if angle else img


def chapter_block(step, title, accent="red", step_size=72, title_size=150, max_width=int(W * 0.86)):
    """章节卡：上行白色宋体小字（"第一步"/"痛点"），下行强调色宋体大字，居中成一块。
    大字宽度超过屏宽 86% 时整体缩小。"""
    k = 1.0
    while True:
        a = render_runs([(step, font(SERIF, int(step_size * k), 900), WHITE)], shadow_alpha=170, shadow_blur=12)[0]
        b = render_runs([(title, font(SERIF, int(title_size * k), 900), ACCENT[accent])],
                        shadow_alpha=190, shadow_blur=14, shadow_dy=6)[0]
        if b.width - 80 <= max_width or k <= 0.5:
            break
        k -= 0.05
    overlap = 70
    w = max(a.width, b.width)
    img = Image.new("RGBA", (w, a.height + b.height - overlap), (0, 0, 0, 0))
    img.alpha_composite(a, ((w - a.width) // 2, 0))
    img.alpha_composite(b, ((w - b.width) // 2, a.height - overlap))
    return img


def place_center(canvas, img, cx, cy):
    """把图层中心对齐到 (cx, cy) 贴到画布上。"""
    canvas.alpha_composite(img, (int(cx - img.width / 2), int(cy - img.height / 2)))
