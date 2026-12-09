#!/usr/bin/env python3
"""Промо-скин «зайчик» для Turret_2T1 — ВИД СВЕРХУ (top-down), 8 стадий.

Почему генератор, а не нейрокартинки: игра нарисована в проекции сверху,
а прежний арт был изометрическим (вид сбоку-сверху) и выбивался из ряда.
Здесь силуэт строится кодом в той же проекции: круглая платформа, корпус
башни, стволы вправо (как у default-скина ракеты), уши назад, хвост-пух.

Метрики берутся с базового скина turret_02/default: в холсте 256 контент
140 px по высоте и низ на y=200. Трансформация одна на все стадии, поэтому
все восемь картинок гарантированно одного размера.

Запуск: python3 tools/gen_promo_topdown.py [--out DIR]
"""

from __future__ import annotations

import argparse
import math
import os

from PIL import Image, ImageDraw, ImageFilter

W = 256
SS = 4                      # суперсэмплинг: рисуем в 1024 и уменьшаем
OUTLINE = (74, 33, 54, 255)  # тёмно-сливовый контур, как у остальных скинов

# Дизайн-бокс (в координатах 256): контент 62..198 по высоте.
DESIGN_TOP, DESIGN_BOTTOM = 62.0, 198.0
TARGET_TOP, TARGET_BOTTOM = 60.0, 200.0
SCALE = (TARGET_BOTTOM - TARGET_TOP) / (DESIGN_BOTTOM - DESIGN_TOP)


def sx(v: float) -> float:
    return (128.0 + (v - 128.0) * SCALE) * SS


def px(v: float) -> float:
    return (TARGET_TOP + (v - DESIGN_TOP) * SCALE) * SS


def new_layer() -> Image.Image:
    return Image.new("RGBA", (W * SS, W * SS), (0, 0, 0, 0))


def gradient(size, top, bottom) -> Image.Image:
    """Вертикальный линейный градиент."""
    g = Image.new("RGBA", (1, size[1]))
    d = ImageDraw.Draw(g)
    for y in range(size[1]):
        t = y / max(1, size[1] - 1)
        d.point((0, y), tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(4)))
    return g.resize(size, Image.BILINEAR)


def radial(size, color, inner=1.0) -> Image.Image:
    """Мягкое радиальное пятно для бликов и свечения."""
    g = Image.new("RGBA", size, (0, 0, 0, 0))
    d = ImageDraw.Draw(g)
    cx, cy = size[0] / 2, size[1] / 2
    rmax = min(cx, cy)
    for i in range(28, 0, -1):
        r = rmax * i / 28.0
        a = int(color[3] * (1.0 - i / 28.0) ** 1.6 * inner)
        if a <= 0:
            continue
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(color[0], color[1], color[2], a))
    return g.filter(ImageFilter.GaussianBlur(SS * 1.2))


def paste_mask(canvas: Image.Image, mask: Image.Image, top, bottom, outline=None, ow=2.4):
    """Заливаем маску вертикальным градиентом и обводим контуром."""
    canvas.paste(gradient(canvas.size, top, bottom), (0, 0), mask)
    if outline is not None:
        grow = max(1, int(ow * SS * 0.5)) * 2 + 1
        edge = mask.filter(ImageFilter.MaxFilter(grow))
        ring = Image.new("L", canvas.size, 0)
        ring.paste(edge.point(lambda v: 255 if v > 8 else 0))
        inv = mask.point(lambda v: 255 - v)
        ring = Image.composite(ring, Image.new("L", canvas.size, 0), inv)
        canvas.paste(Image.new("RGBA", canvas.size, outline), (0, 0), ring)


def disc_mask(center, r):
    m = Image.new("L", (W * SS, W * SS), 0)
    d = ImageDraw.Draw(m)
    cx, cy = sx(center[0]), px(center[1])
    rr = r * SS * SCALE
    d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=255)
    return m


def rr_mask(box, radius):
    m = Image.new("L", (W * SS, W * SS), 0)
    d = ImageDraw.Draw(m)
    d.rounded_rectangle((sx(box[0]), px(box[1]), sx(box[2]), px(box[3])),
                        radius=radius * SS * SCALE, fill=255)
    return m


def capsule_mask(p0, p1, width):
    """Капсула (толстая линия с круглыми концами) — уши, хвост."""
    m = Image.new("L", (W * SS, W * SS), 0)
    d = ImageDraw.Draw(m)
    x0, y0 = sx(p0[0]), px(p0[1])
    x1, y1 = sx(p1[0]), px(p1[1])
    w = width * SS * SCALE
    d.line((x0, y0, x1, y1), fill=255, width=int(w))
    for (x, y) in ((x0, y0), (x1, y1)):
        d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=255)
    return m


def bezier(p0, ctrl, p1, n=26):
    pts = []
    for i in range(n + 1):
        t = i / n
        x = (1 - t) ** 2 * p0[0] + 2 * (1 - t) * t * ctrl[0] + t * t * p1[0]
        y = (1 - t) ** 2 * p0[1] + 2 * (1 - t) * t * ctrl[1] + t * t * p1[1]
        pts.append((x, y))
    return pts


def tapered_mask(pts, w0, w1):
    """Маска уха: центр + переменная ширина, круглый кончик."""
    left, right = [], []
    for i, (x, y) in enumerate(pts):
        t = i / max(1, len(pts) - 1)
        w = (w0 + (w1 - w0) * t) / 2.0
        if i == 0:
            dx, dy = pts[1][0] - x, pts[1][1] - y
        elif i == len(pts) - 1:
            dx, dy = x - pts[-2][0], y - pts[-2][1]
        else:
            dx, dy = pts[i + 1][0] - pts[i - 1][0], pts[i + 1][1] - pts[i - 1][1]
        n = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / n, dx / n
        left.append((x + nx * w, y + ny * w))
        right.append((x - nx * w, y - ny * w))
    poly = left + right[::-1]
    m = Image.new("L", (W * SS, W * SS), 0)
    d = ImageDraw.Draw(m)
    d.polygon([(sx(x), px(y)) for (x, y) in poly], fill=255)
    tip = pts[-1]
    r = (w1 / 2.0) * SS * SCALE
    d.ellipse((sx(tip[0]) - r, px(tip[1]) - r, sx(tip[0]) + r, px(tip[1]) + r), fill=255)
    base = pts[0]
    rb = (w0 / 2.0) * SS * SCALE
    d.ellipse((sx(base[0]) - rb, px(base[1]) - rb, sx(base[0]) + rb, px(base[1]) + rb), fill=255)
    return m


def line(canvas, p0, p1, color, width):
    d = ImageDraw.Draw(canvas)
    d.line((sx(p0[0]), px(p0[1]), sx(p1[0]), px(p1[1])), fill=color,
           width=max(1, int(width * SS * SCALE)))


def dot(canvas, c, r, color, outline=None, ow=1.6):
    d = ImageDraw.Draw(canvas)
    cx, cy, rr = sx(c[0]), px(c[1]), r * SS * SCALE
    d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=color,
              outline=outline, width=max(1, int(ow * SS * SCALE)) if outline else 0)


def star(canvas, c, r, color):
    d = ImageDraw.Draw(canvas)
    cx, cy, rr = sx(c[0]), px(c[1]), r * SS * SCALE
    pts = []
    for i in range(8):
        a = math.pi * i / 4
        rad = rr if i % 2 == 0 else rr * 0.34
        pts.append((cx + math.cos(a) * rad, cy + math.sin(a) * rad))
    d.polygon(pts, fill=color)


# ---------------------------------------------------------------- палитра
PINK_HI = (255, 214, 232, 255)
PINK = (255, 176, 210, 255)
PINK_DK = (226, 132, 173, 255)
PINK_DEEP = (176, 88, 128, 255)
EAR_IN = (255, 138, 182, 255)
CREAM = (255, 246, 250, 255)
METAL_HI = (236, 243, 252, 255)
METAL = (170, 182, 199, 255)
METAL_DK = (108, 120, 138, 255)
GOLD_HI = (255, 232, 158, 255)
GOLD = (233, 183, 84, 255)
GOLD_DK = (168, 118, 40, 255)
CORE = (255, 120, 190, 255)
CORE_HI = (255, 214, 240, 255)


def draw_base(canvas, stage):
    paste_mask(canvas, disc_mask((128, 132), 64), PINK_DK, PINK_DEEP, OUTLINE, 2.6)
    paste_mask(canvas, disc_mask((128, 132), 52), PINK, PINK_DK, OUTLINE, 2.0)
    if stage >= 2:
        paste_mask(canvas, disc_mask((128, 132), 58), PINK_HI, PINK, OUTLINE, 2.0)
        for i in range(10):
            a = math.pi * 2 * i / 10 + 0.31
            dot(canvas, (128 + math.cos(a) * 58, 132 + math.sin(a) * 58), 3.0,
                PINK_HI if i % 2 else CREAM, OUTLINE, 1.2)
    if stage >= 5:
        for i in range(12):
            a = math.pi * 2 * i / 12
            dot(canvas, (128 + math.cos(a) * 55, 132 + math.sin(a) * 55), 4.0,
                PINK_DK, OUTLINE, 1.4)
    if stage >= 6:
        # золотой обод платформы
        d = ImageDraw.Draw(canvas)
        cx, cy, rr = sx(128), px(132), 61 * SS * SCALE
        d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=GOLD, width=int(2.4 * SS * SCALE))
    if stage >= 8:
        # светящиеся заклёпки на ободе — «максимальный» уровень
        for i in range(12):
            a = math.pi * 2 * i / 12
            dot(canvas, (128 + math.cos(a) * 57, 132 + math.sin(a) * 57), 3.2, CORE_HI, GOLD_DK, 1.0)
            g = radial((16 * SS, 16 * SS), (255, 210, 170, 120), 0.8)
            canvas.alpha_composite(g, (int(sx(128 + math.cos(a) * 57) - g.width / 2),
                                       int(px(132 + math.sin(a) * 57) - g.height / 2)))


def draw_ears(canvas, stage):
    """Два уха, заложенных назад: изгиб и сужение к кончику читаются сверху."""
    specs = (((114, 112), (86, 78), (44, 84)), ((114, 152), (86, 186), (44, 180)))
    for (p0, ctrl, tip) in specs:
        path = bezier(p0, ctrl, tip, 28)
        paste_mask(canvas, tapered_mask(path, 26, 15), PINK_HI, PINK_DK, OUTLINE, 2.2)
        inner = bezier((p0[0] - 6, p0[1]), (ctrl[0] - 4, ctrl[1]), (tip[0] + 8, tip[1]), 24)
        paste_mask(canvas, tapered_mask(inner, 12, 6), EAR_IN, (238, 108, 158, 255), None)
        if stage >= 4:
            cap = bezier(tip, tip, tip, 2)
            dx, dy = tip[0] - ctrl[0], tip[1] - ctrl[1]
            n = math.hypot(dx, dy) or 1.0
            ux, uy = dx / n, dy / n
            paste_mask(canvas, tapered_mask([(tip[0] - ux * 15, tip[1] - uy * 15), tip],
                                            17, 15), METAL_HI, METAL_DK, OUTLINE, 1.8)
        if stage >= 6:
            dot(canvas, (p0[0] - 12, p0[1]), 6.0, GOLD, OUTLINE, 1.6)


def draw_tail(canvas, stage):
    for (c, r) in (((78, 132), 15), ((70, 124), 10), ((70, 140), 10), ((64, 132), 9)):
        paste_mask(canvas, disc_mask(c, r), CREAM, (238, 214, 226, 255), OUTLINE, 1.8)
    if stage >= 3:
        dot(canvas, (72, 126), 3.0, (255, 255, 255, 200))


def draw_hull(canvas, stage):
    # мягкая тень под корпусом, чтобы он «стоял» над платформой
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shadow.paste(Image.new("RGBA", canvas.size, (86, 40, 62, 90)), (0, 0),
                 rr_mask((98, 104, 176, 176), 26))
    canvas.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(SS * 2.4)))
    paste_mask(canvas, rr_mask((96, 96, 172, 168), 24), PINK_HI, PINK_DK, OUTLINE, 2.8)
    # приподнятая верхняя плита: даёт объём в проекции сверху
    paste_mask(canvas, rr_mask((104, 104, 166, 160), 14), (255, 235, 244, 255), (247, 184, 214, 255),
               (196, 128, 160, 255), 1.6)
    hi_layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    hi_layer.paste(Image.new("RGBA", canvas.size, (255, 255, 255, 70)), (0, 0),
                   rr_mask((108, 108, 150, 120), 6))
    canvas.alpha_composite(hi_layer)
    paste_mask(canvas, rr_mask((150, 104, 178, 160), 12), PINK, PINK_DK, OUTLINE, 2.2)
    if stage >= 3:
        paste_mask(canvas, rr_mask((98, 84, 128, 102), 9), PINK_HI, PINK, OUTLINE, 2.0)
        paste_mask(canvas, rr_mask((98, 162, 128, 180), 9), PINK_HI, PINK, OUTLINE, 2.0)
    if stage >= 5:
        # кассета: три гнезда, на 7-й стадии среднее горит ядром
        paste_mask(canvas, rr_mask((99, 111, 123, 153), 8), METAL_HI, METAL, OUTLINE, 1.8)
        for yy in (119, 145):
            dot(canvas, (111, yy), 5.0, (74, 58, 74, 255), METAL_HI, 1.4)
        if stage >= 7:
            glow = radial((90 * SS, 90 * SS), CORE, 0.9)
            canvas.alpha_composite(glow, (int(sx(111) - glow.width / 2), int(px(132) - glow.height / 2)))
            paste_mask(canvas, disc_mask((111, 132), 11), CORE_HI, CORE, OUTLINE, 1.8)
            dot(canvas, (111, 132), 4.2, (255, 255, 255, 240))
        else:
            dot(canvas, (111, 132), 5.0, (74, 58, 74, 255), METAL_HI, 1.4)
    if stage >= 6:
        d = ImageDraw.Draw(canvas)
        d.rounded_rectangle((sx(96), px(96), sx(172), px(168)), radius=24 * SS * SCALE,
                            outline=GOLD_HI, width=max(1, int(1.6 * SS * SCALE)))
    if stage >= 3:
        # эмблема-сердечко: тема промокода BUNNYHUG
        hx, hy, hs = 128.0, 181.0, 6.0
        d = ImageDraw.Draw(canvas)
        pts = []
        for i in range(40):
            t = math.pi * 2 * i / 40
            xx = 16 * math.sin(t) ** 3
            yy = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
            pts.append((sx(hx + xx * hs / 16.0), px(hy + yy * hs / 16.0)))
        d.polygon(pts, fill=(255, 116, 164, 235))
        d.line(pts + [pts[0]], fill=OUTLINE, width=max(1, int(1.2 * SS * SCALE)))
    for ey in (116, 148):
        dot(canvas, (144, ey), 7.4, (68, 34, 58, 255))
        dot(canvas, (146.5, ey - 2.4), 2.6, (255, 255, 255, 235))
    d = ImageDraw.Draw(canvas)
    cx, cy = sx(176), px(132)
    d.polygon([(cx - 6 * SS, cy - 5 * SS), (cx - 6 * SS, cy + 5 * SS), (cx + 5 * SS, cy)],
              fill=(255, 140, 180, 255), outline=OUTLINE)
    if stage >= 7:
        # мягкое свечение от ядра по корпусу
        glow = radial((150 * SS, 150 * SS), CORE, 0.42)
        canvas.alpha_composite(glow, (int(sx(111) - glow.width / 2), int(px(132) - glow.height / 2)))


def draw_barrels(canvas, stage):
    tubes = [(118, 16), (146, 16)]
    if stage >= 2:
        tubes = [(116, 15), (148, 15)]
    if stage >= 4:
        tubes = [(114, 14), (132, 13), (150, 14)]
    for (cy, h) in tubes:
        paste_mask(canvas, rr_mask((166, cy - h / 2, 212, cy + h / 2), h / 2),
                   METAL_HI, METAL_DK, OUTLINE, 2.2)
        paste_mask(canvas, rr_mask((204, cy - h / 2 + 1, 214, cy + h / 2 - 1), h / 3),
                   METAL_DK, (74, 60, 74, 255), OUTLINE, 1.6)
        line(canvas, (172, cy - h / 2 + 2.5), (202, cy - h / 2 + 2.5), (255, 255, 255, 150), 2.0)
    if stage >= 6:
        for (cy, h) in tubes:
            line(canvas, (196, cy - h / 2), (196, cy + h / 2), GOLD, 2.4)
    if stage >= 7:
        # дульный тормоз: у 7–8 уровня стволы «тяжёлые», с утолщением на конце
        for (cy, h) in tubes:
            paste_mask(canvas, rr_mask((204, cy - h / 2 - 3, 218, cy + h / 2 + 3), 5),
                       METAL_HI, METAL_DK, OUTLINE, 1.8)
            line(canvas, (207, cy - h / 2 - 1), (215, cy - h / 2 - 1), (255, 255, 255, 160), 1.6)


def draw_sparkles(canvas, stage):
    if stage < 8:
        return
    for (c, r) in (((58, 76), 6), ((202, 84), 5), ((62, 188), 5), ((196, 188), 6)):
        star(canvas, c, r, (255, 236, 172, 235))
        star(canvas, c, r * 0.45, (255, 255, 255, 245))


# ------------------------------------------------ стадийные надстройки ------

def rotated(canvas, draw_fn, angle, center=(128.0, 132.0)):
    """Рисуем деталь на отдельном слое и поворачиваем вокруг центра корпуса."""
    layer = new_layer()
    draw_fn(layer)
    if angle:
        layer = layer.rotate(angle, resample=Image.BICUBIC,
                             center=(sx(center[0]), px(center[1])))
    canvas.alpha_composite(layer)


def _pod(canvas, x0, x1, y0, y1, royal=False):
    """Броневой пилон: корпус + золотая кромка + гнёзда."""
    paste_mask(canvas, rr_mask((x0, y0, x1, y1), 9), PINK_HI, PINK_DK, OUTLINE, 2.2)
    paste_mask(canvas, rr_mask((x0 + 4, y0 + 3, x1 - 6, y1 - 3), 7),
               (255, 244, 250, 255), (240, 176, 206, 255), None)
    d = ImageDraw.Draw(canvas)
    d.rounded_rectangle((sx(x0), px(y0), sx(x1), px(y1)), radius=9 * SS * SCALE,
                        outline=GOLD_HI, width=max(1, int(1.5 * SS * SCALE)))
    cy = (y0 + y1) / 2.0
    holes = 2 if not royal else 3
    for i in range(holes):
        hx = x0 + 12 + i * 13
        dot(canvas, (hx, cy), 5.0, (74, 58, 74, 255), METAL_HI, 1.3)
        if royal:
            glow = radial((14 * SS, 14 * SS), CORE, 0.75)
            canvas.alpha_composite(glow, (int(sx(hx) - glow.width / 2),
                                          int(px(cy) - glow.height / 2)))
    # наконечник
    tip_x = x1 + 2
    d.polygon([(sx(tip_x), px(cy - 6)), (sx(tip_x + 13), px(cy)), (sx(tip_x), px(cy + 6))],
              fill=GOLD_HI, outline=GOLD_DK)


def draw_wings(canvas, stage):
    """6 — два тяжелых пилона сверху/снизу; 7 — четыре диагональных стабилизатора;
    8 — те же стабилизаторы плюс четыре коротких шипа (силуэт-«звезда»)."""
    if stage == 6:
        _pod(canvas, 86, 160, 70, 92)
        _pod(canvas, 86, 160, 172, 194)
    elif stage >= 7:
        # Пилоны ближе к центру: при повороте на 45° силуэт остаётся в рамках
        # общей метрики (иначе 7–8 уровни вылезали за границы и «росли»).
        def upper(layer):
            _pod(layer, 112, 152, 68, 90, royal=(stage >= 8))
        rotated(canvas, upper, 0)
        rotated(canvas, upper, 90)
        rotated(canvas, upper, 180)
        rotated(canvas, upper, 270)
    if stage >= 8:
        def spike(layer):
            d = ImageDraw.Draw(layer)
            cx, cy = sx(128), px(132)
            d.polygon([(cx - 9 * SS, cy - 44 * SS), (cx + 9 * SS, cy - 44 * SS),
                       (cx, cy - 66 * SS)], fill=GOLD_HI, outline=GOLD_DK)
        rotated(canvas, spike, 45)
        rotated(canvas, spike, 135)
        rotated(canvas, spike, 225)
        rotated(canvas, spike, 315)


def draw_laurel(canvas, stage):
    """Стадия 8: золотой лавр по ободу платформы (у 7-го роль акцента играют руны)."""
    if stage < 8:
        return
    for side in (-1, 1):
        for i in range(5):
            a = math.pi * 0.5 + side * (0.45 + i * 0.30)
            c = (128 + math.cos(a) * 58, 132 + math.sin(a) * 58)
            d = ImageDraw.Draw(canvas)
            d.ellipse((sx(c[0]) - 7 * SS, px(c[1]) - 4 * SS,
                       sx(c[0]) + 7 * SS, px(c[1]) + 4 * SS),
                      fill=GOLD_HI, outline=GOLD_DK)


def draw_rune_ring(canvas, stage):
    """Стадия 7+: парящее кольцо золотых рун вокруг корпуса."""
    if stage < 7:
        return
    ring = new_layer()
    rd = ImageDraw.Draw(ring)
    cx, cy = sx(134), px(132)
    rx, ry = 44 * SS * SCALE, 42 * SS * SCALE
    for i in range(8):
        a0 = math.pi * 2 * i / 8 + 0.18
        a1 = a0 + 0.30
        pts = [(cx + math.cos(a0 + (a1 - a0) * k / 6) * rx,
                cy + math.sin(a0 + (a1 - a0) * k / 6) * ry) for k in range(7)]
        rd.line(pts, fill=(255, 234, 168, 230), width=int(2.4 * SS * SCALE))
    canvas.alpha_composite(ring.filter(ImageFilter.GaussianBlur(SS * 0.6)))


def draw_crown(canvas, stage):
    """Стадия 8: настоящая корона — три золотых зубца с камнями."""
    if stage < 8:
        return
    d = ImageDraw.Draw(canvas)
    base_y = 160
    for dx, h in ((-16, 14), (0, 20), (16, 14)):
        x = 128 + dx
        d.polygon([(sx(x - 7), px(base_y)), (sx(x + 7), px(base_y)),
                   (sx(x), px(base_y - h))], fill=GOLD_HI, outline=GOLD_DK)
        dot(canvas, (x, base_y - h + 2), 2.6, CORE_HI, GOLD_DK, 1.0)
    d.rounded_rectangle((sx(108), px(base_y - 2), sx(148), px(base_y + 5)),
                        radius=4 * SS, fill=GOLD, outline=GOLD_DK,
                        width=max(1, int(1.3 * SS * SCALE)))


def draw_aura(canvas, stage):
    """Стадия 8: тёплое свечение вокруг всего скина (рисуется ПОД корпусом)."""
    if stage < 8:
        return
    glow = radial((int(160 * SS * SCALE), int(160 * SS * SCALE)), (255, 206, 140, 80), 0.85)
    canvas.alpha_composite(glow, (int(sx(128) - glow.width / 2), int(px(132) - glow.height / 2)))


def render_stage(stage: int) -> Image.Image:
    canvas = new_layer()
    draw_aura(canvas, stage)
    draw_base(canvas, stage)
    draw_ears(canvas, stage)
    draw_tail(canvas, stage)
    draw_wings(canvas, stage)
    draw_barrels(canvas, stage)
    draw_hull(canvas, stage)
    draw_crown(canvas, stage)
    draw_laurel(canvas, stage)
    draw_rune_ring(canvas, stage)
    draw_sparkles(canvas, stage)
    return canvas.resize((W, W), Image.LANCZOS)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="/tmp/promo_hd")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    for stage in range(1, 9):
        im = render_stage(stage)
        path = os.path.join(args.out, "topdown_%02d.png" % stage)
        im.save(path)
        bbox = im.getbbox()
        print("%s bbox=%s h=%d w=%d" % (path, bbox, bbox[3] - bbox[1], bbox[2] - bbox[0]))


if __name__ == "__main__":
    main()
