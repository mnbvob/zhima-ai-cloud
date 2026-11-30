/* 芝麻锤 · AI 游戏宿主框架 / mods.js — 已整合进框架的模组
 * ------------------------------------------------------------------
 * 这 8 个模组都是「外挂」：游戏本体源码一行没动，能力全部由这里注册。
 * 每个动作通过 GameHost.invoke() 落到原版游戏内部；
 * needs:'sdk' 的模组需要原版游戏开放内部接口，需要反射兜底的会如实反馈。
 * 用户还可以在 APP 的「模组」页粘贴一段 JS 自己加模组。
 */
(function (g) {
  'use strict';
  var M = g.ModLoader;

  /* 动作工厂：hint=中文指令，kw=匹配规则，name=统一动作名，opt=参数，reply=中文回话 */
  function A(hint, kw, name, opt, reply) {
    return {
      hint: hint, kw: kw, group: name + '#' + hint,
      run: function (host, ctx) {
        var o = Object.assign({}, opt || {});
        if (o.n == null) o.n = ctx.num;
        o.text = ctx.text;
        return host.invoke(name, o);
      },
      reply: reply
    };
  }
  function stateText(host) {
    var s = host.state();
    if (s && typeof s.pop === 'number') {
      return '世界里现在 ' + s.pop + ' 位村民、' + s.sheep + ' 只羊、' + s.wolf + ' 只狼、' +
        s.houses + ' 间房，天气' + s.weatherCn + '，' + (s.war ? '部落正在交战 ⚔️' : '大家相安无事 🕊️') + '。';
    }
    if (s && s.mode === 'cross') return '这个网址的游戏和框架不同源，我只能读到界面，读不到它内部的对象。';
    return '这个原版游戏里：' + (s['页面'] || '未命名') + '，' + (s['按钮'] || 0) +
      ' 个按钮、' + (s['画布'] || 0) + ' 块画布。';
  }

  /* ① 时间控制 —— 通用，任何原版游戏都能用 */
  M.register({
    id: 'time', name: '时间控制', icon: '⏱️', builtin: true, needs: 'any',
    desc: '暂停、继续、加速、减速。开放内部接口的游戏用原生时间轴，其它游戏用拦截帧循环。',
    actions: {
      pause: A('暂停', /暂停|停下|别动|停一停|定住|歇一会|先停/, 'pause', {}, '把时间停住了 ⏸'),
      resume: A('继续', /继续|动起来|取消暂停|走起来|恢复运行/, 'resume', {}, '世界又动起来了 ▶'),
      fast: A('时间加速', /加速|快进|快一点|三倍|时间快|变快/, 'speed', { n: 3 }, '时间调到 3 倍速 ⏩'),
      slow: A('恢复正常速度', /恢复正常速度|减速|慢一点|慢点|正常速度/, 'speed', { n: 1 }, '恢复正常速度')
    }
  });

  /* ② 天气与灾害 —— 需要原版游戏开放内部接口 */
  M.register({
    id: 'weather', name: '天气与灾害', icon: '🌦️', builtin: true, needs: 'sdk',
    desc: '下雨、天晴、下雪、雷暴，以及陨石、闪电、洪水、龙卷风、火山、治愈。直接改游戏里的天气与灾害对象。',
    actions: {
      rain: A('下一场雨', /下雨|降雨|来场雨|下场雨|一场雨|下点雨|来点雨|雨水|淋雨|下起雨|要下雨|给下点雨/, 'weather', { v: 'rain' }, '下起雨来了 🌧️'),
      sun: A('天晴吧', /天晴|出太阳|放晴|晴天|别下了|雨停|停雨/, 'weather', { v: 'sun' }, '云散了，出太阳 ☀️'),
      snow: A('下雪', /下雪|飘雪|雪天/, 'weather', { v: 'snow' }, '飘起雪来了 ❄️'),
      storm: A('来场雷暴', /雷暴|雷雨天|暴风雨|暴雨|打雷/, 'weather', { v: 'storm' }, '雷暴来了 ⛈️'),
      meteor: A('扔个陨石', /陨石|流星|天外飞石|砸下来/, 'meteor', { r: 6 }, '砸下 1 颗陨石 ☄️'),
      bolt: A('劈一道闪电', /闪电|雷击|劈一道/, 'cmd', {}, '劈下一道闪电 ⚡'),
      flood: A('发洪水', /洪水|发大水|水灾/, 'cmd', {}, '洪水漫上来了 🌊'),
      tornado: A('来个龙卷风', /龙卷风|旋风/, 'cmd', {}, '龙卷风卷起来了 🌪️'),
      volcano: A('火山爆发', /火山|岩浆喷/, 'cmd', {}, '火山喷发了 🌋'),
      heal: A('治愈所有人', /治愈|治好|恢复生机|灭火|把火灭了/, 'heal', {}, '大家都治好了，火也灭了 💚')
    }
  });

  /* ③ 万物生成 */
  M.register({
    id: 'spawn', name: '万物生成', icon: '🐑', builtin: true, needs: 'sdk',
    desc: '往世界里放村民、羊、狼、房子，或种森林、造山、挖水、铺草地。数量支持中文数字。',
    actions: {
      sheep: A('放一群羊', /羊/, 'spawn', { type: 'sheep' }, '放进一群羊 🐑'),
      villager: A('来二十位村民', /村民|来点人|加人|人口|居民/, 'spawn', { type: 'villager' }, '新来了一批村民 👨‍🌾'),
      wolf: A('放几只狼', /狼/, 'spawn', { type: 'wolf' }, '放进几只狼 🐺'),
      house: A('盖房子', /房子|盖房|房屋|建房子|盖几间/, 'spawn', { type: 'house' }, '盖起了新房子 🏠'),
      forest: A('种一片森林', /森林|种树|树林|树木/, 'spawn', { type: 'forest' }, '长出一片森林 🌲'),
      hill: A('造山', /造山|堆山|来座山|山脉|山丘/, 'spawn', { type: 'hill' }, '隆起一片山 ⛰️'),
      water: A('挖水', /挖水|造湖|开河|水域|一片水|湖泊/, 'spawn', { type: 'water' }, '挖出一片水域 💧'),
      grass: A('铺草地', /草地|草坪|绿地|平地/, 'spawn', { type: 'grass' }, '铺上青草地 🌿')
    }
  });

  /* ④ 部落外交 */
  M.register({
    id: 'diplomacy', name: '部落外交', icon: '⚔️', builtin: true, needs: 'sdk',
    desc: '让部落开战、恢复和平、发瘟疫，或者把整个世界推倒重来。',
    actions: {
      war: A('让部落开战', /开战|打仗|战争|打起来|开打/, 'war', { v: true }, '部落开战了 ⚔️'),
      peace: A('让大家和平', /和平|停战|别打了|和好/, 'war', { v: false }, '大家和好了 🕊️'),
      plague: A('发瘟疫', /瘟疫|瘟病|传染病/, 'cmd', {}, '瘟疫蔓延开了 🦠'),
      reset: A('换个新世界', /换个新世界|新世界|重置世界|重造|再造一个|重新开始世界/, 'reset', {}, '换了一块新大陆 🌍')
    }
  });

  /* ⑤ 输入模拟 —— 通用，任何原版游戏都能用（含 2048 / 贪吃蛇等经典游戏） */
  M.register({
    id: 'input', name: '输入模拟', icon: '👆', builtin: true, needs: 'any',
    desc: '把中文变成游戏真正收得到的键盘/触摸事件：上下左右、点一下、开始、再来一局。不挑游戏。',
    actions: {
      up: { hint: '往上', kw: /往上|向上|上滑|按上|朝上|↑/, group: 'press#up',
        run: function (h) { return h.invoke('press', { key: 'ArrowUp', code: 'ArrowUp' }); }, reply: '往上 ↑' },
      down: { hint: '往下', kw: /往下|向下|下滑|按下|朝下|↓/, group: 'press#down',
        run: function (h) { return h.invoke('press', { key: 'ArrowDown', code: 'ArrowDown' }); }, reply: '往下 ↓' },
      left: { hint: '往左', kw: /往左|向左|左滑|按左|朝左|←/, group: 'press#left',
        run: function (h) { return h.invoke('press', { key: 'ArrowLeft', code: 'ArrowLeft' }); }, reply: '往左 ←' },
      right: { hint: '往右', kw: /往右|向右|右滑|按右|朝右|→/, group: 'press#right',
        run: function (h) { return h.invoke('press', { key: 'ArrowRight', code: 'ArrowRight' }); }, reply: '往右 →' },
      tap: { hint: '点一下', kw: /点一下|点屏幕|轻点|戳一下/, group: 'tap',
        run: function (h) {
          var c = h.doc && h.doc.querySelector('canvas');
          if (c) { var r = c.getBoundingClientRect(); return h.invoke('tap', { x: r.width / 2, y: r.height / 2 }); }
          return h.invoke('click', { sel: 'button' });
        }, reply: '在画面中间点了一下 👆' },
      start: { hint: '开始游戏', kw: /开始游戏|开局|开一局|点开始|玩起来/, group: 'start',
        run: function (h) {
          var r = h.invoke('click', { sel: 'button' });
          return r.supported ? r : h.invoke('cmd', { text: '开始游戏' });
        }, reply: '帮你开了局 ✨' },
      again: { hint: '再来一局', kw: /再来一局|重新开局|重玩|再玩一次/, group: 'again',
        run: function (h) {
          var bs = h.doc ? h.doc.querySelectorAll('button') : [];
          for (var i = 0; i < bs.length; i++) if (/重|再|新/.test(bs[i].textContent)) { bs[i].click(); return { supported: true }; }
          return h.invoke('cmd', { text: '重新开始' });
        }, reply: '重新来一局 🔄' }
    }
  });

  /* ⑥ 存档快照 —— 通用 */
  M.register({
    id: 'snapshot', name: '存档快照', icon: '💾', builtin: true, needs: 'any',
    desc: '把游戏当前内部状态存下来、读回来、列出来。原版游戏不用配合。',
    actions: {
      save: { hint: '存个档', kw: /存个档|存档|保存一下|记一下|存一下/, group: 'snap#save',
        run: function (h) { h.snapshot('默认'); return { supported: true }; },
        reply: function (h) { var s = h.state(); return '存好了 💾' + (typeof s.pop === 'number' ? ' 当时 ' + s.pop + ' 人 · ' + s.sheep + ' 羊' : ''); } },
      load: { hint: '读档', kw: /读档|恢复存档|载入存档|回到刚才/, group: 'snap#load',
        run: function (h) { return h.restore('默认') ? { supported: true } : { supported: false, reason: '还没有存过档' }; },
        reply: function (h) { var x = h.restore('默认'); return x ? '读回刚才那份存档了 📂' : '还没有存档'; } },
      list: { hint: '看看存档', kw: /有哪些存档|看看存档|存档列表/, group: 'snap#list',
        run: function () { return { supported: true }; },
        reply: function (h) { var a = h.listSnaps(); return a.length ? '现在有 ' + a.length + ' 份存档：' + a.join('、') : '还没有存过档'; } }
    }
  });

  /* ⑦ 世界检视 —— 通用，直接读游戏内部对象 */
  M.register({
    id: 'inspect', name: '世界检视', icon: '🔍', builtin: true, needs: 'any',
    desc: '读游戏内部实时状态、列出游戏自己新增的全局对象（就是「游戏里面的东西」）、告诉我你能听懂哪些话。',
    actions: {
      status: { hint: '现在怎么样', kw: /现在怎么样|现在啥样|啥情况|报告|状态|统计|多少人|多少羊|看看世界/, group: 'insp#status',
        run: function () { return { supported: true }; }, reply: stateText },
      objects: { hint: '看看内部对象', kw: /内部对象|有什么东西|游戏里有什么|对象列表|里面有什么/, group: 'insp#objects',
        run: function () { return { supported: true }; },
        reply: function (h) {
          var a = h.inspect().objects || [];
          return a.length ? '我从这个原版游戏里看到 ' + a.length + ' 个内部对象：' + a.slice(0, 6).map(function (x) { return x.path + '(' + x.type + ')'; }).join('、') + '。AI 和它们在一个环境里。'
            : '这个游戏没有暴露额外的全局对象，我通过界面元素来控制它。';
        } },
      help: { hint: '能做什么', kw: /能做什么|会什么|怎么玩|教我|帮助|说明|指令/, group: 'insp#help',
        run: function () { return { supported: true }; },
        reply: function () { var h = g.ModLoader.hints(); return '现在启用的模组让我听懂这些：' + h.slice(0, 12).join('、') + '。也可以去「模组」页自己加。'; } }
    }
  });

  /* ⑧ 口语理解 —— 基础模组，扩展 AI 的中文口语归一化（关掉后 AI 就听不懂口语） */
  M.register({
    id: 'chinese', name: '口语理解', icon: '🗣️', builtin: true, needs: 'any',
    desc: '把「来点雨吧」「弄几只羊来」「开一局呗」这类口语翻成标准指令。关掉它，AI 就只听得懂标准说法。',
    actions: {},
    normalize: function (t) {
      var m = [
        [/来点雨|弄点雨|下点雨|要下雨|给下点雨|来场雨吧/, '下一场雨'],
        [/雨停|别下了|出太阳|放晴|天晴/, '天晴吧'],
        [/弄几只羊|来几只羊|放点羊|加点羊|羊来点/, '放一群羊'],
        [/来点村民|加些人|多来点人|弄点人|来点居民/, '来二十位村民'],
        [/开一局呗|开始吧|开整|走起|玩起来|整起来/, '开始游戏'],
        [/歇一会|停一下|先别动|先停停/, '暂停'],
        [/现在啥样|啥情况|看看情况|报告一下|啥状态/, '现在怎么样'],
        [/弄片林子|来点树|种点树/, '种一片森林'],
        [/砸一下|来块陨石|天外飞石/, '扔个陨石']
      ];
      for (var i = 0; i < m.length; i++) if (m[i][0].test(t)) return m[i][1];
      return t;
    }
  });

  /* 供 APP 里「自己加模组」用的最简模板（不会被自动注册） */
  g.ZhimaModTemplate =
    'ModLoader.register({\n' +
    '  id: "我的模组", name: "我的模组", icon: "🧩", desc: "我自己加的一条指令",\n' +
    '  actions: {\n' +
    '    hi: { hint: "打个招呼", kw: /打招呼|问个好/, group: "my#hi",\n' +
    '      run: function(host, ctx){ return host.invoke("cmd", {text: ctx.text}); },\n' +
    '      reply: "你好呀，模组生效了 🧩" }\n' +
    '  }\n' +
    '});';
})(window);
