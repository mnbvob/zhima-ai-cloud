/* 芝麻锤 · AI 游戏宿主框架 / gamehost.js — 宿主运行时
 * ------------------------------------------------------------------
 * 目标：让「原版游戏」和 AI 待在同一个运行环境里。
 *   · 同源装载：游戏跑在本 APP 内，框架直接拿到 contentWindow 里「同一个对象引用」；
 *   · 反射：自动发现游戏自己新增的全局对象（就是「游戏里面的东西」）；
 *   · 读写：read / write / call / evalInGame 直接操作游戏内部；
 *   · 注入：inject() 往游戏自己的环境里装同源脚本（模组整合进游戏环境的通道）；
 *   · 输入：press / tap / click 派发真实键盘与触摸事件；
 *   · 循环：拦截 requestAnimationFrame 实现暂停/恢复；
 *   · 分派：invoke() 是模组与 AI 控制游戏的统一入口，游戏本体源码一行不改。
 * 与旧版跨 iframe 的 postMessage 消息桥的本质区别：这里不做消息传递，
 * AI 拿到的是游戏 window 里那个对象本身。
 */
(function (g) {
  'use strict';

  var frame = null, win = null, doc = null, baseSet = null;
  var cur = { name: '（还没装载游戏）', url: '', mode: 'none', sdk: false, cross: false };
  var L = {}, snaps = {}, rawRAF = null, lastLoop = null;

  function on(e, f) { (L[e] = L[e] || []).push(f); return function () { L[e] = (L[e] || []).filter(function (x) { return x !== f; }); }; }
  function emit(e, d) { (L[e] || []).forEach(function (f) { try { f(d); } catch (x) {} }); }

  /* 建一个「干净 window」作基准，差集即为原版游戏自己新增的全局对象 */
  function baseline() {
    if (baseSet) return baseSet;
    var f = document.createElement('iframe');
    f.style.cssText = 'display:none;width:0;height:0;border:0';
    try {
      document.body.appendChild(f);
      baseSet = new Set(Object.getOwnPropertyNames(f.contentWindow));
      f.remove();
    } catch (e) { baseSet = new Set(); }
    return baseSet;
  }

  function globals() {
    if (!win || cur.cross) return [];
    var b = baseline(), out = [];
    try {
      Object.getOwnPropertyNames(win).forEach(function (k) {
        if (b.has(k)) return;
        if (/^(on[a-z]+|webkit[A-Z]|chrome|moz[A-Z])/i.test(k)) return;
        var v; try { v = win[k]; } catch (e) { return; }
        var t = typeof v;
        if (t === 'function') out.push({ path: k, type: '函数' });
        else if (v && t === 'object') {
          var ks = []; try { ks = Object.keys(v).slice(0, 6); } catch (e) {}
          out.push({ path: k, type: '对象', keys: ks });
        } else if (t !== 'undefined') out.push({ path: k, type: t, value: String(v).slice(0, 48) });
      });
    } catch (e) {}
    return out.slice(0, 36);
  }

  /* ---- 直接读写游戏内部对象 ---- */
  function read(p) {
    if (!win) return undefined;
    try { return String(p).split('.').reduce(function (o, k) { return o == null ? undefined : o[k]; }, win); }
    catch (e) { return undefined; }
  }
  function write(p, v) {
    if (!win) return false;
    try {
      var a = String(p).split('.'), o = win;
      for (var i = 0; i < a.length - 1; i++) { if (o[a[i]] == null) o[a[i]] = {}; o = o[a[i]]; }
      o[a[a.length - 1]] = v; return true;
    } catch (e) { return false; }
  }
  function call(p, args) {
    var f = read(p);
    if (typeof f !== 'function') throw new Error('游戏里没有这个方法：' + p);
    var parts = String(p).split('.'); parts.pop();
    var owner = parts.length ? read(parts.join('.')) : win;
    return f.apply(owner || win, args || []);
  }

  /* ---- 在「游戏自己的环境」执行代码 / 注入同源脚本 ---- */
  function evalInGame(code) {
    if (!win || cur.cross) return { supported: false, reason: '跨域游戏进不去它的环境' };
    try { return { supported: true, value: win.eval(code) }; }
    catch (e) { return { supported: false, reason: e.message }; }
  }
  function inject(src) {
    if (!doc || cur.cross) return false;
    try {
      var old = doc.querySelector('script[data-zm-mod="' + src + '"]');
      if (old) return true;
      var s = doc.createElement('script');
      s.src = src;                       // 外链同源脚本，兼容生成游戏 CSP 的 script-src 'self'
      s.setAttribute('data-zm-mod', src);
      (doc.body || doc.documentElement).appendChild(s);
      return true;
    } catch (e) { return false; }
  }

  /* ---- 派发真实输入事件到原版游戏（任何游戏都可用的通用能力） ---- */
  function press(key, code) {
    if (!win || cur.cross) return false;
    try {
      var K = win.KeyboardEvent, init = { key: key, code: code || key, bubbles: true, cancelable: true };
      var t = doc.activeElement || doc.body;
      t.dispatchEvent(new K('keydown', init));
      t.dispatchEvent(new K('keyup', init));
      return true;
    } catch (e) { return false; }
  }
  function click(sel) {
    if (!doc || cur.cross) return false;
    try { var el = doc.querySelector(sel); if (!el) return false; el.click(); return true; }
    catch (e) { return false; }
  }
  function tap(x, y) {
    if (!doc || cur.cross) return false;
    try {
      var el = doc.elementFromPoint(x, y) || doc.body;
      if (win.TouchEvent) {
        var t = new win.Touch({ identifier: 1, target: el, clientX: x, clientY: y });
        el.dispatchEvent(new win.TouchEvent('touchstart', { touches: [t], targetTouches: [t], changedTouches: [t], bubbles: true, cancelable: true }));
        el.dispatchEvent(new win.TouchEvent('touchend', { touches: [], targetTouches: [], changedTouches: [t], bubbles: true, cancelable: true }));
      } else {
        var o = { bubbles: true, cancelable: true, clientX: x, clientY: y };
        el.dispatchEvent(new win.MouseEvent('mousedown', o));
        el.dispatchEvent(new win.MouseEvent('mouseup', o));
        el.dispatchEvent(new win.MouseEvent('click', o));
      }
      return true;
    } catch (e) { return false; }
  }

  function detect() {
    if (!win) return { mode: 'none', sdk: false, cross: false };
    var cross = false;
    try { var x = win.document; } catch (e) { cross = true; }
    if (cross) return { mode: 'cross', sdk: false, cross: true };
    try {
      if (win.ZM && typeof win.ZM.state === 'function' && typeof win.ZM.exec === 'function')
        return { mode: 'sdk', sdk: true, cross: false };
    } catch (e) {}
    return { mode: 'reflect', sdk: false, cross: false };
  }

  /* 从「已经装载好的」iframe 建立适配器（上传的 srcdoc 游戏走这条） */
  function attach(iframe, url, meta) {
    frame = iframe; win = iframe.contentWindow; doc = iframe.contentDocument;
    var d = detect();
    cur = {
      name: (meta && meta.name) || (d.cross ? '外部网址的游戏' : (doc.title || '原版游戏')),
      url: url || '', mode: d.mode, sdk: d.sdk, cross: d.cross
    };
    emit('mounted', info()); return info();
  }
  function reset() { win = null; doc = null; rawRAF = null; lastLoop = null; }
  function adopt(iframe, meta) {
    reset();
    try { return Promise.resolve(attach(iframe, '', meta)); }
    catch (e) { return Promise.reject(e); }
  }
  function mount(iframe, url, meta) {
    frame = iframe; reset();
    return new Promise(function (res, rej) {
      var once = false;
      iframe.onload = function () {
        if (once) return; once = true;
        try { res(attach(iframe, url, meta)); } catch (e) { rej(e); }
      };
      iframe.onerror = function () { rej(new Error('装载失败')); };
      try {
        iframe.removeAttribute('srcdoc');   // 从上传游戏切回站内游戏时必须清掉
        iframe.src = url;
      } catch (e) { rej(e); }
    });
  }

  /* ---- 统一动作分派：AI / 模组只面对这一层，不碰游戏源码 ---- */
  var SDK = { weather: 1, meteor: 1, spawn: 1, war: 1, heal: 1, reset: 1 };
  function invoke(name, opt) {
    opt = opt || {};
    if (cur.cross) return { supported: false, reason: '这个网址的游戏与框架不同源，AI 只能做界面级控制' };
    if (name === 'cmd') {                              // 调用游戏自己暴露的指令入口
      if (!cur.sdk || !opt.text) return { supported: false, reason: '当前游戏没有开放指令接口' };
      try { win.ZM.cmd(opt.text); return { supported: true, state: win.ZM.state() }; }
      catch (e) { return { supported: false, reason: e.message }; }
    }
    if (cur.sdk && SDK[name]) {
      try { return { supported: true, state: win.ZM.exec(name, opt) }; }
      catch (e) { return { supported: false, reason: e.message }; }
    }
    if (name === 'pause' || name === 'resume' || name === 'speed') return time(name, opt);
    if (name === 'press') return { supported: press(opt.key, opt.code) };
    if (name === 'click') return { supported: click(opt.sel) };
    if (name === 'tap') return { supported: tap(opt.x, opt.y) };
    if (name === 'write') return { supported: write(opt.path, opt.value) };
    if (name === 'call') { try { return { supported: true, value: call(opt.path, opt.args) }; } catch (e) { return { supported: false, reason: e.message }; } }
    if (name === 'eval') return evalInGame(opt.code);
    return { supported: false, reason: '当前装载的原版游戏没有「' + name + '」这个内部接口' };
  }

  function time(name, opt) {
    if (!win || cur.cross) return { supported: false, reason: '进不去游戏环境' };
    if (cur.sdk) {
      var t = name === 'pause' ? '暂停' : name === 'resume' ? '继续' : ((opt.n || 1) > 1 ? '时间加速' : '恢复正常速度');
      try { win.ZM.cmd(t); return { supported: true, state: win.ZM.state() }; } catch (e) {}
    }
    try {                                            // 通用兜底：拦截游戏帧循环
      if (!rawRAF) { rawRAF = win.requestAnimationFrame.bind(win); win.requestAnimationFrame = function (cb) { lastLoop = cb; return rawRAF(cb); }; }
      if (name === 'pause') win.requestAnimationFrame = function () { return 0; };
      else { win.requestAnimationFrame = function (cb) { lastLoop = cb; return rawRAF(cb); }; if (lastLoop) rawRAF(lastLoop); }
      return { supported: true, note: '通过拦截游戏帧循环实现' };
    } catch (e) { return { supported: false, reason: e.message }; }
  }

  function state() {
    if (cur.cross) return { mode: 'cross', note: '跨域游戏，读不到内部对象' };
    if (cur.sdk) { try { return win.ZM.state(); } catch (e) {} }
    if (!doc) return {};
    return { mode: 'reflect', 页面: doc.title, 按钮: doc.querySelectorAll('button').length,
      画布: doc.querySelectorAll('canvas').length, 输入框: doc.querySelectorAll('input').length,
      文字: (doc.body ? doc.body.innerText : '').replace(/\s+/g, ' ').slice(0, 120) };
  }
  function inspect() {
    return { mode: cur.mode, sdk: cur.sdk, cross: cur.cross, objects: globals(),
      dom: doc ? { 按钮: doc.querySelectorAll('button').length, 画布: doc.querySelectorAll('canvas').length } : null };
  }
  function info() { return Object.assign({}, cur, { objects: globals().length }); }
  function snapshot(k) { var s = state(); snaps[k || '默认'] = { t: Date.now(), s: s }; return s; }
  function restore(k) { return snaps[k || '默认'] || null; }
  function listSnaps() { return Object.keys(snaps); }

  g.GameHost = {
    mount: mount, adopt: adopt, on: on, info: info, state: state, inspect: inspect,
    read: read, write: write, call: call, evalInGame: evalInGame, inject: inject,
    press: press, click: click, tap: tap, invoke: invoke, globals: globals,
    snapshot: snapshot, restore: restore, listSnaps: listSnaps,
    get win() { return win; }, get doc() { return doc; }
  };
})(window);
