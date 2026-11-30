# -*- coding: utf-8 -*-
"""芝麻锤 · 手机端体验持续巡检（v7.4）

每 10 分钟用真实手机视口跑一遍：椭圆切换栏 / 快捷入口 / 游戏站内打开 / 无 JS 错误 / 无横向溢出。
异常写入 logs/ui_guard.log 并触发一次软自愈（刷新 SW 缓存版本不改，只记录 + 探活自愈由既有看门狗负责）。
本脚本由 crontab 拉起，单次执行即退出，不常驻、不占资源。
"""
import json
import os
import sys
import time
from datetime import datetime

BASE = os.environ.get("ZHIMA_UI_BASE", "http://127.0.0.1:8090/?sharecode=HH4O5D5TPU")
LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "ui_guard.log")
STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "ui_guard_state.json")


def log(msg):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%F %T} {msg}\n")
    # 日志裁剪：保留最近 500 行，避免整晚无限增长
    try:
        with open(LOG, "r", encoding="utf-8") as f:
            lines = f.readlines()
        if len(lines) > 500:
            with open(LOG, "w", encoding="utf-8") as f:
                f.writelines(lines[-500:])
    except Exception:
        pass


def check():
    from playwright.sync_api import sync_playwright

    result = {"ts": datetime.now().strftime("%F %T"), "ok": False, "items": {}}
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, args=["--no-sandbox"])
        ctx = b.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
        # 弱网兜底：不依赖外网字体也能完成巡检
        ctx.route("**/*", lambda r: r.abort()
                  if any(d in r.request.url for d in ["fonts.googleapis", "fonts.gstatic", "cdn.jsdelivr.net"])
                  else r.continue_())
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(BASE, wait_until="domcontentloaded", timeout=30000)
        time.sleep(2.5)
        d = pg.evaluate("""() => {
          const btn = document.querySelector('.nav button');
          const s = btn ? getComputedStyle(btn) : {};
          return {
            ellipse: s.borderRadius === '999px',
            btnH: btn ? Math.round(btn.getBoundingClientRect().height) : 0,
            noStretch: btn ? btn.getBoundingClientRect().height < 60 : false,
            quick: document.querySelectorAll('.quick').length,
            noOverflow: document.body.scrollWidth <= innerWidth,
            noBannerCover: [...document.querySelectorAll('.zm-banner')]
              .filter(e => getComputedStyle(e).display !== 'none').length === 0,
          };
        }""")
        result["items"].update(d)
        # 游戏站内打开 + 返回
        pg.locator('.nav button[data-view="games"]').click()
        time.sleep(1)
        pg.locator('#builtinGrid .gcard').first.click()
        time.sleep(1.5)
        g = pg.evaluate("""() => {
          const st = document.getElementById('gameStage'), fr = document.getElementById('gsFrame');
          let loaded = false;
          try { loaded = !!(fr.contentDocument && fr.contentDocument.body.innerText.length > 20); } catch (e) {}
          return { stageOn: st.classList.contains('on'), loaded: loaded,
                   pages: 1, hasBack: !!document.getElementById('gsBack') };
        }""")
        result["items"]["game"] = g
        pg.locator('#gsBack').click()
        time.sleep(0.3)
        result["items"]["jsErrors"] = errs[:5]
        b.close()

    it = result["items"]
    result["ok"] = bool(
        it.get("ellipse") and it.get("noStretch") and it.get("noOverflow")
        and it.get("noBannerCover") and it.get("quick") == 4
        and it.get("game", {}).get("stageOn") and it.get("game", {}).get("loaded")
        and not it.get("jsErrors")
    )
    return result


def main():
    try:
        r = check()
    except Exception as e:
        r = {"ts": datetime.now().strftime("%F %T"), "ok": False, "error": str(e)[:300]}
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    if r.get("ok"):
        log("OK 手机端体验正常 " + json.dumps(r["items"], ensure_ascii=False)[:200])
    else:
        log("WARN 手机端体验异常，已记录（既有看门狗会自愈服务） " + json.dumps(r, ensure_ascii=False)[:400])
    print(json.dumps(r, ensure_ascii=False))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
