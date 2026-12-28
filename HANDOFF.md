# 摄影作品集 · 交接说明

> 写给下一个接手改版的人（或 AI）。先读这一页，再动代码。

## 一、路径

| 东西 | 路径 |
|---|---|
| 项目根目录 | `D:\Works\photo-portfolio` |
| **构建产物（看这个）** | `D:\Works\photo-portfolio\dist` |
| 首页 | `dist\index.html` |
| 系列页 | `dist\series\<slug>.html`（`shanghai` / `haichuang` / `mama` / `shuibuxing`） |
| 地图页 | `dist\map.html` |
| 关于页 | `dist\about.html` |
| 样式（**改样式改这里**） | `assets\style.css` |
| 脚本 | `assets\app.js` |
| 页面模板与生成逻辑 | `build.py` |
| 站点配置 | `site.json` |
| 原始照片与数据 | `photos\<系列>\`（`meta.json`、`story.json`、编号 jpg） |

## 二、怎么构建

```bash
cd D:\Works\photo-portfolio
python build.py
```

依赖：Python 3、Pillow、fonttools（`pip install pillow fonttools`）。
改完 `assets/style.css` 或 `build.py` 后必须重新构建，`dist\` 才会更新。

本地预览：

```bash
cd D:\Works\photo-portfolio\dist
python -m http.server 8769 --bind 127.0.0.1
# 浏览器打开 http://127.0.0.1:8769/
```

> 注意：`dist\` 是生成物，**不要直接改 `dist` 里的 HTML/CSS**，下次构建会被覆盖。要改就改 `assets\style.css`（样式）和 `build.py`（结构与模板）。

## 三、页面与结构

```
首页 index.html        左侧固定索引栏 + 右侧系列卡片网格（每卡：封面 / 名称 / 张数·年份）
系列页 series/x.html   左栏 + 标题区 + 两列瀑布流图片（按文件顺序）+ 图注 + 故事（可选）+ 上下组翻页
地图 map.html          左栏 + 腾讯地图（底图去色成米白）+ 圆形照片标记（DOM 层，保持彩色）
关于 about.html        中英对照简介 + 器材 + 联系 + 统计
```

三个系列（按日期倒序）：

| slug | 标题 | 张数 | 主题 | 说明 |
|---|---|---|---|---|
| `mama` | 妈妈 | 25 | 深色 | 书店里的人像，2026-12-26 |
| `shuibuxing` | 睡不醒的练胖子 | 51 | 浅色 | 西西弗书店人像，2026-12-16 |
| `haichuang` | 简青旭 | 34 | 浅色 | 海创园银杏，2026-12-06，地图有「海创园」 |
| `shanghai` | 上海 | 53 | 深色 | 4 个地点（武康路 / 外滩 / 同济 / 华理），地图 4 个点 |

左侧索引：HIRO / 摄影 → 地图 关于 → 系列（妈妈 / 睡不醒的练胖子 / 简青旭 / 上海）→ 设置 ⚙ → 共 4 组。

## 四、关键设定（改版时别踩）

- **图片宽度**：每张原图自动生成 480 / 960 / 1920 三档 WebP，HTML 用 `srcset` + `sizes` 选图。首页卡片的 `sizes` 特别容易写小导致模糊，改布局时同步改 `build.py` 里 `page_index()` 的 `sizes`。
- **两列瀑布流**：`app.js` 里 `layout()` 用绝对定位按列高填充，保持文件顺序。≤860px 退回单列。脚本失效时退回普通 grid（会有留白）。
- **主题**：`html[data-theme="dark|light"]` 定义在 `style.css` 顶部；「自动」= `html.theme-auto` + `prefers-color-scheme`。选择存 `localStorage`（`pf-theme` / `pf-cap`）。
- **设置面板**：左栏底部「设置 ⚙」，底色三档 + 图注显示/隐藏；移动端隐藏（桌面功能）。
- **图注**：`01 / 25   91mm · f/14 · 1/800 · ISO 64000`，参数来自 `meta.json` 的 `exif` 字段（按文件名）或原图 EXIF。
- **中文字体**：`build.py` 用 fontTools 按全站实际用字把思源宋体裁成 `cjk-<hash>.woff2` 自动子集，新文案会自动进子集。**换文案后一定要重新 build**，否则新字会回落系统字体。
- **地图**：腾讯地图 GL JS，本地预览走 WorkBuddy 代理，**线上必须填 `site.json` 的 `map_key`**（lbs.qq.com，Web端 JS API GL），否则线上只有圆点没有底图。合规上只允许腾讯/高德/百度/天地图，不要换 Mapbox/OSM。
- **分享图**：`dist/og.jpg`、`og-<slug>.jpg` 由 `make_og()` 生成，1200×630。
- **故事**：`photos\<系列>\story.json`，有内容就渲染在照片之后，不隐藏、不加密。

## 五、设计规范（供改版参考）

- 字体：衬线 = EB Garamond + 思源宋体（标题、正文、导语）；等宽 = 系统 mono（图注、日期、参数）
- 字号：品牌 19px、系列项 14px、图注 12px、导语 16–18px、系列大标题 clamp(27–40px)
- 间距：左栏宽 216px（`--rail`）；内容区 `--max: clamp(680px,70vw,1060px)` 居中；两列列间距 `clamp(44px,5.4vw,100px)`，行距 `clamp(40px,4.2vw,68px)`
- 配色：深色底 `#0b0a09` / 字 `#e2dcd1`；浅色底 `#f3f0e9` / 字 `#16140f`
- 系列页头没有「导语」的系列（如 `mama`）不显示导语行，正常

## 六、可以继续做的

1. **地图两级聚合**：现在上海 4 个点和杭州 1 个点同框，外滩与武康路重叠。可做城市级聚合（点城市再展开）。
2. **妈妈这组没上地图**（没有地点信息），如果要加，在 `photos\mama\meta.json` 里加 `city` 和 `places`。
3. **导语与故事**：`mama` 和 `haichuang` 的 `story.json` 还是占位（带「（待你补）」），等本人补写。
4. 线上发布：`site.json` 填 `map_key` 后用发布工具部署 `dist\`。
