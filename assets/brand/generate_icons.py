"""从 logo.svg 的结构生成 PNG/ICO（Pillow 手绘，无需 cairosvg）。

图案：蓝紫渐变圆角方块 + 飞行麻雀（展翅向上、尖嘴、尾羽张开）。
运行：python assets/brand/generate_icons.py
"""
from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
PUBLIC = HERE.parent.parent / "ui" / "public"
PUBLIC.mkdir(parents=True, exist_ok=True)

BG_TOP = (47, 111, 208, 255)
BG_BOTTOM = (109, 77, 224, 255)
WHITE = (255, 255, 255, 255)
WING = (201, 182, 240, 255)
WING_HI = (232, 223, 255, 255)
WING_LOW = (238, 242, 252, 255)
EYE = (61, 74, 128, 255)
BEAK = (242, 163, 60, 255)
BLUSH = (247, 198, 212, 210)


def bezier(p0, p1, p2, steps=18):
    out = []
    for i in range(steps + 1):
        t = i / steps
        x = (1-t)**2 * p0[0] + 2*(1-t)*t * p1[0] + t**2 * p2[0]
        y = (1-t)**2 * p0[1] + 2*(1-t)*t * p1[1] + t**2 * p2[1]
        out.append((x, y))
    return out


def path_shape(segments):
    """segments: [(start, ctrl, end), ...] 首尾相接的二阶贝塞尔，返回闭合点列。"""
    pts = []
    for p0, p1, p2 in segments:
        part = bezier(p0, p1, p2)
        if pts and part[0] == pts[-1]:
            part = part[1:]
        pts.extend(part)
    return pts


def draw_logo(size: int) -> Image.Image:
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    u = s / 256.0
    X = lambda v: v * u
    P = lambda pts: [(X(x), X(y)) for x, y in pts]

    # 渐变底
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([X(8), X(8), X(248), X(248)], radius=X(56), fill=255)
    grad = Image.new("RGBA", (s, s))
    gd = ImageDraw.Draw(grad)
    for y in range(s):
        t = y / max(1, s - 1)
        c = tuple(int(BG_TOP[i] * (1 - t) + BG_BOTTOM[i] * t) for i in range(4))
        gd.line([(0, y), (s, y)], fill=c)
    img.paste(grad, (0, 0), mask)
    d = ImageDraw.Draw(img)

    # 尾羽
    d.polygon(P([(76, 158), (34, 166), (66, 176), (32, 190), (84, 186)]), fill=WHITE)
    # 身体（倾斜椭圆）
    body = []
    ang = math.radians(-16)
    for i in range(48):
        a = 2 * math.pi * i / 48
        ex, ey = 56 * math.cos(a), 38 * math.sin(a)
        body.append((128 + ex*math.cos(ang) - ey*math.sin(ang),
                     152 + ex*math.sin(ang) + ey*math.cos(ang)))
    d.polygon(P(body), fill=WHITE)

    # 上扬主翅：M108 142 Q84 66 116 40 Q150 68 160 128 Z
    main_wing = path_shape([
        ((108, 142), (84, 66), (116, 40)),
        ((116, 40), (150, 68), (160, 128)),
        ((160, 128), (130, 134), (108, 142)),
    ])
    d.polygon(P(main_wing), fill=WING)
    # 翅内高光
    hi = path_shape([
        ((116, 130), (102, 78), (118, 56)),
        ((118, 56), (138, 82), (146, 124)),
        ((146, 124), (130, 128), (116, 130)),
    ])
    d.polygon(P(hi), fill=WING_HI)
    # 下方副翅
    low = path_shape([
        ((112, 166), (82, 202), (52, 210)),
        ((52, 210), (84, 176), (96, 150)),
        ((96, 150), (104, 156), (112, 166)),
    ])
    d.polygon(P(low), fill=WING_LOW)

    # 头
    d.ellipse([X(150), X(86), X(210), X(146)], fill=WHITE)
    # 嘴
    d.polygon(P([(204, 112), (234, 120), (204, 128)]), fill=BEAK)
    # 眼
    d.ellipse([X(180), X(104), X(192), X(116)], fill=EYE)
    # 腮红
    d.ellipse([X(165), X(121), X(179), X(135)], fill=BLUSH)
    # 爪
    cw = max(2, int(X(5)))
    d.line(P(bezier((118, 182), (112, 196), (104, 200))), fill=BEAK, width=cw)
    d.line(P(bezier((134, 184), (132, 198), (126, 204))), fill=BEAK, width=cw)

    return img.resize((size, size), Image.Resampling.LANCZOS)


def main():
    (PUBLIC / "logo.svg").write_bytes((HERE / "logo.svg").read_bytes())
    for sz in (192, 512):
        draw_logo(sz).save(PUBLIC / f"logo-{sz}.png")
    draw_logo(256).save(
        PUBLIC / "favicon.ico",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print("生成完成：", ", ".join(p.name for p in sorted(PUBLIC.iterdir())))


if __name__ == "__main__":
    main()
