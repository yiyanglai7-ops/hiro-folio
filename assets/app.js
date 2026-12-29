/* ===========================================================
   Hiro Folio — app.js
   无依赖原生交互引擎：
   - 智能浮动刊头 / 圆形涟漪主题切换 / 机械快门音效（默认静音）
   - 5 幅错落展厅轮播 / 分类滑轨 + 精选印样墙洗牌
   - 系列页三模式切换（双栏画册 / 三栏印样 / 底片索引）+ 瀑布流
   - FLIP 共享元素影院级灯箱（渐进高清 / 3s 沉浸隐去 / 手势翻图）
   - 卷入显影 & 光学仪表盘笔画绘制观察器
   =========================================================== */
(function () {
  'use strict';
  var doc = document;
  var root = doc.documentElement;
  var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var ease = 'cubic-bezier(.22,.76,.18,1)';

  /* ---------- 1. 输入设备检测（区分鼠标悬停与触屏） ---------- */
  function trackInput(e) { root.classList.toggle('mouse', e.pointerType === 'mouse'); }
  ['pointerover', 'pointerdown', 'pointermove'].forEach(function (t) {
    doc.addEventListener(t, trackInput, { capture: true, passive: true });
  });

  /* ---------- 2. 图片加载完毕淡出 LQIP ---------- */
  function markImgReady(img) {
    img.classList.add('ok');
    var frame = img.closest('.frame');
    if (frame) {
      frame.classList.add('done');
      frame.style.backgroundImage = 'none';
    }
  }
  doc.addEventListener('load', function (e) {
    if (e.target && e.target.tagName === 'IMG') markImgReady(e.target);
  }, true);
  [].forEach.call(doc.querySelectorAll('.frame img'), function (img) {
    if (img.complete && img.naturalWidth) markImgReady(img);
    else img.addEventListener('error', function () {
      var f = img.closest('.frame');
      if (f) f.style.backgroundImage = 'none';
    }, { once: true });
  });

  /* ---------- 3. 机械快门 & 光圈棘轮音效 + 跨页自动背景音乐（默认开启，68% 音量） ---------- */
  var HiroSound = (function () {
    var DEFAULT_VOL = 0.68;
    var ctx = null;
    var enabled = true;
    var vol = DEFAULT_VOL;
    var lastVol = DEFAULT_VOL;
    var pendingOpeningClick = false;
    var bgm = null;
    var bgmRampId = 0;
    var lastSavedAt = 0;
    var bgmNeedsGesture = false;
    try {
      var savedVol = parseFloat(localStorage.getItem('hiro-vol'));
      if (isFinite(savedVol) && savedVol >= 0 && savedVol <= 1) {
        vol = savedVol;
        if (vol > 0.02) lastVol = vol;
      }
      if (localStorage.getItem('hiro-sound') === 'off' || vol <= 0) enabled = false;
    } catch (e) {}

    function sGain(base) {
      return base * (0.35 + 0.65 * Math.max(0, Math.min(1, vol)));
    }

    function ensure() {
      if (!enabled) return null;
      var AC = window.AudioContext || window.webkitAudioContext;
      if (!AC) return null;
      if (!ctx) ctx = new AC();
      if (ctx.state === 'suspended') ctx.resume().catch(function () {});
      return ctx;
    }
    function noiseBurst(c, start, dur, freq, q, gain) {
      var len = Math.max(1, Math.floor(c.sampleRate * dur));
      var buf = c.createBuffer(1, len, c.sampleRate);
      var data = buf.getChannelData(0);
      for (var i = 0; i < len; i++) {
        data[i] = (Math.random() * 2 - 1) * Math.exp(-i / (len * 0.24));
      }
      var src = c.createBufferSource();
      src.buffer = buf;
      var flt = c.createBiquadFilter();
      flt.type = 'bandpass';
      flt.frequency.value = freq;
      flt.Q.value = q;
      var g = c.createGain();
      g.gain.setValueAtTime(gain, start);
      g.gain.exponentialRampToValueAtTime(0.0001, start + dur);
      src.connect(flt); flt.connect(g); g.connect(c.destination);
      src.start(start);
    }
    function thump(c, start, f0, f1, dur, gain) {
      var osc = c.createOscillator();
      var g = c.createGain();
      osc.type = 'triangle';
      osc.frequency.setValueAtTime(f0, start);
      osc.frequency.exponentialRampToValueAtTime(f1, start + dur);
      g.gain.setValueAtTime(gain, start);
      g.gain.exponentialRampToValueAtTime(0.0001, start + dur);
      osc.connect(g); g.connect(c.destination);
      osc.start(start); osc.stop(start + dur + 0.01);
    }

    /* 背景音乐跨页续播（仅在 window.HIRO_BGM 存在时启用） */
    function saveBgmTime() {
      if (!bgm) return;
      try { sessionStorage.setItem('hiro-bgm-time', String(bgm.currentTime || 0)); } catch (e) {}
    }
    function rampVolume(target, ms) {
      if (!bgm) return;
      if (bgmRampId) clearInterval(bgmRampId);
      var startVol = bgm.volume;
      var t0 = performance.now();
      bgmRampId = setInterval(function () {
        var k = Math.min(1, (performance.now() - t0) / ms);
        bgm.volume = Math.max(0, Math.min(1, startVol + (target - startVol) * k));
        if (k >= 1) { clearInterval(bgmRampId); bgmRampId = 0; }
      }, 24);
    }
    function syncBgm() {
      if (!bgm) return;
      if (enabled && vol > 0) {
        if (bgm.paused) {
          bgm.volume = Math.min(0.10, vol * 0.2);
          var p = bgm.play();
          if (p && typeof p.then === 'function') {
            p.then(function () {
              bgmNeedsGesture = false;
              rampVolume(vol, 480);
            }).catch(function (err) {
              if (err && err.name === 'NotAllowedError') bgmNeedsGesture = true;
            });
          } else {
            rampVolume(vol, 480);
          }
        }
      } else {
        if (bgmRampId) { clearInterval(bgmRampId); bgmRampId = 0; }
        bgm.pause();
      }
    }
    if (window.HIRO_BGM) {
      try {
        bgm = new Audio(window.HIRO_BGM);
        bgm.loop = true;
        bgm.preload = 'auto';
        bgm.volume = vol;
        bgm.addEventListener('loadedmetadata', function () {
          try {
            var saved = parseFloat(sessionStorage.getItem('hiro-bgm-time') || '0');
            if (saved > 0 && isFinite(bgm.duration) && saved < bgm.duration - 1) {
              bgm.currentTime = saved;
            }
          } catch (e) {}
        });
        bgm.addEventListener('timeupdate', function () {
          var now = Date.now();
          if (now - lastSavedAt > 1000) { lastSavedAt = now; saveBgmTime(); }
        });
        window.addEventListener('pagehide', saveBgmTime);
        syncBgm();
      } catch (e) { bgm = null; }
    }

    var api = {
      isOn: function () { return enabled && vol > 0; },
      getVolume: function () { return vol; },
      setVolume: function (nextVol) {
        var nv = Math.max(0, Math.min(1, isFinite(nextVol) ? nextVol : DEFAULT_VOL));
        vol = nv;
        try { localStorage.setItem('hiro-vol', nv.toFixed(2)); } catch (e) {}
        if (nv > 0) {
          lastVol = nv;
          if (!enabled) {
            enabled = true;
            try { localStorage.setItem('hiro-sound', 'on'); } catch (e) {}
          }
        } else {
          enabled = false;
          try { localStorage.setItem('hiro-sound', 'off'); } catch (e) {}
        }
        if (bgmRampId) { clearInterval(bgmRampId); bgmRampId = 0; }
        if (bgm) {
          bgm.volume = nv;
          syncBgm();
        }
        return vol;
      },
      toggle: function () {
        enabled = !(enabled && vol > 0);
        if (enabled && vol <= 0.01) {
          vol = lastVol > 0.05 ? lastVol : DEFAULT_VOL;
          try { localStorage.setItem('hiro-vol', vol.toFixed(2)); } catch (e) {}
        }
        try { localStorage.setItem('hiro-sound', enabled ? 'on' : 'off'); } catch (e) {}
        syncBgm();
        if (enabled) this.tick();
        return enabled;
      },
      shutter: function () {
        var c = ensure(); if (!c) return;
        var t = c.currentTime;
        noiseBurst(c, t, 0.028, 2200, 1.4, sGain(0.09));
        thump(c, t, 150, 52, 0.042, sGain(0.09));
        noiseBurst(c, t + 0.038, 0.022, 1600, 1.6, sGain(0.06));
      },
      tick: function () {
        var c = ensure(); if (!c) return;
        noiseBurst(c, c.currentTime, 0.014, 3400, 2.5, sGain(0.05));
      },
      opening: function () {
        var c = ensure(); if (!c) return function () {};
        if (c.state === 'suspended') {
          pendingOpeningClick = true;
        }
        var cancelled = false;
        var timers = [];
        var ticks = [0.04, 0.13, 0.23, 0.35, 0.50, 0.69, 0.92];
        ticks.forEach(function (off) {
          timers.push(setTimeout(function () {
            if (cancelled || !enabled || !ctx || ctx.state !== 'running') return;
            noiseBurst(ctx, ctx.currentTime, 0.014, 3200, 2.6, sGain(0.055));
          }, Math.round(off * 1000)));
        });
        timers.push(setTimeout(function () {
          if (cancelled || !enabled || !ctx || ctx.state !== 'running') return;
          api.shutter();
        }, 1200));
        return function cancel() {
          cancelled = true;
          timers.forEach(clearTimeout);
        };
      },
      unlock: function () {
        if (!enabled) return;
        if (ctx && ctx.state === 'suspended') {
          ctx.resume().then(function () {
            if (pendingOpeningClick) {
              pendingOpeningClick = false;
              api.shutter();
            }
          }).catch(function () {});
        } else if (pendingOpeningClick) {
          pendingOpeningClick = false;
          api.shutter();
        }
        if (bgm && (bgm.paused || bgmNeedsGesture)) syncBgm();
      }
    };
    window.HiroBGM = { sync: syncBgm };

    /* 首次用户交互解锁自动播放（音频上下文 + 背景音乐） */
    function onFirstGesture() {
      api.unlock();
      if ((!bgm || !bgm.paused) && (!ctx || ctx.state === 'running')) {
        ['pointerdown', 'touchstart', 'keydown', 'click'].forEach(function (t) {
          doc.removeEventListener(t, onFirstGesture, true);
        });
      }
    }
    ['pointerdown', 'touchstart', 'keydown', 'click'].forEach(function (t) {
      doc.addEventListener(t, onFirstGesture, { capture: true, passive: true });
    });

    return api;
  })();
  window.HiroSound = HiroSound;

  var soundWrap = doc.querySelector('.sound-wrap');
  var soundBtn = doc.querySelector('.sound-btn');
  var soundPop = doc.querySelector('.sound-pop');
  var soundRange = doc.querySelector('.sound-range');
  var soundPct = doc.querySelector('.sound-pct');
  var soundMuteBtn = doc.querySelector('.sound-mute-btn');
  var volBtn = doc.querySelector('.vol-btn');
  var volPop = doc.querySelector('.vol-pop');
  var soundCloseTimer = 0;

  function syncSoundUI() {
    var on = HiroSound.isOn();
    var pct = on ? Math.round(HiroSound.getVolume() * 100) : 0;
    if (soundBtn) soundBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
    if (soundMuteBtn) {
      soundMuteBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      soundMuteBtn.textContent = on ? '开' : '关';
    }
    if (soundRange) {
      soundRange.value = String(pct);
      soundRange.style.setProperty('--pct', pct + '%');
    }
    if (soundPct) soundPct.textContent = on ? (pct + '%') : '静音';
  }
  function setSoundPop(open) {
    if (!soundPop || !soundBtn) return;
    clearTimeout(soundCloseTimer);
    if (open && volPop && !volPop.hidden) {
      volPop.hidden = true;
      if (volBtn) volBtn.setAttribute('aria-expanded', 'false');
    }
    soundPop.hidden = !open;
    soundBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }
  if (soundBtn) {
    syncSoundUI();
    soundBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (root.classList.contains('mouse')) {
        HiroSound.toggle();
        syncSoundUI();
        setSoundPop(true);
      } else {
        setSoundPop(soundPop ? soundPop.hidden : false);
      }
    });
  }
  if (soundMuteBtn) {
    soundMuteBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      HiroSound.toggle();
      syncSoundUI();
    });
  }
  if (soundRange) {
    soundRange.addEventListener('input', function () {
      HiroSound.setVolume(Number(soundRange.value) / 100);
      syncSoundUI();
    });
  }
  if (soundWrap && soundPop) {
    soundWrap.addEventListener('pointerenter', function (e) {
      if (e.pointerType === 'mouse') setSoundPop(true);
    });
    soundWrap.addEventListener('pointerleave', function (e) {
      if (e.pointerType !== 'mouse') return;
      clearTimeout(soundCloseTimer);
      soundCloseTimer = setTimeout(function () {
        if (!soundPop.contains(doc.activeElement)) setSoundPop(false);
      }, 180);
    });
    doc.addEventListener('click', function (e) {
      if (!soundPop.hidden && !soundWrap.contains(e.target)) setSoundPop(false);
    });
    doc.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !soundPop.hidden) setSoundPop(false);
    });
  }

  /* ---------- 4. 圆形涟漪主题切换 ---------- */
  var themeBtn = doc.querySelector('.theme-btn');
  if (themeBtn) {
    var initDark = root.getAttribute('data-theme') === 'dark' ||
      (root.classList.contains('theme-auto') && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
    themeBtn.setAttribute('aria-pressed', initDark ? 'true' : 'false');
    themeBtn.addEventListener('click', function () {
      HiroSound.tick();
      var curIsDark = root.getAttribute('data-theme') === 'dark' ||
        (root.classList.contains('theme-auto') && window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
      var next = curIsDark ? 'light' : 'dark';
      function apply() {
        root.classList.remove('theme-auto');
        root.setAttribute('data-theme', next);
        try { localStorage.setItem('hiro-theme', next); } catch (e) {}
        var meta = doc.querySelector('meta[name="theme-color"]');
        if (meta) meta.content = next === 'dark' ? '#13110e' : '#f5efe4';
        themeBtn.setAttribute('aria-pressed', next === 'dark' ? 'true' : 'false');
      }
      if (reduced || !doc.startViewTransition || root.classList.contains('theme-wave')) {
        apply(); return;
      }
      var box = themeBtn.getBoundingClientRect();
      var x = box.left + box.width / 2, y = box.top + box.height / 2;
      var r = Math.ceil(Math.hypot(Math.max(x, window.innerWidth - x), Math.max(y, window.innerHeight - y)));
      root.style.setProperty('--wave-x', x + 'px');
      root.style.setProperty('--wave-y', y + 'px');
      root.style.setProperty('--wave-r', r + 'px');
      root.classList.add('theme-wave');
      var vt = doc.startViewTransition(apply);
      vt.finished.then(clean, clean);
      function clean() {
        root.classList.remove('theme-wave');
        root.style.removeProperty('--wave-x');
        root.style.removeProperty('--wave-y');
        root.style.removeProperty('--wave-r');
      }
    });
  }

  /* ---------- 5. 卷目快捷菜单 + 重播开场 ---------- */
  if (volBtn && volPop) {
    volBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      var open = volPop.hidden;
      if (open) setSoundPop(false);
      volPop.hidden = !open;
      volBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
      HiroSound.tick();
    });
    doc.addEventListener('click', function (e) {
      if (!volPop.hidden && !volPop.contains(e.target) && e.target !== volBtn) {
        volPop.hidden = true;
        volBtn.setAttribute('aria-expanded', 'false');
      }
    });
    doc.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && !volPop.hidden) {
        volPop.hidden = true;
        volBtn.setAttribute('aria-expanded', 'false');
      }
    });
  }
  doc.addEventListener('click', function (e) {
    var rp = e.target.closest && e.target.closest('[data-replay-opening]');
    if (rp && typeof window.playHiroOpening === 'function') {
      e.preventDefault();
      window.playHiroOpening(true);
    }
    var jm = e.target.closest && e.target.closest('[data-jump]');
    if (jm) {
      var target = doc.getElementById(jm.getAttribute('data-jump'));
      if (target) target.scrollIntoView({ behavior: reduced ? 'instant' : 'smooth', block: 'start' });
    }
  });

  /* ---------- 6. 智能浮动刊头 & 返回顶部 & 纤细滚动条 ---------- */
  var head = doc.querySelector('.site-head');
  var photoTop = doc.querySelector('.photo-top');
  var prevY = 0, travel = 0, sFrame = 0;
  function onScroll() {
    sFrame = 0;
    var y = Math.max(0, window.scrollY || 0);
    var delta = y - prevY;
    prevY = y;
    travel = (Math.sign(delta) === Math.sign(travel) || !delta) ? travel + delta : delta;
    if (head) {
      var compact = y > head.offsetHeight;
      head.classList.toggle('raised', y > 4);
      head.classList.toggle('compact', compact);
      if (!compact || travel <= -14) head.classList.remove('away');
      else if (travel >= 38) head.classList.add('away');
    }
    if (photoTop) {
      if (y < Math.max(220, window.innerHeight * 0.4) || travel >= 14) photoTop.classList.remove('shown');
      else if (travel <= -12) photoTop.classList.add('shown');
    }
  }
  window.addEventListener('scroll', function () {
    if (!sFrame) sFrame = requestAnimationFrame(onScroll);
  }, { passive: true });
  doc.addEventListener('pointermove', function (e) {
    if (e.pointerType === 'mouse' && e.clientY <= 16 && head && head.classList.contains('away')) {
      travel = 0; head.classList.remove('away');
    }
  }, { passive: true });
  if (photoTop) photoTop.addEventListener('click', function () {
    window.scrollTo({ top: 0, behavior: reduced ? 'instant' : 'smooth' });
  });
  onScroll();
  window.addEventListener('pageshow', onScroll);

  /* 自定义纤细滚动条（仅桌面指针拖拽） */
  (function () {
    if (doc.body.classList.contains('on-map')) return;
    var rail = doc.createElement('div');
    rail.className = 'scroll-rail';
    rail.setAttribute('aria-hidden', 'true');
    var thumb = doc.createElement('i');
    rail.appendChild(thumb);
    doc.body.appendChild(rail);
    root.classList.add('custom-scroll');
    var range = 0, travelPx = 0, size = 0, curY = 0, drag = null, timer = 0;
    function pos() {
      curY = range ? travelPx * Math.min(1, Math.max(0, root.scrollTop / range)) : 0;
      thumb.style.transform = 'translateY(' + curY + 'px)';
    }
    function measure() {
      var ch = root.clientHeight, sh = root.scrollHeight, th = rail.clientHeight;
      range = Math.max(0, sh - ch);
      rail.classList.toggle('empty', !range || !th);
      if (!range || !th) return;
      size = Math.min(th, Math.max(36, th * ch / sh));
      travelPx = th - size;
      thumb.style.height = size + 'px';
      pos();
    }
    function show() {
      pos();
      rail.classList.add('moving');
      clearTimeout(timer);
      timer = setTimeout(function () { rail.classList.remove('moving'); }, 850);
    }
    rail.addEventListener('pointerdown', function (e) {
      if (e.button !== 0) return;
      e.preventDefault(); measure();
      var top = rail.getBoundingClientRect().top;
      var hit = e.clientY - top - curY;
      drag = { id: e.pointerId, off: top + (hit >= 0 && hit <= size ? hit : size / 2) };
      rail.setPointerCapture(e.pointerId);
      rail.classList.add('dragging');
      root.scrollTop = (e.clientY - drag.off) * range / (travelPx || 1);
    });
    rail.addEventListener('pointermove', function (e) {
      if (!drag || e.pointerId !== drag.id) return;
      root.scrollTop = (e.clientY - drag.off) * range / (travelPx || 1);
    });
    rail.addEventListener('lostpointercapture', function () { drag = null; rail.classList.remove('dragging'); });
    window.addEventListener('scroll', show, { passive: true });
    window.addEventListener('resize', measure);
    if (window.ResizeObserver) new ResizeObserver(measure).observe(doc.body);
    measure();
  })();

  /* ---------- 7. FLIP 共享元素影院级灯箱 ---------- */
  var viewer = doc.querySelector('dialog.viewer');
  var screenBox = viewer ? viewer.querySelector('.screen') : null;
  var vTitle = viewer ? viewer.querySelector('.frame-title') : null;
  var vExif = viewer ? viewer.querySelector('.frame-exif') : null;
  var vCount = viewer ? viewer.querySelector('.count') : null;
  var vList = [], vCur = 0, vRev = 0, vOrigin = null, vIdle = 0;

  function wakeViewer() {
    if (!viewer) return;
    clearTimeout(vIdle);
    viewer.classList.remove('immersive');
    if (!viewer.open || viewer.dataset.closing) return;
    vIdle = setTimeout(function () { viewer.classList.add('immersive'); }, 3000);
  }

  function showFrame(idx, step) {
    if (!viewer || !vList.length) return;
    wakeViewer();
    vCur = (idx + vList.length) % vList.length;
    var item = vList[vCur];
    var rev = ++vRev;
    var img = new Image();
    img.alt = item.title || '';
    img.src = item.thumb || item.full;
    var old = screenBox.lastElementChild;
    screenBox.replaceChildren(img);
    if (vTitle) vTitle.textContent = item.title || '';
    if (vExif) vExif.textContent = item.exif || '';
    if (vCount) vCount.textContent = ('0' + (vCur + 1)).slice(-2) + '  /  ' + ('0' + vList.length).slice(-2);

    if (!reduced && step && old) {
      screenBox.prepend(old);
      old.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 220, fill: 'forwards' }).onfinish = function () { old.remove(); };
      img.animate([{ opacity: 0, transform: 'translateX(' + (step * 24) + 'px)' }, { opacity: 1, transform: 'translateX(0)' }], { duration: 360, easing: ease });
      HiroSound.tick();
    } else if (!step && vOrigin && !reduced) {
      var from = vOrigin.getBoundingClientRect();
      var box = screenBox.getBoundingClientRect();
      if (from.width > 0 && box.width > 0 && item.w && item.h) {
        var scale = from.width / Math.min(box.width, box.height * item.w / item.h);
        var dx = from.left + from.width / 2 - (box.left + box.width / 2);
        var dy = from.top + from.height / 2 - (box.top + box.height / 2);
        img.animate(
          [{ transform: 'translate(' + dx.toFixed(1) + 'px,' + dy.toFixed(1) + 'px) scale(' + Math.max(0.15, scale).toFixed(3) + ')' }, { transform: 'none' }],
          { duration: 480, easing: ease }
        );
      }
    }

    if (item.full && item.full !== img.src) {
      var hi = new Image();
      hi.src = item.full;
      if (typeof hi.decode === 'function') {
        hi.decode().then(function () { if (rev === vRev && viewer.open) img.src = hi.src; }, function () {});
      } else {
        hi.onload = function () { if (rev === vRev && viewer.open) img.src = hi.src; };
      }
    }
  }

  function openViewer(list, index, originEl) {
    if (!viewer || !list || !list.length) return;
    vList = list;
    vOrigin = originEl || null;
    if (typeof viewer.showModal === 'function') viewer.showModal();
    else viewer.setAttribute('open', '');
    HiroSound.shutter();
    showFrame(index, 0);
    if (!reduced) viewer.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 240, easing: ease });
  }
  window.openHiroViewer = openViewer;

  function closeViewer() {
    if (!viewer || !viewer.open || viewer.dataset.closing) return;
    clearTimeout(vIdle);
    viewer.dataset.closing = '1';
    var finish = function () {
      viewer.close();
      delete viewer.dataset.closing;
      viewer.classList.remove('immersive');
      screenBox.replaceChildren();
      vRev++;
      if (vOrigin && vOrigin.focus) vOrigin.focus({ preventScroll: true });
      vOrigin = null;
    };
    if (reduced) finish();
    else viewer.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 200 }).onfinish = finish;
  }

  if (viewer) {
    viewer.querySelector('.close').addEventListener('click', closeViewer);
    viewer.querySelector('.prev').addEventListener('click', function () { showFrame(vCur - 1, -1); });
    viewer.querySelector('.next').addEventListener('click', function () { showFrame(vCur + 1, 1); });
    viewer.addEventListener('cancel', function (e) { e.preventDefault(); closeViewer(); });
    ['pointermove', 'keydown', 'pointerdown'].forEach(function (t) { viewer.addEventListener(t, wakeViewer); });
    doc.addEventListener('keydown', function (e) {
      if (!viewer.open) return;
      if (e.key === 'Escape') { e.preventDefault(); closeViewer(); }
      else if (e.key === 'ArrowLeft') showFrame(vCur - 1, -1);
      else if (e.key === 'ArrowRight') showFrame(vCur + 1, 1);
    });
    var st = null;
    screenBox.addEventListener('pointerdown', function (e) {
      if (!e.isPrimary) { st = null; return; }
      st = [e.clientX, e.clientY];
    });
    screenBox.addEventListener('pointerup', function (e) {
      if (!st) return;
      var dx = e.clientX - st[0], dy = e.clientY - st[1];
      st = null;
      if (Math.abs(dx) > 44 && Math.abs(dx) > Math.abs(dy)) showFrame(vCur - Math.sign(dx), -Math.sign(dx));
      else if (dy > 70 || Math.hypot(dx, dy) < 8) closeViewer();
    });
  }

  /* ---------- 8. 首页 5 幅错落展厅轮播 ---------- */
  (function initHeroCarousel() {
    var strip = doc.querySelector('.panels');
    var list = window.HERO_PLAYLIST || [];
    if (!strip || !list.length) return;
    var panels = [].slice.call(strip.querySelectorAll('.panel'));
    var capEl = doc.querySelector('.hero-cap');
    var metaBar = doc.querySelector('.front-meta-bar');
    var center = 0, timer = 0, paused = false, busy = false, settled = false;

    function itemAt(off) {
      return list[((center + off) % list.length + list.length) % list.length];
    }
    function paintPanel(panel, item) {
      panel.classList.toggle('is-land', item.w >= item.h);
      var img = panel.querySelector('img');
      if (img.getAttribute('src') !== item.thumb) img.src = item.thumb;
      img.width = item.w; img.height = item.h;
      img.alt = item.title;
      return new Promise(function (resolve) {
        if (img.complete && img.naturalWidth) {
          if (typeof img.decode === 'function') img.decode().then(resolve, resolve);
          else resolve();
          return;
        }
        img.onload = function () {
          if (typeof img.decode === 'function') img.decode().then(resolve, resolve);
          else resolve();
        };
        img.onerror = resolve;
      });
    }
    function updateCap() {
      if (!capEl) return;
      var cur = itemAt(0);
      capEl.innerHTML = '<b>' + cur.title + '</b>' + (cur.sub ? ' · ' + cur.sub : '');
      if (settled && !reduced && typeof capEl.animate === 'function') {
        capEl.animate([{ opacity: 0.4 }, { opacity: 1 }], { duration: 200, easing: ease });
      }
    }
    function schedule() {
      clearTimeout(timer);
      if (paused || reduced || doc.hidden || list.length < 2) return;
      timer = setTimeout(function () { step(1, false); }, 4200);
    }
    function step(dir, byUser) {
      if (busy || (viewer && viewer.open)) return;
      if (byUser) HiroSound.tick();
      busy = true;
      clearTimeout(timer);
      center = (center + dir + list.length) % list.length;
      var wrapped = panels.find(function (p) { return p.dataset.slot === (dir > 0 ? '-3' : '3'); });
      if (wrapped) wrapped.style.transition = 'none';
      panels.forEach(function (p) {
        var s = Number(p.dataset.slot);
        if (dir > 0) p.dataset.slot = String(s === -3 ? 3 : s - 1);
        else p.dataset.slot = String(s === 3 ? -3 : s + 1);
      });
      if (wrapped) {
        void wrapped.offsetWidth;
        wrapped.style.transition = '';
        paintPanel(wrapped, itemAt(dir > 0 ? 3 : -3));
      }
      updateCap();
      setTimeout(function () { busy = false; schedule(); }, reduced ? 0 : 160);
    }

    var jobs = panels.map(function (p) { return paintPanel(p, itemAt(Number(p.dataset.slot))); });
    Promise.race([Promise.all(jobs), new Promise(function (r) { setTimeout(r, 1400); })]).then(function () {
      strip.classList.remove('is-settling');
      updateCap();
      settled = true;
      schedule();
    });

    [strip, metaBar].forEach(function (el) {
      if (!el) return;
      el.addEventListener('pointerenter', function () { paused = true; clearTimeout(timer); });
      el.addEventListener('pointerleave', function () { paused = false; schedule(); });
    });
    doc.addEventListener('visibilitychange', schedule);

    panels.forEach(function (p) {
      p.addEventListener('click', function () {
        var s = Number(p.dataset.slot);
        if (s === 0) {
          openViewer(list, center, p.querySelector('img'));
        } else {
          step(s > 0 ? 1 : -1, true);
        }
      });
    });
    var prevBtn = doc.querySelector('.hero-prev');
    var nextBtn = doc.querySelector('.hero-next');
    if (prevBtn) prevBtn.addEventListener('click', function () { step(-1, true); });
    if (nextBtn) nextBtn.addEventListener('click', function () { step(1, true); });
  })();

  /* ---------- 9. 首页分类滑轨 & 精选印样洗牌 ---------- */
  (function initShelves() {
    var bar = doc.querySelector('.shelves');
    var edits = doc.querySelector('.edits');
    var selWrap = doc.querySelector('.print-selection');
    var edNote = doc.querySelector('.collection .edition');
    if (!bar || !edits) return;
    var btns = [].slice.call(bar.querySelectorAll('button[data-shelf]'));
    var cards = [].slice.call(edits.querySelectorAll('.edit'));
    var picks = (window.CURATED_PRINTS || []).slice();

    function shuffle(arr) {
      for (var i = arr.length - 1; i > 0; i--) {
        var j = Math.floor(Math.random() * (i + 1));
        var tmp = arr[i]; arr[i] = arr[j]; arr[j] = tmp;
      }
      return arr;
    }
    function renderSelection() {
      if (!selWrap) return;
      var rows = [];
      for (var i = 0; i < picks.length;) {
        var left = picks.length - i;
        var solo = left === 1 || (rows.length % 3 === 1 && left !== 2);
        var mode = 'solo';
        if (!solo) {
          var r0 = picks[i].w / picks[i].h, r1 = picks[i + 1].w / picks[i + 1].h;
          mode = r0 < r1 ? 'right' : 'left';
        }
        function fig(idx) {
          var it = picks[idx];
          return '<figure class="proof reveal visible">' +
            '<button type="button" class="proof-photo" data-pick-idx="' + idx + '" aria-label="放大 ' + it.title + '">' +
              '<img src="' + it.thumb + '" style="--ratio:' + (it.w / it.h).toFixed(3) + '" width="' + it.w + '" height="' + it.h + '" alt="' + it.title + '" loading="lazy">' +
            '</button>' +
            '<figcaption><a href="' + it.href + '">《' + it.title + '》 →</a><span>' + (it.exif || '') + '</span></figcaption>' +
          '</figure>';
        }
        rows.push('<div class="proof-row ' + mode + '">' + fig(i) + (solo ? '' : fig(i + 1)) + '</div>');
        i += solo ? 1 : 2;
      }
      selWrap.innerHTML = rows.join('');
    }
    function setShelf(key, idx) {
      bar.style.setProperty('--selected', idx);
      btns.forEach(function (b, i) { b.setAttribute('aria-pressed', i === idx ? 'true' : 'false'); });
      HiroSound.tick();
      if (key === 'featured') {
        edits.hidden = true;
        if (selWrap) { selWrap.hidden = false; renderSelection(); }
        if (edNote) {
          edNote.innerHTML = '<button type="button" class="reshuffle"><span>换一组排法</span>' +
            '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M2 6h2C11 6 12 18 19 18h3m-4-4 4 4-4 4M2 18h2c2.4 0 4.2-1.6 6-4M14 9c1.4-2 3-3 5-3h3m-4-4 4 4-4 4"/></svg></button>';
          var rf = edNote.querySelector('.reshuffle');
          rf.addEventListener('click', function () {
            HiroSound.tick();
            if (!reduced) rf.querySelector('svg').animate([{ rotate: '0deg' }, { rotate: '180deg' }], { duration: 480, easing: ease });
            shuffle(picks); renderSelection();
          });
        }
      } else {
        if (selWrap) selWrap.hidden = true;
        edits.hidden = false;
        var vis = 0;
        cards.forEach(function (c) {
          var show = key === 'all' || c.dataset.cat === key;
          c.hidden = !show;
          if (show) { c.classList.toggle('is-even', vis % 2 === 1); vis++; }
        });
        if (edNote) edNote.textContent = '共 ' + vis + ' 卷';
      }
    }
    btns.forEach(function (b, i) {
      b.addEventListener('click', function () { setShelf(b.dataset.shelf, i); });
    });
    if (selWrap) {
      selWrap.addEventListener('click', function (e) {
        var btn = e.target.closest && e.target.closest('.proof-photo');
        if (!btn) return;
        openViewer(picks, Number(btn.dataset.pickIdx), btn.querySelector('img'));
      });
    }
  })();

  /* ---------- 10. 系列页：片区筛选 + 三模式瀑布流 + 图注开关 ---------- */
  (function initAlbumGallery() {
    var wrap = doc.querySelector('.shots');
    if (!wrap) return;

    // 地图 ?p= 片区筛选
    var m = location.search.match(/[?&]p=(\d+)/);
    if (m) {
      var idx = m[1];
      var info = (window.PLACE_INFO || [])[+idx];
      if (info) {
        var all = [].slice.call(wrap.querySelectorAll('.shot'));
        var keep = all.filter(function (f) { return f.getAttribute('data-place') === idx; });
        if (keep.length) {
          all.forEach(function (f) { if (f.getAttribute('data-place') !== idx) f.remove(); });
          keep.forEach(function (f, i) {
            var sp = f.querySelector('figcaption .seq');
            if (sp) sp.textContent = ('0' + (i + 1)).slice(-2) + ' / ' + ('0' + keep.length).slice(-2);
          });
          var idBox = doc.querySelector('.identity');
          if (idBox) {
            var metaEl = idBox.querySelector('.meta');
            if (metaEl) metaEl.textContent = keep.length + ' 幅 · ' + info.name + (window.PLACE_DATE ? ' · ' + window.PLACE_DATE : '');
            var back = doc.createElement('p');
            back.className = 'meta place-note';
            back.innerHTML = '<a href="' + location.pathname + '">← 看全部照片</a>';
            idBox.appendChild(back);
          }
        }
      }
    }

    var mode = 'book';
    try { mode = localStorage.getItem('pf-view') || 'book'; } catch (e) {}
    if (['book', 'wall', 'contact'].indexOf(mode) < 0) mode = 'book';

    var modeBtns = [].slice.call(doc.querySelectorAll('.view-modes button[data-mode]'));
    var capBtn = doc.querySelector('.cap-toggle');

    function layout() {
      var shots = [].slice.call(wrap.querySelectorAll('.shot'));
      if (!shots.length) return;
      wrap.classList.remove('mode-book', 'mode-wall', 'mode-contact', 'masonry');
      wrap.classList.add('mode-' + mode);
      wrap.style.height = '';
      shots.forEach(function (s) { s.style.width = s.style.left = s.style.top = ''; });
      if (mode === 'contact') return;
      var w = window.innerWidth;
      var cols = mode === 'wall' ? (w <= 860 ? 2 : 3) : (w <= 860 ? 1 : 2);
      if (cols === 1) return;
      var gx = mode === 'wall' ? (w <= 860 ? 14 : 22) : (w <= 860 ? 18 : 54);
      var gy = mode === 'wall' ? (w <= 860 ? 22 : 28) : (w <= 860 ? 26 : 50);
      wrap.classList.add('masonry');
      var W = wrap.clientWidth;
      var colW = Math.floor((W - gx * (cols - 1)) / cols);
      var h = []; for (var c = 0; c < cols; c++) h.push(0);
      shots.forEach(function (s) {
        var ci = 0;
        for (var k = 1; k < cols; k++) if (h[k] < h[ci]) ci = k;
        s.style.width = colW + 'px';
        s.style.left = Math.round(ci * (colW + gx)) + 'px';
        s.style.top = Math.round(h[ci]) + 'px';
        h[ci] += s.offsetHeight + gy;
      });
      wrap.style.height = Math.max(0, Math.max.apply(null, h) - gy) + 'px';
    }

    function applyMode(next) {
      mode = next;
      try { localStorage.setItem('pf-view', mode); } catch (e) {}
      modeBtns.forEach(function (b) { b.setAttribute('aria-pressed', b.dataset.mode === mode ? 'true' : 'false'); });
      layout();
      setTimeout(layout, 60);
    }

    modeBtns.forEach(function (b) {
      b.addEventListener('click', function () { HiroSound.tick(); applyMode(b.dataset.mode); });
    });

    if (capBtn) {
      var capOn = !root.classList.contains('no-cap');
      capBtn.setAttribute('aria-pressed', capOn ? 'true' : 'false');
      capBtn.addEventListener('click', function () {
        HiroSound.tick();
        var off = root.classList.toggle('no-cap');
        capBtn.setAttribute('aria-pressed', off ? 'false' : 'true');
        try { localStorage.setItem('pf-cap', off ? 'off' : 'on'); } catch (e) {}
        layout();
      });
    }

    // 绑定系列页灯箱
    wrap.addEventListener('click', function (e) {
      var fr = e.target.closest && e.target.closest('.frame');
      if (!fr) return;
      var shots = [].slice.call(wrap.querySelectorAll('.shot'));
      var idx = shots.indexOf(fr.closest('.shot'));
      if (idx < 0) return;
      var title = (doc.querySelector('.identity h1') || {}).textContent || '';
      var items = shots.map(function (s) {
        var im = s.querySelector('img');
        return {
          title: title,
          exif: s.getAttribute('data-exif') || '',
          thumb: im.currentSrc || im.src,
          full: s.getAttribute('data-full') || im.currentSrc || im.src,
          w: Number(im.getAttribute('width')) || 4,
          h: Number(im.getAttribute('height')) || 3
        };
      });
      openViewer(items, idx, fr.querySelector('img'));
    });

    applyMode(mode);
    window.addEventListener('load', function () { layout(); setTimeout(layout, 220); });
    var rTimer = 0;
    window.addEventListener('resize', function () { clearTimeout(rTimer); rTimer = setTimeout(layout, 140); });
    if (doc.fonts && doc.fonts.ready) doc.fonts.ready.then(layout);
  })();

  /* ---------- 11. 关于页：点击 Nikon Z5II 蓝图随机赏片 ---------- */
  var gearCamBtn = doc.querySelector('.gear-camera');
  if (gearCamBtn && window.GEAR_SAMPLES && window.GEAR_SAMPLES.length) {
    gearCamBtn.addEventListener('click', function () {
      var idx = Math.floor(Math.random() * window.GEAR_SAMPLES.length);
      openViewer(window.GEAR_SAMPLES, idx, gearCamBtn.querySelector('.lens-window') || gearCamBtn);
    });
  }

  /* ---------- 12. 卷入显影 & 笔画绘制观察器 ---------- */
  function revealEl(el) {
    if (el.classList.contains('reveal')) el.classList.add('visible');
    if (el.hasAttribute('data-ink') || el.classList.contains('gear-stage')) {
      el.classList.add('drawing');
    }
  }
  var animEls = [].slice.call(doc.querySelectorAll('.reveal,[data-ink],.gear-stage'));
  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (en) {
        if (!en.isIntersecting) return;
        revealEl(en.target);
        io.unobserve(en.target);
      });
    }, { rootMargin: '0px 0px 80px 0px', threshold: 0.01 });
    animEls.forEach(function (el) {
      var r = el.getBoundingClientRect();
      if (r.top < window.innerHeight + 60 && r.bottom > -60) revealEl(el);
      else io.observe(el);
    });
  } else {
    animEls.forEach(revealEl);
  }
})();
