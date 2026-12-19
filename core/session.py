# -*- coding: utf-8 -*-
import json
import os
import re
import threading
import time
import uuid

from .config import DATA_DIR

SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
INDEX_PATH = os.path.join(SESSIONS_DIR, "index.json")
TMP_DIR = os.path.join(DATA_DIR, "tmp")

# 会话 id 只允许自身生成的 hex/短横线：外部传入的 id 直接拼路径时防止目录穿越
_SID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
# 服务是多线程的：索引的“读-改-写”必须串行，否则并发建/删会话会互相覆盖索引
_LOCK = threading.RLock()


def _safe_id(sid):
    sid = str(sid or "")
    return sid if _SID_RE.fullmatch(sid) else ""


def _ensure():
    os.makedirs(SESSIONS_DIR, exist_ok=True)


def _atomic_write(path, obj):
    """先写临时文件再原子替换，避免写一半崩溃把会话/索引写坏。"""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.flush()
        os.fsync(f.fileno())
    # Windows 上文件可能被其他线程/杀软/同步盘瞬时占用（WinError 5），重试几次再放弃
    for attempt in range(6):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 5:
                raise
            time.sleep(0.08 * (attempt + 1))


def _file_names(messages):
    """会话里引用的附件文件名；变体 tail 里的也算，切页时不能误删。
    pngPath 是角色卡底图的绝对路径，也在 data/tmp 下，一并纳入。"""
    out = set()
    for m in messages or []:
        if not isinstance(m, dict):
            continue
        for f in m.get("files") or []:
            if isinstance(f, dict):
                for k in ("path", "pngPath"):
                    if f.get(k):
                        out.add(os.path.basename(str(f[k])))
        for v in m.get("variants") or []:
            if isinstance(v, dict):
                out |= _file_names(v.get("tail") or [])
    return out


def switch_variant(sid, idx, active):
    """把某条 AI 回复切到指定版本：当前分支存回 tail，目标分支展开进主消息列表。"""
    sid = _safe_id(sid)
    sess = get_session(sid) if sid else None
    if not sess:
        return None
    msgs = list(sess.get("messages", []))
    if idx < 0 or idx >= len(msgs):
        return None
    msg = dict(msgs[idx])
    variants = msg.get("variants") or []
    if not variants or active < 0 or active >= len(variants):
        return None
    cur = int(msg.get("active", 0))
    if 0 <= cur < len(variants):
        variants[cur] = dict(variants[cur])
        variants[cur]["content"] = msg.get("content", "")
        if msg.get("meta"):
            variants[cur]["meta"] = msg["meta"]
        else:
            variants[cur].pop("meta", None)
        if msg.get("files"):
            variants[cur]["files"] = msg["files"]     # 工具成品（角色卡 PNG）也要随分支保存
        else:
            variants[cur].pop("files", None)
        variants[cur]["tail"] = list(msgs[idx + 1:])
    target = dict(variants[active])
    msg["variants"] = variants
    msg["active"] = active
    msg["content"] = target.get("content", msg.get("content", ""))
    if target.get("meta"):
        msg["meta"] = target["meta"]
    else:
        msg.pop("meta", None)
    if target.get("files"):
        msg["files"] = target["files"]
    else:
        msg.pop("files", None)
    new_msgs = msgs[:idx] + [msg] + list(target.get("tail") or [])
    return save_messages(sid, new_msgs)


def _drop_files(names):
    for name in names or []:
        fp = os.path.join(TMP_DIR, name)
        try:
            if os.path.isfile(fp):
                os.remove(fp)
        except OSError:
            pass


def _read_index():
    _ensure()
    if os.path.exists(INDEX_PATH):
        try:
            with open(INDEX_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except Exception:
            pass
    return _rebuild_index()


def _rebuild_index():
    """索引丢失或损坏时，从会话文件重建，避免历史对话在列表里“消失”。"""
    items = []
    try:
        for fn in os.listdir(SESSIONS_DIR):
            if not fn.endswith(".json") or fn == "index.json":
                continue
            try:
                with open(os.path.join(SESSIONS_DIR, fn), "r", encoding="utf-8") as f:
                    s = json.load(f)
            except Exception:
                continue
            if isinstance(s, dict) and s.get("id"):
                items.append({"id": s["id"], "title": s.get("title") or "新对话",
                              "updated_at": s.get("updated_at") or 0})
    except Exception:
        return []
    items.sort(key=lambda it: it.get("updated_at") or 0, reverse=True)
    try:
        _write_index(items)
    except Exception:
        pass
    return items


def _write_index(items):
    _ensure()
    _atomic_write(INDEX_PATH, items)


def list_sessions():
    return _read_index()


def create_session(title="新对话"):
    _ensure()
    sid = uuid.uuid4().hex[:12]
    now = time.time()
    sess = {"id": sid, "title": title, "messages": [], "created_at": now, "updated_at": now}
    with _LOCK:
        items = _read_index()          # 先读索引：索引缺失时重建不会把这条新会话重复算进来
        _atomic_write(os.path.join(SESSIONS_DIR, sid + ".json"), sess)
        items.insert(0, {"id": sid, "title": title, "updated_at": now})
        _write_index(items)
    return sess


def get_session(sid):
    sid = _safe_id(sid)
    if not sid:
        return None
    _ensure()
    path = os.path.join(SESSIONS_DIR, sid + ".json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_messages(sid, messages, title=None):
    sid = _safe_id(sid)
    if not sid:
        return None
    sess = get_session(sid)
    if not sess:
        return None
    dropped = _file_names(sess.get("messages", [])) - _file_names(messages)
    # 只保留最近 20 条消息的图片缩略（base64），老消息去掉 images/files[].thumb 避免会话无限膨胀；
    # 原图仍在 files[].path 里，不会丢数据。
    KEEP_IMG_LAST = 20
    for m in messages[:-KEEP_IMG_LAST] if len(messages) > KEEP_IMG_LAST else []:
        if isinstance(m, dict):
            if m.get("images"):
                m.pop("images", None)
            for f in m.get("files") or []:
                if isinstance(f, dict):
                    f.pop("thumb", None)
    sess["messages"] = messages
    sess["updated_at"] = time.time()
    if title:
        sess["title"] = title
    with _LOCK:
        _atomic_write(os.path.join(SESSIONS_DIR, sid + ".json"), sess)
        items = _read_index()
        for it in items:
            if it.get("id") == sid:
                it["title"] = sess["title"]
                it["updated_at"] = sess["updated_at"]
        _write_index(items)
    _drop_files(dropped)          # 编辑/重生成截掉的消息，图片一并清掉
    return sess


def delete_session(sid):
    sid = _safe_id(sid)
    if not sid:
        return
    _ensure()
    sess = get_session(sid)
    path = os.path.join(SESSIONS_DIR, sid + ".json")
    with _LOCK:
        if os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass   # 文件被占用时先移除索引，文件留给后续清理
        _write_index([it for it in _read_index() if it.get("id") != sid])
    if sess:
        _drop_files(_file_names(sess.get("messages", [])))


def rename_session(sid, title):
    sess = get_session(sid)
    if not sess:
        return None
    return save_messages(sid, sess.get("messages", []), title)
