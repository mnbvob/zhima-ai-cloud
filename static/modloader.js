/* 芝麻锤 · AI 游戏宿主框架 / modloader.js — 模组加载器
 * ------------------------------------------------------------------
 * 模组是「外挂到框架上的能力包」，不是写死在游戏里的代码：
 *   · register 注册（可覆盖升级）/ enable / disable / 卸载
 *   · 每个模组声明 actions（中文指令 → 调用 GameHost.invoke）
 *   · 可声明 normalize()，扩展 AI 的中文口语理解
 *   · 可声明 install(host)，在游戏环境里注入脚本、hook 循环
 *   · actionTable() 汇总「所有已启用模组」的动作，AI 只面对这一张表
 * 关掉一个模组，AI 立刻就听不懂它那批指令 —— 这就是框架，而不是一个写死的游戏。
 */
(function (g) {
  'use strict';
  var mods = {}, order = [], L = {};
  function emit(e, d) { (L[e] || []).forEach(function (f) { try { f(d); } catch (x) {} }); }
  function on(e, f) { (L[e] = L[e] || []).push(f); }

  function register(m) {
    if (!m || !m.id) throw new Error('模组必须有一个 id');
    if (mods[m.id]) { try { disable(m.id); } catch (e) {} }
    m = Object.assign({ enabled: false, actions: {}, builtin: false, needs: 'any', autoload: true }, m);
    mods[m.id] = m;
    if (order.indexOf(m.id) < 0) order.push(m.id);
    if (m.autoload) enable(m.id);
    emit('change', list());
    return m;
  }
  function enable(id) {
    var m = mods[id];
    if (!m || m.enabled) return false;
    try {
      if (m.install) m.install(g.GameHost);
      if (m.onEnable) m.onEnable(g.GameHost);
      m.enabled = true; m.error = null;
      emit('change', list()); return true;
    } catch (e) { m.error = e.message; return false; }
  }
  function disable(id) {
    var m = mods[id];
    if (!m || !m.enabled) return false;
    try { if (m.onDisable) m.onDisable(g.GameHost); } catch (e) {}
    m.enabled = false; emit('change', list()); return true;
  }
  function unregister(id) {
    if (!mods[id]) return false;
    try { disable(id); } catch (e) {}
    delete mods[id]; order = order.filter(function (x) { return x !== id; });
    emit('change', list()); return true;
  }
  function get(id) { return mods[id]; }
  function list() {
    return order.map(function (id) {
      var m = mods[id];
      return { id: m.id, name: m.name, icon: m.icon, desc: m.desc, enabled: m.enabled,
        builtin: m.builtin, needs: m.needs, error: m.error,
        hints: Object.keys(m.actions || {}).map(function (k) { return m.actions[k].hint || k; }) };
    });
  }
  function actionTable() {
    var t = {};
    order.forEach(function (id) {
      var m = mods[id];
      if (!m.enabled || !m.actions) return;
      Object.keys(m.actions).forEach(function (k) { t[id + '.' + k] = m.actions[k]; });
    });
    return t;
  }
  function normalizers() {
    var a = [];
    order.forEach(function (id) { var m = mods[id]; if (m.enabled && typeof m.normalize === 'function') a.push(m.normalize); });
    return a;
  }
  function hints() {
    var h = [];
    order.forEach(function (id) {
      var m = mods[id]; if (!m.enabled) return;
      Object.keys(m.actions || {}).forEach(function (k) {
        var x = m.actions[k].hint;
        if (x && h.indexOf(x) < 0 && h.length < 16) h.push(x);
      });
    });
    return h;
  }
  g.ModLoader = {
    register: register, enable: enable, disable: disable, unregister: unregister,
    get: get, list: list, actionTable: actionTable, normalizers: normalizers,
    hints: hints, on: on, count: function () { return order.length; }
  };
})(window);
