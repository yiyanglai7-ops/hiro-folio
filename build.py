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
                "series_title": s["title"],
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
    n_shot = sum(p["count"] for p in pts)

    # 按城市汇总（保持出现顺序，仅用于顶部视角切换标签）
    cities = []
    city_map = {}
    for p in pts:
        p["uri"] = make_round(p["cover"], os.path.join(DIST, "map", "pin-%s.webp" % p["slug"]))
        c = p["city"]
        if c not in city_map:
            city_map[c] = {"name": c, "pins": []}
            cities.append(city_map[c])
        city_map[c]["pins"].append(p)
    n_city = len(cities)

    def one(p):
        cls = "pin lb-top" if p.get("label_top") else "pin"
        tip = f'{p["series_title"]} · {p["name"]} · {p["count"]} 幅'
        return (
            '  <a class="%s" data-kind="place" data-city="%s" data-lat="%.6f" data-lng="%.6f" href="%s" title="%s">\n'
            '    <span class="pin-dot"><img src="%s" alt=""><i>%d</i></span>\n'
            '    <span class="pin-name">%s</span>\n'
            '  </a>'
        ) % (cls, esc(p["city"]), p["lat"], p["lng"], p["href"], esc(tip),
             p["uri"], p["count"], esc(p["name"]))

    pin_html = "\n".join(one(p) for p in pts)

    tabs_html = [f'<button type="button" class="map-tab is-on" data-city="all">全部 <span>{len(pts)}</span></button>']
    for cm in cities:
        tabs_html.append(
            f'<button type="button" class="map-tab" data-city="{esc(cm["name"])}">'
            f'{esc(cm["name"])} <span>{len(cm["pins"])}</span></button>'
        )

    pts_json = json.dumps([
        {
            "city": p["city"],
            "name": p["name"],
            "series": p["series_title"],
            "lat": p["lat"],
            "lng": p["lng"],
            "count": p["count"],
        } for p in pts
    ], ensure_ascii=False)

    head_text = pts[0]["city"] if n_city == 1 else f"{n_city} 个城市"
    head_kick = "足迹地图" if n_city > 1 else "足迹地图 · 城市"
    key = (site.get("map_key") or "").strip()

    body = head_common(site, series, None, base, "light",
                       f'地图 — {site["brand"]}', f'{n_city} 个城市 · {len(pts)} 个地点', "", cjk, "map")

    if key:
        map_canvas_html = '<div id="map"></div><svg id="pin-leaders" class="pin-leaders" aria-hidden="true"></svg>'
        engine_js = f"""<script src="https://map.qq.com/api/gljs?v=1.exp&key={key}"></script>
<script>
(function(){{
  var PTS={pts_json};
  var mapEl=document.getElementById("map");
  var pinsEl=document.getElementById("pins");
  var leadersSvg=document.getElementById("pin-leaders");
  document.body.classList.add("tmap-active");
  var h1=document.getElementById("map-title");
  var meta=document.getElementById("map-meta");
  var hint=document.getElementById("map-hint");
  var pins=[].slice.call(document.querySelectorAll(".pin[data-kind='place']"));
  var tabs=[].slice.call(document.querySelectorAll(".map-tab"));
  var activeCity="all";
  var labelSizes=[];

  function measurePins(){{
    labelSizes=pins.map(function(el){{
      var nm=el.querySelector(".pin-name");
      var w=nm?nm.offsetWidth:0, h=nm?nm.offsetHeight:0;
      if(!w){{ var t=nm?nm.textContent:""; w=t.length*12+20; h=22; }}
      return {{w:w,h:h,isTop:el.classList.contains("lb-top")}};
    }});
  }}
  if(document.fonts && document.fonts.ready) document.fonts.ready.then(measurePins);

  function boundsOf(list){{
    var la=list.map(function(p){{return p.lat;}}), ln=list.map(function(p){{return p.lng;}});
    return {{n0:Math.min.apply(null,la),n1:Math.max.apply(null,la),e0:Math.min.apply(null,ln),e1:Math.max.apply(null,ln)}};
  }}
  function fitView(list){{
    var b=boundsOf(list);
    var w=mapEl.clientWidth||window.innerWidth, h=mapEl.clientHeight||window.innerHeight;
    var dlat=Math.max(b.n1-b.n0,0.012), dlng=Math.max(b.e1-b.e0,0.015);
    var zx=Math.log2(360*w/(256*dlng*2.3));
    var zy=Math.log2(360*h/(256*dlat*2.6));
    var z=Math.max(6.5,Math.min(14.5,Math.min(zx,zy)));
    var lng=(b.e0+b.e1)/2;
    if(w>700) lng-=dlng*0.14;
    return {{lat:(b.n0+b.n1)/2,lng:lng,zoom:z}};
  }}
  var v0=fitView(PTS);
  var map=new TMap.Map("map",{{center:new TMap.LatLng(v0.lat,v0.lng),zoom:v0.zoom,pitch:0,rotation:0,baseMap:{{type:"vector"}}}});

  function project(lat,lng){{
    var z=map.getZoom(), c=map.getCenter();
    var world=256*Math.pow(2,z);
    var px=function(v){{return (v+180)/360*world;}};
    var py=function(v){{var s=Math.sin(v*Math.PI/180);return (0.5-Math.log((1+s)/(1-s))/(4*Math.PI))*world;}};
    return {{x:px(lng)-px(c.lng)+mapEl.clientWidth/2, y:py(lat)-py(c.lat)+mapEl.clientHeight/2}};
  }}

  function separateAll(isOverview,W,H){{
    var R=W<640?(isOverview?19:22):(isOverview?21:25);
    var gap=isOverview?25:30;
    var res=pins.map(function(el,idx){{
      var q=project(+el.dataset.lat,+el.dataset.lng);
      var m=labelSizes[idx]||{{w:80,h:22,isTop:el.classList.contains("lb-top")}};
      var topExt=m.isTop?(gap+m.h):R;
      var botExt=m.isTop?R:(gap+m.h);
      return {{
        el:el, ox:q.x, oy:q.y, x:q.x, y:q.y,
        cyOff:(botExt-topExt)/2,
        hw:Math.max(R+6,m.w/2)+7,
        hh:(topExt+botExt)/2+4
      }};
    }});
    function clamp(it){{
      var minX=it.hw+12, maxX=Math.max(minX,W-it.hw-12);
      var minY=it.hh-it.cyOff+12, maxY=Math.max(minY,H-it.hh-it.cyOff-16);
      if(it.x<minX)it.x=minX; else if(it.x>maxX)it.x=maxX;
      if(it.y<minY)it.y=minY; else if(it.y>maxY)it.y=maxY;
    }}
    for(var it=0;it<44;it++){{
      var hard=it>=28;
      for(var i=0;i<res.length;i++){{
        for(var j=i+1;j<res.length;j++){{
          var a=res[i], b=res[j];
          var acy=a.y+a.cyOff, bcy=b.y+b.cyOff;
          var dx=b.x-a.x, dy=bcy-acy;
          var ox=(a.hw+b.hw)-Math.abs(dx);
          var oy=(a.hh+b.hh)-Math.abs(dy);
          if(ox>0 && oy>0){{
            if(ox<oy){{
              var sx=dx===0?((b.ox>=a.ox)?1:-1):(dx>0?1:-1);
              a.x-=sx*ox*0.5; b.x+=sx*ox*0.5;
            }} else {{
              var sy=dy===0?((b.oy>=a.oy)?1:-1):(dy>0?1:-1);
              a.y-=sy*oy*0.5; b.y+=sy*oy*0.5;
            }}
          }}
        }}
      }}
      if(!hard){{
        for(var k=0;k<res.length;k++){{
          res[k].x+=(res[k].ox-res[k].x)*0.06;
          res[k].y+=(res[k].oy-res[k].y)*0.06;
        }}
      }}
      for(var m=0;m<res.length;m++) clamp(res[m]);
    }}
    return res;
  }}

  function syncTab(city){{
    activeCity=city;
    tabs.forEach(function(t){{t.classList.toggle("is-on",t.dataset.city===city);}});
    var list=city==="all"?PTS:PTS.filter(function(p){{return p.city===city;}});
    var shots=list.reduce(function(a,b){{return a+b.count;}},0);
    if(h1)h1.textContent=city==="all"?("{n_city} 个城市"):city;
    if(meta)meta.textContent=list.length+" 个地点 · "+shots+" 幅照片";
  }}
  function setCity(city){{
    syncTab(city);
    var list=city==="all"?PTS:PTS.filter(function(p){{return p.city===city;}});
    var v=fitView(list);
    map.easeTo({{center:new TMap.LatLng(v.lat,v.lng),zoom:v.zoom}},{{duration:500}});
  }}
  tabs.forEach(function(t){{t.addEventListener("click",function(){{setCity(t.dataset.city);}});}});
  var zIn=document.getElementById("z-in"), zOut=document.getElementById("z-out"), zAll=document.getElementById("z-all");
  if(zIn)zIn.addEventListener("click",function(){{map.easeTo({{zoom:Math.min(17,map.getZoom()+1)}},{{duration:250}});}});
  if(zOut)zOut.addEventListener("click",function(){{map.easeTo({{zoom:Math.max(4,map.getZoom()-1)}},{{duration:250}});}});
  if(zAll)zAll.addEventListener("click",function(){{setCity("all");}});

  var lastOverview=null;
  function tick(){{
    var z=map.getZoom(), W=mapEl.clientWidth||window.innerWidth, H=mapEl.clientHeight||window.innerHeight;
    if(z<9.2 && activeCity!=="all") syncTab("all");
    var isOverview=z<9.3;
    if(pinsEl && lastOverview!==isOverview){{
      pinsEl.classList.toggle("is-overview",isOverview);
      lastOverview=isOverview;
      measurePins();
    }}
    if(!labelSizes.length) measurePins();
    if(hint)hint.textContent="滚轮缩放 · 拖动浏览 · 点击圆点看照片";
    var pos=separateAll(isOverview,W,H);
    var lines="";
    pos.forEach(function(it){{
      it.el.style.display="block";
      it.el.style.left=it.x.toFixed(1)+"px";
      it.el.style.top=it.y.toFixed(1)+"px";
      if(Math.hypot(it.x-it.ox,it.y-it.oy)>5){{
        lines+='<line x1="'+it.ox.toFixed(1)+'" y1="'+it.oy.toFixed(1)+'" x2="'+it.x.toFixed(1)+'" y2="'+it.y.toFixed(1)+'"/>'
          +'<circle cx="'+it.ox.toFixed(1)+'" cy="'+it.oy.toFixed(1)+'" r="2.8"/>';
      }}
    }});
    if(leadersSvg){{
      leadersSvg.setAttribute("viewBox","0 0 "+W+" "+H);
      leadersSvg.innerHTML=lines;
    }}
    requestAnimationFrame(tick);
  }}
  window.addEventListener("resize",measurePins);
  tick();
}})();
</script>"""
    else:
        map_canvas_html = '<div id="map"><canvas id="atlas"></canvas></div>'
        engine_js = f"""<script>
(function(){{
  var PTS={pts_json};
  var mapEl=document.getElementById("map");
  var canvas=document.getElementById("atlas");
  var ctx=canvas.getContext("2d");
  var pinsEl=document.getElementById("pins");
  var h1=document.getElementById("map-title");
  var meta=document.getElementById("map-meta");
  var hint=document.getElementById("map-hint");
  var scaleText=document.getElementById("scale-text");
  var scaleBar=document.getElementById("scale-bar");
  var pins=[].slice.call(document.querySelectorAll(".pin[data-kind='place']"));
  var tabs=[].slice.call(document.querySelectorAll(".map-tab"));

  /* ---------- 矢量地理数据（长三角 · 沪杭区域，GCJ-02 近似轮廓） ---------- */
  var SEA_BAY=[
    [32.25,123.00],[32.25,121.40],[31.95,121.65],[31.82,121.82],
    [31.56,121.94],[31.38,121.52],[31.26,121.74],[31.12,121.86],
    [30.92,121.95],[30.86,121.86],[30.82,121.62],[30.80,121.46],
    [30.73,121.34],[30.67,121.22],[30.58,121.02],[30.48,120.86],
    [30.40,120.71],[30.34,120.54],[30.29,120.41],[30.24,120.45],
    [30.19,120.56],[30.16,120.72],[30.16,120.92],[30.20,121.14],
    [30.22,121.36],[30.12,121.60],[30.00,121.85],[29.85,122.25],
    [29.50,123.00]
  ];
  var CHONGMING=[
    [31.80,121.16],[31.83,121.38],[31.76,121.68],[31.62,121.88],
    [31.49,121.93],[31.48,121.66],[31.57,121.42],[31.66,121.22]
  ];
  var TAIHU=[
    [31.49,120.14],[31.52,120.32],[31.42,120.48],[31.28,120.51],
    [31.10,120.46],[30.98,120.32],[30.96,120.12],[31.04,119.95],
    [31.18,119.92],[31.34,119.97]
  ];
  var DIANSHAN=[
    [31.15,120.90],[31.17,120.99],[31.12,121.03],[31.06,120.98],
    [31.07,120.91]
  ];
  var WEST_LAKE=[
    [30.260,120.142],[30.258,120.158],[30.249,120.163],[30.237,120.162],
    [30.226,120.152],[30.224,120.138],[30.233,120.129],[30.246,120.128],
    [30.255,120.134]
  ];
  var QIANTANG=[
    [29.96,119.86],[30.04,119.95],[30.11,120.04],[30.152,120.095],
    [30.178,120.124],[30.197,120.162],[30.214,120.198],[30.238,120.232],
    [30.268,120.285],[30.295,120.355],[30.312,120.440]
  ];
  var HUANGPU=[
    [31.06,121.06],[31.01,121.20],[31.005,121.34],[31.022,121.445],
    [31.095,121.466],[31.168,121.464],[31.212,121.494],[31.238,121.494],
    [31.258,121.525],[31.305,121.552],[31.378,121.518]
  ];
  var SUZHOU_CK=[
    [31.245,121.05],[31.236,121.22],[31.228,121.34],[31.230,121.41],
    [31.244,121.488]
  ];
  var GRAND_CANAL=[
    [30.52,120.25],[30.40,120.19],[30.32,120.14],[30.265,120.155],[30.244,120.210]
  ];
  var RAIL_HZ_SH=[
    [30.292,120.213],[30.43,120.43],[30.53,120.69],[30.76,120.76],
    [30.90,121.00],[31.01,121.22],[31.194,121.320]
  ];
  var LABELS=[
    {{text:"杭  州  湾",lat:30.48,lng:121.18,min:6,max:10.8,size:13,ls:.32,kind:"water",italic:true}},
    {{text:"东  海",lat:30.95,lng:122.28,min:6,max:10.4,size:13,ls:.4,kind:"water",italic:true}},
    {{text:"太  湖",lat:31.22,lng:120.19,min:6,max:10.6,size:12,ls:.22,kind:"water",italic:true}},
    {{text:"崇 明 岛",lat:31.65,lng:121.50,min:6.5,max:10.6,size:11,ls:.18,kind:"sub"}},
    {{text:"嘉  兴",lat:30.75,lng:120.76,min:6.8,max:10.3,size:11,ls:.2,kind:"sub"}},
    {{text:"苏  州",lat:31.30,lng:120.61,min:6.8,max:10.2,size:11,ls:.2,kind:"sub"}},
    {{text:"杭  州",lat:30.39,lng:120.06,min:6,max:10.2,size:16,ls:.34,kind:"city"}},
    {{text:"上  海",lat:31.39,lng:121.45,min:6,max:10.2,size:16,ls:.34,kind:"city"}},
    {{text:"钱 塘 江",lat:30.258,lng:120.285,min:9.4,max:16,size:12,ls:.24,kind:"water",italic:true}},
    {{text:"西 湖",lat:30.242,lng:120.145,min:9.4,max:16,size:11.5,ls:.16,kind:"water",italic:true}},
    {{text:"滨 江 区",lat:30.168,lng:120.235,min:10.2,max:15,size:12,ls:.24,kind:"sub"}},
    {{text:"余 杭 · 仓 前",lat:30.292,lng:120.032,min:10.2,max:15,size:11,ls:.18,kind:"sub"}},
    {{text:"西 湖 区",lat:30.258,lng:120.095,min:10.4,max:15,size:11,ls:.2,kind:"sub"}},
    {{text:"黄 浦 江",lat:31.158,lng:121.490,min:9.4,max:16,size:12,ls:.22,kind:"water",italic:true}},
    {{text:"苏 州 河",lat:31.236,lng:121.280,min:10.0,max:16,size:10.5,ls:.14,kind:"water",italic:true}},
    {{text:"徐 汇 · 衡 复",lat:31.168,lng:121.395,min:10.1,max:15,size:11,ls:.16,kind:"sub"}},
    {{text:"浦 东",lat:31.215,lng:121.575,min:9.8,max:15,size:12,ls:.22,kind:"sub"}},
    {{text:"嘉 定",lat:31.345,lng:121.230,min:9.6,max:15,size:11.5,ls:.2,kind:"sub"}},
    {{text:"奉 贤",lat:30.895,lng:121.485,min:9.4,max:15,size:11.5,ls:.2,kind:"sub"}}
  ];

  function palette(){{
    var r=document.documentElement;
    var isDark=r.getAttribute("data-theme")==="dark" ||
      (r.classList.contains("theme-auto") && window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
    if(isDark){{
      return {{
        land:"#171410",
        water:"#1d2221",
        coast:"rgba(194,163,118,.34)",
        river:"rgba(130,148,142,.42)",
        grid:"rgba(234,226,211,.055)",
        gridTxt:"rgba(194,163,118,.48)",
        rail:"rgba(194,163,118,.28)",
        city:"#eae2d3",
        sub:"rgba(234,226,211,.42)",
        waterTxt:"rgba(162,182,174,.52)",
        anchor:"rgba(194,163,118,.78)",
        compass:"rgba(194,163,118,.62)",
        vignette:"rgba(0,0,0,.35)"
      }};
    }}
    return {{
      land:"#efe8db",
      water:"#dde2dc",
      coast:"rgba(116,104,88,.34)",
      river:"#cdd5cf",
      grid:"rgba(58,46,34,.065)",
      gridTxt:"rgba(118,106,92,.62)",
      rail:"rgba(140,106,67,.32)",
      city:"#2b241c",
      sub:"rgba(76,65,52,.48)",
      waterTxt:"rgba(92,108,102,.68)",
      anchor:"rgba(140,106,67,.78)",
      compass:"rgba(140,106,67,.68)",
      vignette:"rgba(84,64,42,.10)"
    }};
  }}

  /* ---------- Web Mercator 投影 ---------- */
  function mercX(lng,z){{ return (lng+180)/360 * 256 * Math.pow(2,z); }}
  function mercY(lat,z){{
    var s=Math.sin(lat*Math.PI/180);
    return (0.5 - Math.log((1+s)/(1-s))/(4*Math.PI)) * 256 * Math.pow(2,z);
  }}
  function invMerc(x,y,z){{
    var w=256*Math.pow(2,z);
    var lng=x/w*360-180;
    var n=Math.PI-2*Math.PI*y/w;
    var lat=180/Math.PI*Math.atan(0.5*(Math.exp(n)-Math.exp(-n)));
    return {{lat:lat,lng:lng}};
  }}

  var W=0,H=0,DPR=1;
  var state={{lat:30.72,lng:120.82,zoom:8.2}};
  var animId=0, activeCity="all";
  var labelSizes=[], lastOverview=null;

  function measurePins(){{
    labelSizes=pins.map(function(el){{
      var nm=el.querySelector(".pin-name");
      var w=nm?nm.offsetWidth:0, h=nm?nm.offsetHeight:0;
      if(!w){{ var t=nm?nm.textContent:""; w=t.length*12+20; h=22; }}
      return {{w:w,h:h,isTop:el.classList.contains("lb-top")}};
    }});
  }}
  if(document.fonts && document.fonts.ready) document.fonts.ready.then(function(){{ measurePins(); render(); }});

  function proj(lat,lng){{
    var cx=mercX(state.lng,state.zoom), cy=mercY(state.lat,state.zoom);
    return {{x:mercX(lng,state.zoom)-cx+W/2, y:mercY(lat,state.zoom)-cy+H/2}};
  }}

  function fitView(list){{
    var la=list.map(function(p){{return p.lat;}}), ln=list.map(function(p){{return p.lng;}});
    var n0=Math.min.apply(null,la), n1=Math.max.apply(null,la);
    var e0=Math.min.apply(null,ln), e1=Math.max.apply(null,ln);
    var lat=(n0+n1)/2, lng=(e0+e1)/2;
    var dprPad=W<640?0.64:0.56;
    var wSpan=Math.max(1, W*dprPad), hSpan=Math.max(1, H*0.54);
    var dx=Math.max(mercX(e1,0)-mercX(e0,0), 0.025);
    var dy=Math.max(mercY(n0,0)-mercY(n1,0), 0.025);
    var z=Math.min(Math.log2(wSpan/dx), Math.log2(hSpan/dy));
    if(list.length<=3 && list[0] && list[0].city==="杭州") z=Math.min(z, 11.4);
    var zoom=Math.max(7.2, Math.min(12.2, z));
    // 桌面端将画面略向右偏，避开左上角信息面板（避免海创园被卡片遮挡）
    if(W>700){{
      var shiftPx=56;
      var cx=mercX(lng,zoom)-shiftPx;
      lng=invMerc(cx,mercY(lat,zoom),zoom).lng;
    }}
    return {{lat:lat, lng:lng, zoom:zoom}};
  }}

  function resize(){{
    W=mapEl.clientWidth||window.innerWidth;
    H=mapEl.clientHeight||window.innerHeight;
    DPR=Math.min(window.devicePixelRatio||1, 2);
    canvas.width=Math.round(W*DPR);
    canvas.height=Math.round(H*DPR);
    canvas.style.width=W+"px";
    canvas.style.height=H+"px";
    measurePins();
    render();
  }}

  /* 平滑曲线绘制：让湖泊、岛屿、海岸线与河流呈手绘古地图弧度 */
  function drawSmoothPoly(coords,fill,stroke,lw,keepEnds){{
    if(coords.length<3)return;
    var p=coords.map(function(pt){{return proj(pt[0],pt[1]);}});
    var n=p.length;
    ctx.beginPath();
    if(keepEnds){{
      ctx.moveTo(p[0].x,p[0].y);
      ctx.lineTo(p[1].x,p[1].y);
      for(var i=1;i<n-2;i++){{
        var mx=(p[i].x+p[i+1].x)/2, my=(p[i].y+p[i+1].y)/2;
        ctx.quadraticCurveTo(p[i].x,p[i].y,mx,my);
      }}
      ctx.lineTo(p[n-1].x,p[n-1].y);
    }} else {{
      var mx0=(p[n-1].x+p[0].x)/2, my0=(p[n-1].y+p[0].y)/2;
      ctx.moveTo(mx0,my0);
      for(var j=0;j<n;j++){{
        var nx=(p[j].x+p[(j+1)%n].x)/2, ny=(p[j].y+p[(j+1)%n].y)/2;
        ctx.quadraticCurveTo(p[j].x,p[j].y,nx,ny);
      }}
    }}
    ctx.closePath();
    if(fill){{ctx.fillStyle=fill; ctx.fill();}}
    if(stroke){{ctx.strokeStyle=stroke; ctx.lineWidth=lw||1; ctx.stroke();}}
  }}
  function drawSmoothLine(coords,stroke,lw,dash){{
    if(coords.length<2)return;
    var p=coords.map(function(pt){{return proj(pt[0],pt[1]);}});
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(p[0].x,p[0].y);
    if(p.length===2){{
      ctx.lineTo(p[1].x,p[1].y);
    }} else {{
      for(var i=1;i<p.length-1;i++){{
        var mx=(p[i].x+p[i+1].x)/2, my=(p[i].y+p[i+1].y)/2;
        ctx.quadraticCurveTo(p[i].x,p[i].y,mx,my);
      }}
      ctx.lineTo(p[p.length-1].x,p[p.length-1].y);
    }}
    if(dash)ctx.setLineDash(dash);
    ctx.strokeStyle=stroke;
    ctx.lineWidth=lw||1;
    ctx.lineCap="round";
    ctx.lineJoin="round";
    ctx.stroke();
    ctx.restore();
  }}

  function drawCompass(col){{
    var x=W-(W<640?36:54), y=(W<640?40:54), r=W<640?18:22;
    ctx.save();
    ctx.translate(x,y);
    ctx.strokeStyle=col;
    ctx.fillStyle=col;
    ctx.lineWidth=1;
    ctx.beginPath(); ctx.arc(0,0,r,0,Math.PI*2); ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(0,-r+3); ctx.lineTo(3.5,0); ctx.lineTo(0,r-3); ctx.lineTo(-3.5,0);
    ctx.closePath();
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(0,-r+3); ctx.lineTo(3.5,0); ctx.lineTo(0,-2); ctx.lineTo(-3.5,0);
    ctx.closePath();
    ctx.fill();
    ctx.font="500 10px 'EB Garamond',Georgia,serif";
    ctx.textAlign="center";
    ctx.textBaseline="bottom";
    ctx.fillText("N",0,-r-4);
    ctx.restore();
  }}

  function updateScale(){{
    if(!scaleBar || !scaleText)return;
    var mpp=156543.03392*Math.cos(state.lat*Math.PI/180)/Math.pow(2,state.zoom);
    var steps=[1,2,5,10,20,50,100];
    var best=steps[0];
    for(var i=0;i<steps.length;i++){{
      var px=steps[i]*1000/mpp;
      if(px>=46 && px<=130){{best=steps[i]; break;}}
      if(px<46)best=steps[i];
    }}
    var width=Math.round(Math.max(40,Math.min(130,best*1000/mpp)));
    scaleBar.style.width=width+"px";
    scaleText.textContent=best+" km";
  }}

  /* 2D 包围盒防重叠（圆形 + 文字标签整体避让）：任意缩放下全部 7 个地点始终可见且零重叠 */
  function separateAll(isOverview){{
    var R=W<640?(isOverview?19:22):(isOverview?21:25);
    var gap=isOverview?25:30;
    var res=pins.map(function(el,idx){{
      var q=proj(+el.dataset.lat,+el.dataset.lng);
      var m=labelSizes[idx]||{{w:80,h:22,isTop:el.classList.contains("lb-top")}};
      var topExt=m.isTop?(gap+m.h):R;
      var botExt=m.isTop?R:(gap+m.h);
      return {{
        el:el, ox:q.x, oy:q.y, x:q.x, y:q.y,
        cyOff:(botExt-topExt)/2,
        hw:Math.max(R+6,m.w/2)+7,
        hh:(topExt+botExt)/2+4
      }};
    }});
    function clamp(it){{
      var minX=it.hw+12, maxX=Math.max(minX,W-it.hw-12);
      var minY=it.hh-it.cyOff+12, maxY=Math.max(minY,H-it.hh-it.cyOff-16);
      if(it.x<minX)it.x=minX; else if(it.x>maxX)it.x=maxX;
      if(it.y<minY)it.y=minY; else if(it.y>maxY)it.y=maxY;
    }}
    for(var it=0;it<44;it++){{
      var hard=it>=28;
      for(var i=0;i<res.length;i++){{
        for(var j=i+1;j<res.length;j++){{
          var a=res[i], b=res[j];
          var acy=a.y+a.cyOff, bcy=b.y+b.cyOff;
          var dx=b.x-a.x, dy=bcy-acy;
          var ox=(a.hw+b.hw)-Math.abs(dx);
          var oy=(a.hh+b.hh)-Math.abs(dy);
          if(ox>0 && oy>0){{
            if(ox<oy){{
              var sx=dx===0?((b.ox>=a.ox)?1:-1):(dx>0?1:-1);
              a.x-=sx*ox*0.5; b.x+=sx*ox*0.5;
            }} else {{
              var sy=dy===0?((b.oy>=a.oy)?1:-1):(dy>0?1:-1);
              a.y-=sy*oy*0.5; b.y+=sy*oy*0.5;
            }}
          }}
        }}
      }}
      if(!hard){{
        for(var k=0;k<res.length;k++){{
          res[k].x+=(res[k].ox-res[k].x)*0.06;
          res[k].y+=(res[k].oy-res[k].y)*0.06;
        }}
      }}
      for(var m=0;m<res.length;m++) clamp(res[m]);
    }}
    return res;
  }}

  function syncTab(city){{
    activeCity=city;
    tabs.forEach(function(t){{t.classList.toggle("is-on",t.dataset.city===city);}});
    var list=city==="all"?PTS:PTS.filter(function(p){{return p.city===city;}});
    var shots=list.reduce(function(a,b){{return a+b.count;}},0);
    if(h1)h1.textContent=city==="all"?("{n_city} 个城市"):city;
    if(meta)meta.textContent=list.length+" 个地点 · "+shots+" 幅照片";
  }}

  function render(){{
    if(!W||!H)return;
    var pal=palette();
    ctx.setTransform(DPR,0,0,DPR,0,0);

    // 1. 棉纸底 / 暗房底
    ctx.fillStyle=pal.land;
    ctx.fillRect(0,0,W,H);

    // 2. 经纬网
    var step=state.zoom<8.5?0.5:(state.zoom<10?0.2:(state.zoom<11.5?0.1:0.05));
    var cx=mercX(state.lng,state.zoom), cy=mercY(state.lat,state.zoom);
    var tl=invMerc(cx-W/2,cy-H/2,state.zoom), br=invMerc(cx+W/2,cy+H/2,state.zoom);
    var latMin=Math.floor(br.lat/step)*step, latMax=Math.ceil(tl.lat/step)*step;
    var lngMin=Math.floor(tl.lng/step)*step, lngMax=Math.ceil(br.lng/step)*step;

    ctx.strokeStyle=pal.grid;
    ctx.lineWidth=1;
    ctx.font="10px ui-monospace,'SFMono-Regular',Consolas,monospace";
    ctx.fillStyle=pal.gridTxt;
    for(var la=latMin;la<=latMax+1e-6;la+=step){{
      var y=proj(la,state.lng).y;
      ctx.beginPath(); ctx.moveTo(0,y); ctx.lineTo(W,y); ctx.stroke();
      if(y>26 && y<H-26){{
        ctx.textAlign="left"; ctx.textBaseline="bottom";
        ctx.fillText(la.toFixed(step<0.1?2:1)+"°N",12,y-3);
      }}
    }}
    for(var ln=lngMin;ln<=lngMax+1e-6;ln+=step){{
      var x=proj(state.lat,ln).x;
      ctx.beginPath(); ctx.moveTo(x,0); ctx.lineTo(x,H); ctx.stroke();
      if(x>46 && x<W-50){{
        ctx.textAlign="left"; ctx.textBaseline="top";
        ctx.fillText(ln.toFixed(step<0.1?2:1)+"°E",x+4,10);
      }}
    }}

    // 3. 海湾与湖泊（平滑曲线轮廓）
    drawSmoothPoly(SEA_BAY, pal.water, pal.coast, 1.1, true);
    drawSmoothPoly(CHONGMING, pal.land, pal.coast, 1.0, false);
    drawSmoothPoly(TAIHU, pal.water, pal.coast, 0.9, false);
    drawSmoothPoly(DIANSHAN, pal.water, pal.coast, 0.7, false);
    drawSmoothPoly(WEST_LAKE, pal.water, pal.coast, 0.95, false);

    // 4. 河流（平滑曲线）
    var rScale=Math.max(1, Math.min(2.6, (state.zoom-7)*0.55));
    drawSmoothLine(QIANTANG, pal.river, 4.5*rScale);
    drawSmoothLine(QIANTANG, pal.coast, 0.7);
    drawSmoothLine(HUANGPU, pal.river, 3.2*rScale);
    drawSmoothLine(HUANGPU, pal.coast, 0.6);
    drawSmoothLine(SUZHOU_CK, pal.river, 1.8*rScale);
    drawSmoothLine(GRAND_CANAL, pal.river, 1.6*rScale);

    // 5. 沪杭细虚线轨迹
    drawSmoothLine(RAIL_HZ_SH, pal.rail, 1.1, [4,6]);

    // 6. 地理标注
    LABELS.forEach(function(lb){{
      if(state.zoom<lb.min || state.zoom>lb.max)return;
      var q=proj(lb.lat,lb.lng);
      if(q.x<-60 || q.x>W+60 || q.y<-30 || q.y>H+30)return;
      ctx.save();
      ctx.font=(lb.italic?"italic ":"")+"400 "+lb.size+"px 'EB Garamond','Noto Serif SC',Georgia,serif";
      ctx.fillStyle=lb.kind==="city"?pal.city:(lb.kind==="water"?pal.waterTxt:pal.sub);
      ctx.textAlign="center"; ctx.textBaseline="middle";
      ctx.fillText(lb.text,q.x,q.y);
      ctx.restore();
    }});

    // 7. 边缘轻微暗角 + 指北针
    var grad=ctx.createRadialGradient(W/2,H/2,Math.min(W,H)*0.32,W/2,H/2,Math.max(W,H)*0.78);
    grad.addColorStop(0,"rgba(0,0,0,0)");
    grad.addColorStop(1,pal.vignette);
    ctx.fillStyle=grad;
    ctx.fillRect(0,0,W,H);
    drawCompass(pal.compass);

    // 8. 所有 7 个地点始终显示，按 2D 包围盒自动避让并画古铜引线
    var isOverview=state.zoom<9.3;
    if(pinsEl && lastOverview!==isOverview){{
      pinsEl.classList.toggle("is-overview",isOverview);
      lastOverview=isOverview;
      measurePins();
    }}
    if(!labelSizes.length) measurePins();
    if(hint)hint.textContent="滚轮缩放 · 拖动浏览 · 点击圆点看照片";

    var pPos=separateAll(isOverview);
    pPos.forEach(function(it){{
      var dist=Math.hypot(it.x-it.ox, it.y-it.oy);
      if(dist>5){{
        ctx.save();
        ctx.strokeStyle=pal.anchor;
        ctx.lineWidth=1;
        ctx.beginPath(); ctx.moveTo(it.ox,it.oy); ctx.lineTo(it.x,it.y); ctx.stroke();
        ctx.fillStyle=pal.anchor;
        ctx.beginPath(); ctx.arc(it.ox,it.oy,2.8,0,Math.PI*2); ctx.fill();
        ctx.restore();
      }}
      it.el.style.display="block";
      it.el.style.left=it.x.toFixed(1)+"px";
      it.el.style.top=it.y.toFixed(1)+"px";
    }});

    updateScale();
  }}

  function flyTo(dest){{
    if(animId)cancelAnimationFrame(animId);
    var s0={{lat:state.lat,lng:state.lng,zoom:state.zoom}};
    var t0=performance.now(), dur=520;
    function stepAnim(now){{
      var k=Math.min(1,(now-t0)/dur);
      var e=1-Math.pow(1-k,3);
      state.lat=s0.lat+(dest.lat-s0.lat)*e;
      state.lng=s0.lng+(dest.lng-s0.lng)*e;
      state.zoom=s0.zoom+(dest.zoom-s0.zoom)*e;
      render();
      if(k<1) animId=requestAnimationFrame(stepAnim); else animId=0;
    }}
    animId=requestAnimationFrame(stepAnim);
  }}

  function setCity(city,instant){{
    syncTab(city);
    var list=city==="all"?PTS:PTS.filter(function(p){{return p.city===city;}});
    var v=fitView(list);
    if(instant){{ state=v; render(); }} else flyTo(v);
  }}

  /* ---------- 交互：拖拽 / 滚轮 / 双击 / 触摸 / 按钮 ---------- */
  var dragging=false, lx=0, ly=0;
  canvas.addEventListener("pointerdown",function(e){{
    if(animId){{cancelAnimationFrame(animId); animId=0;}}
    dragging=true; lx=e.clientX; ly=e.clientY;
    canvas.setPointerCapture(e.pointerId);
    canvas.style.cursor="grabbing";
  }});
  canvas.addEventListener("pointermove",function(e){{
    if(!dragging)return;
    var dx=e.clientX-lx, dy=e.clientY-ly;
    lx=e.clientX; ly=e.clientY;
    var cx=mercX(state.lng,state.zoom)-dx;
    var cy=mercY(state.lat,state.zoom)-dy;
    var next=invMerc(cx,cy,state.zoom);
    state.lat=Math.max(29.3,Math.min(32.1,next.lat));
    state.lng=Math.max(119.2,Math.min(122.6,next.lng));
    render();
  }});
  function endDrag(){{ dragging=false; canvas.style.cursor="grab"; }}
  canvas.addEventListener("pointerup",endDrag);
  canvas.addEventListener("pointercancel",endDrag);

  canvas.addEventListener("wheel",function(e){{
    e.preventDefault();
    if(animId){{cancelAnimationFrame(animId); animId=0;}}
    var rect=canvas.getBoundingClientRect();
    var mx=e.clientX-rect.left, my=e.clientY-rect.top;
    var before=invMerc(mercX(state.lng,state.zoom)+mx-W/2, mercY(state.lat,state.zoom)+my-H/2, state.zoom);
    var nz=Math.max(7.0,Math.min(14.5,state.zoom - e.deltaY*0.0022));
    state.zoom=nz;
    var bx=mercX(before.lng,nz), by=mercY(before.lat,nz);
    var c=invMerc(bx-(mx-W/2), by-(my-H/2), nz);
    state.lat=Math.max(29.3,Math.min(32.1,c.lat));
    state.lng=Math.max(119.2,Math.min(122.6,c.lng));
    if(nz<9.2 && activeCity!=="all") syncTab("all");
    render();
  }},{{passive:false}});

  canvas.addEventListener("dblclick",function(){{
    flyTo({{lat:state.lat,lng:state.lng,zoom:Math.min(14.5,state.zoom+1.2)}});
  }});

  tabs.forEach(function(t){{t.addEventListener("click",function(){{setCity(t.dataset.city);}});}});
  var zIn=document.getElementById("z-in"), zOut=document.getElementById("z-out"), zAll=document.getElementById("z-all");
  if(zIn)zIn.addEventListener("click",function(){{flyTo({{lat:state.lat,lng:state.lng,zoom:Math.min(14.5,state.zoom+1)}});}});
  if(zOut)zOut.addEventListener("click",function(){{
    var nz=Math.max(7.0,state.zoom-1);
    if(nz<9.2 && activeCity!=="all") syncTab("all");
    flyTo({{lat:state.lat,lng:state.lng,zoom:nz}});
  }});
  if(zAll)zAll.addEventListener("click",function(){{setCity("all");}});

  // 主题切换（纸本 / 暗房 / 自动）实时重绘底图
  if(window.MutationObserver){{
    new MutationObserver(render).observe(document.documentElement,{{attributes:true,attributeFilter:["data-theme","class"]}});
  }}
  if(window.matchMedia){{
    var mq=window.matchMedia("(prefers-color-scheme: dark)");
    if(mq.addEventListener) mq.addEventListener("change",render);
  }}

  window.addEventListener("resize",resize);
  resize();
  setCity("all",true);
}})();
</script>"""

    body += f"""<main class="map-main">
  {map_canvas_html}
  <div id="pins">
{pin_html}
  </div>
  <div class="map-panel">
    <p class="map-kicker">{head_kick}</p>
    <h1 id="map-title">{esc(head_text)}</h1>
    <p class="map-meta" id="map-meta">{len(pts)} 个地点 · {n_shot} 幅照片</p>
    <div class="map-tabs">
      {"".join(tabs_html)}
    </div>
  </div>
  <div class="map-scale" aria-hidden="true">
    <span id="scale-bar"></span>
    <span id="scale-text">20 km</span>
  </div>
  <div class="map-zoom">
    <button type="button" id="z-in" aria-label="放大">+</button>
    <button type="button" id="z-out" aria-label="缩小">−</button>
    <button type="button" id="z-all" class="z-all">全览</button>
  </div>
  <div class="map-hint" id="map-hint">滚轮缩放 · 拖动浏览 · 点击圆点看照片</div>
</main>
{engine_js}
<script src="assets/app.js" defer></script>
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
        "个地点", "个城市", "张照片", "幅照片", "看全部照片", "年", "月", "日", "摄影", "城市",
        "足迹", "全部", "全览", "处", "放大", "缩小", "点击城市圆点展开", "滚轮缩放",
        "拖动浏览", "点击照片圆点进入", "老妈", "恋",
        "西西弗书店", "滨江天街", "滨江宝龙", "海创园", "钱塘江", "黄浦江",
        "西湖", "太湖", "杭州湾", "苏州河", "崇明岛", "东海", "嘉兴", "苏州",
        "杭州", "上海", "滨江区", "余杭", "仓前", "西湖区", "徐汇", "衡复",
        "浦东", "嘉定", "奉贤",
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
