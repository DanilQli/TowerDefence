"""Сборка иконок приложения из арта: только картинка, без рамки-обводки.

Пользователь: «не нужно никакой обводки в иконке для телефона, просто картинка —
обводка съедает много места». Поэтому декоративное золотое кольцо и точки вокруг
эмблемы в иконку не попадают вообще: картинка вырезается внутри кольца и занимает
всю площадь иконки.

Источник: Assets/Bg/boot_splash.png (720x720) — тот же арт в разрешении вдвое выше,
чем у прежней эмблемы 432x432. Круговая картинка на сплэше заканчивается на радиусе
~236 px, дальше идёт золотое кольцо; берём вписанный квадрат этой окружности.

Раскладка adaptive-иконки (108dp = 432 px, лаунчер показывает центральные 72dp = 288 px):
  • фон   — та же картинка, растянутая на 432 и размытая (мягкая подложка, без чёрного);
  • перед — размытая подложка + резкая картинка ровно на видимые 288 px;
    после маски лаунчера иконка = картинка от края до края, без рамки и без обрезки.

Выходы: android_adaptive_bg_432.png, android_adaptive_fg_432.png,
        android_icon_192.png, app_icon.png, app_icon.ico

Запуск: python3 Assets/Icons/make_app_icons.py
"""
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent.parent
SOURCE = PROJECT / "Assets/Bg/boot_splash.png"
CANVAS = 432          # 108dp @ 4x
VISIBLE = 288         # 72dp @ 4x — столько показывает лаунчер
DISC_RATIO = 0.328    # радиус картинки на сплэше: 236 / 720


def picture() -> Image.Image:
    """Квадрат картинки, вписанный в круг эмблемы (без золотого кольца)."""
    src = Image.open(SOURCE).convert("RGB")
    radius = int(round(src.width * DISC_RATIO))
    side = int(round(radius * 2 / (2 ** 0.5)))   # вписанный квадрат
    cx = cy = src.width // 2
    half = side // 2
    return src.crop((cx - half, cy - half, cx - half + side, cy - half + side))


def resize(im: Image.Image, size: int, sharpen: bool = False) -> Image.Image:
    out = im.resize((size, size), Image.LANCZOS)
    if sharpen:
        out = out.filter(ImageFilter.UnsharpMask(radius=1.6, percent=60, threshold=2))
    return out


def backdrop(pic: Image.Image, size: int) -> Image.Image:
    """Размытая подложка из той же картинки: без швов и без чёрных углов."""
    bg = resize(pic, size).filter(ImageFilter.GaussianBlur(radius=max(3.0, size / 22.0)))
    bg = ImageEnhance.Brightness(bg).enhance(0.86)
    return ImageEnhance.Color(bg).enhance(1.05)


def build() -> None:
    pic = picture()
    print(f"исходник {SOURCE.name}: {Image.open(SOURCE).size}, вырезана картинка {pic.size}")

    # 1. adaptive фон — мягкая подложка во весь холст
    backdrop(pic, CANVAS).save(HERE / "android_adaptive_bg_432.png")

    # 2. adaptive foreground — подложка + резкая картинка на видимых 288 px
    fg = backdrop(pic, CANVAS).convert("RGBA")
    art = resize(pic, VISIBLE, sharpen=True).convert("RGBA")
    fg.alpha_composite(art, ((CANVAS - VISIBLE) // 2, (CANVAS - VISIBLE) // 2))
    fg.save(HERE / "android_adaptive_fg_432.png")

    # 3. legacy-иконка (Android < 8 и лаунчеры без adaptive) — картинка во весь квадрат
    resize(pic, 192, sharpen=True).save(HERE / "android_icon_192.png")

    # 4. desktop / Windows
    app_icon = resize(pic, 512, sharpen=True)
    app_icon.save(HERE / "app_icon.png")
    app_icon.save(HERE / "app_icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48),
                                                (64, 64), (128, 128), (256, 256)])

    for name in ("android_adaptive_bg_432.png", "android_adaptive_fg_432.png",
                 "android_icon_192.png", "app_icon.png", "app_icon.ico"):
        print(f"{name}: {(HERE / name).stat().st_size} bytes")


if __name__ == "__main__":
    build()
