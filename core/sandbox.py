# -*- coding: utf-8 -*-
"""文件沙盒：AI 生成的所有文档先落到 data/sandbox，由这里统一管理。

索引 index.json 只记录元信息（文件实体用 uuid 命名，避免重名和目录穿越）：
  id / name / stored / ext / size / created_at / session_id / session_title
  / tags（用户手写标签）/ keep_forever（单个文件永久保留）

清理规则（在 app 里定时调用，写入文件后也会跑一次）：
  1. 保留期：超过 sandbox_retain_days 天自动删除；0 = 永不按时间删
  2. 配额：总量超过 sandbox_max_mb 或文件数超过 sandbox_max_files 时，
     从最早生成的文件开始删，直到回到限额内
  标了「永久保留」的文件不参与任何自动删除。
"""
import json
import math
import os
import re
import threading
import time
import uuid

from . import blog, config

SANDBOX_DIR = os.path.join(config.DATA_DIR, "sandbox")
INDEX_PATH = os.path.join(SANDBOX_DIR, "index.json")
_LOCK = threading.RLock()

MAX_FILE_BYTES = 200 * 1024 * 1024      # 单个沙盒文件上限 200MB
MAX_TAGS = 8
MAX_TAG_LEN = 12

# AI 不允许在沙盒里创建可执行文件，避免沙盒变成启动器
BLOCKED_EXTS = {"exe", "bat", "cmd", "ps1", "vbs", "scr", "msi", "reg", "com", "pif", "hta"}

KIND_LABELS = {
    "docx": "Word 文档", "doc": "Word 文档",
    "pptx": "PPT 演示文稿", "ppt": "PPT 演示文稿",
    "xlsx": "Excel 表格", "xls": "Excel 表格",
    "csv": "CSV 表格", "md": "Markdown 文档", "markdown": "Markdown 文档",
    "txt": "文本文件", "json": "JSON 文件", "html": "网页文件", "htm": "网页文件",
    "pdf": "PDF 文件", "png": "图片", "jpg": "图片", "jpeg": "图片",
    "webp": "图片", "gif": "图片", "zip": "压缩包",
}
MIME = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "csv": "text/csv; charset=utf-8", "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8", "json": "application/json; charset=utf-8",
    "html": "text/html; charset=utf-8", "htm": "text/html; charset=utf-8",
    "pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg",
    "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif",
    "zip": "application/zip",
}


def ensure():
    os.makedirs(SANDBOX_DIR, exist_ok=True)


def settings(cfg=None):
    """读取沙盒设置：retain_days=0 永不按时间删除；max_mb/max_files=0 不限制。"""
    cfg = cfg or config.load()

    def _int(key, default, low=0, high=3650):
        try:
            v = int(cfg.get(key) if cfg.get(key) is not None else default)
        except (TypeError, ValueError):
            v = default
        return max(low, min(high, v))

    return {
        "retain_days": _int("sandbox_retain_days", 7),
        "max_mb": _int("sandbox_max_mb", 500, 0, 1024 * 100),
        "max_files": _int("sandbox_max_files", 200, 0, 100000),
    }


def _load_index():
    ensure()
    try:
        with open(INDEX_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        files = data.get("files") if isinstance(data, dict) else None
        if isinstance(files, list):
            return {"files": [e for e in files if isinstance(e, dict) and e.get("id")]}
    except Exception:
        pass
    return {"files": []}


def _save_index(idx):
    ensure()
    tmp = INDEX_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    # Windows 上索引可能被其他线程/杀软瞬时占用，重试几次再放弃
    for attempt in range(6):
        try:
            os.replace(tmp, INDEX_PATH)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.08 * (attempt + 1))


def clean_name(name):
    """只保留文件名本身：去掉路径、控制字符和 Windows 非法字符。"""
    name = str(name or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "", name).strip(" .")
    if not name:
        name = "未命名文件"
    base, ext = os.path.splitext(name)
    base = base.strip() or "未命名文件"
    if len(base) > 80:
        base = base[:80]
    ext = ext.lower()
    if len(ext) > 12:
        ext = ext[:12]
    return base + ext


def _ext_of(name):
    return os.path.splitext(name)[1].lower().lstrip(".")


def _clean_tags(tags):
    out = []
    for t in tags or []:
        t = re.sub(r"[\x00-\x1f]", "", str(t or "")).strip()
        if not t:
            continue
        t = t[:MAX_TAG_LEN]
        if t not in out:
            out.append(t)
        if len(out) >= MAX_TAGS:
            break
    return out


def _retain_text(entry, st):
    if entry.get("keep_forever"):
        return "永久保留"
    if st["retain_days"] <= 0:
        return "不自动删除"
    return "%d 天后自动删除" % st["retain_days"]


def _decorate(entry, st, now=None):
    now = now or time.time()
    ext = entry.get("ext") or _ext_of(entry.get("name", ""))
    item = dict(entry)
    item.pop("stored", None)
    item["ext"] = ext
    item["type_label"] = KIND_LABELS.get(ext, (ext.upper() + " 文件") if ext else "文件")
    item["mime"] = MIME.get(ext, "application/octet-stream")
    item["url"] = "/api/sandbox/dl?id=" + str(entry.get("id") or "")
    item["retain_text"] = _retain_text(entry, st)
    item["tags"] = list(entry.get("tags") or [])
    days_left = None
    if not entry.get("keep_forever") and st["retain_days"] > 0:
        expire_at = float(entry.get("created_at") or now) + st["retain_days"] * 86400
        item["expire_at"] = expire_at
        days_left = max(0, int(math.ceil((expire_at - now) / 86400.0)))
    item["days_left"] = days_left
    return item


def _entry_path(entry):
    stored = os.path.basename(str(entry.get("stored") or ""))
    if not stored:
        return ""
    path = os.path.join(SANDBOX_DIR, stored)
    # 二次校验：解析后的真实路径必须仍在沙盒目录内
    try:
        if os.path.commonpath([os.path.abspath(path), os.path.abspath(SANDBOX_DIR)]) != os.path.abspath(SANDBOX_DIR):
            return ""
    except ValueError:
        return ""
    return path


def save_file(name, data, session_id="", session_title="", tags=None):
    """写入一个沙盒文件并登记索引。data 为 bytes；返回索引条目。"""
    name = clean_name(name)
    ext = _ext_of(name)
    if ext in BLOCKED_EXTS:
        raise ValueError("沙盒不允许创建可执行文件（.%s）" % ext)
    if data is None:
        data = b""
    if not isinstance(data, (bytes, bytearray)):
        data = str(data).encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("单个文件超过 %dMB，无法放进沙盒" % (MAX_FILE_BYTES // 1048576))

    ensure()
    eid = uuid.uuid4().hex[:12]
    stored = eid + ("." + ext if ext else "")
    path = os.path.join(SANDBOX_DIR, stored)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)

    entry = {
        "id": eid,
        "name": name,
        "stored": stored,
        "ext": ext,
        "size": len(data),
        "created_at": time.time(),
        "session_id": str(session_id or ""),
        "session_title": str(session_title or "")[:60],
        "tags": _clean_tags(tags),
        "keep_forever": False,
    }
    with _LOCK:
        idx = _load_index()
        idx["files"].append(entry)
        _save_index(idx)
    blog.log("沙盒写入：%s（%d KB）" % (name, max(1, len(data) // 1024)))
    try:
        cleanup()
    except Exception as e:
        blog.log("沙盒清理失败：" + str(e))
    return entry


def get_entry(fid):
    fid = str(fid or "")
    if not fid:
        return None
    with _LOCK:
        for e in _load_index()["files"]:
            if e.get("id") == fid:
                return dict(e)
    return None


def file_path(fid):
    entry = get_entry(fid)
    if not entry:
        return None, None
    path = _entry_path(entry)
    if not path or not os.path.isfile(path):
        return None, None
    return path, entry


def list_files(cfg=None):
    cfg = cfg or config.load()
    st = settings(cfg)
    now = time.time()
    out = []
    with _LOCK:
        entries = _load_index()["files"]
    for e in entries:
        path = _entry_path(e)
        if not path or not os.path.isfile(path):
            continue
        try:
            e["size"] = os.path.getsize(path)
        except OSError:
            continue
        out.append(_decorate(e, st, now))
    out.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
    return out


def panel(cfg=None):
    cfg = cfg or config.load()
    st = settings(cfg)
    files = list_files(cfg)
    total = sum(int(f.get("size") or 0) for f in files)
    return {
        "files": files,
        "stats": {
            "count": len(files),
            "bytes": total,
            "retain_days": st["retain_days"],
            "max_mb": st["max_mb"],
            "max_files": st["max_files"],
            "keep_count": sum(1 for f in files if f.get("keep_forever")),
            "dir": SANDBOX_DIR,
        },
    }


def event_info(entry, cfg=None):
    """AI 工具生成文件后推给聊天窗口的 file 事件数据。"""
    st = settings(cfg)
    item = _decorate(entry, st)
    item["kind"] = "sandbox"
    return item


def delete_file(fid):
    fid = str(fid or "")
    with _LOCK:
        idx = _load_index()
        hit = None
        keep = []
        for e in idx["files"]:
            if e.get("id") == fid:
                hit = e
            else:
                keep.append(e)
        if not hit:
            return False
        idx["files"] = keep
        _save_index(idx)
        path = _entry_path(hit)
        if path:
            try:
                os.remove(path)
            except OSError:
                pass
    blog.log("沙盒删除：%s" % hit.get("name", fid))
    return True


def set_tags(fid, tags):
    tags = _clean_tags(tags)
    with _LOCK:
        idx = _load_index()
        for e in idx["files"]:
            if e.get("id") == fid:
                e["tags"] = tags
                _save_index(idx)
                return True
    return False


def set_keep(fid, keep):
    with _LOCK:
        idx = _load_index()
        for e in idx["files"]:
            if e.get("id") == fid:
                e["keep_forever"] = bool(keep)
                _save_index(idx)
                return True
    return False


def cleanup(cfg=None):
    """按保留期与配额清理，返回被删除的文件名列表。"""
    cfg = cfg or config.load()
    st = settings(cfg)
    now = time.time()
    removed = []
    with _LOCK:
        idx = _load_index()
        live = []
        for e in idx["files"]:
            path = _entry_path(e)
            if not path or not os.path.isfile(path):
                continue        # 实体已丢失：顺手把索引条目清掉
            try:
                e["size"] = os.path.getsize(path)
            except OSError:
                continue
            live.append(e)
        live.sort(key=lambda x: float(x.get("created_at") or 0))

        def _drop(e):
            path = _entry_path(e)
            try:
                if path:
                    os.remove(path)
            except OSError:
                pass
            live.remove(e)
            removed.append(e.get("name") or e.get("id"))

        # 1) 保留期到期
        if st["retain_days"] > 0:
            for e in list(live):
                if e.get("keep_forever"):
                    continue
                if now - float(e.get("created_at") or now) > st["retain_days"] * 86400:
                    _drop(e)

        # 2) 配额：最旧的先删；刚写入 5 分钟内的文件先保护，避免生成完立刻被配额删掉
        max_bytes = st["max_mb"] * 1024 * 1024
        max_files = st["max_files"]
        while True:
            total = sum(int(e.get("size") or 0) for e in live)
            over_size = max_bytes > 0 and total > max_bytes
            over_count = max_files > 0 and len(live) > max_files
            if not (over_size or over_count):
                break
            victim = None
            for e in live:
                if e.get("keep_forever"):
                    continue
                if now - float(e.get("created_at") or 0) < 300:
                    continue
                victim = e
                break
            if victim is None:
                break
            _drop(victim)

        idx["files"] = live
        _save_index(idx)

    if removed:
        blog.log("沙盒清理：删除 %d 个文件（%s）" % (len(removed), "、".join(removed[:8])))
    return removed
