/* ===========================================================
   Hiro Folio — opening.js
   首次进入的旁轴取景器 / 机械光圈刻度盘开场仪式
   - 仅当前标签页首次进入时播放一次（?intro=1 或底部「重播开场」可重播）
   - 点击任意处或按任意键可立即跳过
   - 遵循 prefers-reduced-motion
   =========================================================== */
(function () {
  'use strict';
  var root = document.documentElement;
  var reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  var active = false;

  function playHiroOpening(force) {
    if (active || reduced) return Promise.resolve();
    var brand = document.querySelector('header.site-head .brand-svg');
    if (!brand || typeof brand.animate !== 'function') return Promise.resolve();

    var isReplay = !!force || new URLSearchParams(location.search).get('intro') === '1';
    if (!isReplay) {
      // 仅在首页首次访问触发，避免分享子卷链接时打断阅读
      if (!document.body.classList.contains('on-home')) return Promise.resolve();
      try {
        if (sessionStorage.getItem('hiro-opening')) return Promise.resolve();
        sessionStorage.setItem('hiro-opening', '1');
      } catch (e) {
        return Promise.resolve();
      }
    }

    active = true;
    var ticks = '';
    for (var i = 0; i < 72; i++) {
      var len = i % 6 ? 3.5 : 10.5;
      var op = i % 6 ? '0.26' : '0.74';
      ticks += '<path transform="rotate(' + (i * 5) + ')" d="M0 -160v-' + len + '" opacity="' + op + '"/>';
    }

    var plate = document.createElement('div');
    plate.className = 'opening';
    plate.setAttribute('aria-hidden', 'true');
    plate.innerHTML =
      '<div class="opening-paper"></div>' +
      '<svg class="opening-sight" viewBox="-210 -210 420 420" fill="none" stroke="currentColor" stroke-width="0.9">' +
        '<circle r="151" opacity="0.16"/>' +
        '<circle r="118" opacity="0.1" stroke-dasharray="2 5"/>' +
        '<circle class="opening-arc" r="151" opacity="0.68" transform="rotate(-90)"/>' +
        '<g class="opening-dial">' + ticks +
          '<path d="M-3.5 -179h7l-3.5 7Z" fill="var(--stamp)" stroke="none"/>' +
        '</g>' +
        '<path class="opening-frame" d="M-122 -52v-14h14M108 -66h14v14M122 52v14h-14M-108 66h-14v-14" opacity="0.58"/>' +
      '</svg>' +
      '<div class="opening-brand-wrap">' +
        '<div class="opening-sub">影像志 · PORTRAITS &amp; LIGHT</div>' +
      '</div>';

    var mark = brand.cloneNode(true);
    mark.classList.add('opening-mark');
    mark.removeAttribute('id');
    plate.querySelector('.opening-brand-wrap').prepend(mark);
    document.body.appendChild(plate);
    root.classList.add('opening-active');

    var ease = 'cubic-bezier(.65,0,.18,1)';
    var resolveDone;
    var done = new Promise(function (r) { resolveDone = r; });
    var timerSafety = 0;
    var cancelOpeningSound = null;

    function finish(byUser) {
      if (!plate.isConnected) return;
      clearTimeout(timerSafety);
      if (cancelOpeningSound) { cancelOpeningSound(); cancelOpeningSound = null; }
      if (byUser && window.HiroSound && window.HiroSound.shutter) window.HiroSound.shutter();
      plate.remove();
      root.classList.remove('opening-active');
      window.removeEventListener('keydown', skip);
      window.removeEventListener('pagehide', onHide);
      active = false;
      resolveDone();
    }
    function skip() { finish(true); }
    function onHide() { finish(false); }

    plate.addEventListener('click', skip);
    window.addEventListener('keydown', skip);
    window.addEventListener('pagehide', onHide);
    timerSafety = setTimeout(function () { finish(false); }, 4200);
    setTimeout(function () {
      if (active && window.HiroSound && window.HiroSound.opening) {
        cancelOpeningSound = window.HiroSound.opening();
      }
    }, 45);

    var sight = plate.querySelector('.opening-sight');
    sight.animate(
      [{ opacity: 0, transform: 'scale(1.12)' }, { opacity: 1, transform: 'scale(1)' }],
      { duration: 480, easing: 'ease-out', fill: 'both' }
    );

    var dial = sight.querySelector('.opening-dial');
    var spin = document.createElementNS('http://www.w3.org/2000/svg', 'animateTransform');
    spin.setAttribute('attributeName', 'transform');
    spin.setAttribute('type', 'rotate');
    spin.setAttribute('from', '-55 0 0');
    spin.setAttribute('to', '0 0 0');
    spin.setAttribute('dur', '1.15s');
    spin.setAttribute('calcMode', 'spline');
    spin.setAttribute('keySplines', '.65 0 .18 1');
    spin.setAttribute('begin', 'indefinite');
    dial.appendChild(spin);
    if (typeof spin.beginElement === 'function') spin.beginElement();

    var arc = sight.querySelector('.opening-arc');
    if (arc && typeof arc.getTotalLength === 'function') {
      var arcLen = arc.getTotalLength();
      arc.style.strokeDasharray = String(arcLen);
      arc.animate(
        [{ strokeDashoffset: arcLen }, { strokeDashoffset: 0 }],
        { duration: 1120, easing: ease, fill: 'both' }
      );
    }

    var paths = mark.querySelectorAll('path,circle,rect,line');
    for (var p = 0; p < paths.length; p++) {
      var el = paths[p];
      if (typeof el.getTotalLength !== 'function') continue;
      try {
        var ln = el.getTotalLength();
        if (!ln) continue;
        el.style.strokeDasharray = String(ln);
        el.animate(
          [{ strokeDashoffset: ln, opacity: 0.25 }, { strokeDashoffset: 0, opacity: 1 }],
          { delay: 110 + p * 75, duration: 640, easing: 'ease-in-out', fill: 'backwards' }
        );
      } catch (err) {}
    }

    var sub = plate.querySelector('.opening-sub');
    if (sub) {
      sub.animate(
        [{ opacity: 0, transform: 'translateY(8px)' }, { opacity: 0.78, transform: 'translateY(0)' }],
        { delay: 460, duration: 520, easing: 'ease-out', fill: 'both' }
      );
    }

    setTimeout(function () {
      if (!plate.isConnected) return;
      var box = mark.getBoundingClientRect();
      var target = brand.getBoundingClientRect();
      var dx = target.left + target.width / 2 - (box.left + box.width / 2);
      var dy = target.top + target.height / 2 - (box.top + box.height / 2);
      var sc = box.width > 0 ? target.width / box.width : 1;

      sight.animate(
        [{ opacity: 1, transform: 'scale(1)' }, { opacity: 0, transform: 'scale(0.84)' }],
        { duration: 340, easing: 'ease-in', fill: 'forwards' }
      );
      if (sub) {
        sub.animate(
          [{ opacity: 0.78 }, { opacity: 0 }],
          { duration: 240, easing: 'ease-in', fill: 'forwards' }
        );
      }
      plate.firstElementChild.animate(
        [{ opacity: 1 }, { opacity: 0 }],
        { delay: 170, duration: 500, easing: ease, fill: 'forwards' }
      );
      var fly = mark.animate(
        [
          { transform: 'translate(0px,0px) scale(1)' },
          { transform: 'translate(' + dx.toFixed(1) + 'px,' + dy.toFixed(1) + 'px) scale(' + sc.toFixed(3) + ')' }
        ],
        { duration: 680, easing: ease, fill: 'forwards' }
      );
      fly.onfinish = finish;
    }, 1260);

    return done;
  }

  window.playHiroOpening = playHiroOpening;
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { playHiroOpening(false); });
  } else {
    playHiroOpening(false);
  }
})();
