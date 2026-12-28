/* 私密故事：密文发布，输密码后本地解密。没有密码看不到内容。 */
(function () {
  var host = document.getElementById('story');
  if (!host || !window.crypto || !crypto.subtle) return;

  var enc = null;
  var unlocked = false;

  function b64(s) {
    var bin = atob(s), out = new Uint8Array(bin.length);
    for (var i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
    return out;
  }

  async function decrypt(pass) {
    var saltTxt = '|' + enc.salt;
    var digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(pass + saltTxt));
    var key = await crypto.subtle.importKey('raw', digest, { name: 'AES-GCM' }, false, ['decrypt']);
    var plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: b64(enc.iv) }, key, b64(enc.data));
    return JSON.parse(new TextDecoder().decode(plain));
  }

  function esc(s) {
    return String(s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  function render(data) {
    var body = data.entries.map(function (e) {
      return '<div class="story-entry">'
        + '<div class="story-meta">' + esc(e.place) + (e.date ? ' · ' + esc(e.date) : '') + '</div>'
        + '<p>' + esc(e.text).replace(/\n/g, '<br>') + '</p>'
        + '</div>';
    }).join('');

    var old = document.querySelector('.story-sheet');
    if (old) old.remove();

    var sheet = document.createElement('div');
    sheet.className = 'story-sheet';
    sheet.innerHTML = '<button class="ss-x" type="button">关闭 ESC</button>'
      + '<div class="ss-inner"><p class="story-k">' + esc(data.title || '') + '</p>'
      + '<h2>' + esc(data.intro || '') + '</h2>' + body + '</div>';
    document.body.appendChild(sheet);
    document.body.style.overflow = 'hidden';
    unlocked = true;

    function close() {
      sheet.remove();
      document.body.style.overflow = '';
    }
    sheet.querySelector('.ss-x').addEventListener('click', close);
    document.addEventListener('keydown', function esc2(e) {
      if (e.key === 'Escape' && document.body.contains(sheet)) { close(); document.removeEventListener('keydown', esc2); }
    });
  }

  function panel() {
    var p = document.createElement('div');
    p.className = 'story-gate';
    p.innerHTML = '<div class="gate-box">'
      + '<p class="story-k">私密</p>'
      + '<input type="password" placeholder="密码" autocomplete="current-password">'
      + '<div class="gate-row"><button type="button" class="gate-go">打开</button>'
      + '<button type="button" class="gate-x">关闭</button></div>'
      + '<p class="gate-err" hidden>密码不对</p>'
      + '</div>';
    document.body.appendChild(p);
    var input = p.querySelector('input');
    var err = p.querySelector('.gate-err');
    setTimeout(function () { input.focus(); }, 60);

    function close() { p.remove(); }

    async function go() {
      var pw = input.value;
      if (!pw) return;
      err.hidden = true;
      p.querySelector('.gate-go').textContent = '解密中…';
      try {
        if (!enc) enc = await (await fetch('../story.enc', { cache: 'no-store' })).json();
        var data = await decrypt(pw);
        try { sessionStorage.setItem('pf-story', pw); } catch (e) {}
        render(data);
        close();
      } catch (e) {
        err.hidden = false;
        p.querySelector('.gate-go').textContent = '打开';
      }
    }

    p.querySelector('.gate-go').addEventListener('click', go);
    p.querySelector('.gate-x').addEventListener('click', close);
    input.addEventListener('keydown', function (e) { if (e.key === 'Enter') go(); });
    p.addEventListener('click', function (e) { if (e.target === p) close(); });
  }

  /* 触发：连点左上角品牌三次，或地址带 ?story=1 */
  var brand = document.querySelector('.brand');
  var hits = 0, t0 = 0;
  if (brand) brand.addEventListener('click', function (e) {
    var now = Date.now();
    hits = now - t0 < 900 ? hits + 1 : 1;
    t0 = now;
    if (hits >= 3) { e.preventDefault(); hits = 0; open(); }
  });

  async function open() {
    if (unlocked) { return; }
    var saved = null;
    try { saved = sessionStorage.getItem('pf-story'); } catch (e) {}
    if (saved) {
      try {
        if (!enc) enc = await (await fetch('../story.enc', { cache: 'no-store' })).json();
        render(await decrypt(saved));
        return;
      } catch (e) {}
    }
    panel();
  }

  if (/[?&]story=1/.test(location.search)) open();
})();
