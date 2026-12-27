"""圆形窗口 + 虚线轮廓（参考 ref-user-01 / 02）。

画面缩小放到黑底中间，原背景只在圆里露出，人物上半身探出圆外，
白色虚线沿人物轮廓外扩一圈。用在章节切换、开头钩子这类 2～4 秒的节点上。

分层（从下到上）：黑底 → 圆内的缩小画面 → 探出圆外的人物 → 虚线 → 黑底重点词 → 字幕。

黑底重点词（2026-10-31 用户："应该配合着黑色背景里加一些重点词，避免画面大片黑色太单调"）：
  "lead": {"text": "白色小字铺垫", "s": 秒}, "key": {"text": "大号彩色重点词", "s": 秒},
  "bottom": {"text": "圆下方一行短字", "s": 秒}   （都可选）
  lead / key 放在头顶上方的黑底里（铺垫在上、重点词在下），到说这几个字的时刻弹出；
  bottom 放在圆下沿和底部禁区之间（抖音底部有标题、按钮，字放不下就缩小）。
  文字从这段台词里摘，不自己编（qa.py 会查）。
"""
import cv2
import numpy as np

W, H = 1080, 1920

BG = 12.0            # 底色，接近纯黑但不死黑
ENTER, EXIT = 0.4, 0.35
NECK = 130            # 头可以探出圆外的范围：圆上沿往下多少像素（按半径 375 计）

# 虚线参数（1080 宽下的像素）：由参考视频 720 宽实测换算
OFFSET = 30          # 轮廓外扩距离
LINE_W = 11          # 线宽
DASH, GAP = 38, 26   # 段长、间隔
MARCH = 30           # 虚线沿轮廓缓慢流动的速度（像素/秒），顺带掩盖遮罩的细小抖动
SMOOTH = 15          # 轮廓平滑程度（高斯 sigma）：参考里的轮廓是圆润的"外包"，不贴着发丝


def ease_out(t):
    return 1 - (1 - t) ** 3


def progress(c, t):
    """0→1 的进场程度；不在时间窗内返回 0。"""
    s, e = c["s"], c["e"]
    if t < s or t > e:
        return 0.0
    if t < s + ENTER:
        return ease_out((t - s) / ENTER)
    if t > e - EXIT:
        return ease_out((e - t) / EXIT)
    return 1.0


def layout(c, faces):
    """按这段时间的人脸位置定缩放后的构图：头顶留出标签位置，圆的上沿大约在下巴。

    返回 (缩放, 画面平移 dy, 圆心 y)。画面水平居中缩放，不按脸偏移（保留原构图）。
    """
    k = c.get("scale", 0.7)
    if faces:
        top = float(np.median([f["top"] for f in faces]))
        chin = float(np.median([f["chin"] for f in faces]))
    else:
        top, chin = 200.0, 880.0
    head_top_to = c.get("head_top", 470)   # 缩小后头顶的目标高度
    dy = head_top_to - (H / 2 + k * (top - H / 2))
    r = c.get("radius", 375)
    chin_y = H / 2 + k * (chin - H / 2) + dy
    ccy = chin_y - 70 + r                   # 圆上沿略高于下巴
    # 缩小后的画面要盖满整个圆，否则圆里会露出黑角
    frame_bottom = H / 2 + k * H / 2 + dy
    ccy = min(ccy, frame_bottom - r - 4)
    return k, dy, ccy


TOP_SAFE = 150        # 顶部状态栏、"推荐/关注"标签的高度
BOTTOM_LIMIT = 1500   # 圆下方的字不能低于这里（底部禁区 1440，允许进去一点，和章节卡一致）


def word_layers(c, faces, tx, Layer):
    """黑底重点词：返回 [(图层, 出现时刻, cx, cy)]。tx 是 textfx，Layer 是 render.Layer。"""
    k, dy, ccy = c["_geo"]
    r = c.get("radius", 375)
    head_top = c.get("head_top", 470) - 40          # 头发比人脸检测的头顶还高一点
    out = []
    kf, st = tx.STYLE["key_font"], tx.STYLE["stroke"]
    accent = tx.ACCENT[c.get("accent") or tx.STYLE["accent"]]
    lead, key = c.get("lead"), c.get("key")
    lay_l = lay_k = None
    if lead:
        lay_l = Layer(tx._fit(lambda s: tx.render_runs([(lead["text"], tx.font(kf, int(76 * s), 900), tx.WHITE)],
                                                       stroke=st, stroke_color=(40, 40, 40))[0], 900))
    if key:
        lay_k = Layer(tx._fit(lambda s: tx.render_runs([(key["text"], tx.font(kf, int(132 * s), 900), accent)],
                                                       stroke=st, stroke_color=(40, 30, 25))[0], 900))
    # 头顶上方的空间里，两行整体居中
    hs = [l.ink_h for l in (lay_l, lay_k) if l]
    if hs:
        gap = 28
        total = sum(hs) + gap * (len(hs) - 1)
        y = max(TOP_SAFE, (TOP_SAFE + head_top) / 2 - total / 2)
        for l, it in ((lay_l, lead), (lay_k, key)):
            if l:
                out.append((l, it["s"], W / 2, y + l.ink_h / 2))
                y += l.ink_h + gap
    if c.get("bottom"):
        b = c["bottom"]
        lay = Layer(tx._fit(lambda s: tx.render_runs([(b["text"], tx.font(kf, int(84 * s), 900), tx.WHITE)],
                                                     stroke=st, stroke_color=(40, 40, 40))[0], 860))
        top = ccy + r + 30
        cy = min(top + lay.ink_h / 2, BOTTOM_LIMIT - lay.ink_h / 2)
        out.append((lay, b["s"], W / 2, cy))
    return out


def subtitle_cy(c):
    """圆形窗口期间字幕的高度：圆心略往下，落在胸口；不进底部禁区。"""
    _, _, ccy = c["_geo"]
    return min(ccy + 0.2 * c.get("radius", 375), 1380)


def scene_matrix(k, dy):
    return np.float32([[k, 0, W / 2 * (1 - k)], [0, k, H / 2 * (1 - k) + dy]])


class Outline:
    """逐帧从遮罩算虚线；遮罩先做时间平滑，避免轮廓跟着抠像抖。"""

    def __init__(self):
        self.prev = None

    def mask(self, alpha):
        m = cv2.resize(alpha, (W // 2, H // 2), interpolation=cv2.INTER_AREA)
        self.prev = m if self.prev is None else self.prev * 0.55 + m * 0.45
        return self.prev

    def reset(self):
        self.prev = None


def dashed_outline(alpha_half, visible_half, t):
    """alpha_half：半分辨率人物遮罩（已变换到画面坐标）；visible_half：人物能露出的区域。

    返回整分辨率虚线的 alpha（0–1）。
    """
    hw, hh = W // 2, H // 2
    body = ((alpha_half > 0.5) & visible_half).astype(np.uint8)
    off = OFFSET // 2
    grown = cv2.dilate(body, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * off + 1, 2 * off + 1)))
    # 大半径模糊再取阈值：抹掉手指缝、发丝这些细节，得到圆润的外包形状
    soft = cv2.GaussianBlur(grown.astype(np.float32), (0, 0), SMOOTH / 2)
    shape = (soft > 0.5).astype(np.uint8)
    cnts, _ = cv2.findContours(shape, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    canvas = np.zeros((H, W), np.uint8)
    # 人物被圆、画面边缘截断的地方不画线：线只沿真正的人物外沿走
    edge = cv2.erode(visible_half.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=off + 4)
    for cnt in cnts:
        if cv2.contourArea(cnt) < 4000:
            continue
        pts = cnt[:, 0, :].astype(np.float32)
        pts = smooth_closed(pts, 6)
        draw_dashes(canvas, pts * 2, edge, t)
    return canvas.astype(np.float32) / 255.0


def smooth_closed(pts, sigma):
    n = len(pts)
    r = int(sigma * 3)
    k = np.exp(-0.5 * (np.arange(-r, r + 1) / sigma) ** 2)
    k /= k.sum()
    ext = np.concatenate([pts[-r:], pts, pts[:r]])
    return np.stack([np.convolve(ext[:, i], k, mode="valid") for i in range(2)], axis=1)[:n]


def draw_dashes(canvas, pts, inside_half, t):
    """沿闭合折线画虚线。相位从轮廓最高点（头顶）往两边量（带正负号），
    周长变化不会让另一侧的虚线跳动；流动方向统一为顺时针。"""
    seg = np.linalg.norm(np.diff(np.vstack([pts, pts[:1]]), axis=0), axis=1)
    s = np.concatenate([[0], np.cumsum(seg)])[:-1]
    P = s[-1] + seg[-1]
    top = int(np.argmin(pts[:, 1]))
    d = (s - s[top]) % P
    d = np.where(d > P / 2, d - P, d)          # 头顶为 0，顺时针为正，逆时针为负
    period = DASH + GAP
    phase = (d - MARCH * t + DASH / 2) % period
    on = phase < DASH
    hx = np.clip((pts[:, 0] / 2).astype(int), 0, W // 2 - 1)
    hy = np.clip((pts[:, 1] / 2).astype(int), 0, H // 2 - 1)
    on &= inside_half[hy, hx] > 0
    n = len(pts)
    sh = 2  # 亚像素精度
    for i in range(n):
        j = (i + 1) % n
        if on[i] and on[j]:
            a, b = pts[i], pts[j]
            cv2.line(canvas, (int(a[0] * (1 << sh)), int(a[1] * (1 << sh))),
                     (int(b[0] * (1 << sh)), int(b[1] * (1 << sh))), 255, LINE_W, cv2.LINE_AA, sh)


def composite(frame_f, alpha, c, geo, outline, t, p):
    """frame_f：当前场景（float RGB，整分辨率）；alpha：人物遮罩（整分辨率 0–1，未变换）。
    p：进场程度 0–1。返回合成后的画面。"""
    k_end, dy_end, ccy_end = geo
    k = 1 + (k_end - 1) * p
    dy = dy_end * p
    m = scene_matrix(k, dy)
    scene = cv2.warpAffine(frame_f, m, (W, H), flags=cv2.INTER_LINEAR, borderValue=(BG, BG, BG))
    a = cv2.warpAffine(alpha, m, (W, H), flags=cv2.INTER_LINEAR, borderValue=0)

    # 圆从盖满全屏缩到目标大小
    r_end = c.get("radius", 375)
    r_full = np.hypot(W, H)
    r = r_full + (r_end - r_full) * p
    ccy = H / 2 + (ccy_end - H / 2) * p
    yy, xx = np.ogrid[:H, :W]
    dist = np.sqrt((xx - W / 2) ** 2 + (yy - ccy) ** 2)
    circle = np.clip(r - dist + 0.5, 0, 1).astype(np.float32)   # 1 像素抗锯齿边

    # 画面区域（缩小后的画面以外是黑底，人物也不能出现在那里）
    frame_area = cv2.warpAffine(np.ones((H, W), np.float32), m, (W, H), borderValue=0)
    # 人物能露出的范围：圆内，或圆上沿往下 NECK 像素以上（只让头和脖子探出去）。
    # 近景口播肩膀贴着画面两边，放开肩膀会露出画面边缘切出的直角；
    # 分界线也不能正好在圆的上沿，那里圆太窄，下巴会被横着切掉
    line_y = ccy - r + NECK * r / 375
    above = np.clip((line_y - yy) / 12 + 0.5, 0, 1).astype(np.float32) * np.ones((1, W), np.float32)
    visible = np.maximum(circle, above) * frame_area
    person = a * visible

    bg = np.full_like(scene, BG)
    out = bg * (1 - circle[..., None]) + scene * circle[..., None]
    out = out * (1 - person[..., None]) + scene * person[..., None]

    # 虚线：进场前 0.15 秒淡入
    la = min(1.0, (t - c["s"]) / 0.15) * min(1.0, (c["e"] - t) / 0.15)
    if la > 0:
        vis_half = cv2.resize(visible, (W // 2, H // 2), interpolation=cv2.INTER_AREA) > 0.5
        line = dashed_outline(outline.mask(cv2.resize(a, (W // 2, H // 2), interpolation=cv2.INTER_AREA)),
                              vis_half, t) * la
        # 浅背景上线容易看不清：先垫一层很淡的黑色投影
        shadow = cv2.GaussianBlur(line, (0, 0), 4)[..., None] * 0.35
        out = out * (1 - shadow)
        out = out * (1 - line[..., None]) + 255.0 * line[..., None]
    return out
