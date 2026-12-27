"""模板 D「杂志拼贴」的美术：纸张、相框、贴纸、大字，全部由程序画，不用外部素材。

图层统一为预乘 alpha 的 float32 RGBA；底板为 uint8 RGB（1080x1920）。
"""
import functools
import os

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H = 1080, 1920
YEL, WHT, INK, NAVY, RED = (255, 214, 10), (255, 255, 255), (22, 20, 24), (38, 52, 110), (228, 52, 44)
TEAL, BLUE, PAPER = (48, 120, 122), (62, 104, 150), (255, 252, 244)
FONT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "fonts", "NotoSansSC-Variable.ttf")


# ---------- 基础 ----------
def rgba(w, h):
    return Image.new("RGBA", (int(w), int(h)), (0, 0, 0, 0))


def arr(im):
    a = np.asarray(im).astype(np.float32)
    a[..., :3] *= a[..., 3:] / 255
    return a


@functools.lru_cache(64)
def font(size):
    f = ImageFont.truetype(FONT, int(size))
    f.set_variation_by_name("Black")
    return f


def mat(L, cx, cy, s=1.0, rot=0.0):
    """图层中心放到 (cx, cy) 的 2x3 矩阵。"""
    h, w = L.shape[:2]
    r = np.deg2rad(rot)
    a, b = s * np.cos(r), s * np.sin(r)
    return np.array([[a, -b, cx - a * w / 2 + b * h / 2], [b, a, cy - b * w / 2 - a * h / 2]])


def bounds(L, M):
    h, w = L.shape[:2]
    c = (M @ np.array([[0, w, w, 0], [0, 0, h, h], [1, 1, 1, 1.0]])).T
    return (*c.min(0), *c.max(0))


def blit(f, L, M, op=1.0):
    """把图层贴到 uint8 画面 f，只算覆盖到的区域。"""
    x0, y0, x1, y1 = bounds(L, M)
    x0, y0 = max(0, int(np.floor(x0)) - 1), max(0, int(np.floor(y0)) - 1)
    x1, y1 = min(W, int(np.ceil(x1)) + 1), min(H, int(np.ceil(y1)) + 1)
    if x1 <= x0 or y1 <= y0 or op <= 0:
        return
    N = np.array(M, np.float64)
    N[:, 2] -= (x0, y0)
    sc = np.hypot(M[0, 0], M[1, 0])
    q = cv2.warpAffine(L, N, (x1 - x0, y1 - y0), flags=cv2.INTER_AREA if sc < 0.6 else cv2.INTER_LINEAR)
    if op < 1:
        q = q * op
    r = f[y0:y1, x0:x1].astype(np.float32) * (1 - q[..., 3:] / 255) + q[..., :3]
    f[y0:y1, x0:x1] = np.clip(r + 0.5, 0, 255).astype(np.uint8)


def resize(L, r):
    return cv2.resize(L, None, fx=r, fy=r, interpolation=cv2.INTER_AREA) if r < 1 else L


def EL(r):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def sticker(im, edge=9, sh=(7, 10)):
    """白色剪边 + 投影，所有贴纸统一一个做法。"""
    p = 40
    big = rgba(im.width + 2 * p, im.height + 2 * p)
    big.alpha_composite(im, (p, p))
    a = np.asarray(big)[..., 3]
    e = cv2.dilate(a, EL(edge)) if edge else a
    out = np.zeros((*a.shape, 4), np.float32)
    out[..., 3] = cv2.GaussianBlur(cv2.warpAffine(e, np.float32([[1, 0, sh[0]], [0, 1, sh[1]]]), a.shape[::-1]), (0, 0), 6).astype(np.float32) * 0.42
    e = cv2.GaussianBlur(e, (0, 0), 1).astype(np.float32)[..., None]
    out = out * (1 - e / 255) + np.dstack([e] * 4)
    t = arr(big)
    return out * (1 - t[..., 3:] / 255) + t


def word(text, size, colors=WHT, slant=0.10, stretch=1.0, stroke=0, off=(9, 11)):
    """重磅字：硬投影 + 轻微斜切。colors 可以是一个颜色或逐字颜色。"""
    ft = font(size)
    cols = list(colors) if isinstance(colors, list) else [colors] * len(text)
    p = 60
    # 逐字排版会拆散英文和数字的字距，这里按整串前缀长度定位
    xs = [p + ft.getlength(text[:i]) for i in range(len(text))]
    im = rgba(ft.getlength(text) + 2 * p, size * 1.45 + 2 * p)
    sh = im.copy()
    d, ds = ImageDraw.Draw(im), ImageDraw.Draw(sh)
    for x, c, col in zip(xs, text, cols):
        for k in range(1, 6):
            ds.text((x + off[0] * k / 5, p + off[1] * k / 5), c, font=ft, fill=INK + (255,), stroke_width=stroke, stroke_fill=INK + (255,))
        d.text((x, p), c, font=ft, fill=col + (255,), stroke_width=stroke, stroke_fill=INK + (255,))
    for x, c, col in zip(xs, text, cols):   # 描边全部画完再画字，后一个字的描边不压前一个字
        d.text((x, p), c, font=ft, fill=col + (255,))
    sh.alpha_composite(im)
    a = arr(sh)
    h, w = a.shape[:2]
    nw, nh = int(w + slant * h), int(h * stretch)
    a = cv2.warpAffine(a, np.float32([[1, -slant, slant * h], [0, stretch, 0]]), (nw, nh), flags=cv2.INTER_AREA)
    ys, xs2 = np.where(a[..., 3] > 40)
    return a[max(0, ys.min() - 4):ys.max() + 5, max(0, xs2.min() - 4):xs2.max() + 5].copy()


# ---------- 纸 ----------
def u8(a):
    return np.clip(a + 0.5, 0, 255).astype(np.uint8)


def grain(a, amt=5, seed=1):
    r = np.random.default_rng(seed)
    n = r.normal(0, 1, (H, W)).astype(np.float32)
    n = n * 0.6 + cv2.GaussianBlur(n, (0, 0), 1.6) * 2.4 + cv2.GaussianBlur(n, (0, 0), 14) * 9
    return np.clip(a + (n * amt * 0.5)[..., None], 0, 255).astype(np.float32)


def solid(c):
    return np.ones((H, W, 3), np.float32) * np.float32(c)


def wavy(paper, line, seed=3, step=135):
    r = np.random.default_rng(seed)
    im = Image.new("RGB", (W * 2, H * 2), paper)
    d = ImageDraw.Draw(im)
    t = np.linspace(-20, 2 * H + 20, 160)
    for ax in (0, 1):
        for b in np.arange(step * 0.45, W if ax == 0 else H, step):
            q = r.uniform(0, 6, 3)
            o = 2 * b + 15 * np.sin(t / 300 + q[0]) + 7 * np.sin(t / 118 + q[1]) + 3 * np.sin(t / 45 + q[2])
            d.line(list(zip(o, t)) if ax == 0 else list(zip(t, o)), fill=line, width=9, joint="curve")
    return grain(np.asarray(im.resize((W, H), Image.LANCZOS)).astype(np.float32), 6, seed)


def halftone(paper, dot, seed=4, cell=30, flip=False):
    y, x = np.mgrid[0:H * 2, 0:W * 2].astype(np.float32) / 2
    k = 0.7071
    u, v = (x * k + y * k) / cell, (-x * k + y * k) / cell
    g = 1 - y / H if flip else y / H
    rad = 0.10 + 0.36 * np.clip(np.abs(g - 0.45) * 1.7, 0, 1)
    dd = np.hypot(u - np.round(u), v - np.round(v))
    m = cv2.resize(np.clip((rad - dd) * 14 + 0.5, 0, 1), (W, H), interpolation=cv2.INTER_AREA)[..., None]
    return grain(solid(paper) * (1 - m) + solid(dot) * m, 5, seed)


def crumple(paper, seed=5, amt=1.0):
    r = np.random.default_rng(seed)
    y, x = np.mgrid[0:H // 2, 0:W // 2].astype(np.float32)
    h = np.zeros_like(x)
    wx = cv2.GaussianBlur(r.normal(0, 1, x.shape).astype(np.float32), (0, 0), 40) * 900
    for _ in range(46):
        a = r.uniform(0, np.pi)
        c = r.uniform(0, W / 2), r.uniform(0, H / 2)
        s = r.uniform(90, 300)
        dl = (x - c[0] + wx) * np.cos(a) + (y - c[1]) * np.sin(a)
        al = -(x - c[0]) * np.sin(a) + (y - c[1]) * np.cos(a)
        h += np.abs(dl) * np.exp(-(dl / s) ** 2 - (al / (s * 1.3)) ** 2) * r.choice([-1, 1]) * r.uniform(0.4, 1)
    h = cv2.GaussianBlur(h.astype(np.float32), (0, 0), 1.3)
    gx, gy = cv2.Sobel(h, -1, 1, 0, scale=0.125), cv2.Sobel(h, -1, 0, 1, scale=0.125)
    sh = cv2.resize(np.clip((gx * 0.7 + gy * 0.7) * 15 * amt, -46, 24), (W, H), interpolation=cv2.INTER_CUBIC)
    return grain(np.clip(solid(paper) + sh[..., None], 0, 255), 4, seed)


def rays(c1, c2, cx=540, cy=900, n=18, seed=6):
    y, x = np.mgrid[0:H, 0:W].astype(np.float32)
    a = np.arctan2(y - cy, x - cx) * n / (2 * np.pi)
    m = np.clip((np.abs(a - np.round(a)) - 0.25) * np.hypot(x - cx, y - cy) * 2 * np.pi / n + 0.5, 0, 1)[..., None]
    return grain(solid(c1) * (1 - m) + solid(c2) * m, 6, seed)


# ---------- 相框 ----------
def poly_mask(pts):
    m = np.zeros((H, W), np.uint8)
    cv2.fillPoly(m, [np.int32(np.round(np.float32(pts) * 16))], 255, cv2.LINE_AA, 4)
    return m.astype(np.float32) / 255


def quad(x0, y0, x1, y1, rot):
    c = np.array([(x0 + x1) / 2, (y0 + y1) / 2])
    r = np.deg2rad(rot)
    R = np.array([[np.cos(r), -np.sin(r)], [np.sin(r), np.cos(r)]])
    return (np.array([[x0, y0], [x1, y0], [x1, y1], [x0, y1]]) - c) @ R.T + c


def rrect(x0, y0, x1, y1, r):
    im = Image.new("L", (W * 2, H * 2), 0)
    ImageDraw.Draw(im).rounded_rectangle((x0 * 2, y0 * 2, x1 * 2, y1 * 2), r * 2, fill=255)
    return np.asarray(im.resize((W, H), Image.LANCZOS)).astype(np.float32) / 255


def put(bg, m, c, sh=None):
    if sh:
        s = cv2.GaussianBlur(cv2.warpAffine(m, np.float32([[1, 0, sh[0]], [0, 1, sh[1]]]), (W, H)), (0, 0), sh[2])[..., None] * sh[3]
        bg *= 1 - s
    m = m[..., None]
    bg[:] = bg * (1 - m) + (c if isinstance(c, np.ndarray) else np.float32(c)) * m


def upward(m, y):
    """相框上沿以上放行：头可以伸出框外。"""
    u = m.copy()
    u[:y] = 1
    return u


# ---------- 贴纸 ----------
def ss(w, h):
    im = rgba(w * 2, h * 2)
    return im, ImageDraw.Draw(im)


def fin(im, **k):
    return sticker(im.resize((im.width // 2, im.height // 2), Image.LANCZOS), **k)


def tape(w=230, h=62, c=(244, 196, 88), seed=1):
    r = np.random.default_rng(seed)
    im = rgba(w, h)
    d = ImageDraw.Draw(im)
    edge = [(x + r.uniform(-4, 4), y) for x in (6,) for y in np.linspace(0, h, 9)] +\
           [(w - 7 + r.uniform(-4, 4), y) for y in np.linspace(0, h, 9)[::-1]]
    d.polygon(edge, fill=c + (225,))
    for i in range(-h, w, 34):
        d.line([(i, h), (i + h, 0)], fill=tuple(int(v * .7 + 255 * .3) for v in c) + (225,), width=9)
    q = Image.new("L", (w, h), 0)
    ImageDraw.Draw(q).polygon(edge, fill=225)
    a = np.asarray(im).copy()
    a[..., 3] = np.minimum(a[..., 3], np.asarray(q))
    return sticker(Image.fromarray(a), 0, (2, 4))


def torn(w, h, c, seed=2):
    r = np.random.default_rng(seed)
    im, d = ss(w, h)
    n = 40

    def j():
        return cv2.GaussianBlur(r.normal(0, 14, (1, n + 1)).astype(np.float32), (0, 0), 0.7)[0]
    xs = np.linspace(6, 2 * w - 6, n + 1)
    d.polygon(list(zip(xs, 26 + j())) + list(zip(xs[::-1], 2 * h - 26 + j())), fill=c)
    return fin(im, edge=0, sh=(4, 8))


def bubble(text, w=850, h=262, tail=300):
    im, d = ss(w, h + 90)
    d.polygon([(2 * (tail - 50), 2 * (h - 30)), (2 * (tail + 40), 2 * (h - 30)), (2 * (tail + 6), 2 * (h + 72))], fill=WHT, outline=INK, width=20)
    d.rounded_rectangle((10, 10, 2 * w - 10, 2 * h - 10), 110, fill=WHT, outline=INK, width=20)
    d.polygon([(2 * (tail - 41), 2 * (h - 34)), (2 * (tail + 31), 2 * (h - 34)), (2 * (tail + 14), 2 * (h + 8)), (2 * (tail - 18), 2 * (h + 8))], fill=WHT)
    L = fin(im, edge=0, sh=(10, 14))
    t = word(text, 214, YEL, stroke=10, off=(8, 10))
    q = cv2.warpAffine(t, mat(t, 40 + w / 2, 40 + h / 2, min(1, (w - 90) / t.shape[1])), L.shape[1::-1])
    return L * (1 - q[..., 3:] / 255) + q


def container(c=(216, 74, 48)):
    im, d = ss(430, 210)
    dk, lt = tuple(int(v * 0.72) for v in c), tuple(min(255, int(v * 1.15 + 14)) for v in c)
    d.rectangle((4, 4, 856, 416), fill=c, outline=INK, width=10)
    for x in range(40, 600, 40):
        d.rectangle((x, 44, x + 17, 376), fill=dk)
        d.rectangle((x + 17, 44, x + 22, 376), fill=lt)
    d.rectangle((630, 30, 836, 390), fill=c, outline=INK, width=7)
    d.line((733, 30, 733, 390), fill=INK, width=7)
    for x in (672, 706, 760, 796):
        d.line((x, 50, x, 370), fill=(235, 235, 235), width=8)
        d.rectangle((x - 9, 215, x + 9, 250), fill=INK)
    for x in (4, 816):
        for y in (4, 376):
            d.rectangle((x, y, x + 40, y + 40), fill=INK)
    return fin(im)


def parcel():
    im, d = ss(250, 230)
    d.polygon([(20, 110), (250, 180), (250, 450), (20, 380)], fill=(212, 160, 100))
    d.polygon([(250, 180), (480, 110), (480, 380), (250, 450)], fill=(176, 122, 70))
    d.polygon([(20, 110), (250, 40), (480, 110), (250, 180)], fill=(196, 142, 86))
    d.polygon([(110, 83), (340, 153), (390, 138), (160, 68)], fill=(244, 226, 180))
    d.polygon([(340, 153), (390, 138), (390, 215), (340, 230)], fill=(228, 208, 160))
    d.line([(20, 110), (250, 40), (480, 110), (480, 380), (250, 450), (20, 380), (20, 110), (250, 180), (480, 110)], fill=INK, width=9, joint="curve")
    d.line((250, 180, 250, 450), fill=INK, width=9)
    return fin(im)


def stamp(t):
    im, d = ss(270, 270)
    c = RED + (240,)
    d.ellipse((12, 12, 528, 528), outline=c, width=26)
    d.ellipse((56, 56, 484, 484), outline=c, width=9)
    f = font(300)
    b = f.getbbox(t)
    d.text((270 - (b[0] + b[2]) / 2, 270 - (b[1] + b[3]) / 2), t, font=f, fill=c)
    a = np.asarray(im).copy()
    n = cv2.GaussianBlur(np.random.default_rng(2).normal(0, 1, a.shape[:2]).astype(np.float32), (0, 0), 4)
    a[..., 3] = (a[..., 3] * np.clip(1.25 - np.clip(n * 9 - 0.9, 0, 1), 0, 1)).astype(np.uint8)
    base, bd = ss(270, 270)
    bd.ellipse((0, 0, 540, 540), fill=PAPER + (255,))
    base.alpha_composite(Image.fromarray(a))
    return fin(base, edge=3)


def phone():
    im, d = ss(180, 300)
    d.rounded_rectangle((8, 8, 352, 592), 54, fill=INK)
    d.rounded_rectangle((30, 34, 330, 566), 34, fill=(58, 72, 120))
    d.rounded_rectangle((130, 46, 230, 66), 10, fill=INK)
    d.ellipse((110, 110, 250, 250), fill=(205, 212, 232))
    d.ellipse((152, 134, 208, 190), fill=(120, 132, 170))
    d.pieslice((130, 190, 230, 290), 180, 360, fill=(120, 132, 170))
    for i in range(3):
        d.ellipse((120 + 48 * i, 300, 142 + 48 * i, 322), fill=WHT)
    d.ellipse((118, 400, 242, 524), fill=RED)
    d.line((155, 437, 205, 487), fill=WHT, width=18)
    d.line((205, 437, 155, 487), fill=WHT, width=18)
    return fin(im)


def coins():
    im, d = ss(260, 200)
    for cx, n in ((120, 3), (300, 5)):
        for i in range(n):
            y = 330 - i * 40
            d.rounded_rectangle((cx - 95, y - 22, cx + 95, y + 22), 20, fill=(246, 190, 40), outline=INK, width=8)
    d.ellipse((330, 30, 510, 210), fill=(255, 214, 60), outline=INK, width=9)
    d.text((375, 38), "¥", font=font(120), fill=INK)
    return fin(im)


def pricetag():
    im, d = ss(250, 150)
    d.polygon([(10, 150), (110, 14), (486, 14), (486, 286), (110, 286)], fill=RED, outline=INK, width=9)
    d.ellipse((84, 126, 132, 174), fill=WHT, outline=INK, width=7)
    d.text((190, 20), "¥", font=font(190), fill=YEL)
    return fin(im)


def star(c=YEL, r=48):
    im, d = ss(2 * r + 8, 2 * r + 8)
    o = r * 2 + 8
    d.polygon([(o + (2 * r if i % 2 == 0 else r * 0.95) * np.sin(i * np.pi / 5), o - (2 * r if i % 2 == 0 else r * 0.95) * np.cos(i * np.pi / 5)) for i in range(10)], fill=c, outline=INK, width=7)
    return fin(im, edge=6)


def clock():
    im, d = ss(230, 230)
    d.ellipse((14, 14, 446, 446), fill=PAPER, outline=INK, width=22)
    for i in range(12):
        a = i * np.pi / 6
        r0 = 158 if i % 3 else 140
        d.line([(230 + r0 * np.sin(a), 230 - r0 * np.cos(a)), (230 + 182 * np.sin(a), 230 - 182 * np.cos(a))], fill=INK, width=12)
    d.line((230, 230, 230, 112), fill=INK, width=22)
    d.line((230, 230, 316, 282), fill=RED, width=18)
    d.ellipse((210, 210, 250, 250), fill=INK)
    return fin(im)


def truck():
    im, d = ss(330, 210)
    d.rounded_rectangle((10, 40, 420, 310), 18, fill=(236, 240, 244), outline=INK, width=12)
    d.rectangle((16, 130, 414, 186), fill=RED)
    d.polygon([(420, 120), (540, 120), (640, 226), (640, 310), (420, 310)], fill=YEL, outline=INK, width=12)
    d.polygon([(460, 150), (528, 150), (590, 222), (460, 222)], fill=(150, 205, 232), outline=INK, width=8)
    for x in (140, 520):
        d.ellipse((x - 62, 250, x + 62, 374), fill=INK)
        d.ellipse((x - 28, 284, x + 28, 340), fill=(220, 220, 224))
    return fin(im)


def chart(up=True):
    im, d = ss(260, 220)
    d.rounded_rectangle((8, 8, 512, 432), 26, fill=PAPER, outline=INK, width=12)
    for i, h in enumerate((90, 150, 220, 300) if up else (300, 220, 150, 90)):
        d.rectangle((60 + i * 104, 390 - h, 130 + i * 104, 390), fill=(TEAL if up else RED), outline=INK, width=7)
    p = [(70, 250), (180, 200), (280, 130), (420, 60)] if up else [(70, 60), (180, 110), (280, 170), (420, 270)]
    d.line(p, fill=YEL if up else INK, width=16, joint="curve")
    x, y = p[-1]
    d.polygon([(x + 34, y - 26), (x - 26, y - 22), (x + 12, y + 30)] if up else [(x + 34, y + 26), (x - 26, y + 22), (x + 12, y - 30)], fill=YEL if up else INK)
    return fin(im)


def warn():
    im, d = ss(240, 220)
    d.polygon([(240, 20), (464, 416), (16, 416)], fill=YEL)
    d.line([(240, 20), (464, 416), (16, 416), (240, 20), (300, 126)], fill=INK, width=24, joint="curve")
    d.rounded_rectangle((220, 150, 260, 300), 18, fill=INK)
    d.ellipse((216, 326, 264, 374), fill=INK)
    return fin(im)


def mark(ok=True):
    im, d = ss(220, 220)
    d.ellipse((12, 12, 428, 428), fill=TEAL if ok else RED, outline=INK, width=14)
    if ok:
        d.line([(118, 226), (196, 304), (326, 146)], fill=WHT, width=46, joint="curve")
    else:
        d.line((140, 140, 300, 300), fill=WHT, width=46)
        d.line((300, 140, 140, 300), fill=WHT, width=46)
    return fin(im)


def question():
    im, d = ss(210, 240)
    f = font(400)
    b = f.getbbox("?")
    x, y = 210 - (b[0] + b[2]) / 2, 240 - (b[1] + b[3]) / 2
    d.text((x + 12, y + 14), "?", font=f, fill=INK, stroke_width=14, stroke_fill=INK)
    d.text((x, y), "?", font=f, fill=YEL, stroke_width=14, stroke_fill=INK)
    return fin(im)


def chat():
    im, d = ss(290, 210)
    d.rounded_rectangle((10, 10, 420, 230), 60, fill=(120, 190, 214), outline=INK, width=12)
    d.polygon([(80, 222), (150, 222), (86, 290)], fill=(120, 190, 214), outline=INK, width=10)
    d.rectangle((88, 208, 142, 224), fill=(120, 190, 214))
    for i in range(3):
        d.ellipse((130 + 66 * i, 100, 168 + 66 * i, 138), fill=WHT)
    d.rounded_rectangle((240, 210, 570, 392), 52, fill=WHT, outline=INK, width=12)
    d.line((300, 274, 510, 274), fill=(150, 150, 156), width=18)
    d.line((300, 326, 440, 326), fill=(150, 150, 156), width=18)
    return fin(im)


def doc():
    im, d = ss(210, 260)
    d.polygon([(14, 14), (300, 14), (406, 120), (406, 506), (14, 506)], fill=PAPER, outline=INK, width=12)
    d.polygon([(300, 14), (406, 120), (300, 120)], fill=(206, 206, 210), outline=INK, width=8)
    d.rectangle((60, 70, 230, 100), fill=NAVY)
    for i in range(5):
        d.line((60, 180 + 54 * i, 356 if i % 2 == 0 else 300, 180 + 54 * i), fill=(150, 150, 158), width=16)
    d.ellipse((256, 372, 366, 482), outline=RED, width=16)
    return fin(im)


def pin():
    im, d = ss(180, 250)
    d.ellipse((90, 452, 270, 492), fill=(120, 112, 104))
    d.polygon([(34, 226), (326, 226), (180, 476)], fill=RED)
    d.ellipse((14, 14, 346, 346), fill=RED)
    d.arc((14, 14, 346, 346), 150, 30, fill=INK, width=14)
    d.line((40, 268, 180, 476), fill=INK, width=14)
    d.line((320, 268, 180, 476), fill=INK, width=14)
    d.ellipse((108, 108, 252, 252), fill=WHT, outline=INK, width=12)
    return fin(im)


def calendar():
    im, d = ss(230, 230)
    d.rounded_rectangle((10, 40, 450, 450), 34, fill=PAPER, outline=INK, width=12)
    d.rounded_rectangle((16, 46, 444, 150), 28, fill=RED)
    d.rectangle((16, 110, 444, 156), fill=RED)
    for x in (120, 340):
        d.rounded_rectangle((x - 16, 8, x + 16, 86), 14, fill=INK)
    for r in range(3):
        for c in range(4):
            d.rounded_rectangle((52 + c * 96, 190 + r * 80, 112 + c * 96, 240 + r * 80), 8, fill=YEL if (r, c) == (1, 2) else (206, 206, 212))
    return fin(im)


def chip():
    im, d = ss(230, 230)
    for i in range(4):
        q = 128 + i * 62
        for r in ((q, 10, q + 26, 90), (q, 370, q + 26, 450), (10, q, 90, q + 26), (370, q, 450, q + 26)):
            d.rectangle(r, fill=(210, 176, 70), outline=INK, width=6)
    d.rounded_rectangle((70, 70, 390, 390), 30, fill=NAVY, outline=INK, width=12)
    f = font(150)
    b = f.getbbox("AI")
    d.text((230 - (b[0] + b[2]) / 2, 230 - (b[1] + b[3]) / 2), "AI", font=f, fill=YEL)
    return fin(im)


def horn():
    im, d = ss(290, 220)
    d.polygon([(150, 150), (400, 30), (400, 390), (150, 270)], fill=RED, outline=INK, width=12)
    d.rounded_rectangle((30, 140, 170, 280), 26, fill=PAPER, outline=INK, width=12)
    d.polygon([(80, 280), (150, 280), (176, 410), (104, 410)], fill=(210, 206, 198), outline=INK, width=10)
    for a, b in (((440, 130), (540, 80)), ((450, 210), (560, 210)), ((440, 290), (540, 340))):
        d.line((a, b), fill=YEL, width=24)
    return fin(im)


def cup():
    im, d = ss(190, 260)
    d.polygon([(50, 120), (330, 120), (296, 506), (84, 506)], fill=PAPER, outline=INK, width=12)
    d.polygon([(66, 230), (314, 230), (300, 400), (80, 400)], fill=(150, 96, 58), outline=INK, width=8)
    d.rounded_rectangle((26, 70, 354, 128), 22, fill=INK)
    d.rounded_rectangle((70, 24, 310, 80), 20, fill=INK)
    return fin(im)


def shop():
    im, d = ss(290, 230)
    d.rectangle((50, 160, 530, 440), fill=PAPER, outline=INK, width=12)
    d.rectangle((90, 240, 300, 380), fill=(150, 205, 232), outline=INK, width=9)
    d.rectangle((360, 240, 470, 440), fill=BLUE, outline=INK, width=9)
    for i in range(6):
        x = 20 + i * 90
        d.polygon([(x + (45 - i * 9) * 0.6, 24), (x + 90 - (i * 9) * 0.6, 24), (x + 90, 150), (x, 150)], fill=RED if i % 2 == 0 else WHT)
        d.pieslice((x, 110, x + 90, 190), 0, 180, fill=RED if i % 2 == 0 else WHT, outline=INK, width=6)
    d.line((30, 22, 550, 22), fill=INK, width=12)
    return fin(im)


def lens():
    im, d = ss(230, 230)
    d.line((290, 290, 430, 430), fill=INK, width=66)
    d.line((300, 300, 424, 424), fill=(196, 142, 86), width=40)
    d.ellipse((20, 20, 330, 330), fill=(196, 226, 238), outline=INK, width=32)
    d.arc((76, 76, 274, 274), 180, 260, fill=WHT, width=20)
    return fin(im)


def gear():
    im, d = ss(230, 230)
    for i in range(8):
        a = i * np.pi / 4
        c, s = np.cos(a), np.sin(a)
        d.polygon([(230 + x * c - y * s, 230 + x * s + y * c) for x, y in ((130, -48), (214, -34), (214, 34), (130, 48))], fill=(150, 160, 172), outline=INK, width=10)
    d.ellipse((66, 66, 394, 394), fill=(150, 160, 172), outline=INK, width=12)
    for i in range(8):
        a = i * np.pi / 4
        c, s = np.cos(a), np.sin(a)
        d.polygon([(230 + x * c - y * s, 230 + x * s + y * c) for x, y in ((110, -38), (176, -32), (176, 32), (110, 38))], fill=(150, 160, 172))
    d.ellipse((156, 156, 304, 304), fill=YEL, outline=INK, width=12)
    return fin(im)


def bulb():
    im, d = ss(200, 270)
    d.ellipse((30, 20, 370, 360), fill=YEL, outline=INK, width=14)
    d.polygon([(130, 320), (270, 320), (254, 400), (146, 400)], fill=YEL)
    d.line((118, 326, 140, 402), fill=INK, width=14)
    d.line((282, 326, 260, 402), fill=INK, width=14)
    d.line([(160, 380), (150, 220), (200, 260), (250, 220), (240, 380)], fill=INK, width=12, joint="curve")
    for y in (396, 436, 476):
        d.rounded_rectangle((132, y, 268, y + 34), 14, fill=(170, 176, 184), outline=INK, width=7)
    return fin(im)


def scissors():
    im, d = ss(230, 250)
    d.polygon([(150, 20), (196, 30), (276, 300), (236, 316)], fill=(206, 212, 220), outline=INK, width=9)
    d.polygon([(310, 20), (264, 30), (184, 300), (224, 316)], fill=(232, 236, 240), outline=INK, width=9)
    d.ellipse((210, 210, 250, 250), fill=INK)
    for x in (134, 326):
        d.ellipse((x - 84, 300, x + 84, 480), outline=INK, width=58)
        d.ellipse((x - 72, 312, x + 72, 468), outline=RED, width=36)
    return fin(im)


def battery():
    im, d = ss(290, 170)
    d.rounded_rectangle((10, 20, 510, 320), 40, fill=PAPER, outline=INK, width=20)
    d.rounded_rectangle((512, 110, 566, 230), 16, fill=INK)
    d.rounded_rectangle((44, 54, 136, 286), 18, fill=RED)
    d.polygon([(330, 70), (240, 186), (306, 186), (274, 274), (372, 150), (306, 150)], fill=YEL, outline=INK, width=8)
    return fin(im)


KINDS = {"container": container, "parcel": parcel, "phone": phone, "coins": coins, "pricetag": pricetag, "clock": clock, "truck": truck,
         "up": lambda: chart(True), "down": lambda: chart(False), "warn": warn, "check": lambda: mark(True), "cross": lambda: mark(False),
         "question": question, "chat": chat, "doc": doc, "pin": pin, "calendar": calendar, "chip": chip, "horn": horn, "cup": cup,
         "shop": shop, "lens": lens, "gear": gear, "bulb": bulb, "scissors": scissors, "battery": battery}


@functools.lru_cache(64)
def make(kind):
    """按名字取贴纸；stamp:扣 是一字印章。"""
    return stamp(kind[6:]) if kind.startswith("stamp:") else KINDS[kind]()


# ---------- 底板 ----------
WINDOW = {"grid": (80, 640, 1000, 1660, 90), "photo": (118, 660, 962, 1560, 2.5)}   # 相框内窗


@functools.lru_cache(8)
def board(kind, alt):
    """返回 uint8 底板。kind: grid/photo/paper/rays；alt=1 是换色版。"""
    if kind == "grid":
        b = wavy((236, 214, 160), (196, 92, 60), 8) if alt else wavy((171, 156, 138), NAVY)
        put(b, rrect(66, 626, 1014, 1674, 102), INK, (12, 18, 16, 0.4))
        put(b, rrect(*WINDOW["grid"]), halftone((120, 176, 150), (92, 150, 124), 7, 34) if alt else halftone((150, 205, 232), (112, 176, 214), 7, 34))
    elif kind == "photo":
        r = 2.5 if alt else -2.5
        b = halftone((250, 220, 120), (244, 188, 66), 9, 30, True) if alt else halftone((248, 196, 206), (240, 150, 172))
        put(b, poly_mask(quad(70, 610, 1010, 1730, r)), (252, 250, 244), (14, 22, 20, 0.38))
        put(b, poly_mask(quad(118, 660, 962, 1560, r)), halftone((206, 226, 232), (184, 210, 220), 7, 34))
        b = u8(b)
        t = tape(250, 66, (236, 130, 130) if alt else (120, 190, 214), 3)
        blit(b, t, mat(t, 930 if alt else 150, 640, 1, 38 if alt else -38))
        return b
    elif kind == "paper":
        b = crumple((186, 208, 196), 12) if alt else crumple((240, 236, 226), 5)
    else:
        b = rays((34, 38, 66), (44, 50, 84)) if alt else rays((190, 36, 34), (212, 50, 42))
    return u8(b)


@functools.lru_cache(4)
def strip(alt):
    return torn(1240, 330, (250, 206, 70), 4) if alt else torn(1240, 330, (226, 84, 66))
