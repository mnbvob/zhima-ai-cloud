// 芝麻锤 PWA Service Worker（v6.0 重写）
// ---------------------------------------------------------------
// 职责：
//  1) 应用外壳（HTML/CSS/JS）网络优先 + 离线兜底 —— 部署新版本后立刻生效；
//  2) 静态资源（图片/字体）缓存优先 —— 离线也能打开门户；
//  3) 新版本上线时主动通知页面（postMessage），配合「内部自动更新」自动应用。
// 注：真正的「版本号比较」由前端调用 /api/version 完成；本 SW 只负责把新外壳及时换成线上最新。
const CACHE = "zhima-app-v28"; // 框架容器 v2.0：内置世界盒子 + 事件盒子 + NML 模组包，清旧缓存让门户入口立刻生效
const SHELL = [
  "./", "/", "/portal.html", "/portal.css", "/core.js", "/index.html",
  "/lab.html", "/deploy.html", "/auto.html",
  "/manifest.json", "/icon.png", "/appupdate.js",
  // v7.8 框架 APP：网络优先 + 离线兜底，装到桌面后断网也能打开
  "/framework.html", "/framework-manifest.json",
  "/gamehost.js", "/modloader.js", "/mods.js", "/aiagent.js", "/gameai.js",
];
// 自动建站的接口与专属服务器反代必须永远走网络；/auto.html 页面本身仍走「网络优先 + 离线兜底」
// 中文说明页 / 日志页 / 一键脚本：内容会随升级变化，绝不能被旧缓存挡住（v7.6）
const NO_CACHE_PATH = [
  "/api/", "/admin/api/", "/health", "/status", "/version.json", "/auto/",
  "/start.html", "/jianyun.html", "/openlocal.html", "/logs.html",
  "/weblog.txt", "/jy", "/jy.txt", "/jy.sh",
  // 世界盒子 AI / 框架容器：下载页、安装包、模组包、框架页、效果图全部永不缓存，保证拿到最新版
  "/worldbox-ai.html", "/worldbox-ai", "/wbai", "/wbmod", "/wbmods", "/wbframe",
  "/framework.html", "/worldbox-app.html",
  "/wbai-home.png", "/wbai-mods.png", "/wbai-acts.png", "/wbai-panel.png",
  "/wbai-framework.png", "/wbai-app-fw.png", "/wbai-app-event.png",
  "/wbai-app-packs.png", "/wbai-app-src.png",
];
const API_PREFIX = NO_CACHE_PATH;

self.addEventListener("install", (e) => {
  self.skipWaiting(); // 新 SW 直接激活，缩短更新等待
  e.waitUntil(
    caches.open(CACHE).then((c) =>
      Promise.allSettled(SHELL.map((a) => c.add(a).catch(() => {})))
    )
  );
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    (async () => {
      // 清理旧缓存
      const keys = await caches.keys();
      await Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)));
      await self.clients.claim();
      // 通知所有已打开页面：新版本已就绪
      const cls = await self.clients.matchAll({ includeUncontrolled: true });
      cls.forEach((c) => c.postMessage({ type: "sw-updated", cache: CACHE }));
    })()
  );
});

// 页面可主动要求跳过等待（用于「内部自动更新」一键应用）
self.addEventListener("message", (e) => {
  if (e.data && e.data.type === "skip-waiting") self.skipWaiting();
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  // 接口 / 健康检查 / 版本元数据：永远走网络，保证数据新鲜
  if (API_PREFIX.some((p) => url.pathname.startsWith(p))) return;
  // 安装包、资源包、在线安装脚本、校验值与说明：绝对不进缓存，永远拿最新版本
  if (/\.(apk|zip|bin|tar|gz|tgz|txt)$/i.test(url.pathname)) return;

  const isShell =
    SHELL.indexOf(url.pathname) >= 0 ||
    url.pathname.endsWith(".css") ||
    url.pathname.endsWith(".js");

  if (isShell) {
    // 外壳：网络优先，失败回退缓存（离线可用）
    e.respondWith(
      fetch(req)
        .then((resp) => {
          if (resp.ok && resp.type === "basic") {
            const cp = resp.clone();
            caches.open(CACHE).then((c) => c.put(req, cp)).catch(() => {});
          }
          return resp;
        })
        .catch(() =>
          caches.match(req).then((r) => r || caches.match("./portal.html"))
        )
    );
    return;
  }

  // 其余静态资源：缓存优先，离线可用；缺失再回源
  e.respondWith(
    caches.match(req).then(
      (r) =>
        r ||
        fetch(req)
          .then((resp) => {
            if (resp.ok && resp.type === "basic") {
              const cp = resp.clone();
              caches.open(CACHE).then((c) => c.put(req, cp)).catch(() => {});
            }
            return resp;
          })
          .catch(() => caches.match("./portal.html"))
    )
  );
});
