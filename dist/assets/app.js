/* photo-portfolio / app.js —— 无依赖，约 2KB */
(function () {
  'use strict';
  var doc = document;

  /* ---- 图片淡入 + LQIP 模糊层移除 ---- */
  function ready(frame, img) {
    img.classList.add('ok');
    frame.classList.add('done');
    frame.style.backgroundImage = 'none';
  }

  var imgs = [].slice.call(doc.querySelectorAll('.frame img'));
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (!e.isIntersecting) return;
        var fig = e.target.closest('.shot') || e.target.closest('.card');
        if (fig) fig.classList.add('is-in');
        io.unobserve(e.target);
      });
    }, { rootMargin: '400px 0px' });
    imgs.forEach(function (i) { io.observe(i); });
  } else {
    [].forEach.call(doc.querySelectorAll('.shot,.card'), function (f) { f.classList.add('is-in'); });
  }

  imgs.forEach(function (img) {
    var frame = img.parentElement;
    if (img.complete && img.naturalWidth) ready(frame, img);
    else {
      img.addEventListener('load', function () { ready(frame, img); }, { once: true });
      img.addEventListener('error', function () { frame.style.backgroundImage = 'none'; }, { once: true });
    }
  });

  /* ---- 灯箱 ---- */
  var lb = doc.createElement('div');
  lb.className = 'lb';
  lb.innerHTML = '<button class="x" type="button">关闭 ESC</button>'
    + '<button class="lb-prev" type="button" aria-label="上一张">←</button>'
    + '<img alt="">'
    + '<button class="lb-next" type="button" aria-label="下一张">→</button>'
    + '<div class="bar"></div>';
  doc.body.appendChild(lb);

  var lbImg = lb.querySelector('img');
  var lbBar = lb.querySelector('.bar');
  var shots = [].slice.call(doc.querySelectorAll('.shot'));
  var cur = -1;

  function show(i) {
    if (i < 0 || i >= shots.length) return;
    cur = i;
    var f = shots[i];
    var im = f.querySelector('img');
    var full = f.getAttribute('data-full') || im.currentSrc || im.src;
    lbImg.src = full;
    lbImg.alt = im.alt || '';
    lbBar.textContent = (i + 1) + ' / ' + shots.length + '   ' + (f.getAttribute('data-exif') || '');
    lb.classList.add('on');
    doc.body.style.overflow = 'hidden';
  }
  function hide() {
    lb.classList.remove('on');
    lbImg.removeAttribute('src');
    doc.body.style.overflow = '';
    cur = -1;
  }
  doc.addEventListener('click', function (e) {
    var frame = e.target.closest && e.target.closest('.frame');
    if (frame && shots.length) {
      var idx = shots.indexOf(frame.closest('.shot'));
      if (idx > -1) { show(idx); return; }
    }
    if (e.target === lb) hide();
  });
  lb.querySelector('.x').addEventListener('click', hide);
  lb.querySelector('.lb-prev').addEventListener('click', function (e) { e.stopPropagation(); show(cur - 1); });
  lb.querySelector('.lb-next').addEventListener('click', function (e) { e.stopPropagation(); show(cur + 1); });

  /* 手机左右滑动翻图 */
  var tx = 0, ty = 0;
  lb.addEventListener('touchstart', function (e) {
    if (e.touches.length === 1) { tx = e.touches[0].clientX; ty = e.touches[0].clientY; }
  }, { passive: true });
  lb.addEventListener('touchend', function (e) {
    if (!tx) return;
    var dx = e.changedTouches[0].clientX - tx, dy = e.changedTouches[0].clientY - ty;
    tx = 0;
    if (Math.abs(dx) > 48 && Math.abs(dx) > Math.abs(dy)) {
      if (dx < 0) show(cur + 1); else show(cur - 1);
    }
  }, { passive: true });

  doc.addEventListener('keydown', function (e) {
    var k = e.key;
    if (k === 'Escape') { hide(); doc.body.classList.remove('nav-open'); return; }
    var nav = doc.querySelector('.pager');
    if (lb.classList.contains('on')) {
      if (k === 'ArrowRight') show(cur + 1);
      if (k === 'ArrowLeft') show(cur - 1);
    } else if (nav) {
      var nx = nav.querySelector('a.next'), pv = nav.querySelector('a.prev');
      if (k === 'ArrowRight' && nx) location.href = nx.href;
      if (k === 'ArrowLeft' && pv) location.href = pv.href;
    }
  });

  /* ---- 移动端目录 ---- */
  var tg = doc.querySelector('.nav-toggle');
  if (tg) tg.addEventListener('click', function () {
    doc.body.classList.toggle('nav-open');
    tg.setAttribute('aria-expanded', doc.body.classList.contains('nav-open') ? 'true' : 'false');
  });
  [].forEach.call(doc.querySelectorAll('.rail-list a'), function (a) {
    a.addEventListener('click', function () { doc.body.classList.remove('nav-open'); });
  });

  /* ---- 侧栏当前项滚入视野 ---- */
  var act = doc.querySelector('.rail-list a[aria-current="page"]');
  var list = doc.querySelector('.rail-list');
  if (act && list) {
    var r = act.getBoundingClientRect(), lr = list.getBoundingClientRect();
    if (r.top < lr.top + 40 || r.bottom > lr.bottom - 40) {
      list.scrollTop = act.offsetTop - list.clientHeight / 2;
    }
  }

  /* ---- 预取相邻系列页 ---- */
  var pg = doc.querySelector('.pager');
  if (pg) [].forEach.call(pg.querySelectorAll('a'), function (a) {
    var l = doc.createElement('link');
    l.rel = 'prefetch'; l.href = a.href; doc.head.appendChild(l);
  });
})();

/* ---- 从地图点进来的片区筛选 ---- */
(function () {
  var m = location.search.match(/[?&]p=(\d+)/);
  if (!m) return;
  var idx = m[1];
  var info = (window.PLACE_INFO || [])[+m[1]];
  if (!info) return;
  var figs = [].slice.call(document.querySelectorAll('.shot'));
  var keep = figs.filter(function (f) { return f.getAttribute('data-place') === idx; });
  if (!keep.length) return;
  figs.forEach(function (f) {
    if (f.getAttribute('data-place') !== idx) f.parentNode.removeChild(f);
  });
  keep.forEach(function (f, i) {
    var sp = f.querySelector('figcaption span');
    if (sp) sp.textContent = ('0' + (i + 1)).slice(-2) + ' / ' + ('0' + keep.length).slice(-2);
  });

  var head = document.querySelector('.head');
  if (head) {
    var m0 = head.querySelector('.meta');
    if (m0) m0.textContent = keep.length + ' 张 · ' + info.name + (window.PLACE_DATE ? ' · ' + window.PLACE_DATE : '');
    var p = document.createElement('p');
    p.className = 'meta place-note';
    p.innerHTML = '<a href="' + location.pathname + '">← 看全部照片</a>';
    head.appendChild(p);
  }
  var n = document.querySelectorAll('.rail-foot');
  if (n.length) n[0].textContent = info.name;
})();

/* ---- 两列瀑布流：保持文件顺序，按列高自动填充，避免横竖混排留白 ---- */
(function () {
  var wrap = document.querySelector('.shots');
  if (!wrap) return;
  var GAP_X = 56, GAP_Y = 52;

  function reset() {
    wrap.classList.remove('masonry');
    wrap.style.height = '';
    [].forEach.call(wrap.querySelectorAll('.shot'), function (s) {
      s.style.width = s.style.left = s.style.top = '';
    });
  }

  function layout() {
    var shots = [].slice.call(wrap.querySelectorAll('.shot'));
    if (!shots.length) return;
    if (window.innerWidth <= 860) { reset(); return; }
    wrap.classList.add('masonry');
    var W = wrap.clientWidth;
    var colW = Math.floor((W - GAP_X) / 2);
    var h = [0, 0];
    shots.forEach(function (s) {
      var i = h[0] <= h[1] ? 0 : 1;
      s.style.width = colW + 'px';
      s.style.left = Math.round(i * (colW + GAP_X)) + 'px';
      s.style.top = Math.round(h[i]) + 'px';
      h[i] += s.offsetHeight + GAP_Y;
    });
    wrap.style.height = (Math.max(h[0], h[1]) - GAP_Y) + 'px';
  }

  window.__pfLayout = layout;
  layout();
  window.addEventListener('load', function () { layout(); setTimeout(layout, 250); });
  var t;
  window.addEventListener('resize', function () {
    clearTimeout(t);
    t = setTimeout(layout, 160);
  });
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(layout);
})();

/* ---- 界面设置：底色 / 图注 ---- */
(function () {
  var toggle = document.querySelector('.set-toggle');
  var panel = document.querySelector('.set-panel');
  if (!toggle || !panel) return;
  var root = document.documentElement;

  function mark(setName, val) {
    [].forEach.call(panel.querySelectorAll('[data-set="' + setName + '"] button'), function (b) {
      b.setAttribute('aria-pressed', b.dataset.v === val ? 'true' : 'false');
    });
  }

  function curTheme() {
    if (root.classList.contains('theme-auto')) return 'auto';
    return root.getAttribute('data-theme') === 'light' ? 'light' : 'dark';
  }
  mark('theme', curTheme());
  mark('cap', root.classList.contains('no-cap') ? 'off' : 'on');

  toggle.addEventListener('click', function (e) {
    e.stopPropagation();
    var open = panel.hidden;
    panel.hidden = !open;
    toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
  });

  panel.addEventListener('click', function (e) {
    var b = e.target.closest('button[data-v]');
    if (!b) return;
    var setName = b.parentNode.dataset.set, v = b.dataset.v;
    if (setName === 'theme') {
      if (v === 'auto') {
        root.classList.add('theme-auto');
        root.removeAttribute('data-theme');
      } else {
        root.classList.remove('theme-auto');
        root.setAttribute('data-theme', v);
      }
      try { localStorage.setItem('pf-theme', v); } catch (err) {}
      mark('theme', v);
    } else {
      root.classList.toggle('no-cap', v === 'off');
      try { localStorage.setItem('pf-cap', v); } catch (err) {}
      mark('cap', v);
    }
    if (window.__pfLayout) window.__pfLayout();
  });

  document.addEventListener('click', function (e) {
    if (!panel.hidden && !panel.contains(e.target) && e.target !== toggle) {
      panel.hidden = true;
      toggle.setAttribute('aria-expanded', 'false');
    }
  });
})();
