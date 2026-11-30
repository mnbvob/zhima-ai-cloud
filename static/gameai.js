/* ===================================================================
   芝麻 AI · 游戏内控制桥（gameai.js）
   -------------------------------------------------------------------
   任何游戏引入本文件，就立刻获得「用中文指挥游戏」的能力：
     1) 接收外层主站播放器发来的中文指令（postMessage）
     2) 本地离线执行通用控制：开始 / 重开 / 暂停 / 上下左右 / 点击
     3) 本地听不懂时，请主站代理调用云端芝麻 AI 理解，再执行
     4) 把 AI 的中文回话与游戏状态回报给主站显示
   生成游戏带 CSP connect-src:'none'，所以云端请求必须由主站代理。
   简云本机 / 断网时自动只用离线能力，不发任何请求。

   游戏若想提供专属能力，可注册：
     window.ZhimaAI.register({ name:'我的游戏', onCommand:function(text){...}, state:function(){...} });
   =================================================================== */
(function () {
  'use strict';
  var inFrame = false;
  try { inFrame = (window.top !== window.self); } catch (e) { inFrame = true; }

  var hooks = null;          // 游戏注册的专属处理器
  var bridgeOK = inFrame;    // 只有嵌在主站里才有代理 AI 可用
  var pending = {};          // id -> 回调
  var seq = 0;

  function post(type, data) {
    try {
      if (window.parent && window.parent !== window.self)
        window.parent.postMessage({ __zhima: type, data: data }, '*');
    } catch (e) {}
  }
  function deck() { return String(location.pathname).split('/').pop().replace('.html', ''); }

  /* ---------- 通用控制：对任何游戏都尽量做点什么 ---------- */
  function findButton(words) {
    var bs = document.querySelectorAll('button, [role="button"], a.btn, .btn, input[type="button"]');
    for (var i = 0; i < bs.length; i++) {
      var t = (bs[i].textContent || bs[i].value || '').trim();
      for (var j = 0; j < words.length; j++)
        if (t.indexOf(words[j]) >= 0) return bs[i];
    }
    return null;
  }
  function clickCenter() {
    var f = document.getElementById('field') || document.querySelector('canvas') || document.body;
    var r = f.getBoundingClientRect();
    var x = r.left + r.width / 2, y = r.top + r.height / 2;
    var el = document.elementFromPoint(x, y) || f;
    try {
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, clientX: x, clientY: y }));
      el.dispatchEvent(new MouseEvent('touchstart', { bubbles: true }));
    } catch (e) {}
  }
  function key(k) {
    var names = { '上': 'ArrowUp', '下': 'ArrowDown', '左': 'ArrowLeft', '右': 'ArrowRight' };
    var code = names[k] || k;
    try {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: code, bubbles: true }));
      window.dispatchEvent(new KeyboardEvent('keydown', { key: code, bubbles: true }));
      document.dispatchEvent(new KeyboardEvent('keyup', { key: code, bubbles: true }));
    } catch (e) {}
  }
  function pauseTry() {
    var b = findButton(['暂停', '停止', '结束']);
    if (b) { b.click(); return true; }
    key('Escape');
    return false;
  }
  function readState() {
    var out = {};
    ['s', 'score', 't', 'time'].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) out[id] = (el.textContent || '').trim();
    });
    return out;
  }

  /* ---------- 离线中文理解（通用层，零依赖） ---------- */
  function local(text) {
    var s = String(text || '').trim();
    if (!s) return null;
    var acts = [], label = [];
    // 方向（贪吃蛇 / 2048 / 飞机都能吃键盘事件）
    var dirs = { '往上': '上', '向上': '上', '上': '上', '往下': '下', '向下': '下', '下': '下',
      '往左': '左', '向左': '左', '左': '左', '往右': '右', '向右': '右', '右': '右' };
    var dm = s.match(/往上|向上|往下|向下|往左|向左|往右|向右|[上]/);
    if (s.indexOf('上') >= 0 || s.indexOf('下') >= 0 || s.indexOf('左') >= 0 || s.indexOf('右') >= 0) {
      ['上', '下', '左', '右'].forEach(function (d) {
        if (s.indexOf(d) >= 0) acts.push(function () { key(d); });
      });
      label.push('按了方向键');
    }
    if (/开始|开局|再来|重开|重新|再来一局|玩一局|启动/.test(s)) {
      acts.push(function () {
        var b = findButton(['开始', '再来', '重开', '重新', '启动', '玩']) || document.getElementById('btn');
        if (b) b.click();
      });
      label.push('帮你开了新的一局');
    }
    if (/暂停|停下|别动|停一下|等一下/.test(s)) {
      acts.push(function () { pauseTry(); });
      label.push('暂停了');
    }
    if (/点一下|点击|点中间|戳一下|按一下/.test(s)) {
      acts.push(function () { clickCenter(); });
      label.push('点了一下画面');
    }
    if (/得分|多少分|状态|怎么样|现在|情况/.test(s)) {
      var st = readState();
      return { ok: true, text: '现在得分 ' + (st.s || st.score || '0') + '，时间 ' + (st.t || st.time || '—') + '。' };
    }
    if (!acts.length) return null;
    acts.forEach(function (f) { try { f(); } catch (e) {} });
    return { ok: true, text: '好嘞，' + label.join('，') + ' ✨' };
  }

  /* ---------- 云端理解：交给主站代理（CSP 不允许本页直连） ---------- */
  function cloud(text, cb) {
    if (!bridgeOK) { cb(null); return; }
    var id = ++seq;
    pending[id] = cb;
    post('ask', { id: id, text: text, game: hooks && hooks.name || deck() });
    setTimeout(function () {
      if (pending[id]) { delete pending[id]; cb(null); }
    }, 40000); // 免费模型约 30 秒，留足余量
  }

  /* ---------- 统一入口 ---------- */
  function command(text) {
    var r = null;
    // ① 游戏专属能力优先
    if (hooks && typeof hooks.onCommand === 'function') {
      try { r = hooks.onCommand(text); } catch (e) {}
    }
    // ② 通用离线能力
    if (!r) r = local(text);
    // ③ 还听不懂 → 云端芝麻 AI
    if (!r) {
      cloud(text, function (ans) {
        if (ans) {
          var again = local(ans);      // 标准指令再执行一遍，并把中文结果回报
          if (again && again.ok) {
            post('reply', { text: again.text, ok: true });
            try { post('state', hooks && hooks.state ? hooks.state() : readState()); } catch (e) {}
            return;
          }
        }
        post('reply', {
          text: ans || '这句话我还没学会 🤔 试试「开始」「重开」「往上」「暂停」',
          ok: !!ans
        });
      });
      return { ok: false, pending: true };
    }
    post('reply', { text: r.text, ok: r.ok });
    try { post('state', hooks && hooks.state ? hooks.state() : readState()); } catch (e) {}
    return r;
  }

  /* ---------- 消息通道 ---------- */
  window.addEventListener('message', function (e) {
    var d = e.data;
    if (!d || typeof d !== 'object') return;
    if (d.__zhima === 'cmd') {
      var text = (d.data && d.data.text) || d.text || '';
      command(String(text));
    } else if (d.__zhima === 'answer' && d.data && pending[d.data.id]) {
      var cb = pending[d.data.id];
      delete pending[d.data.id];
      cb(d.data.text || null);
    } else if (d.__zhima === 'ping') {
      post('ready', { name: (hooks && hooks.name) || deck(), bridge: true });
    }
  });

  /* ---------- 对外 API ---------- */
  window.ZhimaAI = {
    register: function (h) {
      hooks = h || {};
      post('ready', { name: hooks.name || deck(), bridge: true,
        state: typeof hooks.state === 'function' ? hooks.state() : readState() });
      return this;
    },
    command: command,
    say: function (text) { post('reply', { text: text, ok: true }); },
    state: function (s) { post('state', s || (hooks && hooks.state ? hooks.state() : readState())); },
    ready: function (name) { post('ready', { name: name || deck(), bridge: true }); }
  };

  // 主动报到，让主站显示「AI 指挥条」
  setTimeout(function () { post('ready', { name: deck(), bridge: true, state: readState() }); }, 350);
})();
