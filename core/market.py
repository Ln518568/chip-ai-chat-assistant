# -*- coding: utf-8 -*-
import json
import os
import sys
import tempfile
from urllib.parse import urljoin, urlparse

import requests

from . import skills
from .config import DATA_DIR

if getattr(sys, "frozen", False):
    _BUNDLE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(sys.executable)))
    MARKET_DIR = os.path.join(_BUNDLE, "market")
else:
    MARKET_DIR = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "market"
    )

UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}
MAX_BYTES = 1024 * 1024


def _items():
    items = skills.scan_folder(MARKET_DIR)
    return [it for it in items if os.path.basename(it["source"])]


def list_items():
    installed = {x.get("name") for x in skills.list_skills()}
    out = []
    for it in _items():
        out.append({
            "id": os.path.basename(it["source"]),
            "name": it["name"],
            "description": it["description"],
            "category": it["category"],
            "installed": it["name"] in installed,
        })
    out.sort(key=lambda x: (x["category"], x["name"]))
    return out


def install_defaults():
    """首次启动（技能索引不存在）时把内置市场的技能灌进技能库。
    只做一次；用户之后删掉某个技能或整个库，重启都不会再自动补回。"""
    idx = os.path.join(skills.SKILLS_DIR, "_index.json")
    if os.path.exists(idx):
        return 0
    n = 0
    for it in _items():
        try:
            install(os.path.basename(it["source"]))
            n += 1
        except Exception:
            pass
    return n


def install(item_id):
    item_id = str(item_id or "").strip()
    match = next((it for it in _items() if os.path.basename(it["source"]) == item_id), None)
    if not match:
        raise ValueError("未找到该插件")

    md = skills._find_md(match["source"])
    if not md:
        raise ValueError("插件目录里没有 SKILL.md")
    with open(md, "r", encoding="utf-8", errors="ignore") as f:
        meta, body = skills._parse_md(f.read())

    name = str(meta.get("name") or match["name"]).strip()
    cat = str(meta.get("category") or match.get("category") or "未分类").strip()
    # 整个技能目录复制过去，references / templates 等资源不能丢
    skills.import_items([{
        "source": match["source"],
        "name": name,
        "description": meta.get("description") or match.get("description") or "",
        "category": cat,
    }])
    # 返回安装后的真实文件数，而不是扫描市场目录时的估值
    actual = next((x.get("file_count") for x in skills.list_skills() if x.get("name") == name), None)
    return {"name": name, "category": cat, "file_count": actual or match.get("file_count", 1)}


def _fetch(url, as_json=False):
    parsed = urlparse(str(url or ""))
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("地址需为 http/https")
    r = requests.get(url, headers=UA, timeout=15)
    r.raise_for_status()
    if len(r.content) > MAX_BYTES:
        raise ValueError("内容超过 1MB")
    enc = (r.encoding or "").lower()
    if not enc or enc in ("iso-8859-1", "latin-1"):
        enc = "utf-8"
    text = r.content.decode(enc, errors="replace").lstrip("\ufeff")
    if not as_json:
        return text
    try:
        return json.loads(text)
    except Exception:
        raise ValueError("市场清单不是合法 JSON")


def remote_catalog(url):
    data = _fetch(url, as_json=True)
    if isinstance(data, dict):
        title = str(data.get("name") or urlparse(url).netloc)
        raw_items = data.get("items") or data.get("skills") or data.get("plugins") or []
    elif isinstance(data, list):
        title = urlparse(url).netloc
        raw_items = data
    else:
        raise ValueError("市场清单格式不正确")

    installed = {x.get("name") for x in skills.list_skills()}
    items = []
    for i, it in enumerate(raw_items):
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()
        if not name:
            continue
        item_url = str(it.get("url") or it.get("download") or it.get("skill_url") or "").strip()
        content = str(it.get("content") or "")
        if not item_url and not content:
            continue
        if item_url:
            item_url = urljoin(url, item_url)
        items.append({
            "id": str(it.get("id") or i),
            "name": name,
            "description": str(it.get("description") or "").strip(),
            "category": str(it.get("category") or "未分类").strip(),
            "url": item_url,
            "content": content,
            "installed": name in installed,
        })
    return {"name": title, "items": items}


def install_remote(name, description, category, url="", content=""):
    # 市场条目可以直接给技能 ZIP 包地址：解包后整个目录（含 references/assets）一起安装
    if url and not content and str(url).lower().split("?")[0].endswith(".zip"):
        return _install_remote_zip(url, name, category)
    if content:
        text = str(content)
    elif url:
        text = _fetch(url)
    else:
        raise ValueError("缺少技能下载地址")
    meta, body = skills._parse_md(text)
    if not body.strip():
        raise ValueError("技能内容为空")
    final_name = str(meta.get("name") or name or "").strip()
    if not final_name:
        raise ValueError("缺少技能名称")
    final_cat = str(meta.get("category") or category or "未分类").strip()
    skills.save_skill(final_name, meta.get("description") or description or "", final_cat, body)
    return {"name": final_name, "category": final_cat, "file_count": 1,
            "note": "这是单文件技能；如果该技能带 references、templates 等资源，请用 ZIP 包导入。"}


MAX_ZIP_BYTES = 20 * 1024 * 1024


def _install_remote_zip(url, name, category):
    parsed = urlparse(str(url or ""))
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("地址需为 http/https")
    r = requests.get(url, headers=UA, timeout=60, stream=True)
    r.raise_for_status()
    size = 0
    tmp_dir = os.path.join(DATA_DIR, "tmp")
    os.makedirs(tmp_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix="market_", suffix=".zip", dir=tmp_dir)
    try:
        with os.fdopen(fd, "wb") as out:
            for chunk in r.iter_content(64 * 1024):
                if not chunk:
                    continue
                size += len(chunk)
                if size > MAX_ZIP_BYTES:
                    raise ValueError("技能包超过 20MB")
                out.write(chunk)
        items = skills.scan_zip(tmp_path)
        if not items:
            raise ValueError("ZIP 里没找到含 SKILL.md 的技能文件夹")
        pick = next((it for it in items if it["name"] == name), None)
        if pick is None:
            pick = items[0] if len(items) == 1 else None
        if pick is None:
            raise ValueError("ZIP 里有多个技能，无法确定安装哪一个")
        if category and not pick.get("category"):
            pick["category"] = category
        skills.import_items([pick])
        try:
            skills.cleanup_import_tmp([pick])   # 删掉 scan_zip 解出来的临时目录
        except Exception:
            pass
        actual = next((x.get("file_count") for x in skills.list_skills() if x.get("name") == pick["name"]), None)
        return {"name": pick["name"], "category": pick.get("category"),
                "file_count": actual or pick.get("file_count", 1)}
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
