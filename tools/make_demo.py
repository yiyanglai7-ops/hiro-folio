# -*- coding: utf-8 -*-
"""生成占位用的示例"照片"，用于在真实作品进来前先看设计效果。
真实照片到位后，直接删掉 photos/ 下这些示例目录即可。
"""
import json, math, os, random

from PIL import Image, ImageDraw, ImageFilter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "photos")

PALETTES = {
    "night_city":  [(8, 12, 22), (30, 52, 74), (196, 158, 92)],
    "dawn":        [(22, 26, 40), (92, 108, 140), (238, 176, 126)],
    "fog":         [(150, 158, 162), (196, 200, 200), (236, 238, 236)],
    "desert":      [(46, 34, 28), (140, 96, 66), (230, 196, 150)],
    "neon":        [(10, 8, 18), (78, 20, 60), (236, 84, 96)],
    "forest":      [(14, 20, 18), (40, 62, 52), (168, 190, 168)],
    "sea":         [(16, 26, 34), (54, 92, 108), (208, 214, 208)],
}

# (标题, 文件夹slug, 年份, 机身, 镜头, 配色, 尺寸)
SPECS = [
    ("纽约街头 · 白日", "new-york-street", 2025, "Nikon Z5II", "NIKKOR Z 40mm f/2", "night_city", [(1920, 1280)] * 4),
    ("塔玛山云海", "mt-tam-cloud", 2025, "Nikon Z5II", "NIKKOR Z 70-200mm f/2.8", "dawn", [(1920, 1280), (1280, 1920), (1920, 1280)]),
    ("巴黎街头", "paris-street", 2024, "Canon EOS 5D Mark IV", "EF 24-70mm f/2.8L II", "fog", [(1280, 1920)] * 3),
    ("白马湖 · 雨后", "baimahu", 2026, "Nikon Z5II", "NIKKOR Z 24-70mm f/4", "sea", [(1920, 1280), (1920, 1280)]),
    ("雷斯角 · 日落", "point-reyes", 2025, "Nikon Z5II", "NIKKOR Z 20mm f/1.8", "desert", [(1920, 1200)] * 3),
    ("旺角夜色", "mong-kok", 2024, "Sony A7C II", "FE 35mm f/1.8", "neon", [(1280, 1920)] * 4),
    ("双峰山", "twin-peaks", 2025, "Canon EOS 5D Mark IV", "EF 70-200mm f/2.8L IS II", "forest", [(1920, 1280)] * 3),
]


DEMO_EXIF = {
    ("纽约街头 · 白日", 1): '24mm · f/8 · 1/500 · ISO 200',
    ("纽约街头 · 白日", 2): '35mm · f/5.6 · 1/250 · ISO 100',
    ("纽约街头 · 白日", 3): '50mm · f/4 · 1/1000 · ISO 160',
    ("纽约街头 · 白日", 4): '24mm · f/11 · 1/320 · ISO 100',
    ("塔玛山云海", 1): '70mm · f/4.3 · 8" · ISO 100',
    ("塔玛山云海", 2): '120mm · f/5.6 · 4" · ISO 64',
    ("塔玛山云海", 3): '200mm · f/2.8 · 2" · ISO 200',
    ("巴黎街头", 1): '35mm · f/2.8 · 1/320 · ISO 100',
    ("巴黎街头", 2): '50mm · f/4 · 1/160 · ISO 320',
    ("巴黎街头", 3): '35mm · f/2 · 1/500 · ISO 100',
    ("白马湖 · 雨后", 1): '24mm · f/8 · 1/125 · ISO 100',
    ("白马湖 · 雨后", 2): '70mm · f/5.6 · 1/250 · ISO 100',
    ("雷斯角 · 日落", 1): '20mm · f/11 · 1/60 · ISO 64',
    ("雷斯角 · 日落", 2): '20mm · f/8 · 1/125 · ISO 100',
    ("雷斯角 · 日落", 3): '24mm · f/13 · 1/30 · ISO 64',
    ("旺角夜色", 1): '35mm · f/1.8 · 1/60 · ISO 3200',
    ("旺角夜色", 2): '35mm · f/2 · 1/80 · ISO 2500',
    ("旺角夜色", 3): '35mm · f/1.8 · 1/50 · ISO 4000',
    ("旺角夜色", 4): '35mm · f/2.8 · 1/125 · ISO 1600',
    ("双峰山", 1): '200mm · f/2.8 · 1/400 · ISO 200',
    ("双峰山", 2): '135mm · f/4 · 1/250 · ISO 320',
    ("双峰山", 3): '70mm · f/5.6 · 1/500 · ISO 100',
}


def make(w, h, pal, seed):
    rnd = random.Random(seed)
    a, b, c = pal
    im = Image.new("RGB", (w, h), a)
    d = ImageDraw.Draw(im, "RGBA")
    # 垂直渐变
    for y in range(h):
        t = y / (h - 1)
        col = tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))
        d.line([(0, y), (w, y)], fill=col + (255,))
    # 光源
    lx, ly = rnd.uniform(.2, .8) * w, rnd.uniform(.1, .5) * h
    for r, al in [(w * .75, 60), (w * .45, 70), (w * .22, 85)]:
        d.ellipse([lx - r, ly - r * .7, lx + r, ly + r * .7], fill=c + (al,))
    # 地平线暗部
    hy = int(h * rnd.uniform(.55, .78))
    for dy in range(h - hy):
        al = int(230 * (dy / max(1, h - hy)) ** .7)
        d.line([(0, hy + dy), (w, hy + dy)], fill=(int(a[0] * .6), int(a[1] * .6), int(a[2] * .65), al))
    im = im.filter(ImageFilter.GaussianBlur(w / 90))
    # 颗粒
    noise = Image.effect_noise((w, h), 26).convert("L").point(lambda v: int(128 + (v - 128) * .55))
    im = Image.blend(im, Image.merge("RGB", (noise, noise, noise)), .055)
    # 暗角
    vig = Image.new("L", (w, h), 0)
    ImageDraw.Draw(vig).ellipse([-w * .2, -h * .25, w * 1.2, h * 1.25], fill=255)
    vig = vig.filter(ImageFilter.GaussianBlur(w / 12))
    im = Image.composite(im, Image.new("RGB", (w, h), (int(a[0] * .55), int(a[1] * .55), int(a[2] * .6))), vig)
    return im


def main():
    for title, slug, year, body, lens, pname, sizes in SPECS:
        folder = os.path.join(SRC, slug)
        os.makedirs(folder, exist_ok=True)
        for i, (w, h) in enumerate(sizes, 1):
            p = os.path.join(folder, f"{i:02d}.jpg")
            if not os.path.exists(p):
                make(w, h, PALETTES[pname], seed=hash((title, i)) % 99999).save(p, quality=92)
        ex = {}
        for i, (w, h) in enumerate(sizes, 1):
            ex[f"{i:02d}.jpg"] = DEMO_EXIF[(title, i)]
        meta = {"title": title, "year": year, "camera": body, "lens": lens, "exif": ex}
        if slug == "paris-street":
            meta["theme"] = "light"        # 示例里留一个浅色底，看效果
            meta["lede"] = "午后两点的左岸，影子比人长。"
        with open(os.path.join(folder, "meta.json"), "w", encoding="utf-8") as f:
            json.dump(meta, f, ensure_ascii=False, indent=2)
        print("demo:", title, len(sizes), "张")


if __name__ == "__main__":
    main()
