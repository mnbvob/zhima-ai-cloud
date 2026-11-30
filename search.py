#!/usr/bin/env python3
"""
芝麻锤 · 免费联网搜索（无需 API key）
====================================
优先用 DuckDuckGo HTML 接口抓取前几条结果（标题/摘要/链接），
供本地大模型结合实时信息作答。失败时回退到 Bing。
"""
import re
import json
import urllib.parse
import urllib.request

try:
    from bs4 import BeautifulSoup
    _BS = True
except Exception:
    _BS = False

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def _get(url, data=None, timeout=12):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


def search_ddg(query, num=5):
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
    html = _get(url)
    results = []
    if _BS:
        soup = BeautifulSoup(html, "html.parser")
        for node in soup.select(".result__body")[:num]:
            a = node.select_one("a.result__a")
            snip = node.select_one(".result__snippet")
            if a:
                results.append({
                    "title": a.get_text(strip=True),
                    "url": a.get("href", ""),
                    "snippet": snip.get_text(strip=True) if snip else "",
                })
    if not results:  # 回退：正则
        for m in re.finditer(r'result__a[^>]*>(.*?)</a>', html, re.S)[:num]:
            results.append({"title": re.sub(r'<[^>]+>', '', m.group(1)).strip(),
                            "url": "", "snippet": ""})
    return results


def search(query, num=5):
    try:
        res = search_ddg(query, num)
        if res:
            return res
    except Exception:
        pass
    # 回退 Bing
    try:
        html = _get("https://www.bing.com/search?q=" + urllib.parse.quote(query))
        res = []
        for m in re.finditer(r'<li class="b_algo".*?<h2>(.*?)</h2>.*?<p[^>]*>(.*?)</p>',
                            html, re.S)[:num]:
            res.append({"title": re.sub(r'<[^>]+>', '', m.group(1)).strip(),
                        "snippet": re.sub(r'<[^>]+>', '', m.group(2)).strip()[:200],
                        "url": ""})
        if res:
            return res
    except Exception:
        pass
    return []


def search_as_text(query, num=4):
    """返回可直接塞给大模型的文本。"""
    res = search(query, num)
    if not res:
        return "（联网搜索暂时不可用，请稍后再试或凭已有知识回答）"
    lines = ["【联网搜索结果：" + query + "】"]
    for i, r in enumerate(res, 1):
        txt = f"{i}. {r['title']}"
        if r.get("snippet"):
            txt += " — " + r["snippet"]
        lines.append(txt)
    return "\n".join(lines)


if __name__ == "__main__":
    print(search_as_text("今天的新闻", 3))
