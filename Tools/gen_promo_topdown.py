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


def draw_sparkles(canvas, stage):
    if stage < 8:
        return
    for (c, r) in (((58, 76), 6), ((202, 84), 5), ((62, 188), 5), ((196, 188), 6)):
        star(canvas, c, r, (255, 236, 172, 235))
        star(canvas, c, r * 0.45, (255, 255, 255, 245))


def draw_wings(canvas, stage):
    """Стадия 6+: броневые крылья-пилоны с ракетами — силуэт перестаёт быть «кружком»."""
    if stage < 6:
        return
    for (y0, y1, tip_dir) in ((72, 88, -1), (174, 190, 1)):
        paste_mask(canvas, rr_mask((86, y0, 162, y1), 9), PINK_HI, PINK_DK, OUTLINE, 2.2)
        paste_mask(canvas, rr_mask((90, y0 + 3, 156, y1 - 3), 7), (255, 242, 249, 255),
                   (240, 176, 206, 255), None)
        # золотая кромка крыла
        d = ImageDraw.Draw(canvas)
        d.rounded_rectangle((sx(86), px(y0), sx(162), px(y1)), radius=9 * SS * SCALE,
                            outline=GOLD_HI, width=max(1, int(1.4 * SS * SCALE)))
        # ракетные гнёзда
        for xx in (100, 122, 144):
            dot(canvas, (xx, (y0 + y1) / 2.0), 4.6, METAL_DK, METAL_HI, 1.2)
            dot(canvas, (xx, (y0 + y1) / 2.0), 2.2, GOLD, None)
        # кончик-наконечник
        cx_tip = 156
        cy_tip = (y0 + y1) / 2.0
        d.polygon([(sx(cx_tip), px(cy_tip - 6)), (sx(cx_tip + 12), px(cy_tip)),
                   (sx(cx_tip), px(cy_tip + 6))], fill=GOLD_HI, outline=GOLD_DK)
    if stage >= 8:
        for (y0, y1) in ((72, 88), (174, 190)):
            for xx in (100, 122, 144):
                glow = radial((26 * SS, 26 * SS), CORE, 0.8)
                canvas.alpha_composite(glow, (int(sx(xx) - glow.width / 2),
                                              int(px((y0 + y1) / 2.0) - glow.height / 2)))


def draw_laurel(canvas, stage):
    """Стадия 7+: золотой лавр по ободу платформы — «элитность» без пересечения силуэта."""
    if stage < 7:
        return
    for side in (-1, 1):
        for i in range(5):
            a = math.pi * 0.5 + side * (0.45 + i * 0.30)
            c = (128 + math.cos(a) * 60, 132 + math.sin(a) * 60)
            rx, ry = 7.0, 4.0
            d = ImageDraw.Draw(canvas)
            d.ellipse((sx(c[0]) - rx * SS, px(c[1]) - ry * SS,
                       sx(c[0]) + rx * SS, px(c[1]) + ry * SS),
                      fill=GOLD_HI, outline=GOLD_DK)
    if stage >= 8:
        # заряженные стволы: свечение в дульных срезах
        for cy_b in (114, 132, 150):
            dot(canvas, (210, cy_b), 3.0, CORE_HI, None)
            glow = radial((14 * SS, 14 * SS), CORE, 0.85)
            canvas.alpha_composite(glow, (int(sx(210) - glow.width / 2),
                                          int(px(cy_b) - glow.height / 2)))


def draw_rune_ring(canvas, stage):
    """Стадия 7+: парящее кольцо золотых рун вокруг корпуса."""
    if stage < 7:
        return
    ring = Image.new("RGBA", (W * SS, W * SS), (0, 0, 0, 0))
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


def draw_aura(canvas, stage):
    """Стадия 8: тёплое свечение вокруг всего скина (рисуется ПОД корпусом)."""
    if stage < 8:
        return
    glow = radial((int(150 * SS * SCALE), int(150 * SS * SCALE)), (255, 214, 150, 90), 0.85)
    canvas.alpha_composite(glow, (int(sx(128) - glow.width / 2), int(px(132) - glow.height / 2)))


def draw_sparkles(canvas, stage):
    if stage < 8:
        return
    for (c, r) in (((58, 76), 6), ((202, 84), 5), ((62, 188), 5), ((196, 188), 6)):
        star(canvas, c, r, (255, 236, 172, 235))
        star(canvas, c, r * 0.45, (255, 255, 255, 245))


def draw_wings(canvas, stage):
    """Стадия 6+: броневые крылья-пилоны с ракетами — силуэт перестаёт быть «кружком»."""
    if stage < 6:
        return
    for (y0, y1, tip_dir) in ((72, 88, -1), (174, 190, 1)):
        paste_mask(canvas, rr_mask((86, y0, 162, y1), 9), PINK_HI, PINK_DK, OUTLINE, 2.2)
        paste_mask(canvas, rr_mask((90, y0 + 3, 156, y1 - 3), 7), (255, 242, 249, 255),
                   (240, 176, 206, 255), None)
        # золотая кромка крыла
        d = ImageDraw.Draw(canvas)
        d.rounded_rectangle((sx(86), px(y0), sx(162), px(y1)), radius=9 * SS * SCALE,
                            outline=GOLD_HI, width=max(1, int(1.4 * SS * SCALE)))
        # ракетные гнёзда
        for xx in (100, 122, 144):
            dot(canvas, (xx, (y0 + y1) / 2.0), 4.6, METAL_DK, METAL_HI, 1.2)
            dot(canvas, (xx, (y0 + y1) / 2.0), 2.2, GOLD, None)
        # кончик-наконечник
        cx_tip = 156
        cy_tip = (y0 + y1) / 2.0
        d.polygon([(sx(cx_tip), px(cy_tip - 6)), (sx(cx_tip + 12), px(cy_tip)),
                   (sx(cx_tip), px(cy_tip + 6))], fill=GOLD_HI, outline=GOLD_DK)
    if stage >= 8:
        for (y0, y1) in ((72, 88), (174, 190)):
            for xx in (100, 122, 144):
                glow = radial((26 * SS, 26 * SS), CORE, 0.8)
                canvas.alpha_composite(glow, (int(sx(xx) - glow.width / 2),
                                              int(px((y0 + y1) / 2.0) - glow.height / 2)))


def draw_crown(canvas, stage):
    """Стадия 7+: золотая корона-шипы и парящее кольцо рун вокруг корпуса."""
    if stage < 7:
        return
    d = ImageDraw.Draw(canvas)
    for yy in (104, 132, 160):
        d.polygon([(sx(100), px(yy - 7)), (sx(80), px(yy)), (sx(100), px(yy + 7))],
                  fill=GOLD_HI, outline=GOLD_DK)
        dot(canvas, (94, yy), 2.6, CORE_HI, None)
    # кольцо рун: восемь золотых насечек по эллипсу вокруг корпуса
    ring = Image.new("RGBA", (W * SS, W * SS), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring)
    cx, cy = sx(134), px(132)
    rx, ry = 46 * SS * SCALE, 42 * SS * SCALE
    for i in range(8):
        a0 = math.pi * 2 * i / 8
        a1 = a0 + 0.34
        pts = []
        for k in range(7):
            a = a0 + (a1 - a0) * k / 6
            pts.append((cx + math.cos(a) * rx, cy + math.sin(a) * ry))
        rd.line(pts, fill=(255, 232, 158, 220), width=int(2.6 * SS * SCALE))
    ring = ring.filter(ImageFilter.GaussianBlur(SS * 0.8))
    canvas.alpha_composite(ring)
    # заряженные стволы
    for cy_b in (114, 132, 150):
        dot(canvas, (211, cy_b), 3.0, CORE_HI, None)
        glow = radial((16 * SS, 16 * SS), CORE, 0.8)
        canvas.alpha_composite(glow, (int(sx(211) - glow.width / 2), int(px(cy_b) - glow.height / 2)))


def draw_halo(canvas, stage):
    """Стадия 8: второе гало с лепестками и звёзды-спутники."""
    if stage < 8:
        return
    cx, cy = sx(128), px(132)
    rx, ry = 72 * SS * SCALE, 60 * SS * SCALE
    halo = Image.new("RGBA", (W * SS, W * SS), (0, 0, 0, 0))
    hd = ImageDraw.Draw(halo)
    hd.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), outline=(255, 226, 150, 190),
               width=int(2.2 * SS * SCALE))
    for i in range(16):
        a = math.pi * 2 * i / 16 + 0.1
        px_, py_ = cx + math.cos(a) * rx, cy + math.sin(a) * ry
        r = (3.4 if i % 2 else 5.2) * SS * SCALE
        hd.ellipse((px_ - r, py_ - r, px_ + r, py_ + r), fill=(255, 238, 178, 210))
    halo = halo.filter(ImageFilter.GaussianBlur(SS * 0.6))
    canvas.alpha_composite(halo)
    for (c, r) in (((200, 106), 6), ((200, 158), 6), ((78, 106), 5), ((78, 158), 5)):
        star(canvas, c, r, (255, 240, 190, 240))
        star(canvas, c, r * 0.4, (255, 255, 255, 250))


def render_stage(stage: int) -> Image.Image:
    canvas = new_layer()
    draw_aura(canvas, stage)
    draw_base(canvas, stage)
    draw_ears(canvas, stage)
    draw_tail(canvas, stage)
    draw_wings(canvas, stage)
    draw_barrels(canvas, stage)
    draw_hull(canvas, stage)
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
