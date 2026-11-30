/* =====================================================================
 * 芝麻锤 · 更新中心 / 内部自动更新 / 安装引导  (v6.0)
 * ---------------------------------------------------------------------
 * 职责：
 *  1) 注册并管理 Service Worker，支持「内部自动更新」自动应用新版本；
 *  2) 调用 /api/version 检测是否有新版本，发现后弹横幅 + 角标提示；
 *  3) 提供「更新中心」弹窗：当前版本 / 最新版本 / 更新日志 / 检查更新 / 立即更新 / 自动更新开关；
 *  4) 提供「安装到手机桌面」引导（beforeinstallprompt + 手动步骤）。
 * 说明：本脚本自包含（自带样式与 DOM），对 portal.html 结构零侵入。
 * ===================================================================== */
(function () {
  "use strict";
  var KEY_AUTO = "zhima.auto_update";
  var KEY_SEEN = "zhima.seen_version";
  var CHECK_MS = 10 * 60 * 1000; // 自动更新开启时每 10 分钟轮询一次

  var state = {
    running: "…",
    latest: "…",
    updateAvailable: false,
    auto: (function () { try { return localStorage.getItem(KEY_AUTO) === "1"; } catch (e) { return false; } })(),
    swReg: null,
    deferredPrompt: null,
  };

  /* ---------- 注入样式 ---------- */
  function injectCSS() {
    var css = [
      ".zm-up-fab{position:fixed;bottom:16px;right:16px;top:auto;z-index:60;width:40px;height:40px;border-radius:50%;",
      "border:1px solid rgba(255,177,92,.5);background:rgba(20,17,13,.9);color:#ffb15c;font-size:20px;",
      "display:grid;place-items:center;cursor:pointer;box-shadow:0 4px 16px rgba(0,0,0,.4)}",
      ".zm-up-fab .badge{position:absolute;top:-4px;right:-4px;min-width:18px;height:18px;border-radius:9px;",
      "background:#ff4d4f;color:#fff;font-size:11px;line-height:18px;text-align:center;padding:0 4px;display:none}",
      /* v7.4 横幅改为正常流，插到 body 最前：不再 fixed 覆盖顶栏导航、不与悬浮按钮重叠 */
      ".zm-banner{position:relative;z-index:5;flex:0 0 auto;background:linear-gradient(90deg,#2a1d0c,#3a2a12);",
      "color:#ffe6c2;font-size:13px;padding:7px 14px;display:none;align-items:center;gap:10px;",
      "box-shadow:0 2px 12px rgba(0,0,0,.4)}",
      ".zm-banner b{color:#ffb15c}",
      ".zm-banner .x{cursor:pointer;opacity:.7;font-size:18px;flex:none;line-height:1}",
      ".zm-banner button{margin-left:auto;background:#ffb15c;color:#1a1208;border:0;border-radius:999px;padding:6px 14px;font-weight:700;cursor:pointer;flex:none}",
      ".zm-modal{position:fixed;inset:0;z-index:80;background:rgba(0,0,0,.6);display:none;align-items:center;justify-content:center;padding:16px}",
      ".zm-modal.on{display:flex}",
      ".zm-card{width:100%;max-width:420px;max-height:86vh;overflow:auto;background:#161310;border:1px solid #2c2519;border-radius:16px;padding:18px;color:#efe7da}",
      ".zm-card h3{margin:0 0 4px;font-size:18px;color:#ffb15c}",
      ".zm-row{display:flex;justify-content:space-between;align-items:center;font-size:13px;margin:8px 0;color:#cbbda8}",
      ".zm-row .v{color:#fff;font-weight:700}",
      ".zm-notes{list-style:none;padding:0;margin:10px 0;font-size:13px;line-height:1.7;color:#d7cab6}",
      ".zm-notes li{padding-left:18px;position:relative;margin-bottom:6px}",
      ".zm-notes li:before{content:'•';color:#ffb15c;position:absolute;left:2px}",
      ".zm-actions{display:flex;gap:10px;margin-top:12px}",
      ".zm-actions button{flex:1;border:0;border-radius:10px;padding:11px;font-weight:700;cursor:pointer;font-size:14px}",
      ".zm-btn-primary{background:#ffb15c;color:#1a1208}",
      ".zm-btn-ghost{background:#2a241b;color:#efe7da;border:1px solid #3a3225!important}",
      ".zm-switch{display:inline-flex;align-items:center;gap:8px;cursor:pointer;font-size:13px}",
      ".zm-switch input{width:18px;height:18px;accent-color:#ffb15c}",
      ".zm-status{font-size:12px;color:#9a8e7c;margin-top:8px;min-height:16px}",
      "@media (max-width:480px){.zm-card{max-width:100%}}",
    ].join("");
    var s = document.createElement("style");
    s.textContent = css;
    document.head.appendChild(s);
  }

  /* ---------- 注入 DOM ---------- */
  function el(tag, cls, html) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (html != null) e.innerHTML = html;
    return e;
  }
  function buildUI() {
    // 悬浮更新按钮
    var fab = el("button", "zm-up-fab", "⬆<span class='badge' id='zmBadge'>1</span>");
    fab.id = "zmUpFab";
    fab.title = "更新中心";
    fab.onclick = openModal;
    document.body.appendChild(fab);

    // v7.4 更新横幅：改为正常流并插到 body 最前，不再 fixed 遮挡顶栏
    var banner = el("div", "zm-banner");
    banner.id = "zmBanner";
    banner.innerHTML = "<span>🔔 发现新版本 <b id='zmBNVer'>…</b>，点击更新</span><button id='zmBNBtn'>立即更新</button><span class='x' id='zmBNX'>×</span>";
    document.body.insertBefore(banner, document.body.firstChild);

    // 安装横幅（同样正常流，紧随其后）
    var install = el("div", "zm-banner");
    install.id = "zmInstall";
    install.style.background = "linear-gradient(90deg,#0c2230,#103040)";
    install.innerHTML = "<span>📲 把芝麻锤「安装到手机桌面」，像 APP 一样随时打开</span><button id='zmInstallBtn'>安装</button><span class='x' id='zmInstallX'>×</span>";
    document.body.insertBefore(install, banner.nextSibling);

    // 更新中心弹窗
    var modal = el("div", "zm-modal");
    modal.id = "zmModal";
    modal.innerHTML =
      "<div class='zm-card'>" +
      "<h3>更新中心</h3>" +
      "<div class='zm-row'><span>当前版本</span><span class='v' id='zmCur'>…</span></div>" +
      "<div class='zm-row'><span>最新版本</span><span class='v' id='zmNew'>…</span></div>" +
      "<div class='zm-row'><span>发布日期</span><span class='v' id='zmDate'>—</span></div>" +
      "<ul class='zm-notes' id='zmNotes'></ul>" +
      "<label class='zm-switch'><input type='checkbox' id='zmAuto'> 开启「内部自动更新」（发现新版本自动应用）</label>" +
      "<div class='zm-status' id='zmStatus'></div>" +
      "<div class='zm-actions'>" +
      "<button class='zm-btn-ghost' id='zmCheck'>检查更新</button>" +
      "<button class='zm-btn-primary' id='zmApply'>立即更新</button>" +
      "</div>" +
      "<a id='zmApkBtn' class='zm-btn-ghost' style='display:none;width:100%;margin-top:8px;text-align:center;text-decoration:none' target='_blank' rel='noopener'>📦 下载安卓原生安装包（APK）</a>" +
      "</div>";
    document.body.appendChild(modal);
    modal.onclick = function (e) { if (e.target === modal) modal.classList.remove("on"); };

    // 绑定
    document.getElementById("zmBNBtn").onclick = applyUpdate;
    document.getElementById("zmBNX").onclick = function () { banner.style.display = "none"; };
    document.getElementById("zmInstallBtn").onclick = doInstall;
    document.getElementById("zmInstallX").onclick = function () { install.style.display = "none"; localStorage.setItem("zhima.install_dismiss", "1"); };
    document.getElementById("zmCheck").onclick = function () { setStatus("正在检查更新…"); checkVersion(true); };
    document.getElementById("zmApply").onclick = applyUpdate;
    var auto = document.getElementById("zmAuto");
    auto.checked = state.auto;
    auto.onchange = function () {
      state.auto = auto.checked;
      try { localStorage.setItem(KEY_AUTO, auto.checked ? "1" : "0"); } catch (e) {}
      setStatus(auto.checked ? "已开启内部自动更新，将每 10 分钟检查一次。" : "已关闭内部自动更新。");
      if (auto.checked) checkVersion(true);
    };
  }

  function setStatus(t) { var s = document.getElementById("zmStatus"); if (s) s.textContent = t || ""; }
  function badge(on) { var b = document.getElementById("zmBadge"); if (b) b.style.display = on ? "block" : "none"; }

  /* v7.4 手机端静默应用：横幅/悬浮按钮已隐藏，检测到新版本时后台自动刷新一次。
     sessionStorage 按版本做一次性标记，彻底避免"发现新版本→刷新→又发现→再刷新"的死循环。
     保护：用户正在交互 / 游戏全屏 / 页面隐藏时不刷新，等空闲或下次打开再自然生效，避免打断操作。 */
  function silentApply(ver) {
    var v = ver || "v7.4";
    try {
      // 用 localStorage 持久化：同一版本全生命周期只静默刷新一次，之后每次打开都直接是新版
      if (localStorage.getItem("zhima.auto.applied") === v) return false;
      localStorage.setItem("zhima.auto.applied", v);
    } catch (e) { return false; }
    var idleSince = Date.now(), started = Date.now();
    ["touchstart", "click", "keydown"].forEach(function (t) {
      document.addEventListener(t, function () { idleSince = Date.now(); }, { passive: true });
    });
    var tick = setInterval(function () {
      if (document.hidden) return;                       // 切到后台不打扰
      var stage = document.getElementById("gameStage");
      if (stage && stage.classList.contains("on")) return; // 正在玩游戏，绝不打断
      var force = Date.now() - started > 30000;          // 30 秒兜底：不无限等待
      if (!force && Date.now() - idleSince < 2500) return; // 2.5 秒内有交互，继续等
      clearInterval(tick);
      applyUpdate();
    }, 1200);
    return true;
  }
  function isMobile() { return !!(window.matchMedia && window.matchMedia("(max-width: 720px)").matches); }

  /* ---------- 版本检查 ---------- */
  function checkVersion(verbose) {
    fetch("/api/version", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        state.running = d.running || state.running;
        state.latest = d.latest || state.latest;
        state.updateAvailable = !!d.update_available;
        fillModal(d);
        if (d.update_available) {
          badge(true);
          var bn = document.getElementById("zmBanner");
          document.getElementById("zmBNVer").textContent = d.latest;
          // v7.4 手机端：横幅已隐藏（避免遮挡顶栏），改为静默自动应用（一次性标记防刷新循环）
          if (isMobile()) {
            silentApply(d.latest);
            try { setStatus("发现新版本 " + d.latest + "，正在静默更新…"); } catch (e) {}
          } else {
            bn.style.display = "flex";
            if (state.auto) { setStatus("发现新版本 " + d.latest + "，内部自动更新已触发…"); applyUpdate(); }
            else if (verbose) setStatus("发现新版本 " + d.latest + "，可点击「立即更新」。");
          }
        } else {
          badge(false);
          document.getElementById("zmBanner").style.display = "none";
          if (verbose) setStatus("已是最新版本 " + d.running + "。");
        }
      })
      .catch(function () { if (verbose) setStatus("更新检查失败（网络异常）。"); });
  }

  function fillModal(d) {
    document.getElementById("zmCur").textContent = d.running || "—";
    document.getElementById("zmNew").textContent = d.latest || "—";
    document.getElementById("zmDate").textContent = d.released || "—";
    var ul = document.getElementById("zmNotes");
    ul.innerHTML = "";
    (d.notes || []).forEach(function (n) {
      var li = document.createElement("li");
      li.textContent = n;
      ul.appendChild(li);
    });
    // 若已发布原生 APK（size>0），展示下载入口；否则隐藏，避免坏链
    var apkBtn = document.getElementById("zmApkBtn");
    var apk = d.apk || {};
    if (apkBtn && apk.url && apk.size > 0) {
      apkBtn.href = apk.url;
      apkBtn.setAttribute("download", "");
      apkBtn.style.display = "block";
    } else if (apkBtn) {
      apkBtn.style.display = "none";
    }
  }

  function openModal() {
    var m = document.getElementById("zmModal");
    m.classList.add("on");
    checkVersion(false);
  }

  /* ---------- 应用更新（内部自动更新核心） ---------- */
  function applyUpdate() {
    setStatus("正在应用更新…");
    // 1) 若有等待中的 Service Worker，先让它接管
    if (state.swReg && state.swReg.waiting) {
      state.swReg.waiting.postMessage({ type: "skip-waiting" });
    }
    // 2) 触发 SW 重新拉取新外壳（网络优先会拿到线上最新）
    if (state.swReg) { try { state.swReg.update(); } catch (e) {} }
    // 3) 稍后刷新页面，加载新外壳
    setTimeout(function () { window.location.reload(true); }, 600);
  }

  /* ---------- Service Worker 注册与自动更新 ---------- */
  function initSW() {
    if (!("serviceWorker" in navigator)) return;
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js").then(function (reg) {
        state.swReg = reg;
        // 监听新版本就绪消息
        navigator.serviceWorker.addEventListener("message", function (e) {
          if (e.data && e.data.type === "sw-updated") {
            // v7.4：新外壳就绪时，手机端一律静默应用一次（横幅已隐藏，必须自动生效）
            if (isMobile()) { silentApply(e.data.cache || state.latest); }
            else if (state.auto) { applyUpdate(); }
            else { badge(true); var bn = document.getElementById("zmBanner");
              document.getElementById("zmBNVer").textContent = state.latest;
              bn.style.display = "flex"; setStatus("新版本已就绪，可点击更新。"); }
          }
        });
        // 已有等待中的 SW（部署后立即生效）
        if (reg.waiting) {
          if (state.auto) applyUpdate();
        }
      }).catch(function () {});
    });
  }

  /* ---------- 安装引导 ---------- */
  function isInstalled() {
    if (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches) return true;
    if (navigator.standalone === true) return true; // iOS
    return false;
  }
  function initInstall() {
    if (isInstalled()) return;
    try { if (localStorage.getItem("zhima.install_dismiss") === "1") return; } catch (e) {}
    window.addEventListener("beforeinstallprompt", function (e) {
      e.preventDefault();
      state.deferredPrompt = e;
      document.getElementById("zmInstall").style.display = "flex";
    });
    // 某些浏览器不支持 beforeinstallprompt，给出常驻手动引导
    setTimeout(function () {
      var ins = document.getElementById("zmInstall");
      if (ins && ins.style.display !== "flex" && !isInstalled()) {
        ins.style.display = "flex";
        document.getElementById("zmInstallBtn").textContent = "如何安装";
        document.getElementById("zmInstallBtn").onclick = showInstallHelp;
      }
    }, 4000);
  }
  function doInstall() {
    if (state.deferredPrompt) {
      state.deferredPrompt.prompt();
      state.deferredPrompt.userChoice.then(function () { state.deferredPrompt = null; document.getElementById("zmInstall").style.display = "none"; });
    } else { showInstallHelp(); }
  }
  function showInstallHelp() {
    alert("安装芝麻锤到手机桌面：\n\n安卓 Chrome/Edge：右上角 ⋮ 菜单 →「添加到主屏幕」\niPhone Safari：底部分享 →「添加到主屏幕」\n\n安装后即可像 APP 一样离线打开，并享受自动更新。");
  }

  /* ---------- 启动 ---------- */
  function boot() {
    injectCSS();
    buildUI();
    initSW();
    initInstall();
    checkVersion(false);
    setInterval(function () { if (state.auto) checkVersion(false); }, CHECK_MS);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();

  window.ZHIMA_UPDATE = {
    check: function () { checkVersion(true); },
    apply: applyUpdate,
    open: openModal,
    state: state,
  };
})();
