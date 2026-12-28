#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
photo-portfolio 静态站生成器
------------------------------------------------------------
输入： photos/<系列名>/  里的原图（jpg / png / tif / webp）
      site.json         品牌与站点设置
      photos/<系列名>/meta.json  （可选）系列标题、年份、相机、镜头、主题
输出： dist/              可直接部署的纯静态站点（HTML + WebP）

用法：
    python build.py            # 生成到 dist/
    python build.py --clean     # 先清空 dist/ 再生成

设计原则：
  1. 纯静态、零外部请求（字体、CSS、JS 全部自托管）
  2. 每个系列一页，首屏只加载 1 张图（~500px 宽），其余懒加载
  3. 每张图带 24px 的 LQIP 占位（内联 base64），加载时模糊渐显，不跳动
"""

import base64, io, json, math, os, re, shutil, subprocess, sys
from datetime import datetime

from PIL import Image, ImageOps, ImageStat

try:
    import pillow_heif  # 可选：支持 iPhone 的 .heic
    pillow_heif.register_heif_opener()
except Exception:
    pass

ROOT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(ROOT, "photos")
DIST = os.path.join(ROOT, "dist")
ASSETS = os.path.join(ROOT, "assets")

WIDTHS = [480, 960, 1920]      # 生成的三个尺寸
QUALITY = 82                    # WebP 质量
LQIP_W = 24                     # 占位图宽度
EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp", ".heic", ".heif", ".bmp"}

THEME_BOOT = (
    "<script>document.documentElement.classList.add('js');"
    "(function(){try{var t=localStorage.getItem('pf-theme');"
    "if(t==='auto'){document.documentElement.classList.add('theme-auto');}"
    "else if(t==='dark'||t==='light'){document.documentElement.setAttribute('data-theme',t);}"
    "if(localStorage.getItem('pf-cap')==='off')document.documentElement.classList.add('no-cap');"
    "}catch(e){}})();</script>"
)

DEFAULTS = {
    "brand": "your name",
    "brand_sub": "摄影",
    "title": "Photographs",
    "intro": "一个持续更新的摄影作品集。按系列归档，每张附带拍摄参数。",
    "email": "",
    "instagram": "",
    "default_theme": "auto",   # auto | dark | light
    "cover_series": None,      # 首页大图用哪个系列（默认最新的）
}


# ----------------------------------------------------------------- 工具
def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def slugify(name):
    s = re.sub(r"\s+", "-", name.strip().lower())
    s = re.sub(r"[^\w\-\u4e00-\u9fff]+", "-", s)   # 空格/标点统一成连字符
    s = re.sub(r"-{2,}", "-", s).strip("-_")
    return s or "series"


def ratio_rational(v):
    try:
        f = float(v)
        if f == int(f):
            return int(f)
        return round(f, 1)
    except Exception:
        return None


def fmt_shutter(v):
    try:
        t = float(v)
    except Exception:
        return ""
    if t <= 0:
        return ""
    if t >= 1:
        return f"{t:g}\""
    return f"1/{round(1 / t)}"


def exif_of(img, path):
    """返回 (相机, 镜头, 拍摄时间, 每张图的参数行)"""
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
            try:
                iso = iso[0] if isinstance(iso, (tuple, list)) else iso
                parts.append(f"ISO {int(iso)}")
            except Exception:
                pass
        out["line"] = " · ".join(parts)
    except Exception:
        pass
    return out


def luminance(im):
    st = ImageStat.Stat(im.convert("L").resize((16, 16)))
    return st.mean[0] / 255.0


def fmt_date(raw, long=False):
    """EXIF 的 2026:11:26 16:11:46 或手写的 2026-11-26 都统一成 2026.11.26"""
    t = str(raw or "").strip()
    if not t:
        return ""
    t = t.replace(":", "-").replace(" ", "-").split("-")
    if len(t) < 3:
        return t[0] if t and t[0] else ""
    y, m, d = t[0], t[1].zfill(2), t[2].zfill(2)
    if long:
        return f"{y} 年 {int(m)} 月 {int(d)} 日"
    return f"{y}.{m}.{d}"


def orient_of(sh):
    """l = 横构图，p = 竖构图（近乎正方算横）"""
    return "p" if sh["h"] > sh["w"] * 1.02 else "l"


def cluster_by_orient(shots, win=5):
    """把相近的同朝向照片挪到一起，让两列版面里横配横、竖配竖。
    只做窗口内相邻交换，整体叙事顺序基本不变。"""
    a = list(shots)
    n = len(a)
    i = 0
    while i < n - 2:
        if orient_of(a[i]) == orient_of(a[i + 1]):
            i += 1
            continue
        j = None
        for k in range(i + 1, min(n, i + 1 + win)):
            if orient_of(a[k]) == orient_of(a[i]):
                j = k
                break
        if j is not None:
            a.insert(i + 1, a.pop(j))
            i += 1
        else:
            i += 1

    # 第二道：按「两两成行」检查，混排的行与外向同朝向的图对调
    for _ in range(3):
        fixed = True
        for i in range(0, n - 1, 2):
            if orient_of(a[i]) == orient_of(a[i + 1]):
                continue
            j = next((k for k in range(i + 2, n) if orient_of(a[k]) == orient_of(a[i])), None)
            if j is None:
                continue
            a[i + 1], a[j] = a[j], a[i + 1]
            fixed = False
        if fixed:
            break
    return a


# ----------------------------------------------------------------- 处理单张
def process(path, out_dir, stem):
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    w, h = im.size
    maxw = max(WIDTHS[-1], w) if w < WIDTHS[0] else w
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

    info = exif_of(Image.open(path), path)
    return {
        "variants": variants,
        "w": w, "h": h,
        "lqip": lqip,
        "lum": luminance(im),
        **info,
    }


# ----------------------------------------------------------------- 采集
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
        files = [f for f in sorted(os.listdir(d))
                 if os.path.splitext(f)[1].lower() in EXTS]
        if not files:
            continue

        meta = {}
        mp = os.path.join(d, "meta.json")
        if os.path.exists(mp):
            with open(mp, encoding="utf-8") as f:
                meta = json.load(f)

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
        shots = []
        img_dir = os.path.join(DIST, "img", slug)
        cache_file = os.path.join(img_dir, "_cache.json")
        try:
            cache = json.load(open(cache_file, encoding="utf-8"))
        except Exception:
            cache = {}
        new_cache = {}
        hits = 0
        for i, f in enumerate(files, 1):
            p = os.path.join(d, f)
            st = os.stat(p)
            key = f"{f}|{int(st.st_mtime)}|{st.st_size}"
            cached = cache.get(key)
            if cached and all(os.path.exists(os.path.join(img_dir, v[0]))
                              for v in cached.get("variants", [])):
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
            if not info.get("caption"):
                info = dict(info, caption="")
            info = dict(info, place=str(place_map.get(i - 1, "")), seq=i)
            shots.append(info)

        os.makedirs(img_dir, exist_ok=True)
        json.dump(new_cache, open(cache_file, "w", encoding="utf-8"))
        if hits:
            print(f"  · {name}: {hits}/{len(files)} 张复用缓存")

        if not shots:
            continue
        sdate = meta.get("date") or shots[0]["date"]
        year = str(meta.get("year") or (str(sdate)[:4] if sdate else ""))
        body = meta.get("camera") or shots[0]["body"]
        lens = meta.get("lens") or shots[0]["lens"]
        theme = meta.get("theme") or site["default_theme"]
        if theme == "auto":
            theme = "dark" if shots[0]["lum"] < 0.52 else "light"
        series.append({
            "slug": slug, "folder": name,
            "title": meta.get("title") or name,
            "year": year, "camera": body, "lens": lens,
            "lede": meta.get("lede", ""),
            "theme": theme,
            "order": meta.get("order", 999),
            "date": sdate,
            "city": meta.get("city", ""),
            "date_str": fmt_date(sdate),
            "places": meta.get("places", []),
            "story": story,
            "center": meta.get("center"),
            "shots": shots,
        })

    series.sort(key=lambda s: (s["order"], s["date"] or ""), reverse=False)
    # 未指定 order 的按拍摄时间从新到旧排在后面
    ordered = [s for s in series if s["order"] != 999]
    rest = [s for s in series if s["order"] == 999]
    rest.sort(key=lambda s: s["date"] or "", reverse=True)
    return site, ordered + rest


# ------------------------------------------------------- 中文字体子集
CJK_SRC = os.path.join(ROOT, "tools", "NotoSerifSC-Regular.otf")


def build_cjk_font(chars, out_dir):
    """按站点实际用到的字，把思源宋体裁成一个极小的 woff2。返回文件名或 None。"""
    if not chars or not os.path.exists(CJK_SRC):
        return None
    import hashlib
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
        font = subset.load_font(CJK_SRC, opts)
        sub = subset.Subsetter(opts)
        sub.populate(text=chars)
        sub.subset(font)
        subset.save_font(font, out, opts)
        return name
    except Exception as e:
        print(f"  ! 中文字体子集失败: {e}")
        return None


def collect_cjk(texts):
    chars = set()
    for t in texts:
        for ch in str(t):
            if ord(ch) > 0x2E7F:      # 中日韩 + 全角标点
                chars.add(ch)
    return "".join(sorted(chars))


# ----------------------------------------------------------------- 模板
def rail_html(series, cur_slug, base):
    items = []
    for s in series:
        cur = ' aria-current="page"' if s["slug"] == cur_slug else ""
        cnt = f"{len(s['shots']):02d}"
        items.append(
            f'<li><a href="{base}series/{s["slug"]}.html"{cur}>'
            f'<span class="s-name">{esc(s["title"])}</span>'
            f'<span class="s-cnt">{cnt}</span></a></li>'
        )
    return "\n".join(items)


def rail_block(site, series, cur_slug, base, cur_page=None):
    index_cur = ' aria-current="page"' if cur_page == "index" else ""
    map_cur = ' aria-current="page"' if cur_page == "map" else ""
    about_cur = ' aria-current="page"' if cur_page == "about" else ""
    n_total = sum(len(s["shots"]) for s in series)
    return f"""<header class="rail">
  <a class="brand" href="{base}index.html">
    <span class="name">{esc(site['brand'])}</span>
    <span class="brand-rule" aria-hidden="true"></span>
    <span class="sub">{esc(site['brand_sub'])}</span>
  </a>
  <nav class="rail-links">
    <a href="{base}index.html"{index_cur}>影集</a>
    <a href="{base}map.html"{map_cur}>地图</a>
    <a href="{base}about.html"{about_cur}>关于</a>
  </nav>
  <button class="nav-toggle" type="button" aria-expanded="false" aria-label="目录">卷目</button>
  <div class="rail-head">卷目 · SERIES</div>
  <nav class="rail-list"><ol>
{rail_html(series, cur_slug, base)}
  </ol></nav>
  <div class="rail-set">
    <button class="set-toggle" type="button" aria-expanded="false"><span>设置</span></button>
    <div class="set-panel" hidden>
      <p class="set-title">阅览界面</p>
      <div class="set-group">
        <span class="set-k">底色</span>
        <div class="set-opts" data-set="theme">
          <button type="button" data-v="auto">自动</button>
          <button type="button" data-v="light">纸本</button>
          <button type="button" data-v="dark">暗房</button>
        </div>
      </div>
      <div class="set-group">
        <span class="set-k">图注</span>
        <div class="set-opts" data-set="cap">
          <button type="button" data-v="on">显示</button>
          <button type="button" data-v="off">隐藏</button>
        </div>
      </div>
    </div>
  </div>
  <div class="rail-foot">共 {len(series)} 卷 · {n_total} 幅</div>
</header>"""


def head_common(site, series, cur_slug, base, theme, title, desc, extra="", cjk=None, cur_page=None, og="og.jpg"):
    bg_hex = "#13110e" if theme == "dark" else "#f2ece1"
    fg_hex = "%23eae2d3" if theme == "dark" else "%231f1b16"
    bg_enc = "%2313110e" if theme == "dark" else "%23f2ece1"
    return f"""<!doctype html>
<html lang="zh-CN" data-theme="{theme}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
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
{f'<link rel="preload" href="{base}assets/fonts/{cjk}" as="font" type="font/woff2" crossorigin><style>@font-face{{font-family:"Noto Serif SC";font-style:normal;font-weight:400;font-display:swap;src:url({base}assets/fonts/{cjk}) format("woff2")}}</style>' if cjk else ''}
<link rel="stylesheet" href="{base}assets/style.css">
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'><rect width='32' height='32' fill='{bg_enc}'/><circle cx='16' cy='16' r='7' fill='none' stroke='{fg_hex}' stroke-width='1.5'/></svg>">
{extra}</head>
<body>
{rail_block(site, series, cur_slug, base, cur_page)}
"""


def story_html(story):
    if not story or not story.get("entries"):
        return ""
    items = []
    for e in story["entries"]:
        meta = " · ".join(x for x in [e.get("place", ""), e.get("date", "")] if x)
        items.append(f"""    <div class="story-entry">
      <div class="story-meta">{esc(meta)}</div>
      <p>{esc(e.get("text", "")).replace(chr(10), "<br>")}</p>
    </div>""")
    return f"""  <section class="story">
    <div class="story-ornament" aria-hidden="true">✦</div>
    <p class="story-k">{esc(story.get("title", ""))}</p>
    <h2>{esc(story.get("intro", ""))}</h2>
{chr(10).join(items)}
  </section>
"""


def page_series(site, series, idx, cjk=None):
    s = series[idx]
    base = "../"
    prev_s = series[idx - 1] if idx > 0 else None
    next_s = series[idx + 1] if idx + 1 < len(series) else None
    n = len(s["shots"])

    shots_html = []
    for i, sh in enumerate(s["shots"], 1):
        srcset = ", ".join(f"{base}img/{s['slug']}/{v[0]} {v[1]}w" for v in sh["variants"])
        single = f"{base}img/{s['slug']}/{sh['variants'][0][0]}"
        full = f"{base}img/{s['slug']}/{sh['variants'][-1][0]}"
        exif = sh["line"] or sh["caption"]
        # 前四张（大致是首屏能看到的）直接加载，避免慢网络下滑进视口才出图
        img_attr = ('loading="eager"' + (' fetchpriority="high"' if i == 1 else '')
                    if i <= 4 else 'loading="lazy" decoding="async"')
        ratio = f'{sh["w"]} / {sh["h"]}'
        shots_html.append(f"""  <figure class="shot is-{orient_of(sh)}" data-place="{sh.get('place', '')}" data-exif="{esc(exif)}" data-full="{full}">
    <div class="plate">
      <div class="frame" style="aspect-ratio:{ratio};background-image:url({sh['lqip']})">
        <img src="{single}" srcset="{srcset}" sizes="(max-width:860px) 94vw, min(560px, 38vw)"
             width="{sh['w']}" height="{sh['h']}" alt="{esc(sh.get('caption') or s['title'])}" {img_attr}>
      </div>
    </div>
    <figcaption>
      <span class="seq">{i:02d} / {n:02d}</span>
      <span class="exif">{esc(exif)}</span>
    </figcaption>
  </figure>""")

    first = s["shots"][0]
    preload = ", ".join(f"{base}img/{s['slug']}/{v[0]} {v[1]}w" for v in first["variants"])
    extra = (f'<link rel="preload" as="image" imagesrcset="{preload}" '
             f'imagesizes="(max-width:860px) 94vw, min(560px, 38vw)" fetchpriority="high">\n')

    dstr = fmt_date(s.get("date"))
    kicker_parts = [f"NO. {idx + 1:02d}"]
    if s.get("city"):
        kicker_parts.append(s["city"])
    if dstr:
        kicker_parts.append(dstr)
    kicker = " · ".join(kicker_parts)
    meta2 = f"共 {n} 幅" + (f" · {dstr}" if dstr else "")
    cam = " · ".join(x for x in [s["camera"], s["lens"]] if x)
    meta_line = meta2 + (f" · {cam}" if cam else "")

    pager = '<nav class="pager">'
    if prev_s:
        pager += (f'<a class="prev" href="{prev_s["slug"]}.html"><span class="k">← 上一卷</span>'
                  f'<span class="t">{esc(prev_s["title"])}</span></a>')
    else:
        pager += '<span></span>'
    if next_s:
        pager += (f'<a class="next n" href="{next_s["slug"]}.html"><span class="k">下一卷 →</span>'
                  f'<span class="t">{esc(next_s["title"])}</span></a>')
    pager += '</nav>'

    body = head_common(site, series, s["slug"], base, s["theme"], f'{s["title"]} — {site["brand"]}',
                       s["lede"] or f'{s["title"]} · {meta2}', extra, cjk, None,
                       og=f'og-{s["slug"]}.jpg')
    body += f"""<main class="main"><div class="wrap">
  <div class="head">
    <p class="kicker">{esc(kicker)}</p>
    <h1>{esc(s['title'])}</h1>
    <div class="head-rule" aria-hidden="true"></div>
    <p class="meta">{esc(meta_line)}</p>
    {f'<p class="lede">{esc(s["lede"])}</p>' if s["lede"] else ''}
  </div>
  <div class="shots">
{chr(10).join(shots_html)}
  </div>
{story_html(s.get("story"))}
{pager}
</div></main>
<script>window.PLACE_INFO={json.dumps(s.get("places") or [], ensure_ascii=False)};
window.PLACE_DATE="{fmt_date(s.get("date"))}";</script>
<script src="{base}assets/app.js" defer></script>
</body></html>
"""
    return body



# ------------------------------------------------------------ 地图标记
CJK_FONT = os.path.join(ROOT, "tools", "NotoSerifSC-Regular.otf")


def parse_photo_spec(spec, n):
    """"1-12" / "1-12,15" / ["01.jpg",...] → 0 基索引集合"""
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


def make_round(cover, out_path, dia=128, scale=1):
    """圆形裁切 + 白边，输出带透明通道的 WebP data URI。"""
    from PIL import ImageDraw
    d = dia * scale
    pad = 5 * scale
    canvas = Image.new("RGBA", (d + pad * 2, d + pad * 2), (0, 0, 0, 0))
    im = Image.open(cover).convert("RGB")
    im = ImageOps.fit(im, (d, d), Image.LANCZOS)
    mask = Image.new("L", (d, d), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, d - 1, d - 1), fill=255)
    draw = ImageDraw.Draw(canvas)
    draw.ellipse((0, 0, d + pad * 2 - 1, d + pad * 2 - 1), fill=(255, 255, 255, 255))
    photo = Image.new("RGBA", (d, d), (0, 0, 0, 0))
    photo.paste(im, (0, 0), mask)
    canvas.paste(photo, (pad, pad), photo)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.save(out_path, "WEBP", quality=90, method=6, lossless=False)
    with open(out_path, "rb") as f:
        return "data:image/webp;base64," + base64.b64encode(f.read()).decode()


def collect_places(site, series):
    """把各系列 meta 里的 places 汇总成地图点。"""
    pts = []
    for s in series:
        places = s.get("places") or []
        for i, pl in enumerate(places):
            idx = parse_photo_spec(pl.get("photos", ""), len(s["shots"]))
            shots = [sh for j, sh in enumerate(s["shots"]) if j in idx] or s["shots"]
            ci = int(pl.get("cover", 1))
            cv = next((x for x in s["shots"] if x.get("seq") == ci), shots[0])
            cover = os.path.join(DIST, "img", s["slug"], cv["variants"][0][0])
            pts.append({
                "id": f'{s["slug"]}-{i}',
                "name": pl.get("name") or s["title"],
                "city": s.get("city") or s["title"],
                "lat": float(pl["lat"]), "lng": float(pl["lng"]),
                "count": len(shots),
                "href": f'series/{s["slug"]}.html?p={i}',
                "cover": cover,
                "label_top": pl.get("label") == "top",
                "slug": f'{s["slug"]}-{i}',
            })
    return pts


def page_map(site, series, pts, cjk=None):
    base = ""
    n_city = len({p["city"] for p in pts})
    n_shot = sum(p["count"] for p in pts)
    lat0 = sum(p["lat"] for p in pts) / len(pts)
    lng0 = sum(p["lng"] for p in pts) / len(pts)

    for p in pts:
        p["uri"] = make_round(p["cover"], os.path.join(DIST, "map", "pin-%s.webp" % p["slug"]))

    def one(p):
        cls = "pin lb-top" if p.get("label_top") else "pin"
        return (
            '  <a class="%s" data-lat="%.6f" data-lng="%.6f" href="%s" title="%s · %d 张">\n'
            '    <span class="pin-dot"><img src="%s" alt=""><i>%d</i></span>\n'
            '    <span class="pin-name">%s</span>\n'
            '  </a>'
        ) % (cls, p["lat"], p["lng"], p["href"], esc(p["name"]), p["count"],
             p["uri"], p["count"], esc(p["name"]))

    pin_html = "\n".join(one(p) for p in pts)
    coords = ",".join("[%.6f,%.6f]" % (p["lat"], p["lng"]) for p in pts)

    key = (site.get("map_key") or "").strip()
    if key:
        sdk = '<script src="https://map.qq.com/api/gljs?v=1.exp&key=%s"></script>' % key
    else:
        sdk = ('<script>window._TMapSecurityConfig={serviceHost:'
               '"http://127.0.0.1:__WB_HTTP_PORT__/_TMapService/_wbt/__WB_TMAP_SECRET__"};</script>\n'
               '<script src="https://map.qq.com/api/gljs?v=1.exp"></script>')

    body = head_common(site, series, None, base, "light",
                       f'地图 — {site["brand"]}', f'{n_city} 个城市 · {len(pts)} 个地点', "", cjk, "map")
    head_text = pts[0]["city"] if n_city == 1 else f"{n_city} 个城市"
    head_kick = "地图" if n_city > 1 else "地图 · 城市"

    body += f"""<main class="map-main">
  <div id="map"></div>
  <div id="pins">
{pin_html}
  </div>
  <div class="map-panel">
    <p class="map-kicker">{head_kick}</p>
    <h1>{esc(head_text)}</h1>
    <p class="map-meta">{len(pts)} 个地点 · {n_shot} 张照片</p>
  </div>
</main>
{sdk}
<script>
(function(){{
  var PTS=[{coords}];
  function fitZoom(){{
    var el=document.getElementById("map");
    var w=el.clientWidth||window.innerWidth, h=el.clientHeight||window.innerHeight;
    var la=PTS.map(function(p){{return p[0];}}), ln=PTS.map(function(p){{return p[1];}});
    var n0=Math.min.apply(null,la), n1=Math.max.apply(null,la);
    var e0=Math.min.apply(null,ln), e1=Math.max.apply(null,ln);
    var dlat=Math.max(n1-n0,0.0015), dlng=Math.max(e1-e0,0.0015);
    var zx=Math.log2(360*w/(256*dlng*2.4));
    var zy=Math.log2(360*h/(256*dlat*2.9));
    return Math.max(3,Math.min(17,Math.min(zx,zy)));
  }}
  var map=new TMap.Map("map",{{center:new TMap.LatLng({lat0:.6f},{lng0:.6f}),zoom:fitZoom(),pitch:0,rotation:0,
    baseMap:{{type:"vector"}}}});

  /* 标记画在 DOM 层，底图去色不会影响照片本身的颜色 */
  var pins=[].slice.call(document.querySelectorAll(".pin"));
  function project(lat,lng){{
    var z=map.getZoom(), c=map.getCenter();
    var world=256*Math.pow(2,z);
    var px=function(v){{return (v+180)/360*world;}};
    var py=function(v){{var s=Math.sin(v*Math.PI/180);return (0.5-Math.log((1+s)/(1-s))/(4*Math.PI))*world;}};
    var el=document.getElementById("map");
    return {{x:px(lng)-px(c.lng)+el.clientWidth/2, y:py(lat)-py(c.lat)+el.clientHeight/2}};
  }}
  function tick(){{
    for(var i=0;i<pins.length;i++){{
      var p=pins[i], q=project(+p.dataset.lat,+p.dataset.lng);
      p.style.left=q.x+"px"; p.style.top=q.y+"px";
    }}
    requestAnimationFrame(tick);
  }}
  tick();
}})();
</script>
</body></html>
"""
    body = body.replace("<body>", '<body class="on-map">', 1)
    try:
        css = open(os.path.join(ASSETS, "style.css"), encoding="utf-8").read()
        css = css.replace("url(fonts/", "url(assets/fonts/")
        body = body.replace('<link rel="stylesheet" href="assets/style.css">',
                            "<style>%s</style>" % css)
    except Exception:
        pass
    return body


def make_og(site, series, out_path, w=1200, h=630):
    """生成分享用的横图：封面压暗 + 品牌 + 系列名。"""
    from PIL import ImageDraw, ImageFont
    s = series[0]
    shot = s["shots"][0]
    src = os.path.join(DIST, "img", s["slug"], shot["variants"][-1][0])
    im = Image.open(src).convert("RGB")
    im = ImageOps.fit(im, (w, h), Image.LANCZOS)
    veil = Image.new("RGB", (w, h), (19, 17, 14))
    im = Image.blend(im, veil, 0.50)

    draw = ImageDraw.Draw(im)
    try:
        f_brand = ImageFont.truetype(CJK_FONT, 46)
        f_title = ImageFont.truetype(CJK_FONT, 104)
        f_small = ImageFont.truetype(CJK_FONT, 24)
    except Exception:
        f_brand = f_title = f_small = ImageFont.load_default()

    pad = 74
    brand = site.get("brand", "")
    bw = draw.textbbox((0, 0), brand, font=f_brand)[2]
    draw.text((pad, pad), brand, font=f_brand, fill=(240, 236, 228))
    draw.line((pad, pad + 62, pad + max(bw, 40), pad + 62), fill=(240, 236, 228, 120), width=2)

    title = s["title"]
    draw.text((pad - 5, h - pad - 178), title, font=f_title, fill=(250, 247, 240))

    n = len(s["shots"])
    n_place = len(s.get("places") or [])
    tail = f"{n} 张" + (f" · {n_place} 个地点" if n_place else "")
    draw.text((pad, h - pad - 6), tail, font=f_small, fill=(206, 198, 185))

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    im.save(out_path, "JPEG", quality=88, optimize=True, progressive=True)
    return os.path.basename(out_path)


def page_about(site, series, cjk=None):
    a = site.get("about") or {}
    base = ""
    n_shot = sum(len(s["shots"]) for s in series)
    n_place = sum(len(s.get("places") or []) for s in series)
    last_date = fmt_date(max((str(x.get("date") or "") for x in series), default=""))

    paras = ""
    for zh, en in zip(a.get("body_zh", []), a.get("body_en", []) + [""] * 9):
        paras += f'    <p class="about-p">{esc(zh)}</p>\n'
        if en:
            paras += f'    <p class="about-p en">{esc(en)}</p>\n'

    gear = a.get("gear") or []
    gear_html = ""
    if gear:
        gear_html = ('  <div class="about-block">\n    <div class="about-k">器材</div>\n'
                     + "".join(f'    <p class="about-line">{esc(g)}</p>\n' for g in gear)
                     + "  </div>\n")

    links = []
    if a.get("instagram"):
        u = a["instagram"]
        href = u if u.startswith("http") else f"https://instagram.com/{u.lstrip('@')}"
        links.append(f'<a href="{href}" target="_blank" rel="noopener">Instagram</a>')
    if a.get("email"):
        links.append(f'<a href="mailto:{a["email"]}">{esc(a["email"])}</a>')
    links_html = ""
    if links:
        links_html = '  <div class="about-block">\n    <div class="about-k">联系</div>\n    <p class="about-line">' \
                     + "　".join(links) + "</p>\n  </div>\n"

    body = head_common(site, series, None, base, site.get("default_theme", "dark"),
                       f'关于 — {site["brand"]}', a.get("title", ""), "", cjk, "about")
    body += f"""<main class="main"><div class="wrap">
  <div class="head about-head">
    <p class="kicker">{esc(a.get("kicker", "关于"))}</p>
    <h1>{esc(a.get("title", ""))}</h1>
    <p class="about-en-title">{esc(a.get("title_en", ""))}</p>
  </div>
  <div class="about-body">
{paras}{gear_html}{links_html}  <div class="about-block">
    <div class="about-k">这本集子</div>
    <p class="about-line">{len(series)} 组 · {n_shot} 张 · {n_place} 个地点</p>
    {f'<p class="about-line">最近一次：{last_date}</p>' if last_date else ''}
    <p class="about-p small">照片按地方整理，左侧可以按系列翻，也可以在地图上按地点找。每张下面那行是焦段、光圈、快门和 ISO。</p>
  </div>
  </div>
</div></main>
<script src="{base}assets/app.js" defer></script>
</body></html>
"""
    return body


def _flatten_texts(obj):
    out = []
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, list):
        for x in obj:
            out.extend(_flatten_texts(x))
    elif isinstance(obj, dict):
        for v in obj.values():
            out.extend(_flatten_texts(v))
    return out


def page_index(site, series, cjk=None):
    base = ""
    n_total = sum(len(s["shots"]) for s in series)
    cards = []
    for idx, s in enumerate(series, 1):
        c = s["shots"][0]
        srcset = ", ".join(f"img/{s['slug']}/{v[0]} {v[1]}w" for v in c["variants"])
        img_attr = ('loading="eager" fetchpriority="high"'
                    if idx <= 2 else 'loading="eager" decoding="async"')
        meta_tail = f"{len(s['shots'])} 幅" + (f" · {s['date_str']}" if s["date_str"] else "")
        lede_html = f'<p class="card-lede">{esc(s["lede"])}</p>' if s["lede"] else ""
        cards.append(f"""  <figure class="card is-{orient_of(c)}">
    <a href="series/{s['slug']}.html">
      <div class="plate">
        <div class="frame" style="background-image:url({c['lqip']})">
          <img src="img/{s['slug']}/{c['variants'][0][0]}" srcset="{srcset}" sizes="(max-width:860px) 92vw, min(580px, 42vw)"
               width="{c['w']}" height="{c['h']}" alt="{esc(s['title'])}" {img_attr}>
        </div>
      </div>
      <div class="card-body">
        <div class="card-meta"><span class="plate-no">No. {idx:02d}</span><span>{esc(meta_tail)}</span></div>
        <div class="card-title"><h2>{esc(s['title'])}</h2><span class="card-arrow" aria-hidden="true">→</span></div>
        {lede_html}
      </div>
    </a>
  </figure>""")

    theme = site.get("default_theme") if site.get("default_theme") in ("dark", "light") else "light"
    body = head_common(site, series, None, base, theme,
                       f'{site["brand"]} — {site["title"]}', site["intro"], "", cjk, cur_page="index")
    gear_line = " · ".join((site.get("about") or {}).get("gear") or [])
    body += f"""<main class="main"><div class="wrap">
  <div class="masthead">
    <span>ARCHIVE · VOL. I</span>
    <span>{len(series)} 卷 · {n_total} 幅 · 持续增补</span>
  </div>
  <div class="hero">
    <h1>{esc(site['title'])}</h1>
    <div class="hero-rule" aria-hidden="true"></div>
    <p class="hero-intro">{esc(site['intro'])}</p>
  </div>
  <div class="grid">
{chr(10).join(cards)}
  </div>
  <footer class="colophon">
    <div class="colophon-l">
      <span class="colophon-brand">{esc(site['brand'])} · 影像留存</span>
      {f'<span class="colophon-gear">{esc(gear_line)}</span>' if gear_line else ''}
    </div>
    <div class="colophon-r">
      <a href="map.html">足迹地图</a>
      <a href="about.html">关于这本集子</a>
    </div>
  </footer>
</div></main>
<script src="assets/app.js" defer></script>
</body></html>
"""
    return body


# ----------------------------------------------------------------- 主流程
def main():
    if "--clean" in sys.argv and os.path.isdir(DIST):
        shutil.rmtree(DIST)

    site, series = collect()
    if not series:
        print("没找到照片。请把图片放进 photos/<系列名>/ 后重新运行。")
        return

    os.makedirs(os.path.join(DIST, "series"), exist_ok=True)
    os.makedirs(os.path.join(DIST, "assets", "fonts"), exist_ok=True)
    shutil.copy(os.path.join(ASSETS, "style.css"), os.path.join(DIST, "assets", "style.css"))
    shutil.copy(os.path.join(ASSETS, "app.js"), os.path.join(DIST, "assets", "app.js"))
    if os.path.exists(os.path.join(ASSETS, "story.js")):
        shutil.copy(os.path.join(ASSETS, "story.js"), os.path.join(DIST, "assets", "story.js"))
    if os.path.isdir(os.path.join(ASSETS, "fonts")):
        for f in os.listdir(os.path.join(ASSETS, "fonts")):
            shutil.copy(os.path.join(ASSETS, "fonts", f), os.path.join(DIST, "assets", "fonts", f))

    # 照片按文件夹里的顺序原样排列，不做朝向重排
    # （如需按横竖构图重新配对，把下一行打开）
    # for s in series:
    #     s["shots"] = cluster_by_orient(s["shots"])

    # 中文字体：按全站实际用到的字做子集
    texts = _flatten_texts(site) + [
        "首页", "影集", "地图", "关于", "卷目", "系列", "共", "张", "幅", "组", "卷",
        "作品", "持续更新", "持续增补", "上一卷", "下一卷", "上一组", "下一组",
        "关闭", "目录", "设置", "界面", "阅览界面", "底色", "自动", "纸本", "暗房",
        "浅色", "深色", "图注", "显示", "隐藏", "足迹地图", "关于这本集子",
        "影像留存", "翻阅此卷", "器材", "联系", "这本集子", "最近一次",
        "个地点", "个城市", "张照片", "看全部照片", "年", "月", "日", "摄影", "城市",
        "照片按地方整理，左侧可以按系列翻，也可以在地图上按地点找。每张下面那行是焦段、光圈、快门和 ISO。",
    ]
    for s in series:
        texts += [s["title"], s["lede"], s["camera"], s["lens"], s["year"], s.get("city", "")]
        texts += _flatten_texts(s.get("places") or [])
        texts += _flatten_texts(s.get("story") or {})
        for sh in s["shots"]:
            texts += [sh.get("caption", ""), sh.get("line", "")]
    fonts_out = os.path.join(DIST, "assets", "fonts")
    os.makedirs(fonts_out, exist_ok=True)
    for old in os.listdir(fonts_out):
        if old.startswith("cjk-") and old.endswith(".woff2"):
            try:
                os.remove(os.path.join(fonts_out, old))
            except OSError:
                pass
    cjk = build_cjk_font(collect_cjk(texts), fonts_out)

    for i, s in enumerate(series):
        html = page_series(site, series, i, cjk)
        with open(os.path.join(DIST, "series", f'{s["slug"]}.html'), "w", encoding="utf-8") as f:
            f.write(html)

    with open(os.path.join(DIST, "index.html"), "w", encoding="utf-8") as f:
        f.write(page_index(site, series, cjk))

    for sg in series:
        make_og(site, [sg] + [x for x in series if x is not sg],
                os.path.join(DIST, f'og-{sg["slug"]}.jpg'))
    make_og(site, series, os.path.join(DIST, "og.jpg"))

    with open(os.path.join(DIST, "about.html"), "w", encoding="utf-8") as f:
        f.write(page_about(site, series, cjk))

    pts = collect_places(site, series)
    if pts:
        n_total = sum(len(s["shots"]) for s in series)
        html = page_map(site, series, pts, cjk)
        html = html.replace(f'<div class="rail-foot">共 {len(series)} 卷 · {n_total} 幅</div>',
                            f'<div class="rail-foot">{len(pts)} 个地点</div>')
        with open(os.path.join(DIST, "map.html"), "w", encoding="utf-8") as f:
            f.write(html)
        print(f"  · 地图：{len(pts)} 个地点")

    # 部署辅助文件
    with open(os.path.join(DIST, "robots.txt"), "w") as f:
        f.write("User-agent: *\nAllow: /\n")
    with open(os.path.join(DIST, ".nojekyll"), "w") as f:
        f.write("")

    total = sum(os.path.getsize(os.path.join(dp, fn))
                for dp, _, fns in os.walk(DIST) for fn in fns)
    n_shots = sum(len(s["shots"]) for s in series)
    cjk_size = 0
    if cjk:
        cjk_size = os.path.getsize(os.path.join(DIST, "assets", "fonts", cjk))
    print(f"OK  {len(series)} 个系列 / {n_shots} 张照片 → dist/  ({total/1048576:.1f} MB)"
          + (f"，中文字体子集 {cjk_size/1024:.0f}KB" if cjk else ""))
    for s in series:
        print(f"   - {s['title']}  ({len(s['shots'])} 张, {s['theme']})")


def _mkdir_assets():
    p = os.path.join(DIST, "assets")
    os.makedirs(p, exist_ok=True)
    return os.path.join(p, "style.css")


if __name__ == "__main__":
    main()
