#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Hiro Folio — 复古画册与光学档案静态站生成器
------------------------------------------------------------
输入： photos/<系列名>/  原图 + meta.json + story.json
      site.json         品牌与站点设置
输出： dist/              纯静态站点（零外部请求，GitHub Pages / Cloudflare Pages 直接部署）
"""

import base64, hashlib, io, json, math, os, re, shutil, subprocess, sys
from collections import Counter

from PIL import Image, ImageDraw, ImageFont, ImageOps, ImageStat

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "photos")
DIST = os.path.join(ROOT, "dist")
ASSETS = os.path.join(ROOT, "assets")

WIDTHS = [480, 960, 1920]
QUALITY = 82
LQIP_W = 24
EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".heic", ".heif", ".bmp"}
CJK_FONT = os.path.join(ROOT, "tools", "NotoSerifSC-Regular.otf")

THEME_BOOT = (
    "<script>document.documentElement.classList.add('js');"
    "(function(){try{var t=localStorage.getItem('hiro-theme');"
    "if(t==='auto'){document.documentElement.classList.add('theme-auto');}"
    "else if(t==='dark'||t==='light'){document.documentElement.setAttribute('data-theme',t);}"
    "if(localStorage.getItem('pf-cap')==='off')document.documentElement.classList.add('no-cap');"
    "}catch(e){}})();</script>"
)

BGM_REL = ""

DEFAULTS = {
    "brand": "HIRO",
    "brand_sub": "影像志",
    "title": "光影留念",
    "intro": "拍下认真相遇的人，与光线恰好落下来的时刻。每一卷，都是一份留给彼此的纪念。",
    "email": "",
    "instagram": "",
    "default_theme": "dark",
    "map_key": "",
}


# ----------------------------------------------------------------- 工具
def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def shot_v(sh):
    return hashlib.md5(str(sh.get("lqip") or "").encode("utf-8")).hexdigest()[:6]


def shot_url(base, slug, fn, sh):
    return f"{base}img/{slug}/{fn}?v={shot_v(sh)}"


_ASSET_VER = {}


def asset_v(rel_name):
    if rel_name not in _ASSET_VER:
        p = os.path.join(ASSETS, rel_name)
        _ASSET_VER[rel_name] = hashlib.md5(open(p, "rb").read()).hexdigest()[:6] if os.path.exists(p) else ""
    v = _ASSET_VER[rel_name]
    return f"?v={v}" if v else ""


def slugify(name):
    s = re.sub(r"\s+", "-", name.strip().lower())
    s = re.sub(r"[^\w\-\u4e00-\u9fff]+", "-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-_")
    return s or "series"


def ratio_rational(v):
    try:
        f = float(v)
        return int(f) if f == int(f) else round(f, 1)
    except Exception:
        return None


def fmt_shutter(v):
    try:
        t = float(v)
    except Exception:
        return ""
    if t <= 0:
        return ""
    return f'{t:g}"' if t >= 1 else f"1/{round(1 / t)}"


def exif_of(img):
    out = {"body": "", "lens": "", "date": "", "line": ""}
    try:
        ex = img.getexif()
        ifd = ex.get_ifd(0x8769)
        model = (ex.get(0x0110) or "").strip()
        make = (ex.get(0x010F) or "").strip()
        lens = (ifd.get(0xA434) or "").strip()
        if model:
            out["body"] = model if not make or make.split()[0] in model else f"{make} {model}"
        out["lens"] = lens
        d = ifd.get(0x9003) or ex.get(0x0132) or ""
        if d:
            out["date"] = str(d)[:10].replace(":", "-")
        parts = []
        fl = ratio_rational(ifd.get(0x920A))
        if fl:
            parts.append(f"{fl}mm")
        fn = ratio_rational(ifd.get(0x829D))
        if fn:
            parts.append(f"f/{fn}")
        sh = fmt_shutter(ifd.get(0x829A))
        if sh:
            parts.append(sh)
        iso = ifd.get(0x8827)
        if iso:
            iso = iso[0] if isinstance(iso, (tuple, list)) else iso
            parts.append(f"ISO {int(iso)}")
        out["line"] = " · ".join(parts)
    except Exception:
        pass
    return out


def parse_exif_line(line):
    """解析 '91mm · f/14 · 1/800 · ISO 64000' → dict"""
    s = str(line or "")
    out = {}
    m = re.search(r"(\d+(?:\.\d+)?)\s*mm", s, re.I)
    if m:
        out["focal"] = float(m.group(1))
    m = re.search(r"f/(\d+(?:\.\d+)?)", s, re.I)
    if m:
        v = float(m.group(1))
        out["aperture"] = f"ƒ/{int(v) if v == int(v) else v}"
    m = re.search(r"(\d+/\d+|\d+(?:\.\d+)?\")", s)
    if m:
        out["shutter"] = m.group(1)
    m = re.search(r"ISO\s*(\d+)", s, re.I)
    if m:
        out["iso"] = int(m.group(1))
    return out


def luminance(im):
    return ImageStat.Stat(im.convert("L").resize((16, 16))).mean[0] / 255.0


def fmt_date(raw, long=False):
    t = str(raw or "").strip()
    if not t:
        return ""
    t = t.replace(":", "-").replace(" ", "-").split("-")
    if len(t) < 3:
        return t[0] if t and t[0] else ""
    y, m, d = t[0], t[1].zfill(2), t[2].zfill(2)
    return f"{y} 年 {int(m)} 月 {int(d)} 日" if long else f"{y}.{m}.{d}"


def orient_of(sh):
    return "p" if sh["h"] > sh["w"] * 1.02 else "l"


def parse_photo_spec(spec, n):
    if isinstance(spec, list):
        out = set()
        for x in spec:
            try:
                out.add(int(str(x).split(".")[0]) - 1)
            except ValueError:
                pass
        return out
    out = set()
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            for i in range(int(a), int(b) + 1):
                out.add(i - 1)
        else:
            out.add(int(part) - 1)
    return {i for i in out if 0 <= i < n}


# ----------------------------------------------------------------- 图片处理
def process(path, out_dir, stem):
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    w, h = im.size
    variants = []
    os.makedirs(out_dir, exist_ok=True)
    for tw in WIDTHS:
        if tw > w * 1.02 and variants:
            break
        aw = min(tw, w)
        resized = im if aw == w else im.resize((aw, round(h * aw / w)), Image.LANCZOS)
        fn = f"{stem}-{aw}.webp"
        resized.save(os.path.join(out_dir, fn), "WEBP", quality=QUALITY, method=6)
        variants.append((fn, aw, round(h * aw / w)))

    lq = im.resize((LQIP_W, max(1, round(h * LQIP_W / w))), Image.LANCZOS)
    buf = io.BytesIO()
    lq.save(buf, "WEBP", quality=55, method=6)
    lqip = "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode()
    return {"variants": variants, "w": w, "h": h, "lqip": lqip, "lum": luminance(im), **exif_of(Image.open(path))}


def collect():
    site = dict(DEFAULTS)
    cfg_path = os.path.join(ROOT, "site.json")
    if os.path.exists(cfg_path):
        with open(cfg_path, encoding="utf-8") as f:
            site.update(json.load(f))

    series = []
    if not os.path.isdir(SRC):
        return site, series

    for name in sorted(os.listdir(SRC)):
        d = os.path.join(SRC, name)
        if not os.path.isdir(d) or name.startswith("."):
            continue
        files = [f for f in sorted(os.listdir(d)) if os.path.splitext(f)[1].lower() in EXTS]
        if not files:
            continue

        meta = json.load(open(os.path.join(d, "meta.json"), encoding="utf-8")) if os.path.exists(os.path.join(d, "meta.json")) else {}
        story = {}
        sp = os.path.join(d, "story.json")
        if os.path.exists(sp):
            try:
                story = json.load(open(sp, encoding="utf-8"))
            except Exception:
                story = {}

        slug = meta.get("slug") or slugify(name)
        caps = meta.get("captions", {})
        exifs = meta.get("exif", {})
        place_map = {}
        for pi, pl in enumerate(meta.get("places") or []):
            for j in parse_photo_spec(pl.get("photos", ""), len(files)):
                place_map.setdefault(j, pi)

        img_dir = os.path.join(DIST, "img", slug)
        cache_file = os.path.join(img_dir, "_cache.json")
        try:
            cache = json.load(open(cache_file, encoding="utf-8"))
        except Exception:
            cache = {}

        shots, new_cache, hits = [], {}, 0
        for i, f in enumerate(files, 1):
            p = os.path.join(d, f)
            st = os.stat(p)
            key = f"{f}|{int(st.st_mtime)}|{st.st_size}"
            cached = cache.get(key)
            if cached and all(os.path.exists(os.path.join(img_dir, v[0])) for v in cached.get("variants", [])):
                info = dict(cached)
                hits += 1
            else:
                try:
                    info = process(p, img_dir, f"{i:02d}")
                except Exception as e:
                    print(f"  ! 跳过 {f}: {e}")
                    continue
            new_cache[key] = info
            if caps.get(f):
                info = dict(info, caption=caps[f])
            if exifs.get(f):
                info = dict(info, line=exifs[f])
            info = dict(info, caption=info.get("caption") or "", place=str(place_map.get(i - 1, "")), seq=i)
            shots.append(info)

        os.makedirs(img_dir, exist_ok=True)
        json.dump(new_cache, open(cache_file, "w", encoding="utf-8"))
        if hits:
            print(f"  · {name}: {hits}/{len(files)} 张复用缓存")
        if not shots:
            continue

        sdate = meta.get("date") or shots[0]["date"]
        theme = meta.get("theme") or site["default_theme"]
        if theme == "auto":
            theme = "dark" if shots[0]["lum"] < 0.52 else "light"
        series.append({
            "slug": slug,
            "folder": name,
            "title": meta.get("title") or name,
            "en": meta.get("en") or slug.title(),
            "city": meta.get("city", ""),
            "city_en": meta.get("city_en", ""),
            "category": meta.get("category") or "portrait",
            "year": str(meta.get("year") or (str(sdate)[:4] if sdate else "")),
            "date": sdate,
            "date_str": fmt_date(sdate),
            "camera": meta.get("camera") or shots[0]["body"],
            "lens": meta.get("lens") or shots[0]["lens"],
            "lede": meta.get("lede", ""),
            "theme": theme,
            "order": meta.get("order", 999),
            "hero": meta.get("hero", True),
            "pair": meta.get("pair") or [],
            "picks": meta.get("picks") or [],
            "places": meta.get("places", []),
            "story": story,
            "shots": shots,
        })

    ordered = sorted([s for s in series if s["order"] != 999], key=lambda s: (s["order"], s["date"] or ""))
    rest = sorted([s for s in series if s["order"] == 999], key=lambda s: s["date"] or "", reverse=True)
    return site, ordered + rest


# ----------------------------------------------------------------- 字体子集
def build_cjk_font(chars, out_dir):
    if not chars or not os.path.exists(CJK_FONT):
        return None
    h = hashlib.md5(chars.encode("utf-8")).hexdigest()[:8]
    name = f"cjk-{h}.woff2"
    out = os.path.join(out_dir, name)
    os.makedirs(out_dir, exist_ok=True)
    if os.path.exists(out):
        return name
    try:
        from fontTools import subset
        opts = subset.Options()
        opts.flavor = "woff2"
        opts.desubroutinize = True
        opts.drop_tables += ["DSIG"]
        font = subset.load_font(CJK_FONT, opts)
        sub = subset.Subsetter(opts)
        sub.populate(text=chars)
        sub.subset(font)
        subset.save_font(font, out, opts)
        return name
    except Exception as e:
        print(f"  ! 中文字体子集失败: {e}")
        return None


def collect_cjk_from_html(html_list):
    chars = set()
    for raw in html_list:
        stripped = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", raw, flags=re.S | re.I)
        stripped = re.sub(r"<[^>]+>", "", stripped)
        for ch in stripped:
            if ord(ch) > 0x2E7F:
                chars.add(ch)
    # 补充 canvas / 动态 JS 中会绘制的中文地名与按钮
    for extra in (
        "杭州湾东海太湖崇明岛嘉兴苏州杭州上海钱塘江西湖滨江区余杭仓前西湖区黄浦江苏州河徐汇衡复浦东嘉定奉贤"
        "全部人像纪念城市漫游精选印样换一组排法共卷幅重播开场双栏画册三栏印样底片索引看全部照片西西弗书店滨江天街滨江宝龙海创园"
        "常用焦段最常用光圈快门感光度张至拍摄历程音量开关静音西安钟楼张辰楠秦岭渭河明城墙黄长武南东"
    ):
        for ch in extra:
            if ord(ch) > 0x2E7F:
                chars.add(ch)
    return "".join(sorted(chars))


# ----------------------------------------------------------------- SVG 图元
def brand_svg():
    """HIRO 几何衬线字标 + 光圈微记（用于刊头与开场 FLIP 动画）"""
    return (
        '<svg class="brand-svg" viewBox="0 0 132 36" fill="none" stroke="currentColor" '
        'stroke-width="2.1" stroke-linecap="square" stroke-linejoin="miter" aria-hidden="true">'
        '<path d="M12 5v26M12 18h19M31 5v26"/>'
        '<path d="M47 5v26"/>'
        '<path d="M63 31V5h11c6.5 0 10.5 3.6 10.5 8.2S80.5 21 74 21H63m9.5 0L85 31"/>'
        '<circle cx="111" cy="18" r="12.5"/>'
        '<circle cx="111" cy="18" r="2.2" fill="currentColor" stroke="none"/>'
        '</svg>'
    )


def nikon_z5ii_svg():
    """Nikon Z5II + NIKKOR Z 24-120mm f/4 S 自绘工程蓝图"""
    ticks = "".join(
        f'<path d="M{202 + i * 5} 118v15"/>' for i in range(18)
    )
    lens_ticks = "".join(
        f'<path d="M{(194 * math.cos(i * math.pi / 60)):.1f} {(194 * math.sin(i * math.pi / 60)):.1f}'
        f'L{(200 if i % 5 else 204) * math.cos(i * math.pi / 60):.1f} {(200 if i % 5 else 204) * math.sin(i * math.pi / 60):.1f}"/>'
        for i in range(120)
    )
    blades = "".join(
        f'<g transform="rotate({45 * i})"><path class="trace" pathLength="1" stroke-width="1.6" '
        f'style="--start:{1550 + i * 45}ms;--travel:520ms" d="M-132 -35Q-86 -64 -26 -64H26"/></g>'
        for i in range(8)
    )
    return f"""<svg class="body-art" aria-hidden="true" viewBox="0 0 1000 650" fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round">
  <g opacity=".3" stroke-dasharray="6 4 1 4">
    <path class="trace" pathLength="1" stroke-width="1.1" style="--start:0ms;--travel:650ms" d="M24 352H976M532 16V636"/>
    <circle class="trace" pathLength="1" stroke-width="1.0" style="--start:120ms;--travel:850ms" cx="532" cy="352" r="236"/>
    <path class="trace" pathLength="1" stroke-width="0.9" style="--start:180ms;--travel:680ms" d="M48 128H952M48 552H952"/>
  </g>
  <!-- 机身外廓与 Z 系列标志性军舰部 -->
  <path class="trace" pathLength="1" stroke-width="3.2" style="--start:240ms;--travel:1250ms"
        d="M114 316V228Q114 188 150 176L298 164H378L422 76Q430 56 456 56H608Q634 56 644 76L686 164L848 176Q886 184 886 226V512Q886 552 848 552H616M448 552H154Q114 552 114 510V316"/>
  <path class="trace" pathLength="1" stroke-width="1.8" style="--start:560ms;--travel:880ms"
        d="M392 164L434 78Q442 66 462 66H602Q622 66 630 78L672 164"/>
  <path class="trace" pathLength="1" stroke-width="2.1" style="--start:680ms;--travel:680ms"
        d="M446 56V38H618V56M458 45H606"/>
  <!-- 拨盘与手柄 -->
  <g transform="translate(0 0)">
    <path class="trace" pathLength="1" stroke-width="2.2" style="--start:720ms;--travel:500ms" d="M196 138V114Q196 108 202 108H292Q298 108 298 114V138"/>
    <g stroke-width="1.2" opacity=".7">{ticks}</g>
  </g>
  <path class="trace" pathLength="1" stroke-width="2.2" style="--start:760ms;--travel:460ms" d="M708 152V122Q708 116 714 116H816Q822 116 822 122V156"/>
  <path class="trace" pathLength="1" stroke-width="2.8" style="--start:480ms;--travel:900ms"
        d="M114 252Q136 172 224 188Q302 204 282 292Q262 362 284 526L296 552"/>
  <path class="trace" pathLength="1" stroke-width="1.6" style="--start:860ms;--travel:720ms"
        d="M132 522V264Q148 190 222 202Q282 214 268 290Q248 362 270 522"/>
  <circle class="trace" pathLength="1" stroke-width="2.2" style="--start:1020ms;--travel:420ms" cx="332" cy="212" r="13"/>
  <circle class="trace" pathLength="1" stroke-width="1.3" style="--start:1100ms;--travel:380ms" cx="332" cy="212" r="7.5"/>
  <!-- NIKON & Z5II 字样 -->
  <g transform="translate(480 88) skewX(-11)" stroke-width="2.4">
    <path class="trace" pathLength="1" style="--start:1180ms;--travel:450ms" d="M0 30V0L21 30V0"/>
    <path class="trace" pathLength="1" style="--start:1260ms;--travel:320ms" d="M31 2V3M31 11V30"/>
    <path class="trace" pathLength="1" style="--start:1320ms;--travel:450ms" d="M41 0V30M58 10L41 23M49 17L59 30"/>
    <path class="trace" pathLength="1" style="--start:1380ms;--travel:420ms" d="M74 10C61 10 61 30 74 30S87 10 74 10"/>
    <path class="trace" pathLength="1" style="--start:1440ms;--travel:440ms" d="M92 10V30M92 18C92 8 110 8 110 18V30"/>
  </g>
  <g transform="translate(760 226) skewX(-10)" stroke-width="2.1">
    <path class="trace" pathLength="1" style="--start:1480ms;--travel:580ms"
          d="M0 0H18L0 23H18 M42 0H28L27 11C42 2 48 27 26 21 M56 0V23 M70 0V23"/>
  </g>
  <!-- Z 卡口与镜头 -->
  <g transform="translate(532 352)">
    <circle class="trace" pathLength="1" stroke-width="3.2" style="--start:580ms;--travel:1050ms" cx="0" cy="0" r="212"/>
    <circle class="trace" pathLength="1" stroke-width="1.5" style="--start:740ms;--travel:900ms" cx="0" cy="0" r="194"/>
    <g stroke-width="1.2" opacity=".72">{lens_ticks}</g>
    <circle class="trace" pathLength="1" stroke-width="2.2" style="--start:920ms;--travel:820ms" cx="0" cy="0" r="168"/>
    <circle class="trace" pathLength="1" stroke-width="1.6" style="--start:1080ms;--travel:720ms" cx="0" cy="0" r="142"/>
    <g class="lens-window">{blades}</g>
  </g>
  <!-- 背带环 -->
  <path class="trace" pathLength="1" stroke-width="2.2" style="--start:1040ms;--travel:400ms" d="M114 236H98A13 13 0 0 0 98 262H114"/>
  <path class="trace" pathLength="1" stroke-width="2.2" style="--start:1060ms;--travel:400ms" d="M886 232H902A13 13 0 0 1 902 258H886"/>
</svg>"""


def mini_atlas_svg(pts):
    """首页足迹入口的迷你华东—西安水系与朱红点位图"""
    def xy(lat, lng):
        x = (lng - 106.4) / (123.6 - 106.4) * 480
        y = (36.4 - lat) / (36.4 - 28.0) * 320
        return x, y

    def poly(coords):
        return "M" + "L".join(f"{xy(a, b)[0]:.1f},{xy(a, b)[1]:.1f}" for a, b in coords)

    sea_east = poly([
        (37.6, 124.2), (37.6, 118.9), (37.2, 122.4), (36.1, 120.4), (34.6, 119.5),
        (33.2, 120.8), (31.8, 121.8), (31.38, 121.52), (30.92, 121.95), (30.65, 121.2),
        (30.29, 120.41), (30.18, 121.35), (29.7, 122.2), (27.4, 120.9), (27.4, 124.2),
    ]) + "Z"
    taihu = poly([
        (31.48, 120.14), (31.50, 120.36), (31.28, 120.50), (31.02, 120.40),
        (30.98, 120.06), (31.22, 119.93),
    ]) + "Z"
    yellow_river = poly([(37.2, 110.7), (35.5, 110.45), (34.62, 110.28), (34.92, 113.65), (35.1, 115.2), (36.7, 117.0), (37.6, 119.0)])
    wei_river = poly([(34.36, 107.2), (34.34, 108.2), (34.39, 108.94), (34.61, 110.28)])
    yangtze = poly([(30.7, 111.3), (30.58, 114.3), (29.72, 116.0), (31.33, 118.35), (32.06, 118.78), (32.05, 120.1), (31.42, 121.55)])
    qiantang = poly([(29.7, 119.4), (30.15, 120.09), (30.29, 120.41)])
    route = poly([(34.261, 108.942), (33.3, 112.4), (32.1, 116.0), (30.8, 118.9), (30.292, 120.213), (31.23, 121.47)])
    dots = "".join(
        f'<circle class="ma-stop" cx="{xy(p["lat"], p["lng"])[0]:.1f}" cy="{xy(p["lat"], p["lng"])[1]:.1f}" r="5"/>'
        for p in pts
    )
    return (
        '<svg class="mini-atlas" viewBox="0 0 480 320" fill="none" aria-hidden="true">'
        f'<path d="{sea_east}" fill="var(--sea)" stroke="var(--bronze)" stroke-opacity=".35" stroke-width="1"/>'
        f'<path d="{taihu}" fill="var(--sea)" stroke="var(--bronze)" stroke-opacity=".3" stroke-width="0.9"/>'
        f'<path d="{yellow_river}" stroke="var(--water-ink)" stroke-opacity=".46" stroke-width="2" stroke-linecap="round"/>'
        f'<path d="{wei_river}" stroke="var(--water-ink)" stroke-opacity=".42" stroke-width="1.6" stroke-linecap="round"/>'
        f'<path d="{yangtze}" stroke="var(--water-ink)" stroke-opacity=".55" stroke-width="2.4" stroke-linecap="round"/>'
        f'<path d="{qiantang}" stroke="var(--water-ink)" stroke-opacity=".45" stroke-width="1.6" stroke-linecap="round"/>'
        f'<path d="{route}" stroke="var(--bronze)" stroke-opacity=".52" stroke-width="1.2" stroke-dasharray="4 5"/>'
        f'{dots}'
        '</svg>'
    )


def exposure_html(series, pts):
    """基于全站 163 张照片真实 EXIF 生成的光学统计与雕刻仪表盘"""
    all_parsed = []
    dates = []
    for s in series:
        if s.get("date"):
            dates.append(fmt_date(s["date"])[:7])
        for sh in s["shots"]:
            all_parsed.append(parse_exif_line(sh.get("line") or ""))

    n_shots = sum(len(s["shots"]) for s in series)
    n_city = len({p["city"] for p in pts})
    d_first = min(dates) if dates else ""
    d_last = max(dates) if dates else ""

    link_svg = (
        '<svg viewBox="0 0 124 70" aria-label="至" role="img" fill="none" stroke="currentColor" stroke-linecap="round">'
        '<path pathLength="1" class="ink-path" d="M6 46C34 45 58 28 74 10C62 28 46 56 60 52C76 48 92 26 118 32"/>'
        '<path pathLength="1" class="ink-path" style="--lag:240ms" d="M22 28Q62 22 102 23"/>'
        '</svg>'
    )
    journey = (
        '<div class="journey" data-ink>'
        f'<div class="journey-dates"><b>{esc(d_first)}{link_svg + esc(d_last) if d_first != d_last else ""}</b>'
        '<span>拍摄历程 <em>Timeline</em></span></div>'
        f'<div style="--delay:80ms"><b>{n_city}</b><span>城市 <em>Cities</em></span></div>'
        f'<div style="--delay:140ms"><b>{len(pts)}</b><span>足迹 <em>Places</em></span></div>'
        f'<div style="--delay:200ms"><b>{len(series)}</b><span>卷册 <em>Volumes</em></span></div>'
        f'<div style="--delay:260ms"><b>{n_shots}</b><span>幅作品 <em>Plates</em></span></div>'
        '</div>'
    )

    # 焦段分桶（匹配 NIKKOR Z 24-120mm f/4 S）
    edges = [30, 40, 50, 65, 80, 95, 110, 999]
    labels = ["24–30", "30–40", "40–50", "50–65", "65–80", "80–95", "95–110", "110–120"]
    bins = [0] * len(edges)
    focals = [p["focal"] for p in all_parsed if "focal" in p]
    for f in focals:
        for i, ub in enumerate(edges):
            if f < ub:
                bins[i] += 1
                break
    total_f = max(1, sum(bins))
    max_b = max(1, max(bins))
    peak = bins.index(max(bins))

    # 54 层雕刻等高线山脊 SVG
    heights = [0] + [b * 215 / max_b for b in bins] + [0]
    step = 1200 / len(bins)
    base_y = 290

    def rx(i):
        return max(0.0, min(1200.0, (i - 0.5) * step))

    def ridge(layer):
        t = layer / 54.0
        ys = [round(base_y - h * (1 - t) * (1 - 0.42 * t * (math.sin(0.76 * i + 3.8 * t) ** 2)), 2) for i, h in enumerate(heights)]
        slopes = []
        for i in range(len(ys)):
            if i == 0 or i == len(ys) - 1:
                slopes.append(0.0)
            else:
                lf, rt = ys[i] - ys[i - 1], ys[i + 1] - ys[i]
                slopes.append(2 * lf * rt / (lf + rt) if lf * rt > 0 else 0.0)
        d = f"M0 {ys[0]}"
        for i in range(len(ys) - 1):
            a, b = rx(i), rx(i + 1)
            dx = (b - a) * 0.36
            d += f"C{a + dx:.1f} {ys[i] + 0.36 * slopes[i]:.1f} {b - dx:.1f} {ys[i + 1] - 0.36 * slopes[i + 1]:.1f} {b:.1f} {ys[i + 1]}"
        return d

    edge_d = ridge(0)
    layers_svg = "".join(
        f'<path pathLength="1" class="ink-path" style="--lag:{120 + 14 * i}ms" opacity="{0.66 - i * 0.009:.3f}" d="{ridge(i + 1)}"/>'
        for i in range(53)
    )
    axis_html = "".join(f'<span><strong>{lb}</strong><small>{n} 幅</small></span>' for lb, n in zip(labels, bins))

    focal_section = (
        '<section class="focal" data-ink>'
        '<div class="focal-head">'
        '<div><h2>常用焦段分布 · FOCAL LENGTH</h2><p>NIKKOR Z 24-120mm f/4 S 实拍统计</p></div>'
        f'<div class="focal-peak"><b>{labels[peak]} <em>mm</em></b>'
        f'<p>{bins[peak]} 幅 · {bins[peak] * 100 / total_f:.1f}%</p></div>'
        '</div>'
        '<svg class="focal-land" viewBox="0 0 1200 292" fill="none" stroke="currentColor" aria-hidden="true">'
        f'<defs><clipPath id="fc-clip"><path d="{edge_d}V290H0Z"/></clipPath>'
        '<linearGradient id="fc-fade" x2="0" y2="1">'
        '<stop stop-color="currentColor" stop-opacity=".22"/>'
        '<stop offset="1" stop-color="var(--paper)" stop-opacity=".06"/>'
        '</linearGradient></defs>'
        '<g opacity=".12"><path d="M0 220H1200M0 150H1200M0 80H1200" stroke-dasharray="3 6"/></g>'
        f'<g clip-path="url(#fc-clip)"><path fill="url(#fc-fade)" stroke="none" d="M0 0H1200V290H0Z"/>'
        f'<g stroke="currentColor" stroke-width=".85">{layers_svg}</g></g>'
        f'<path class="ink-path" pathLength="1" stroke-width="1.8" d="{edge_d}"/>'
        '<path d="M0 290H1200" opacity=".55"/>'
        '</svg>'
        f'<div class="focal-axis" style="--bins:{len(bins)}">{axis_html}</div>'
        '</section>'
    )

    # 4 个机械光学仪表盘（真实 EXIF Top 3）
    c_ap = Counter(p["aperture"] for p in all_parsed if "aperture" in p).most_common(3)
    c_sh = Counter(p["shutter"] for p in all_parsed if "shutter" in p).most_common(3)
    c_iso = Counter(f'ISO {p["iso"]}' for p in all_parsed if "iso" in p).most_common(3)
    c_fl = Counter(labels[next(i for i, ub in enumerate(edges) if p["focal"] < ub)] + " mm" for p in all_parsed if "focal" in p).most_common(3)

    ticks96 = "".join(f'<path transform="rotate({i * 3.75})" d="M0 -81v{8 if i % 8 == 0 else 3}"/>' for i in range(96))
    blades9 = "".join(
        f'<g transform="rotate({40 * i})"><path d="M10.2 -28Q38 -28 66.5 14A68 68 0 0 0 59.9 -32Q37 -24 10.2 -28Z" fill="url(#ex-hatch)" stroke="none"/>'
        f'<path d="M-10.2 -28H10.2Q38 -28 66.5 14"/></g>'
        for i in range(9)
    )
    grains = "".join(
        f'<circle cx="{(i - 10) * 6.5:.1f}" cy="{(j - 10) * 6.5:.1f}" r="{0.5 + 0.1 * i:.2f}"/>'
        for i in range(21) for j in range(21)
        if ((i - 10) * 6.5) ** 2 + ((j - 10) * 6.5) ** 2 <= 68 ** 2
    )

    dial_svgs = {
        "ap": f'<circle r="86"/><circle r="82"/>{ticks96}<circle r="68"/><g class="blades">{blades9}</g><path d="M-3 -88H3L0 -79Z" fill="var(--stamp)" stroke="none"/>',
        "sh": f'<circle r="86"/><circle r="73"/>{ticks96}<g stroke-width="1.25"><path d="M-54 -36H54V36H-54Z"/><g class="shutter-slit"><path fill="url(#ex-hatch)" d="M-49 -26H49V-7H-49ZM-49 6H49V26H-49Z"/><path stroke="var(--stamp)" d="M-49 -1H49"/></g></g>',
        "iso": f'<circle r="86"/><circle r="80"/><g fill="currentColor" stroke="none" opacity=".78">{grains}</g><path stroke="var(--stamp)" d="M0 -92V-75M0 75V92" stroke-width="2"/>',
        "fl": f'<circle r="86"/><circle r="82"/>{ticks96}<rect x="-48" y="-32" width="96" height="64" opacity=".45" stroke-dasharray="4 3"/><rect x="-32" y="-22" width="64" height="44" stroke="var(--stamp)" stroke-width="1.4"/><g class="focal-needle"><path d="M0 -54L3 0L0 14L-3 0Z" fill="currentColor" stroke="none"/></g><circle r="3.5" fill="var(--paper)"/>',
    }

    def card(kind, title, items, total):
        if not items:
            return ""
        mode, cnt = items[0]
        subs = "".join(f'<div class="optical-sub"><span>{esc(k)}</span><span>{n} 幅</span></div>' for k, n in items[1:3])
        return (
            f'<div class="optical" data-ink>'
            f'<svg viewBox="-108 -100 216 200" fill="none" stroke="currentColor" aria-hidden="true">'
            f'<path d="M-104 0H104M0 -94V94" stroke-dasharray="6 3 1 3" opacity=".3"/>{dial_svgs[kind]}</svg>'
            f'<h3>{title}</h3><b>{esc(mode)}</b>'
            f'<small>{cnt} 幅 · {cnt * 100 / max(1, total):.1f}%</small>{subs}</div>'
        )

    optics = (
        '<section class="optics" aria-label="常用拍摄参数">'
        '<svg width="0" height="0" aria-hidden="true" style="position:absolute">'
        '<defs><pattern id="ex-hatch" width="3" height="3" patternUnits="userSpaceOnUse">'
        '<path d="M0 3L3 0" stroke="currentColor" stroke-width=".7"/></pattern></defs></svg>'
        + card("ap", "常用光圈", c_ap, len(all_parsed))
        + card("sh", "常用快门", c_sh, len(all_parsed))
        + card("iso", "常用感光度", c_iso, len(all_parsed))
        + card("fl", "峰值焦段", c_fl, len(focals))
        + '</section>'
    )
    return f'<section class="exposure" aria-label="拍摄数据档案">{journey}{focal_section}{optics}</section>'


# ----------------------------------------------------------------- 公共框架
def viewer_dialog():
    return """<dialog class="viewer" aria-label="查看大图">
  <div class="viewer-top">
    <div class="viewer-title-wrap"><span class="frame-title"></span><span class="frame-exif"></span></div>
    <button class="close" type="button" aria-label="关闭大图"><svg viewBox="0 0 24 24"><path d="M3 3l18 18M3 21 21 3"/></svg></button>
  </div>
  <div class="screen"></div>
  <div class="viewer-foot">
    <button class="prev" type="button" aria-label="上一张"><svg class="arrow" viewBox="0 0 32 32"><path d="M2 16h27M18 5l11 11-11 11"/></svg></button>
    <span class="count" aria-live="polite"></span>
    <button class="next" type="button" aria-label="下一张"><svg class="arrow" viewBox="0 0 32 32"><path d="M2 16h27M18 5l11 11-11 11"/></svg></button>
  </div>
</dialog>"""


ARROW_SVG = '<svg class="arrow" aria-hidden="true" viewBox="0 0 32 32"><path d="M2 16h27M18 5l11 11-11 11"/></svg>'


def header_block(site, series, cur_slug, base, cur_page=None, theme="dark"):
    def nav_a(href, label, active):
        return f'<a href="{href}"' + (' aria-current="page"' if active else '') + f'>{label}</a>'

    vols = "".join(
        f'<a href="{base}series/{s["slug"]}.html"' + (' aria-current="page"' if s["slug"] == cur_slug else '') + '>'
        f'<span class="vp-zh">{esc(s["title"])}</span>'
        f'<span class="vp-en" lang="en">{esc(s["en"])}</span>'
        f'<span class="vp-cnt">{len(s["shots"]):02d}</span></a>'
        for s in series
    )
    track_line = '<p class="sound-track">Erik Satie · Gymnopédie No.1</p>' if BGM_REL else ''
    return f"""<header class="site-head">
  <nav class="head-nav" aria-label="主导航">
    {nav_a(base + "index.html", "主页", cur_page == "index")}
    {nav_a(base + "index.html#volumes", "影集", cur_page == "series")}
    {nav_a(base + "map.html", "足迹", cur_page == "map")}
    {nav_a(base + "about.html", "档案", cur_page == "about")}
  </nav>
  <a class="brand" href="{base}index.html" aria-label="{esc(site['brand'])}，返回主页">
    {brand_svg()}
    <span class="brand-sub">{esc(site['brand_sub'])}</span>
  </a>
  <div class="head-tools">
    <button class="vol-btn" type="button" aria-expanded="false">卷目 <i>▾</i></button>
    <div class="vol-pop" hidden>
      <div class="vol-pop-k">VOLUMES · {len(series)} 卷</div>
      {vols}
    </div>
    <span class="tool-sep" aria-hidden="true"></span>
    <div class="sound-wrap">
      <button class="sound-btn" type="button" aria-label="开关背景音乐与调节音量" aria-pressed="true" aria-expanded="false" title="背景音乐与音量">
        <svg viewBox="0 0 24 24"><path d="M11 5L6 9H2v6h4l5 4V5z"/>
        <path class="s-waves" d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14"/>
        <path class="s-mute" d="M16 9l5 6M21 9l-5 6"/></svg>
      </button>
      <div class="sound-pop" hidden>
        <div class="sound-pop-head">
          <span>AUDIO · 音量</span>
          <b class="sound-pct">68%</b>
        </div>
        <div class="sound-slider-row">
          <button type="button" class="sound-mute-btn" aria-pressed="true">开</button>
          <input type="range" class="sound-range" min="0" max="100" value="68" style="--pct:68%" aria-label="调节背景音乐音量">
        </div>
        {track_line}
      </div>
    </div>
    <button class="theme-btn" type="button" aria-label="切换纸本 / 暗房主题" aria-pressed="{'true' if theme == 'dark' else 'false'}" title="纸本 / 暗房"><i></i></button>
  </div>
</header>"""


def colophon_block(site, base, is_home=False):
    gear_line = " · ".join((site.get("about") or {}).get("gear") or [])
    replay = f'<button type="button" data-replay-opening>重播开场</button>' if is_home else f'<a href="{base}index.html?intro=1">重播开场</a>'
    return f"""<footer class="colophon">
  <div class="colophon-l">
    <span class="colophon-brand">{esc(site['brand'])} · {esc(site['brand_sub'])}</span>
    {f'<span class="colophon-gear">{esc(gear_line)}</span>' if gear_line else ''}
  </div>
  <div class="colophon-r">
    <a href="{base}map.html">足迹与光学档案</a>
    <a href="{base}about.html">器材与关于</a>
    {replay}
  </div>
</footer>"""


def head_common(site, series, cur_slug, base, theme, title, desc, extra="", cur_page=None, og="og.jpg", body_cls=""):
    bg_hex = "#13110e" if theme == "dark" else "#f5efe4"
    fg_enc = "%23ece4d5" if theme == "dark" else "%231b1713"
    bg_enc = "%2313110e" if theme == "dark" else "%23f5efe4"
    opening_tag = f'<script src="{base}assets/opening.js{asset_v("opening.js")}" defer></script>\n' if cur_page == "index" else ""
    bgm_tag = f'<script>window.HIRO_BGM="{base}{BGM_REL}";</script>\n' if BGM_REL else ""
    cls_attr = f' class="{body_cls}"' if body_cls else ""
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{theme}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
{THEME_BOOT}
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:type" content="website">
<meta property="og:image" content="{base}{og}">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta name="twitter:card" content="summary_large_image">
<meta name="theme-color" content="{bg_hex}">
<link rel="preload" href="{base}assets/fonts/ebgaramond-400-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="{base}assets/fonts/mrssaintdelafield.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="{base}assets/fonts/__CJK_FONT__" as="font" type="font/woff2" crossorigin>
<style>@font-face{{font-family:"Noto Serif SC";font-style:normal;font-weight:400;font-display:swap;src:url({base}assets/fonts/__CJK_FONT__) format("woff2")}}</style>
<link rel="stylesheet" href="{base}assets/style.css{asset_v("style.css")}">
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' fill='{bg_enc}'/><circle cx='16' cy='16' r='7' fill='none' stroke='{fg_enc}' stroke-width='1.5'/></svg>">
{opening_tag}{bgm_tag}{extra}</head>
<body{cls_attr}>
{header_block(site, series, cur_slug, base, cur_page, theme)}
"""


def story_html(story):
    if not story or not story.get("entries"):
        return ""
    items = []
    for e in story["entries"]:
        meta = " · ".join(x for x in [e.get("place", ""), e.get("date", "")] if x)
        items.append(f"""  <div class="story-entry">
    <div class="story-meta">{esc(meta)}</div>
    <p>{esc(e.get("text", "")).replace(chr(10), "<br>")}</p>
  </div>""")
    return f"""<section class="story reveal">
  <div class="story-ornament" aria-hidden="true">✦</div>
  <p class="story-k">{esc(story.get("title", ""))}</p>
  <h2>{esc(story.get("intro", ""))}</h2>
{chr(10).join(items)}
</section>"""


# ----------------------------------------------------------------- 首页
def page_index(site, series, pts):
    base = ""
    n_total = sum(len(s["shots"]) for s in series)

    # 精选 5 幅展厅轮播播放列表 & 精选印样墙
    def hero_sub(s, sh):
        loc = ""
        pidx = str(sh.get("place", ""))
        places = s.get("places") or []
        if s.get("city") and s["city"] != s["title"]:
            loc = s["city"]
        elif pidx.isdigit() and int(pidx) < len(places):
            loc = places[int(pidx)].get("name", "")
        return " · ".join(x for x in [loc, s["date_str"]] if x)

    hero_list = []
    curated = []
    for s in series:
        pick_seqs = s["picks"] or [1, min(2, len(s["shots"]))]
        for seq in pick_seqs:
            sh = next((x for x in s["shots"] if x["seq"] == seq), None)
            if not sh:
                continue
            thumb = shot_url("", s["slug"], sh["variants"][min(1, len(sh["variants"]) - 1)][0], sh)
            full = shot_url("", s["slug"], sh["variants"][-1][0], sh)
            entry = {
                "title": s["title"],
                "sub": hero_sub(s, sh),
                "exif": sh.get("line", ""),
                "thumb": thumb,
                "full": full,
                "href": f'series/{s["slug"]}.html',
                "w": sh["w"],
                "h": sh["h"],
            }
            curated.append(entry)
    # 交错排序让轮播与精选墙画面丰富多变（支持 hero: false 跳过指定卷）
    hero_series = [s for s in series if s.get("hero", True)]
    max_len = max((len(s["picks"]) for s in hero_series), default=1)
    for k in range(max_len):
        for s in hero_series:
            if k < len(s["picks"]):
                sh = next((x for x in s["shots"] if x["seq"] == s["picks"][k]), None)
                if sh:
                    hero_list.append({
                        "title": s["title"],
                        "sub": hero_sub(s, sh),
                        "exif": sh.get("line", ""),
                        "thumb": shot_url("", s["slug"], sh["variants"][min(1, len(sh["variants"]) - 1)][0], sh),
                        "full": shot_url("", s["slug"], sh["variants"][-1][0], sh),
                        "w": sh["w"],
                        "h": sh["h"],
                    })

    # 7 个轮播槽位 (-3..+3)
    panels_html = "".join(
        f'<div class="panel" data-slot="{slot}" style="--i:{abs(slot)}"><div><img alt="" decoding="async" draggable="false"></div></div>'
        for slot in range(-3, 4)
    )

    # 双图错落杂志跨页 (.edit / .pair)
    edits_html = []
    for idx, s in enumerate(series):
        pair = s["pair"] or [1, min(2, len(s["shots"]))]
        sh_l = next((x for x in s["shots"] if x["seq"] == pair[0]), s["shots"][0])
        sh_p = next((x for x in s["shots"] if x["seq"] == pair[1]), s["shots"][min(1, len(s["shots"]) - 1)])
        src_l = shot_url("", s["slug"], sh_l["variants"][min(1, len(sh_l["variants"]) - 1)][0], sh_l)
        src_p = shot_url("", s["slug"], sh_p["variants"][min(1, len(sh_p["variants"]) - 1)][0], sh_p)
        place_str = s["city"] or s["date_str"]
        even_cls = " is-even" if idx % 2 == 1 else ""
        edits_html.append(f"""  <a class="edit reveal{even_cls}" data-cat="{esc(s['category'])}" href="series/{s['slug']}.html" aria-label="进入《{esc(s['title'])}》">
    <div class="pair">
      <div class="landscape"><img src="{src_l}" width="{sh_l['w']}" height="{sh_l['h']}" alt="{esc(s['title'])}" loading="lazy" decoding="async"></div>
      <div class="portrait"><img src="{src_p}" width="{sh_p['w']}" height="{sh_p['h']}" alt="{esc(s['title'])}" loading="lazy" decoding="async"></div>
    </div>
    <div class="editorial">
      <div class="meta"><span class="plate-idx">No. {idx + 1:02d}</span><i></i><span>{esc(place_str)}</span>{f'<span>{esc(s["date_str"])}</span>' if s["city"] and s["date_str"] else ''}</div>
      <h3 class="title">{esc(s['title'])}</h3>
      <span class="signature" lang="en">{esc(s['en'])}</span>
      {f'<p class="lede">{esc(s["lede"])}</p>' if s["lede"] else ''}
      <span class="open-link"><span>翻阅此卷 · {len(s['shots'])} 幅</span>{ARROW_SVG}</span>
    </div>
  </a>""")

    theme = site.get("default_theme") if site.get("default_theme") in ("dark", "light") else "dark"
    body = head_common(site, series, None, base, theme, f'{site["brand"]} — {site["title"]}',
                       site["intro"], "", cur_page="index", body_cls="on-home")
    body += f"""<main>
  <section class="front-stage">
    <div class="exhibit">
      <div class="panels is-settling">{panels_html}</div>
      <div class="front-meta-bar">
        <button class="hero-step hero-prev" type="button" aria-label="上一幅">‹</button>
        <div class="hero-cap">&nbsp;</div>
        <button class="hero-step hero-next" type="button" aria-label="下一幅">›</button>
      </div>
      <div class="front-caption">
        <h1>{esc(site['title'])}</h1>
        <span class="front-sig" lang="en">Portraits &amp; Light</span>
        <p class="front-intro">{esc(site['intro'])}</p>
        <div class="front-actions">
          <button type="button" class="open-link" data-jump="volumes"><span>浏览 {len(series)} 卷影集</span>{ARROW_SVG}</button>
          <a class="open-link is-muted" href="map.html"><span>足迹与光学档案</span>{ARROW_SVG}</a>
        </div>
      </div>
    </div>
    <button class="more-chapters" type="button" data-jump="volumes" aria-label="向下浏览影集">{ARROW_SVG}</button>
  </section>

  <section class="collection" id="volumes">
    <div class="section-head">
      <div class="section-head-title">
        <h2>Selected <em>Volumes</em></h2>
        <p>ARCHIVE · {len(series)} 卷 · {n_total} 幅 · 持续增补</p>
      </div>
      <span class="shelf-k">INDEX / 卷目</span>
      <div class="shelves" role="group" aria-label="筛选影集">
        <button type="button" data-shelf="all" aria-pressed="true">全部</button>
        <button type="button" data-shelf="portrait" aria-pressed="false">人像纪念</button>
        <button type="button" data-shelf="journey" aria-pressed="false">城市漫游</button>
        <button type="button" data-shelf="featured" aria-pressed="false">精选印样</button>
      </div>
      <span class="edition" aria-live="polite">共 {len(series)} 卷</span>
    </div>
    <div class="edits">
{chr(10).join(edits_html)}
    </div>
    <div class="print-selection" hidden></div>
  </section>

  <div class="home-chapters">
    <a class="chapter chapter-atlas reveal" href="map.html">
      <div class="chapter-visual">{mini_atlas_svg(pts)}</div>
      <div class="chapter-caption">
        <p class="chap-k">ATLAS &amp; EXIF ARCHIVE</p>
        <h2>Foot<em>prints</em></h2>
        <p>循着杭州滨江的书店与银杏、上海的梧桐与江风、西安钟楼的秋光，在手绘古地图上重游 {len(pts)} 处拍摄坐标，并查阅 {n_total} 幅照片的真实光学数据。</p>
        <span class="open-link"><span>打开足迹与档案</span>{ARROW_SVG}</span>
      </div>
    </a>
    <a class="chapter chapter-gear reveal" href="about.html">
      <div class="chapter-visual gear-sketch">{nikon_z5ii_svg()}</div>
      <div class="chapter-caption">
        <p class="chap-k">MONOGRAPH &amp; CAMERA</p>
        <h2>Optics &amp; <em>Gear</em></h2>
        <p>一台 Nikon Z5II 与一支 24–120mm f/4 S，记下认真相遇的人与光线落下来的午后。</p>
        <span class="open-link"><span>查看器材与关于</span>{ARROW_SVG}</span>
      </div>
    </a>
  </div>
</main>
{colophon_block(site, base, True)}
{viewer_dialog()}
<script>window.HERO_PLAYLIST={json.dumps(hero_list, ensure_ascii=False)};
window.CURATED_PRINTS={json.dumps(curated, ensure_ascii=False)};</script>
<script src="assets/app.js{asset_v("app.js")}" defer></script>
</body></html>
"""
    return body


# ----------------------------------------------------------------- 系列页
def page_series(site, series, idx):
    s = series[idx]
    base = "../"
    prev_s = series[idx - 1] if idx > 0 else None
    next_s = series[idx + 1] if idx + 1 < len(series) else None
    n = len(s["shots"])

    shots_html = []
    for i, sh in enumerate(s["shots"], 1):
        srcset = ", ".join(f"{shot_url(base, s['slug'], v[0], sh)} {v[1]}w" for v in sh["variants"])
        single = shot_url(base, s["slug"], sh["variants"][0][0], sh)
        full = shot_url(base, s["slug"], sh["variants"][-1][0], sh)
        exif = sh["line"] or sh["caption"]
        img_attr = ('loading="eager"' + (' fetchpriority="high"' if i == 1 else '')
                    if i <= 4 else 'loading="lazy" decoding="async"')
        shots_html.append(f"""  <figure class="shot is-{orient_of(sh)}" data-place="{sh.get('place', '')}" data-exif="{esc(exif)}" data-full="{full}">
    <div class="plate">
      <div class="frame" style="aspect-ratio:{sh['w']} / {sh['h']};background-image:url({sh['lqip']})">
        <img src="{single}" srcset="{srcset}" sizes="(max-width:860px) 50vw, min(580px, 42vw)"
             width="{sh['w']}" height="{sh['h']}" alt="{esc(sh.get('caption') or s['title'])}" {img_attr}>
      </div>
    </div>
    <figcaption><span class="seq">{i:02d} / {n:02d}</span><span class="exif">{esc(exif)}</span></figcaption>
  </figure>""")

    dstr = fmt_date(s.get("date"))
    cam = " · ".join(x for x in [s["camera"], s["lens"]] if x)
    meta_line = " · ".join(x for x in [s.get("city", ""), dstr, cam] if x)

    pager = '<nav class="album-turn" aria-label="切换卷册">'
    if prev_s:
        pager += f'<a href="{prev_s["slug"]}.html" rel="prev"><span>{ARROW_SVG}上一卷</span><strong>{esc(prev_s["title"])}</strong></a>'
    else:
        pager += '<span></span>'
    if next_s:
        pager += f'<a href="{next_s["slug"]}.html" rel="next"><span>{ARROW_SVG}下一卷</span><strong>{esc(next_s["title"])}</strong></a>'
    pager += '</nav>'

    body = head_common(site, series, s["slug"], base, s["theme"], f'{s["title"]} — {site["brand"]}',
                       s["lede"] or f'{s["title"]} · {meta_line}', "", cur_page="series",
                       og=f'og-{s["slug"]}.jpg', body_cls="on-series")
    body += f"""<main class="album-wrap">
  <div class="album-head">
    <a class="return" href="{base}index.html">{ARROW_SVG}返回主页</a>
    <div class="identity">
      <h1>{esc(s['title'])}</h1>
      <span class="signature" lang="en">{esc(s['en'])}</span>
    </div>
    <span class="edition">共 {n} 幅 · NO. {idx + 1:02d}</span>
    <div class="identity" style="grid-column:1/-1">
      <p class="meta">{esc(meta_line)}</p>
      {f'<p class="lede">{esc(s["lede"])}</p>' if s["lede"] else ''}
    </div>
  </div>
  <div class="view-toolbar">
    <div class="view-modes" role="group" aria-label="排布模式">
      <button type="button" data-mode="book" aria-pressed="true">双栏画册</button>
      <button type="button" data-mode="wall" aria-pressed="false">三栏印样</button>
      <button type="button" data-mode="contact" aria-pressed="false">底片索引</button>
    </div>
    <button type="button" class="cap-toggle" aria-pressed="true">参数图注</button>
  </div>
  <div class="shots mode-book">
{chr(10).join(shots_html)}
  </div>
{story_html(s.get("story"))}
{pager}
</main>
<button class="photo-top" type="button" aria-label="返回顶部">{ARROW_SVG}</button>
{colophon_block(site, base)}
{viewer_dialog()}
<script>window.PLACE_INFO={json.dumps(s.get("places") or [], ensure_ascii=False)};
window.PLACE_DATE="{fmt_date(s.get("date"))}";</script>
<script src="{base}assets/app.js{asset_v("app.js")}" defer></script>
</body></html>
"""
    return body


# ----------------------------------------------------------------- 地图页
def make_round(cover, out_path, dia=128):
    d = dia
    pad = 5
    canvas = Image.new("RGBA", (d + pad * 2, d + pad * 2), (0, 0, 0, 0))
    im = ImageOps.fit(Image.open(cover).convert("RGB"), (d, d), Image.LANCZOS)
    mask = Image.new("L", (d, d), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, d - 1, d - 1), fill=255)
    draw = ImageDraw.Draw(canvas)
    draw.ellipse((0, 0, d + pad * 2 - 1, d + pad * 2 - 1), fill=(248, 244, 236, 255))
    photo = Image.new("RGBA", (d, d), (0, 0, 0, 0))
    photo.paste(im, (0, 0), mask)
    canvas.paste(photo, (pad, pad), photo)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.save(out_path, "WEBP", quality=90, method=6)
    return "data:image/webp;base64," + base64.b64encode(open(out_path, "rb").read()).decode()


def collect_places(site, series):
    pts = []
    for s in series:
        for i, pl in enumerate(s.get("places") or []):
            idx = parse_photo_spec(pl.get("photos", ""), len(s["shots"]))
            shots = [sh for j, sh in enumerate(s["shots"]) if j in idx] or s["shots"]
            ci = int(pl.get("cover", 1))
            cv = next((x for x in s["shots"] if x.get("seq") == ci), shots[0])
            cover = os.path.join(DIST, "img", s["slug"], cv["variants"][0][0])
            # 供左侧相片画页轮播的 4 张图
            slides = []
            for sh in shots[:4]:
                slides.append(shot_url("", s["slug"], sh["variants"][min(1, len(sh["variants"]) - 1)][0], sh))
            pts.append({
                "id": f'{s["slug"]}-{i}',
                "name": pl.get("name") or s["title"],
                "en": pl.get("en") or s["en"],
                "series_title": s["title"],
                "city": s.get("city") or s["title"],
                "city_en": s.get("city_en") or "",
                "date": fmt_date(s.get("date")),
                "lat": float(pl["lat"]),
                "lng": float(pl["lng"]),
                "count": len(shots),
                "href": f'series/{s["slug"]}.html?p={i}',
                "cover": cover,
                "slides": slides,
                "label_top": pl.get("label") == "top",
                "slug": f'{s["slug"]}-{i}',
            })
    return pts


def page_map(site, series, pts):
    base = ""
    n_shot = sum(p["count"] for p in pts)
    cities, city_map = [], {}
    for p in pts:
        p["uri"] = make_round(p["cover"], os.path.join(DIST, "map", f"pin-{p['slug']}.webp"))
        c = p["city"]
        if c not in city_map:
            city_map[c] = {"name": c, "pins": []}
            cities.append(city_map[c])
        city_map[c]["pins"].append(p)
    n_city = len(cities)

    pin_html = "\n".join(
        f'  <button type="button" class="{"pin lb-top" if p["label_top"] else "pin"}" data-kind="place" data-idx="{i}" '
        f'data-city="{esc(p["city"])}" data-lat="{p["lat"]:.6f}" data-lng="{p["lng"]:.6f}" '
        f'title="{esc(p["series_title"])} · {esc(p["name"])} · {p["count"]} 幅">\n'
        f'    <span class="pin-dot"><img src="{p["uri"]}" alt=""><i>{p["count"]}</i></span>\n'
        f'    <span class="pin-name">{esc(p["name"])}</span>\n'
        f'  </button>'
        for i, p in enumerate(pts)
    )
    stop_html = "\n".join(
        f'  <button type="button" class="fp-stop{" is-on" if i == 0 else ""}" data-stop="{i}">'
        f'<span class="st-n">{i + 1:02d}</span><span>{esc(p["name"])}</span><span class="st-c">{p["count"]}</span></button>'
        for i, p in enumerate(pts)
    )
    tabs_html = [f'<button type="button" class="map-tab is-on" data-city="all">全部 <span>{len(pts)}</span></button>']
    for cm in cities:
        tabs_html.append(f'<button type="button" class="map-tab" data-city="{esc(cm["name"])}">{esc(cm["name"])} <span>{len(cm["pins"])}</span></button>')

    pts_json = json.dumps([
        {
            "city": p["city"], "city_en": p["city_en"], "name": p["name"], "en": p["en"],
            "series": p["series_title"], "date": p["date"], "lat": p["lat"], "lng": p["lng"],
            "count": p["count"], "href": p["href"], "slides": p["slides"],
        } for p in pts
    ], ensure_ascii=False)

    p0 = pts[0]
    engine_js = f"""<script>
(function(){{
  var PTS={pts_json};
  var mapEl=document.getElementById("map");
  var canvas=document.getElementById("atlas");
  var ctx=canvas.getContext("2d");
  var pinsEl=document.getElementById("pins");
  var scaleText=document.getElementById("scale-text");
  var scaleBar=document.getElementById("scale-bar");
  var pins=[].slice.call(document.querySelectorAll(".pin[data-kind='place']"));
  var tabs=[].slice.call(document.querySelectorAll(".map-tab"));
  var stopBtns=[].slice.call(document.querySelectorAll(".fp-stop"));
  var fpPic=document.getElementById("fp-pic");
  var fpImg=document.getElementById("fp-img");
  var fpCity=document.getElementById("fp-city");
  var fpCityEn=document.getElementById("fp-city-en");
  var fpName=document.getElementById("fp-name");
  var fpEn=document.getElementById("fp-en");
  var fpLink=document.getElementById("fp-link");
  var fpLinkText=document.getElementById("fp-link-text");

  var SEA_BAY=[
    [38.50,127.00],[38.50,118.20],[37.90,118.90],[37.50,120.00],[37.45,121.60],[37.38,122.65],
    [36.85,122.25],[36.15,120.45],[35.40,119.55],[34.70,119.35],[33.90,120.40],[33.00,120.88],
    [32.10,121.55],[31.82,121.82],[31.56,121.94],[31.38,121.52],[31.26,121.74],[31.12,121.86],
    [30.92,121.95],[30.86,121.86],[30.82,121.62],[30.80,121.46],[30.73,121.34],[30.67,121.22],
    [30.58,121.02],[30.48,120.86],[30.40,120.71],[30.34,120.54],[30.29,120.41],[30.24,120.45],
    [30.19,120.56],[30.16,120.72],[30.16,120.92],[30.20,121.14],[30.22,121.36],[30.12,121.60],
    [30.00,121.85],[29.50,122.10],[28.60,121.60],[27.60,120.80],[26.00,119.80],[26.00,127.00]
  ];
  var CHONGMING=[[31.80,121.16],[31.83,121.38],[31.76,121.68],[31.62,121.88],[31.49,121.93],[31.48,121.66],[31.57,121.42],[31.66,121.22]];
  var TAIHU=[[31.49,120.14],[31.52,120.32],[31.42,120.48],[31.28,120.51],[31.10,120.46],[30.98,120.32],[30.96,120.12],[31.04,119.95],[31.18,119.92],[31.34,119.97]];
  var DIANSHAN=[[31.15,120.90],[31.17,120.99],[31.12,121.03],[31.06,120.98],[31.07,120.91]];
  var WEST_LAKE=[[30.260,120.142],[30.258,120.158],[30.249,120.163],[30.237,120.162],[30.226,120.152],[30.224,120.138],[30.233,120.129],[30.246,120.128],[30.255,120.134]];
  var YANGTZE=[[30.7,111.3],[30.58,114.3],[29.72,116.0],[31.33,118.35],[32.06,118.78],[32.05,120.1],[31.78,121.05],[31.42,121.55]];
  var YELLOW_RIVER=[[37.5,110.8],[35.6,110.45],[34.62,110.28],[34.78,111.2],[34.92,113.65],[35.1,115.2],[36.7,117.0],[37.75,119.15]];
  var WEI_RIVER=[[34.36,107.2],[34.34,108.2],[34.39,108.94],[34.48,109.55],[34.61,110.28]];
  var XIAN_WALL=[[34.274,108.920],[34.274,108.966],[34.248,108.966],[34.248,108.920]];
  var QIANTANG=[[29.96,119.86],[30.04,119.95],[30.11,120.04],[30.152,120.095],[30.178,120.124],[30.197,120.162],[30.214,120.198],[30.238,120.232],[30.268,120.285],[30.295,120.355],[30.312,120.440]];
  var HUANGPU=[[31.06,121.06],[31.01,121.20],[31.005,121.34],[31.022,121.445],[31.095,121.466],[31.168,121.464],[31.212,121.494],[31.238,121.494],[31.258,121.525],[31.305,121.552],[31.378,121.518]];
  var SUZHOU_CK=[[31.245,121.05],[31.236,121.22],[31.228,121.34],[31.230,121.41],[31.244,121.488]];
  var GRAND_CANAL=[[30.52,120.25],[30.40,120.19],[30.32,120.14],[30.265,120.155],[30.244,120.210]];
  var RAIL_HZ_SH=[[30.292,120.213],[30.43,120.43],[30.53,120.69],[30.76,120.76],[30.90,121.00],[31.01,121.22],[31.194,121.320]];
  var ROUTE_XA_HZ=[[34.261,108.942],[33.3,112.4],[32.1,116.0],[30.8,118.9],[30.292,120.213]];
  var LABELS=[
    {{text:"西 安",lat:35.15,lng:108.15,min:4.0,max:9.6,size:15,kind:"city"}},
    {{text:"秦 岭",lat:33.68,lng:108.90,min:4.2,max:9.6,size:11.5,kind:"sub",italic:true}},
    {{text:"黄 河",lat:35.35,lng:113.80,min:4.0,max:8.4,size:12,kind:"water",italic:true}},
    {{text:"长 江",lat:31.25,lng:116.30,min:4.0,max:8.4,size:12,kind:"water",italic:true}},
    {{text:"东 海",lat:29.40,lng:123.30,min:4.0,max:8.6,size:13,kind:"water",italic:true}},
    {{text:"武 汉",lat:30.58,lng:114.30,min:4.0,max:7.6,size:10.5,kind:"sub"}},
    {{text:"南 京",lat:32.06,lng:118.78,min:4.5,max:8.2,size:10.5,kind:"sub"}},
    {{text:"杭 州 湾",lat:30.48,lng:121.18,min:7.2,max:10.8,size:13,kind:"water",italic:true}},
    {{text:"太 湖",lat:31.22,lng:120.19,min:7.2,max:10.6,size:12,kind:"water",italic:true}},
    {{text:"嘉 兴",lat:30.75,lng:120.76,min:7.6,max:10.3,size:11,kind:"sub"}},
    {{text:"苏 州",lat:31.30,lng:120.61,min:7.6,max:10.2,size:11,kind:"sub"}},
    {{text:"杭 州",lat:30.46,lng:119.96,min:7.2,max:9.8,size:15,kind:"city"}},
    {{text:"上 海",lat:31.46,lng:121.58,min:7.2,max:9.8,size:15,kind:"city"}},
    {{text:"钱 塘 江",lat:30.258,lng:120.285,min:9.4,max:16,size:12,kind:"water",italic:true}},
    {{text:"西 湖",lat:30.242,lng:120.145,min:9.4,max:16,size:11,kind:"water",italic:true}},
    {{text:"黄 浦 江",lat:31.158,lng:121.490,min:9.4,max:16,size:12,kind:"water",italic:true}},
    {{text:"渭 河",lat:34.415,lng:108.94,min:9.4,max:16,size:12,kind:"water",italic:true}},
    {{text:"明 城 墙",lat:34.281,lng:108.943,min:10.0,max:16,size:10.5,kind:"sub"}}
  ];

  function pal(){{
    var r=document.documentElement;
    var dark=r.getAttribute("data-theme")==="dark"||(r.classList.contains("theme-auto")&&matchMedia("(prefers-color-scheme:dark)").matches);
    return dark?{{
      land:"#171410",water:"#1d2423",coast:"rgba(196,164,119,.34)",river:"rgba(137,165,157,.42)",
      grid:"rgba(236,228,213,.055)",gridTxt:"rgba(196,164,119,.45)",rail:"rgba(196,164,119,.3)",
      city:"#ece4d5",sub:"rgba(236,228,213,.4)",waterTxt:"rgba(154,178,170,.52)",
      anchor:"rgba(196,164,119,.78)",hop:"#d96b56",compass:"rgba(196,164,119,.62)"
    }}:{{
      land:"#f0e9dc",water:"#dce2dc",coast:"rgba(116,104,88,.34)",river:"#ccd5ce",
      grid:"rgba(58,46,34,.065)",gridTxt:"rgba(118,106,92,.6)",rail:"rgba(140,106,67,.32)",
      city:"#2b241c",sub:"rgba(76,65,52,.48)",waterTxt:"rgba(84,110,104,.66)",
      anchor:"rgba(140,106,67,.78)",hop:"#a63a28",compass:"rgba(140,106,67,.66)"
    }};
  }}

  function mercX(lng,z){{return (lng+180)/360*256*Math.pow(2,z);}}
  function mercY(lat,z){{var s=Math.sin(lat*Math.PI/180);return (0.5-Math.log((1+s)/(1-s))/(4*Math.PI))*256*Math.pow(2,z);}}
  function invMerc(x,y,z){{
    var w=256*Math.pow(2,z);
    return {{lng:x/w*360-180, lat:180/Math.PI*Math.atan(0.5*(Math.exp(Math.PI-2*Math.PI*y/w)-Math.exp(-(Math.PI-2*Math.PI*y/w))))}};
  }}

  var W=0,H=0,DPR=1,state={{lat:32.3,lng:115.2,zoom:5.2}},animId=0,activeCity="all";
  var labelSizes=[],lastOv=null,lastWide=null,chosen=0,hop=null,slideTimer=0,slideIdx=0;

  function measurePins(){{
    labelSizes=pins.map(function(el){{
      var nm=el.querySelector(".pin-name");
      var w=nm?nm.offsetWidth:0,h=nm?nm.offsetHeight:0;
      if(!w){{w=(nm?nm.textContent.length:6)*12+18;h=22;}}
      return {{w:w,h:h,isTop:el.classList.contains("lb-top")}};
    }});
  }}
  if(document.fonts&&document.fonts.ready)document.fonts.ready.then(function(){{measurePins();render();}});

  function proj(lat,lng){{
    var cx=mercX(state.lng,state.zoom),cy=mercY(state.lat,state.zoom);
    return {{x:mercX(lng,state.zoom)-cx+W/2,y:mercY(lat,state.zoom)-cy+H/2}};
  }}
  function fitView(list){{
    if(list.length===1)return {{lat:list[0].lat,lng:list[0].lng,zoom:11.2}};
    var la=list.map(function(p){{return p.lat;}}),ln=list.map(function(p){{return p.lng;}});
    var n0=Math.min.apply(null,la),n1=Math.max.apply(null,la),e0=Math.min.apply(null,ln),e1=Math.max.apply(null,ln);
    var dx=Math.max(mercX(e1,0)-mercX(e0,0),0.025),dy=Math.max(mercY(n0,0)-mercY(n1,0),0.025);
    var z=Math.min(Math.log2(Math.max(1,W*0.72)/dx),Math.log2(Math.max(1,H*0.62)/dy));
    if(list.length<=3&&list[0]&&list[0].city==="杭州")z=Math.min(z,11.1);
    return {{lat:(n0+n1)/2,lng:(e0+e1)/2,zoom:Math.max(4.4,Math.min(12.2,z))}};
  }}
  function resize(){{
    W=mapEl.clientWidth||window.innerWidth;H=mapEl.clientHeight||480;DPR=Math.min(window.devicePixelRatio||1,2);
    canvas.width=Math.round(W*DPR);canvas.height=Math.round(H*DPR);
    canvas.style.width=W+"px";canvas.style.height=H+"px";
    measurePins();render();
  }}
  function drawSmoothPoly(coords,fill,stroke,lw,keepEnds){{
    var p=coords.map(function(pt){{return proj(pt[0],pt[1]);}}),n=p.length;
    ctx.beginPath();
    if(keepEnds){{
      ctx.moveTo(p[0].x,p[0].y);ctx.lineTo(p[1].x,p[1].y);
      for(var i=1;i<n-2;i++)ctx.quadraticCurveTo(p[i].x,p[i].y,(p[i].x+p[i+1].x)/2,(p[i].y+p[i+1].y)/2);
      ctx.lineTo(p[n-1].x,p[n-1].y);
    }} else {{
      ctx.moveTo((p[n-1].x+p[0].x)/2,(p[n-1].y+p[0].y)/2);
      for(var j=0;j<n;j++)ctx.quadraticCurveTo(p[j].x,p[j].y,(p[j].x+p[(j+1)%n].x)/2,(p[j].y+p[(j+1)%n].y)/2);
    }}
    ctx.closePath();
    if(fill){{ctx.fillStyle=fill;ctx.fill();}}
    if(stroke){{ctx.strokeStyle=stroke;ctx.lineWidth=lw||1;ctx.stroke();}}
  }}
  function drawSmoothLine(coords,stroke,lw,dash){{
    var p=coords.map(function(pt){{return proj(pt[0],pt[1]);}});
    ctx.save();ctx.beginPath();ctx.moveTo(p[0].x,p[0].y);
    for(var i=1;i<p.length-1;i++)ctx.quadraticCurveTo(p[i].x,p[i].y,(p[i].x+p[i+1].x)/2,(p[i].y+p[i+1].y)/2);
    ctx.lineTo(p[p.length-1].x,p[p.length-1].y);
    if(dash)ctx.setLineDash(dash);
    ctx.strokeStyle=stroke;ctx.lineWidth=lw||1;ctx.lineCap="round";ctx.lineJoin="round";ctx.stroke();ctx.restore();
  }}
  function separateAll(isOv,isWide){{
    var R=isWide?(W<640?15:17):(W<640?(isOv?18:20):(isOv?20:23)),gap=isWide?21:(isOv?24:28);
    var res=pins.map(function(el,idx){{
      var q=proj(+el.dataset.lat,+el.dataset.lng);
      var m=labelSizes[idx]||{{w:80,h:22,isTop:el.classList.contains("lb-top")}};
      var tE=m.isTop?(gap+m.h):R,bE=m.isTop?R:(gap+m.h);
      return {{el:el,ox:q.x,oy:q.y,x:q.x,y:q.y,cyOff:(bE-tE)/2,hw:Math.max(R+6,m.w/2)+6,hh:(tE+bE)/2+4}};
    }});
    function clamp(it){{
      var mx=it.hw+12,Mx=Math.max(mx,W-it.hw-12),my=it.hh-it.cyOff+54,My=Math.max(my,H-it.hh-it.cyOff-48);
      it.x=Math.max(mx,Math.min(Mx,it.x));it.y=Math.max(my,Math.min(My,it.y));
      if(it.y+it.cyOff+it.hh>H-152&&it.x+it.hw>W-56){{it.x=Math.max(mx,W-it.hw-58);}}
    }}
    for(var it=0;it<72;it++){{
      var hard=it>=44;
      for(var i=0;i<res.length;i++)for(var j=i+1;j<res.length;j++){{
        var a=res[i],b=res[j],dx=b.x-a.x,dy=(b.y+b.cyOff)-(a.y+a.cyOff);
        var ox=(a.hw+b.hw)-Math.abs(dx),oy=(a.hh+b.hh)-Math.abs(dy);
        if(ox>0&&oy>0){{
          if(ox<oy){{var sx=dx===0?(b.ox>=a.ox?1:-1):(dx>0?1:-1);a.x-=sx*ox*0.5;b.x+=sx*ox*0.5;}}
          else{{var sy=dy===0?(b.oy>=a.oy?1:-1):(dy>0?1:-1);a.y-=sy*oy*0.5;b.y+=sy*oy*0.5;}}
        }}
      }}
      if(!hard)res.forEach(function(k){{k.x+=(k.ox-k.x)*0.035;k.y+=(k.oy-k.y)*0.035;}});
      res.forEach(clamp);
    }}
    return res;
  }}

  function render(){{
    if(!W||!H)return;
    var p=pal();
    ctx.setTransform(DPR,0,0,DPR,0,0);
    ctx.fillStyle=p.land;ctx.fillRect(0,0,W,H);
    var step=state.zoom<6.2?2.0:(state.zoom<8.2?1.0:(state.zoom<9.8?0.2:0.1));
    var cx=mercX(state.lng,state.zoom),cy=mercY(state.lat,state.zoom);
    var tl=invMerc(cx-W/2,cy-H/2,state.zoom),br=invMerc(cx+W/2,cy+H/2,state.zoom);
    ctx.strokeStyle=p.grid;ctx.lineWidth=1;ctx.font="9.5px ui-monospace,Consolas,monospace";ctx.fillStyle=p.gridTxt;
    for(var la=Math.floor(br.lat/step)*step;la<=Math.ceil(tl.lat/step)*step+1e-6;la+=step){{
      var y=proj(la,state.lng).y;ctx.beginPath();ctx.moveTo(0,y);ctx.lineTo(W,y);ctx.stroke();
      if(y>22&&y<H-22){{ctx.textAlign="left";ctx.textBaseline="bottom";ctx.fillText(la.toFixed(step>=1?0:1)+"°N",10,y-2);}}
    }}
    for(var ln=Math.floor(tl.lng/step)*step;ln<=Math.ceil(br.lng/step)*step+1e-6;ln+=step){{
      var x=proj(state.lat,ln).x;ctx.beginPath();ctx.moveTo(x,0);ctx.lineTo(x,H);ctx.stroke();
    }}
    drawSmoothPoly(SEA_BAY,p.water,p.coast,1.0,true);
    drawSmoothPoly(CHONGMING,p.land,p.coast,1.0,false);
    drawSmoothPoly(TAIHU,p.water,p.coast,0.9,false);
    drawSmoothPoly(DIANSHAN,p.water,p.coast,0.7,false);
    drawSmoothPoly(WEST_LAKE,p.water,p.coast,0.9,false);
    var rs=Math.max(1,Math.min(2.4,(state.zoom-7)*0.55));
    drawSmoothLine(YANGTZE,p.river,Math.max(1.8,2.6*rs));drawSmoothLine(YANGTZE,p.coast,0.45);
    drawSmoothLine(YELLOW_RIVER,p.river,Math.max(1.6,2.1*rs));
    drawSmoothLine(WEI_RIVER,p.river,Math.max(1.4,2.0*rs));
    drawSmoothLine(QIANTANG,p.river,4.2*rs);drawSmoothLine(QIANTANG,p.coast,0.6);
    drawSmoothLine(HUANGPU,p.river,3.0*rs);drawSmoothLine(HUANGPU,p.coast,0.5);
    drawSmoothLine(SUZHOU_CK,p.river,1.7*rs);drawSmoothLine(GRAND_CANAL,p.river,1.5*rs);
    if(state.zoom>=9.6){{
      var wp=XIAN_WALL.map(function(pt){{return proj(pt[0],pt[1]);}});
      ctx.save();ctx.strokeStyle=p.coast;ctx.lineWidth=2.0;ctx.beginPath();
      ctx.moveTo(wp[0].x,wp[0].y);for(var wi=1;wi<wp.length;wi++)ctx.lineTo(wp[wi].x,wp[wi].y);
      ctx.closePath();ctx.stroke();ctx.restore();
    }}
    drawSmoothLine(ROUTE_XA_HZ,p.rail,1.15,[5,6]);
    drawSmoothLine(RAIL_HZ_SH,p.rail,1.1,[4,6]);
    LABELS.forEach(function(lb){{
      if(state.zoom<lb.min||state.zoom>lb.max)return;
      var q=proj(lb.lat,lb.lng);
      ctx.save();ctx.font=(lb.italic?"italic ":"")+lb.size+"px 'EB Garamond','Noto Serif SC',serif";
      ctx.fillStyle=lb.kind==="city"?p.city:(lb.kind==="water"?p.waterTxt:p.sub);
      ctx.textAlign="center";ctx.textBaseline="middle";ctx.fillText(lb.text,q.x,q.y);ctx.restore();
    }});
    // 指北针
    var rx=W-38,ry=42;
    ctx.save();ctx.translate(rx,ry);ctx.strokeStyle=p.compass;ctx.fillStyle=p.compass;ctx.lineWidth=1;
    ctx.beginPath();ctx.arc(0,0,17,0,Math.PI*2);ctx.stroke();
    ctx.beginPath();ctx.moveTo(0,-14);ctx.lineTo(3,0);ctx.lineTo(0,14);ctx.lineTo(-3,0);ctx.closePath();ctx.stroke();
    ctx.beginPath();ctx.moveTo(0,-14);ctx.lineTo(3,0);ctx.lineTo(0,-1);ctx.lineTo(-3,0);ctx.closePath();ctx.fill();
    ctx.font="10px 'EB Garamond',serif";ctx.textAlign="center";ctx.textBaseline="bottom";ctx.fillText("N",0,-20);ctx.restore();

    // 朱红迁跃弧线（切换地点时短暂画出）
    if(hop){{
      var t=(performance.now()-hop.t0)/900;
      if(t<1){{
        var qa=proj(hop.a.lat,hop.a.lng),qb=proj(hop.b.lat,hop.b.lng);
        var bend=Math.min(90,Math.hypot(qb.x-qa.x,qb.y-qa.y)*0.26);
        var mx=(qa.x+qb.x)/2,my=(qa.y+qb.y)/2-bend;
        ctx.save();ctx.strokeStyle=p.hop;ctx.lineWidth=1.8;ctx.globalAlpha=Math.sin(t*Math.PI);
        ctx.beginPath();
        for(var u=0;u<=20;u++){{
          var s=(u/20)*t;
          var px=(1-s)*(1-s)*qa.x+2*(1-s)*s*mx+s*s*qb.x;
          var py=(1-s)*(1-s)*qa.y+2*(1-s)*s*my+s*s*qb.y;
          if(u===0)ctx.moveTo(px,py);else ctx.lineTo(px,py);
        }}
        ctx.stroke();ctx.restore();
        requestAnimationFrame(render);
      }} else hop=null;
    }}

    var isOv=state.zoom<9.2,isWide=state.zoom<7.2;
    if(pinsEl&&(lastOv!==isOv||lastWide!==isWide)){{
      pinsEl.classList.toggle("is-overview",isOv);
      pinsEl.classList.toggle("is-wide",isWide);
      lastOv=isOv;lastWide=isWide;measurePins();
    }}
    if(!labelSizes.length)measurePins();
    var pos=separateAll(isOv,isWide);
    pos.forEach(function(it,idx){{
      if(Math.hypot(it.x-it.ox,it.y-it.oy)>5){{
        ctx.save();ctx.strokeStyle=p.anchor;ctx.lineWidth=1;
        ctx.beginPath();ctx.moveTo(it.ox,it.oy);ctx.lineTo(it.x,it.y);ctx.stroke();
        ctx.fillStyle=idx===chosen?p.hop:p.anchor;
        ctx.beginPath();ctx.arc(it.ox,it.oy,2.8,0,Math.PI*2);ctx.fill();ctx.restore();
      }}
      it.el.classList.toggle("is-chosen",idx===chosen);
      it.el.style.display="block";it.el.style.left=it.x.toFixed(1)+"px";it.el.style.top=it.y.toFixed(1)+"px";
    }});

    if(scaleBar&&scaleText){{
      var mpp=156543.03392*Math.cos(state.lat*Math.PI/180)/Math.pow(2,state.zoom);
      var steps=[1,2,5,10,20,50,100,200,500],best=10;
      for(var si=0;si<steps.length;si++){{var wpx=steps[si]*1000/mpp;if(wpx>=42&&wpx<=115){{best=steps[si];break;}}if(wpx<42)best=steps[si];}}
      scaleBar.style.width=Math.round(Math.max(36,Math.min(115,best*1000/mpp)))+"px";
      scaleText.textContent=best+" km";
    }}
  }}

  function chooseStop(idx,fromInit){{
    var prev=PTS[chosen];
    chosen=(idx+PTS.length)%PTS.length;
    var p=PTS[chosen];
    if(!fromInit && prev!==p){{
      hop={{a:prev,b:p,t0:performance.now()}};
      if(window.HiroSound)window.HiroSound.tick();
    }}
    stopBtns.forEach(function(b,i){{b.classList.toggle("is-on",i===chosen);}});
    if(fpCity)fpCity.textContent=p.city+" · "+p.count+" 幅"+(p.date?" · "+p.date:"");
    if(fpCityEn)fpCityEn.textContent=p.city_en||"";
    if(fpName)fpName.textContent=p.name;
    if(fpEn)fpEn.textContent=p.en;
    if(fpPic)fpPic.href=p.href;
    if(fpLink)fpLink.href=p.href;
    if(fpLinkText)fpLinkText.textContent="进入《"+p.series+"》影集";
    clearTimeout(slideTimer);slideIdx=0;
    function setSlide(){{
      if(!fpImg||!p.slides||!p.slides.length)return;
      var src=p.slides[slideIdx%p.slides.length];
      fpImg.src=src;
      fpImg.alt=p.name;
      slideIdx++;
      if(p.slides.length>1)slideTimer=setTimeout(setSlide,4200);
    }}
    setSlide();
    render();
  }}

  function flyTo(dest){{
    if(animId)cancelAnimationFrame(animId);
    var s0={{lat:state.lat,lng:state.lng,zoom:state.zoom}},t0=performance.now();
    (function anim(now){{
      var k=Math.min(1,(now-t0)/500),e=1-Math.pow(1-k,3);
      state.lat=s0.lat+(dest.lat-s0.lat)*e;state.lng=s0.lng+(dest.lng-s0.lng)*e;state.zoom=s0.zoom+(dest.zoom-s0.zoom)*e;
      render();if(k<1)animId=requestAnimationFrame(anim);else animId=0;
    }})(t0);
  }}
  function setCity(city,instant){{
    tabs.forEach(function(t){{t.classList.toggle("is-on",t.dataset.city===city);}});
    var list=city==="all"?PTS:PTS.filter(function(p){{return p.city===city;}});
    if(city!=="all"&&PTS[chosen]&&PTS[chosen].city!==city){{
      var fi=PTS.findIndex(function(p){{return p.city===city;}});
      if(fi>=0)chooseStop(fi,instant);
    }}
    var v=fitView(list);
    if(instant){{state=v;render();}}else flyTo(v);
  }}

  var drag=false,lx=0,ly=0;
  canvas.addEventListener("pointerdown",function(e){{if(animId){{cancelAnimationFrame(animId);animId=0;}}drag=true;lx=e.clientX;ly=e.clientY;canvas.setPointerCapture(e.pointerId);canvas.style.cursor="grabbing";}});
  canvas.addEventListener("pointermove",function(e){{
    if(!drag)return;var dx=e.clientX-lx,dy=e.clientY-ly;lx=e.clientX;ly=e.clientY;
    var n=invMerc(mercX(state.lng,state.zoom)-dx,mercY(state.lat,state.zoom)-dy,state.zoom);
    state.lat=Math.max(27.0,Math.min(37.5,n.lat));state.lng=Math.max(104.5,Math.min(124.5,n.lng));render();
  }});
  canvas.addEventListener("pointerup",function(){{drag=false;canvas.style.cursor="grab";}});
  canvas.addEventListener("pointercancel",function(){{drag=false;canvas.style.cursor="grab";}});
  canvas.addEventListener("wheel",function(e){{
    e.preventDefault();if(animId){{cancelAnimationFrame(animId);animId=0;}}
    var rc=canvas.getBoundingClientRect(),mx=e.clientX-rc.left,my=e.clientY-rc.top;
    var b=invMerc(mercX(state.lng,state.zoom)+mx-W/2,mercY(state.lat,state.zoom)+my-H/2,state.zoom);
    var nz=Math.max(4.2,Math.min(14.5,state.zoom-e.deltaY*0.0022));state.zoom=nz;
    var c=invMerc(mercX(b.lng,nz)-(mx-W/2),mercY(b.lat,nz)-(my-H/2),nz);
    state.lat=Math.max(27.0,Math.min(37.5,c.lat));state.lng=Math.max(104.5,Math.min(124.5,c.lng));
    if(nz<7.2)tabs.forEach(function(t){{t.classList.toggle("is-on",t.dataset.city==="all");}});
    render();
  }},{{passive:false}});

  pins.forEach(function(el,i){{el.addEventListener("click",function(){{chooseStop(i,false);}});}});
  stopBtns.forEach(function(b,i){{b.addEventListener("click",function(){{chooseStop(i,false);}});}});
  tabs.forEach(function(t){{t.addEventListener("click",function(){{setCity(t.dataset.city,false);}});}});
  document.getElementById("z-in").addEventListener("click",function(){{flyTo({{lat:state.lat,lng:state.lng,zoom:Math.min(14.5,state.zoom+1)}});}});
  document.getElementById("z-out").addEventListener("click",function(){{flyTo({{lat:state.lat,lng:state.lng,zoom:Math.max(4.2,state.zoom-1)}});}});
  document.getElementById("z-all").addEventListener("click",function(){{setCity("all",false);}});

  if(window.MutationObserver)new MutationObserver(render).observe(document.documentElement,{{attributes:true,attributeFilter:["data-theme","class"]}});
  window.addEventListener("resize",resize);
  resize();setCity("all",true);chooseStop(0,true);
}})();
</script>"""

    body = head_common(site, series, None, base, site.get("default_theme", "dark"), f'足迹与光学档案 — {site["brand"]}',
                       f'{n_city} 个城市 · {len(pts)} 个地点 · {n_shot} 幅照片', "", cur_page="map", body_cls="on-map")
    body += f"""<main>
  <section class="fp-spread" aria-label="足迹地图">
    <div class="fp-heading">
      <div class="fp-title-row"><h1>Foot<em>prints</em></h1><span class="zh">足迹</span></div>
      <span class="fp-summary">{n_city} 个城市 · {len(pts)} 个地点 · {n_shot} 幅照片</span>
    </div>
    <div class="fp-leaf">
      <div class="fp-card">
        <a class="fp-picture" id="fp-pic" href="{p0['href']}"><img id="fp-img" src="{p0['slides'][0]}" alt="{esc(p0['name'])}"></a>
        <div class="fp-info">
          <div class="fp-city-row"><span id="fp-city">{esc(p0['city'])} · {p0['count']} 幅</span><span id="fp-city-en">{esc(p0['city_en'])}</span></div>
          <h2 id="fp-name">{esc(p0['name'])}</h2>
          <span class="fp-en" id="fp-en" lang="en">{esc(p0['en'])}</span>
          <a class="fp-book" id="fp-link" href="{p0['href']}"><span id="fp-link-text">进入《{esc(p0['series_title'])}》影集</span>{ARROW_SVG}</a>
        </div>
      </div>
      <div class="fp-stops" role="group" aria-label="选择地点">
{stop_html}
      </div>
    </div>
    <div class="map-frame">
      <div id="map"><canvas id="atlas"></canvas></div>
      <div id="pins">
{pin_html}
      </div>
      <div class="map-tabs">{"".join(tabs_html)}</div>
      <div class="map-scale" aria-hidden="true"><span id="scale-bar"></span><span id="scale-text">20 km</span></div>
      <div class="map-zoom">
        <button type="button" id="z-in" aria-label="放大">+</button>
        <button type="button" id="z-out" aria-label="缩小">−</button>
        <button type="button" id="z-all" class="z-all">全览</button>
      </div>
      <div class="map-hint">点击任意圆点切换左页 · 滚轮缩放</div>
    </div>
  </section>
  {exposure_html(series, pts)}
</main>
{colophon_block(site, base)}
{viewer_dialog()}
{engine_js}
<script src="assets/app.js{asset_v("app.js")}" defer></script>
</body></html>
"""
    return body


# ----------------------------------------------------------------- 关于与器材页
def page_about(site, series, pts):
    a = site.get("about") or {}
    base = ""
    n_shot = sum(len(s["shots"]) for s in series)
    last_date = fmt_date(max((str(x.get("date") or "") for x in series), default=""))
    samples = []
    for s in series:
        for seq in (s["picks"] or [1]):
            sh = next((x for x in s["shots"] if x["seq"] == seq), None)
            if sh:
                samples.append({
                    "title": s["title"], "exif": sh.get("line", ""),
                    "thumb": shot_url("", s["slug"], sh["variants"][min(1, len(sh["variants"]) - 1)][0], sh),
                    "full": shot_url("", s["slug"], sh["variants"][-1][0], sh),
                    "w": sh["w"], "h": sh["h"],
                })
    paras = ""
    for zh, en in zip(a.get("body_zh", []), a.get("body_en", []) + [""] * 9):
        paras += f'<p class="about-p">{esc(zh)}</p>\n'
        if en:
            paras += f'<p class="about-p en">{esc(en)}</p>\n'
    lenses_html = "".join(
        f'<li><span class="lens-star" aria-hidden="true">✳</span><span>{esc(g)}</span></li>'
        for g in (a.get("gear") or [])[1:]
    )
    body = head_common(site, series, None, base, site.get("default_theme", "dark"),
                       f'档案与器材 — {site["brand"]}', a.get("title", ""), "", cur_page="about", body_cls="on-about")
    body += f"""<main>
  <section class="gear-stage" aria-label="Nikon Z5II 相机蓝图">
    <div class="gear-info">
      <p class="gear-make">NIKON</p>
      <h1>Z5II</h1>
      <div class="gear-format">全画幅 <i></i> EXPEED 7</div>
      <div class="gear-lenses">
        <p>常驻镜头 · PRIMARY LENS</p>
        <ul>{lenses_html or '<li><span class="lens-star">✳</span><span>NIKKOR Z 24-120mm f/4 S</span></li>'}</ul>
      </div>
    </div>
    <button type="button" class="gear-camera" aria-label="点击相机随机欣赏一幅作品">
      {nikon_z5ii_svg()}
      <span class="gear-cam-hint">点击蓝图 · 随机翻看一幅作品</span>
    </button>
    <div class="gear-date">
      <span>档案总览 · ARCHIVE</span>
      <p>{len(series)} 卷 · {n_shot} 幅</p>
      <div class="gear-stat-note">
        足迹：{len({p['city'] for p in pts})} 个城市 · {len(pts)} 处<br>
        最近更新：{last_date}
      </div>
    </div>
  </section>

  <section class="about-spread">
    <div class="about-left">
      <p class="kicker">ABOUT · 关于这本集子</p>
      <h2>{esc(a.get("title", ""))}</h2>
      <p class="about-en-title" lang="en">{esc(a.get("title_en", ""))}</p>
    </div>
    <div>
      {paras}
      <p class="about-note">这本静态画册使用纯 HTML / CSS / 原生 JavaScript 生成，不依赖第三方框架或数据库。每一张作品均保留原始焦段、光圈、快门与感光度记录，并可点击放大进入影院级暗房灯箱。</p>
      {'<p class="about-note">背景音乐：Erik Satie《Gymnopédie No.1》，Robin Alciatore 钢琴演奏（公有领域录音，来自 Wikimedia Commons）。右上角喇叭图标可随时开关。</p>' if BGM_REL else ''}
    </div>
  </section>
</main>
{colophon_block(site, base)}
{viewer_dialog()}
<script>window.GEAR_SAMPLES={json.dumps(samples, ensure_ascii=False)};</script>
<script src="assets/app.js{asset_v("app.js")}" defer></script>
</body></html>
"""
    return body


# ----------------------------------------------------------------- OG 图与主流程
def make_og(site, series, out_path, w=1200, h=630):
    s = series[0]
    shot = s["shots"][0]
    im = ImageOps.fit(Image.open(os.path.join(DIST, "img", s["slug"], shot["variants"][-1][0])).convert("RGB"), (w, h), Image.LANCZOS)
    im = Image.blend(im, Image.new("RGB", (w, h), (19, 17, 14)), 0.50)
    draw = ImageDraw.Draw(im)
    try:
        f_brand = ImageFont.truetype(CJK_FONT, 46)
        f_title = ImageFont.truetype(CJK_FONT, 100)
        f_small = ImageFont.truetype(CJK_FONT, 24)
    except Exception:
        f_brand = f_title = f_small = ImageFont.load_default()
    pad = 74
    brand = site.get("brand", "")
    bw = draw.textbbox((0, 0), brand, font=f_brand)[2]
    draw.text((pad, pad), brand, font=f_brand, fill=(242, 236, 226))
    draw.line((pad, pad + 62, pad + max(bw, 40), pad + 62), fill=(196, 164, 119), width=2)
    draw.text((pad - 4, h - pad - 174), s["title"], font=f_title, fill=(250, 246, 238))
    n_place = len(s.get("places") or [])
    draw.text((pad, h - pad - 6), f'{len(s["shots"])} 幅' + (f" · {n_place} 处" if n_place else ""), font=f_small, fill=(210, 200, 185))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    im.save(out_path, "JPEG", quality=88, optimize=True, progressive=True)


def prepare_bgm():
    """自动读取 assets/audio/ 里的音频，或用 ffmpeg 从放入的 .mp4/.mov/.mkv 提取 bgm.mp3"""
    src_dir = os.path.join(ASSETS, "audio")
    os.makedirs(src_dir, exist_ok=True)
    audio_exts = (".mp3", ".m4a", ".ogg", ".wav")
    video_exts = (".mp4", ".mov", ".mkv")
    files = sorted(f for f in os.listdir(src_dir) if os.path.isfile(os.path.join(src_dir, f)) and not f.startswith("."))
    audios = [f for f in files if os.path.splitext(f)[1].lower() in audio_exts]
    chosen = "bgm.mp3" if "bgm.mp3" in audios else (audios[0] if audios else "")
    if not chosen:
        videos = [f for f in files if os.path.splitext(f)[1].lower() in video_exts]
        if videos:
            vid = os.path.join(src_dir, videos[0])
            out_mp3 = os.path.join(src_dir, "bgm.mp3")
            ff = shutil.which("ffmpeg")
            if ff:
                try:
                    subprocess.run([ff, "-y", "-i", vid, "-vn", "-acodec", "libmp3lame", "-q:a", "4", out_mp3],
                                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    chosen = "bgm.mp3"
                    print(f"  · 已从 {videos[0]} 自动提取背景音乐 bgm.mp3")
                except Exception as e:
                    print(f"  ! ffmpeg 提取背景音乐失败: {e}")
    if not chosen:
        return ""
    dst_dir = os.path.join(DIST, "assets", "audio")
    os.makedirs(dst_dir, exist_ok=True)
    shutil.copy(os.path.join(src_dir, chosen), os.path.join(dst_dir, chosen))
    return f"assets/audio/{chosen}"


def main():
    global BGM_REL
    if "--clean" in sys.argv and os.path.isdir(DIST):
        shutil.rmtree(DIST)
    site, series = collect()
    if not series:
        print("没找到照片。请把图片放进 photos/<系列名>/ 后重新运行。")
        return

    os.makedirs(os.path.join(DIST, "series"), exist_ok=True)
    os.makedirs(os.path.join(DIST, "assets", "fonts"), exist_ok=True)
    for fn in ("style.css", "app.js", "opening.js", "story.js"):
        src_f = os.path.join(ASSETS, fn)
        if os.path.exists(src_f):
            shutil.copy(src_f, os.path.join(DIST, "assets", fn))
    if os.path.isdir(os.path.join(ASSETS, "fonts")):
        for f in os.listdir(os.path.join(ASSETS, "fonts")):
            shutil.copy(os.path.join(ASSETS, "fonts", f), os.path.join(DIST, "assets", "fonts", f))
    BGM_REL = prepare_bgm()
    if BGM_REL:
        print(f"  · 背景音乐：{BGM_REL}")

    pts = collect_places(site, series)
    pages = [("index.html", page_index(site, series, pts))]
    for i, s in enumerate(series):
        pages.append((os.path.join("series", f'{s["slug"]}.html'), page_series(site, series, i)))
    pages.append(("about.html", page_about(site, series, pts)))
    if pts:
        pages.append(("map.html", page_map(site, series, pts)))
        print(f"  · 地图：{len(pts)} 个地点")

    # 精确收集所有页面实际出现的 CJK 字符并生成单一极小 woff2 子集
    fonts_out = os.path.join(DIST, "assets", "fonts")
    for old in os.listdir(fonts_out):
        if old.startswith("cjk-") and old.endswith(".woff2"):
            try:
                os.remove(os.path.join(fonts_out, old))
            except OSError:
                pass
    cjk = build_cjk_font(collect_cjk_from_html([h for _, h in pages]), fonts_out) or ""
    for rel, html in pages:
        out_p = os.path.join(DIST, rel)
        os.makedirs(os.path.dirname(out_p), exist_ok=True)
        with open(out_p, "w", encoding="utf-8") as f:
            f.write(html.replace("__CJK_FONT__", cjk))

    for sg in series:
        make_og(site, [sg] + [x for x in series if x is not sg], os.path.join(DIST, f'og-{sg["slug"]}.jpg'))
    make_og(site, series, os.path.join(DIST, "og.jpg"))

    with open(os.path.join(DIST, "robots.txt"), "w") as f:
        f.write("User-agent: *\nAllow: /\n")
    with open(os.path.join(DIST, ".nojekyll"), "w") as f:
        f.write("")

    total = sum(os.path.getsize(os.path.join(dp, fn)) for dp, _, fns in os.walk(DIST) for fn in fns)
    n_shots = sum(len(s["shots"]) for s in series)
    cjk_size = os.path.getsize(os.path.join(fonts_out, cjk)) if cjk else 0
    print(f"OK  {len(series)} 个系列 / {n_shots} 张照片 → dist/  ({total/1048576:.1f} MB)"
          + (f"，中文字体子集 {cjk_size/1024:.0f}KB" if cjk else ""))
    for s in series:
        print(f"   - {s['title']} / {s['en']}  ({len(s['shots'])} 张, {s['theme']})")


if __name__ == "__main__":
    main()
