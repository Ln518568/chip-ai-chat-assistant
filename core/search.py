# -*- coding: utf-8 -*-
import html as html_lib
import re
from urllib.parse import quote, urlparse

import requests

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def _clean(text):
    text = re.sub(r"<[^>]+>", "", text or "")
    return html_lib.unescape(re.sub(r"\s+", " ", text)).strip()


def _fmt(results):
    out = []
    for i, r in enumerate(results[:6], 1):
        title = r.get("title", "")
        url = r.get("url", "")
        content = (r.get("content") or r.get("snippet") or "").strip()
        out.append("[%d] %s\n%s\n%s" % (i, title, url, content[:400]))
    return "\n\n".join(out) if out else "未找到相关结果。"


def _tavily(query, key):
    r = requests.post(
        "https://api.tavily.com/search",
        json={"api_key": key, "query": query, "search_depth": "basic", "max_results": 5},
        timeout=30,
    )
    r.raise_for_status()
    return r.json().get("results", [])


def _bing(query):
    r = requests.get(
        "https://cn.bing.com/search",
        params={"q": query, "mkt": "zh-CN", "setlang": "zh-Hans"},
        headers=UA,
        timeout=20,
    )
    r.raise_for_status()
    results = []
    for block in re.findall(r'<li class="b_algo".*?</li>', r.text, re.S):
        link = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not link:
            continue
        url = html_lib.unescape(link.group(1))
        if url.startswith("/"):
            url = "https://cn.bing.com" + url
        snippet = re.search(r"<p[^>]*>(.*?)</p>", block, re.S)
        results.append({
            "title": _clean(link.group(2)),
            "url": url,
            "content": _clean(snippet.group(1)) if snippet else "",
        })
    return results


def _parse_ddg(html):
    res = []
    for m in re.finditer(r'<a[^>]*class="result-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        res.append({"title": title, "url": m.group(1), "content": ""})
    snips = [re.sub(r"<[^>]+>", "", s).strip() for s in re.findall(r'class="result-snippet"[^>]*>(.*?)</td>', html, re.S)]
    for i, s in enumerate(snips):
        if i < len(res):
            res[i]["content"] = s
    return res


def _duckduckgo(query):
    r = requests.get(
        "https://lite.duckduckgo.com/lite/",
        params={"q": query},
        headers=UA,
        timeout=20,
    )
    r.raise_for_status()
    return _parse_ddg(r.text)


# 中文提问里常见的无信息词，搜之前先剔掉，避免 Bing 只抓住“今天”“多少”给出无关结果
_STOP = ("今天", "现在", "目前", "最近", "实时", "一下", "多少钱", "多少", "什么", "怎么",
         "如何", "请问", "帮我", "查一下", "有没有", "以及", "还有", "我们", "你们",
         "重新", "再次", "告诉", "介绍", "简单", "详细", "看看", "查询", "请", "好",
         "的", "是", "吗", "呢", "了", "我", "你")


def _keywords(query):
    text = re.sub(r"[，。！？、,.!?;；:：()（）\[\]【】\"'“”‘’/]", " ", query)
    words = []
    for part in text.split():
        for w in re.split("|".join(map(re.escape, _STOP)), part):
            w = w.strip()
            if len(w) >= 2:
                words.append(w)
    return words


def _units(words):
    """长中文词拆成相邻二字组合再匹配：问句里很少逐字出现原词，直接整词比会全部落空"""
    units = []
    for w in words:
        if len(w) > 2 and re.search(r"[\u4e00-\u9fa5]", w):
            units.extend(w[i:i + 2] for i in range(len(w) - 1))
        units.append(w)
    return list(dict.fromkeys(units))


def _relevant(results, words):
    """按关键词命中数过滤排序：命不中的结果宁可不给，也不让模型拿错资料硬编"""
    units = _units(words)
    if not units:
        return results
    scored = []
    for item in results:
        blob = (item.get("title") or "") + " " + (item.get("content") or "")
        hit = sum(1 for u in units if u in blob)
        if hit:
            scored.append((hit, item))
    scored.sort(key=lambda x: -x[0])
    return [item for _, item in scored]


def image_search(query, limit=4):
    """按关键词搜真实图片，返回 Markdown 图片行（前端会直接渲染成大图）"""
    query = (query or "").strip()
    if not query:
        return "没有收到图片关键词。"
    try:
        r = requests.get(
            "https://cn.bing.com/images/search",
            params={"q": query, "form": "HDRSC2"},
            headers=UA,
            timeout=20,
        )
        r.raise_for_status()
        urls = re.findall(r'murl&quot;:&quot;(https?://[^&"]+?)&quot;', r.text)
    except Exception as e:
        return "图片搜索失败：%s" % e

    seen, picked = set(), []
    for u in urls:
        u = html_lib.unescape(u)
        if u in seen or not u.lower().split("?")[0].endswith((".jpg", ".jpeg", ".png", ".webp", ".gif")):
            continue
        seen.add(u)
        if not _img_ok(u):
            continue                      # 先验一遍，坏链/防盗链结果不进给模型
        picked.append(u)
        if len(picked) >= limit:
            break
    if not picked:
        return "没有找到相关图片。"
    # 走本地中转：带来源站 Referer 代取，避免浏览器直连被防盗链拦成破图
    return "\n\n".join("![%s](/api/img?u=%s)" % (query, quote(u, safe="")) for u in picked)


def _img_ok(url, min_bytes=3000):
    try:
        p = urlparse(url)
        r = requests.get(url, stream=True, timeout=8, headers={
            "User-Agent": UA["User-Agent"],
            "Referer": p.scheme + "://" + p.hostname + "/",
        })
        try:
            ctype = r.headers.get("Content-Type", "").lower()
            size = int(r.headers.get("Content-Length") or 0)
            return r.status_code == 200 and ctype.startswith("image/") and (size == 0 or size >= min_bytes)
        finally:
            r.close()
    except Exception:
        return False


def web_search(query, config):
    query = (query or "").strip()
    if not query:
        return "搜索关键词为空。"

    cfg = config or {}
    provider = (cfg.get("search_provider") or "bing").lower()
    key = (cfg.get("search_api_key") or "").strip()
    words = _keywords(query)

    results = []
    if provider == "tavily" and key:
        try:
            results = _tavily(query, key)
        except Exception:
            results = []
    if not results and provider == "duckduckgo":
        try:
            results = _duckduckgo(query)
        except Exception:
            results = []

    if not results:
        # Bing 对长中文问句经常给无关结果：原句 → 关键词组合 → 首个关键词逐级退化，
        # 取“相关条目最多”的那一次，凑够 3 条就收手
        attempts = [query, " ".join(words)] + words[:2]
        best, seen = [], set()
        for q in attempts:
            q = (q or "").strip()
            if not q or q in seen:
                continue
            seen.add(q)
            try:
                found = _relevant(_bing(q), words)
            except Exception:
                found = []
            if len(found) > len(best):
                best = found
            if len(best) >= 3:
                break
        results = best

    if not results:
        return "未找到与问题相关的搜索结果，请如实告知用户没有查到。"

    return _fmt(results)
