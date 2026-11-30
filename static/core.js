/* ==========================================================================
   芝麻锤 · 统一门户内核 core.js
   --------------------------------------------------------------------------
   解决的核心问题：托管网关要求每个请求都带 ?sharecode=XXXX，
   而页面内 fetch('/xxx') 用相对路径会丢失 sharecode → 网关返回 403，
   导致登录 / 控制台 / 游戏 / 状态 全部不可用。

   本文件提供：
     1) 从当前 URL（query / hash）捕获 sharecode，并存入 sessionStorage
     2) 拦截全局 fetch：所有同源请求自动补上 sharecode
     3) 自动改写站内链接（同源 <a href>），保证页面跳转不丢 sharecode
     4) 提供 SB.api(path) / SB.to(url) / SB.sc 便捷方法
     5) 统一 toast 提示、登录态探测
   ========================================================================== */
(function () {
  'use strict';

  var KEY = 'zhima_sharecode';

  /* ---------- 1. 捕获 sharecode ---------- */
  function readFromLocation() {
    var m = null;
    try { m = new URLSearchParams(location.search).get('sharecode'); } catch (e) {}
    if (!m && location.hash) {
      var hm = location.hash.match(/sharecode=([^&]+)/);
      if (hm) m = hm[1];
    }
    if (m) {
      m = decodeURIComponent(m);
      try { sessionStorage.setItem(KEY, m); } catch (e) {}
    }
    return m;
  }
  function readStored() {
    try { return sessionStorage.getItem(KEY) || ''; } catch (e) { return ''; }
  }

  var SC = readFromLocation() || readStored();

  /* ---------- 2. URL 工具 ---------- */
  function withSC(url) {
    if (!SC) return url;
    if (typeof url !== 'string') return url;
    // 外部/非 http(s)/data/blob 直接放行
    if (/^(data:|blob:|mailto:|tel:|javascript:|about:|#)/i.test(url)) return url;
    // 绝对地址但非同源 → 放行
    if (/^https?:\/\//i.test(url)) {
      try {
        var u = new URL(url);
        if (u.host !== location.host) return url;
      } catch (e) { return url; }
    }
    // 已含 sharecode → 不重复添加
    if (/[?&]sharecode=/.test(url)) return url;
    // 带 hash 的相对地址：把 sharecode 插到 hash 之前
    var hash = '';
    var hi = url.indexOf('#');
    if (hi >= 0) { hash = url.slice(hi); url = url.slice(0, hi); }
    var sep = url.indexOf('?') >= 0 ? '&' : '?';
    return url + sep + 'sharecode=' + encodeURIComponent(SC) + hash;
  }

  /* ---------- 3. 拦截全局 fetch ---------- */
  var _fetch = window.fetch;
  if (_fetch) {
    window.fetch = function (input, init) {
      try {
        if (typeof input === 'string') input = withSC(input);
        else if (input && typeof URL === 'function' && input instanceof URL) {
          input = new URL(withSC(input.toString()), location.href);
        } else if (input && typeof Request === 'function' && input instanceof Request) {
          // Request 对象：重建 URL
          var ru = withSC(input.url);
          if (ru !== input.url) {
            try { input = new Request(ru, input); } catch (e) {}
          }
        }
      } catch (e) {}
      return _fetch.call(window, input, init);
    };
  }

  /* ---------- 4. 拦截 XMLHttpRequest（兜底） ---------- */
  try {
    var _open = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function (method, url) {
      try { url = withSC(url); } catch (e) {}
      return _open.apply(this, [method, url].concat([].slice.call(arguments, 2)));
    };
  } catch (e) {}

  /* ---------- 5. 自动改写站内链接 ---------- */
  function fixLinks(root) {
    if (!SC) return;
    var scope = root || document;
    var nodes = scope.querySelectorAll ? scope.querySelectorAll('a[href]') : [];
    for (var i = 0; i < nodes.length; i++) {
      var a = nodes[i];
      var href = a.getAttribute('href') || '';
      if (!href || href.charAt(0) === '#' || /^https?:\/\//i.test(href)) continue;
      if (a.dataset && a.dataset.scFixed === '1') continue;
      var fixed = withSC(href);
      if (fixed !== href) { a.setAttribute('href', fixed); if (a.dataset) a.dataset.scFixed = '1'; }
    }
  }
  document.addEventListener('DOMContentLoaded', function () { fixLinks(); });
  if (document.body) fixLinks();
  try {
    new MutationObserver(function () { fixLinks(); })
      .observe(document.documentElement, { childList: true, subtree: true });
  } catch (e) {}

  /* ---------- 6. 全局 API ---------- */
  var SB = {
    get sc() { return SC; },
    set sc(v) {
      SC = v || '';
      try {
        if (SC) sessionStorage.setItem(KEY, SC); else sessionStorage.removeItem(KEY);
      } catch (e) {}
    },
    withSC: withSC,
    /** 取回带 sharecode 的 URL */
    to: function (path) { return withSC(path); },
    /** fetch 简写（自动带 sharecode） */
    api: function (path, opts) { return fetch(withSC(path), opts); },
    /** 带鉴权的 fetch：401 自动跳登录 */
    authFetch: async function (path, opts) {
      opts = opts || {};
      var headers = opts.headers || {};
      if (!headers['Content-Type'] && opts.body && typeof opts.body === 'string') {
        headers['Content-Type'] = 'application/json';
      }
      opts.headers = headers;
      opts.credentials = 'same-origin';
      var r = await fetch(withSC(path), opts);
      if (r.status === 401) {
        var sc = SC ? '?sharecode=' + encodeURIComponent(SC) : '';
        location.href = '/login' + sc;
        throw new Error('未登录');
      }
      return r;
    },
    /** 登录态探测 */
    isAuthed: async function () {
      try {
        var r = await fetch(withSC('/admin/api/status'), { credentials: 'same-origin' });
        return r.ok;
      } catch (e) { return false; }
    },
    /** 统一 toast */
    toast: function (msg, type) {
      var host = document.getElementById('sb-toast-host');
      if (!host) {
        host = document.createElement('div');
        host.id = 'sb-toast-host';
        host.style.cssText =
          'position:fixed;left:50%;transform:translateX(-50%);top:16px;z-index:99999;' +
          'display:flex;flex-direction:column;gap:8px;align-items:center;pointer-events:none';
        document.body.appendChild(host);
      }
      var bg = type === 'err' ? '#e5484d' : (type === 'warn' ? '#f5a524' : '#17c964');
      var el = document.createElement('div');
      el.textContent = msg;
      el.style.cssText =
        'background:' + bg + ';color:#fff;padding:9px 16px;border-radius:10px;font-size:14px;' +
        'box-shadow:0 8px 24px rgba(0,0,0,.28);max-width:88vw;text-align:center;' +
        'animation:sbIn .22s ease;white-space:pre-wrap';
      host.appendChild(el);
      setTimeout(function () {
        el.style.transition = 'opacity .3s'; el.style.opacity = '0';
        setTimeout(function () { el.remove(); }, 320);
      }, 2600);
    }
  };
  window.SB = SB;

  /* toast 动画 */
  var st = document.createElement('style');
  st.textContent = '@keyframes sbIn{from{opacity:0;transform:translateY(-8px)}to{opacity:1;transform:none}}';
  document.head ? document.head.appendChild(st) : document.addEventListener('DOMContentLoaded', function () {
    document.head.appendChild(st);
  });
})();
