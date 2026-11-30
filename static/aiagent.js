/* 芝麻锤 · AI 游戏宿主框架 / aiagent.js — 同环境 AI 控制层
 * ------------------------------------------------------------------
 * AI 与游戏 / 模组处在同一个 JS 环境：它读的是 GameHost.state() 拿到的
 * 游戏内部实时状态，执行的是 GameHost.invoke() 直接落进游戏内部的方法。
 * 中文 → 遍历「当前已启用模组」的动作表 → 命中即执行；关掉的模组，
 * 它那批指令 AI 立刻就听不懂（这是框架可插拔的直接体现）。
 */
(function (g) {
  'use strict';
  var CN = { '二十五': 25, '三十': 30, '五十': 50, '二十': 20, '十五': 15, '十二': 12,
    '十一': 11, '十': 10, '百': 100, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
    '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '零': 0 };

  function num(t) {
    t = String(t);
    var m = t.match(/(\d+)/);
    if (m) return Math.min(parseInt(m[1], 10), 99);
    // 先剥掉「一群/一片」这类模糊量词，否则「一群羊」会被「一」读成 1 只
    var fuzzy = /一群|一片|好多|很多|大量|成群|铺满|漫山/.test(t);
    var s = t.replace(/一群|一片|一些|一点|一下|成群|好多|很多|大量|铺满|漫山|几|来点|点儿/g, '');
    var ks = Object.keys(CN).sort(function (a, b) { return b.length - a.length; });
    for (var i = 0; i < ks.length; i++) if (s.indexOf(ks[i]) >= 0) return CN[ks[i]];
    if (fuzzy) return 16;
    if (/几|一些|来点|点儿/.test(t)) return 5;
    return 1;
  }
  function normalize(t) {
    var x = String(t || '').trim();
    var fns = g.ModLoader.normalizers() || [];
    for (var i = 0; i < fns.length; i++) { try { x = fns[i](x) || x; } catch (e) {} }
    return x;
  }
  function match(t) {
    var table = g.ModLoader.actionTable(), hits = [], seen = {};
    var clean = String(t).replace(/[，,。！!？?；;、]/g, ' ');
    Object.keys(table).forEach(function (k) {
      var a = table[k]; if (!a || !a.kw) return;
      var r = a.kw instanceof RegExp ? a.kw : new RegExp(a.kw);
      if (r.test(t) || r.test(clean)) {
        var key = a.group || k;
        if (seen[key]) return;
        seen[key] = 1; hits.push({ key: k, a: a });
      }
    });
    return hits;
  }
  function run(text) {
    var raw = String(text || '').trim();
    if (!raw) return { ok: false, reply: '跟我说一句中文就行 😊' };
    var hits = match(raw);
    if (!hits.length) {
      var n2 = normalize(raw);
      if (n2 !== raw) hits = match(n2);
    }
    if (!hits.length) {
      var h = g.ModLoader.hints().slice(0, 4);
      return { ok: false, unmatched: raw, needCloud: true, state: g.GameHost.state(),
        reply: '这句我还没学会 🤔 ' + (h.length ? '试试「' + h.join('」「') + '」' : '现在没有启用任何模组，去「模组」页开几个吧') };
    }
    var n = num(raw), replies = [], acted = [], blocked = [];
    hits.slice(0, 4).forEach(function (h) {
      try {
        var r = h.a.run(g.GameHost, { num: n, text: raw });
        if (r && r.supported === false) blocked.push(h.a.hint + '（' + (r.reason || '当前游戏不支持') + '）');
        else {
          var msg = typeof h.a.reply === 'function' ? h.a.reply(g.GameHost, { num: n }) : (h.a.reply || '照做了 ✨');
          replies.push(msg); acted.push(h.key);
        }
      } catch (e) { blocked.push(h.a.hint + '：' + e.message); }
    });
    var st = g.GameHost.state();
    var tail = (st && typeof st.pop === 'number') ? '现在 ' + st.pop + ' 人 · ' + st.sheep + ' 羊 · ' + st.weatherCn + '。' : '';
    return {
      ok: acted.length > 0, actions: acted, blocked: blocked, state: st,
      reply: replies.join(' ') + (tail && acted.length ? ' ' + tail : '') +
        (blocked.length ? ' ⚠️ ' + blocked.join('；') : '')
    };
  }
  g.ZhimaAgent = { run: run, num: num, normalize: normalize, match: match };
})(window);
