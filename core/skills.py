# -*- coding: utf-8 -*-
import json
import os
import re
import shutil
import tempfile
import time
import zipfile

from .config import DATA_DIR

SKILLS_DIR = os.path.join(DATA_DIR, "skills")
INDEX_PATH = os.path.join(SKILLS_DIR, "_index.json")

# 技能正文注入/读取上限：长技能（提示词模板库）必须整段给模型，否则输出规则会被截掉
MAX_INLINE_CHARS = 60000
MAX_READ_CHARS = 60000
# 附属规则文件默认单页字数：本地小上下文模型一次读太多会撑爆窗口，分页读更稳
PAGE_CHARS = 7000
MAX_READ_BYTES = 2 * 1024 * 1024
# 同一轮对话里整页读取的额度：工具结果不会被上下文裁剪，每多读一整页都会拖进
# 后续所有请求，小上下文本地模型很快被拒。一轮对话用静默间隔近似：超过
# TURN_GAP 秒没有读取就当作新的一轮。超限后只返回章节索引，让模型改用
# offset+limit 小步跳读或直接作答。
TURN_GAP = 180.0
TURN_PAGES = 3
TURN_CHARS = 30000
BIG_PAGE = PAGE_CHARS // 2
_TURN = {"t": 0.0, "pages": 0, "chars": 0}


def _turn_budget(now):
    st = _TURN
    if now - st["t"] > TURN_GAP:
        st["pages"] = 0
        st["chars"] = 0
    st["t"] = now
    return st


TEXT_EXTS = {
    ".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".py", ".js", ".ts",
    ".html", ".htm", ".css", ".xml", ".ini", ".toml", ".cfg", ".conf",
    ".log", ".sh", ".bat", ".ps1", ".sql",
}


def _ensure():
    os.makedirs(SKILLS_DIR, exist_ok=True)


def _safe_name(s):
    s = re.sub(r'[\\/:*?"<>|]', "_", str(s)).strip(" .")
    return s[:60] or "skill"


def _find_md(dirpath):
    """兼容大小写：规范是大写 SKILL.md，也接受小写 skill.md。"""
    for n in ("SKILL.md", "skill.md", "Skill.md"):
        p = os.path.join(dirpath, n)
        if os.path.isfile(p):
            return p
    return ""


def _parse_md(text):
    meta, body = {}, text
    if text.startswith("---"):
        m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", text, re.S)
        if m:
            try:
                import yaml
                loaded = yaml.safe_load(m.group(1)) or {}
                if isinstance(loaded, dict):
                    meta = loaded
            except Exception:
                for line in m.group(1).splitlines():
                    if ":" in line:
                        k, v = line.split(":", 1)
                        meta[k.strip()] = v.strip().strip('"\'')
            body = m.group(2)
    return meta, body


def _classify(meta, parent_name):
    for key in ("category", "分类", "type", "类型"):
        if meta.get(key):
            return str(meta[key]).strip()
    tags = meta.get("tags") or meta.get("标签") or []
    if isinstance(tags, list) and tags:
        return str(tags[0]).strip()
    if isinstance(tags, str) and tags.strip():
        return tags.split(",")[0].strip()
    if parent_name and parent_name.lower() not in ("skills", "技能", "skills库"):
        return parent_name
    return "未分类"


def _dir_item(dirpath, text, parent_name, default_name=None):
    meta, body = _parse_md(text)
    name = str(meta.get("name") or default_name or os.path.basename(dirpath)).strip()
    desc = str(meta.get("description") or meta.get("描述") or "").strip()
    if not desc:
        for line in body.splitlines():
            line = line.strip().lstrip("#").strip()
            if line:
                desc = line[:150]
                break
    cat = _classify(meta, parent_name)
    file_count = sum(len(fs) for _, _, fs in os.walk(dirpath))
    return {
        "source": dirpath,
        "name": name,
        "description": desc,
        "category": cat,
        "file_count": file_count,
    }


def scan_folder(root):
    items = []
    if not root or not os.path.isdir(root):
        return items
    root_abs = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in ("__pycache__", "node_modules")]
        md_file = _find_md(dirpath)
        if not md_file:
            continue
        try:
            with open(md_file, "r", encoding="utf-8", errors="ignore") as f:
                text = f.read(20000)
        except Exception:
            continue
        parent_abs = os.path.abspath(os.path.dirname(dirpath))
        rel_parent = os.path.basename(parent_abs) if parent_abs != root_abs else ""
        items.append(_dir_item(dirpath, text, rel_parent))
    return items


def _zip_member_name(info):
    """Windows 下用资源管理器压出来的 zip，文件名是 GBK 且没置 UTF-8 标志位，这里还原一下。"""
    name = info.filename
    if not (info.flag_bits & 0x800):
        try:
            name = name.encode("cp437").decode("gbk")
        except Exception:
            pass
    return name.replace("\\", "/")


MAX_ZIP_FILES = 2000
MAX_ZIP_TOTAL = 300 * 1024 * 1024


def extract_zip(zip_path):
    """把技能 ZIP 解压到 data/tmp 下的临时目录，返回根目录。"""
    if not zip_path or not os.path.isfile(zip_path):
        raise ValueError("找不到 ZIP 文件")
    if not zipfile.is_zipfile(zip_path):
        raise ValueError("不是有效的 ZIP 文件")
    tmp_root = os.path.join(DATA_DIR, "tmp")
    os.makedirs(tmp_root, exist_ok=True)
    dest = tempfile.mkdtemp(prefix="skillzip_", dir=tmp_root)
    base = os.path.abspath(dest)
    try:
        count = 0
        total = 0
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                name = _zip_member_name(info).lstrip("/")
                if not name:
                    continue
                target = os.path.abspath(os.path.join(base, name))
                if target != base and not target.startswith(base + os.sep):
                    continue  # 防 ../ 路径穿越
                if name.endswith("/") or info.is_dir():
                    os.makedirs(target, exist_ok=True)
                    continue
                count += 1
                total += info.file_size
                if count > MAX_ZIP_FILES or total > MAX_ZIP_TOTAL:
                    raise ValueError("ZIP 解压后过大（超过 %d 个文件或 %d MB），已拒绝"
                                     % (MAX_ZIP_FILES, MAX_ZIP_TOTAL // (1024 * 1024)))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return dest


def scan_zip(zip_path):
    root = extract_zip(zip_path)
    # 压缩包根目录直接放 SKILL.md（扁平结构）：用压缩包名当技能名，分类取 meta
    md = _find_md(root)
    if md:
        with open(md, "r", encoding="utf-8", errors="ignore") as f:
            text = f.read(20000)
        return [_dir_item(root, text, "", os.path.splitext(os.path.basename(zip_path))[0])]
    return scan_folder(root)


def scan_file(md_path):
    """单个 .md 技能文件：复制到临时目录并重命名为 SKILL.md，走同一套解析/导入。"""
    if not md_path or not os.path.isfile(md_path):
        raise ValueError("找不到文件")
    if not md_path.lower().endswith(".md"):
        raise ValueError("不是 Markdown 文件")
    tmp_root = os.path.join(DATA_DIR, "tmp")
    os.makedirs(tmp_root, exist_ok=True)
    dest = tempfile.mkdtemp(prefix="skillfile_", dir=tmp_root)
    shutil.copy2(md_path, os.path.join(dest, "SKILL.md"))
    with open(os.path.join(dest, "SKILL.md"), "r", encoding="utf-8", errors="ignore") as f:
        text = f.read(20000)
    stem = os.path.splitext(os.path.basename(md_path))[0]
    # 文件名就是 SKILL.md 且没写 name 时，给个友好兜底，避免技能名变成临时目录名
    default_name = stem if stem.upper() != "SKILL" else "导入的技能"
    return [_dir_item(dest, text, "", default_name)]


def _rebuild_index():
    """索引损坏时按磁盘目录重建，避免下一次写入把整个技能库覆盖成空。"""
    items = []
    if not os.path.isdir(SKILLS_DIR):
        return items
    for dirpath, dirnames, _ in os.walk(SKILLS_DIR):
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != "__pycache__"]
        md = _find_md(dirpath)
        if not md:
            continue
        rel = os.path.relpath(dirpath, SKILLS_DIR)
        if rel != ".":
            dirnames[:] = []   # 技能内部子目录不再当作独立技能
        try:
            with open(md, "r", encoding="utf-8", errors="ignore") as f:
                meta = _parse_md(f.read(20000))[0]
        except Exception:
            meta = {}
        cat_dir = os.path.dirname(rel).replace("\\", "/")
        items.append({
            "name": str(meta.get("name") or os.path.basename(dirpath)).strip(),
            "description": str(meta.get("description") or meta.get("描述") or "").strip(),
            "category": str(meta.get("category") or cat_dir or "未分类").strip(),
            "folder": rel,
            "imported_at": time.time(),
            "file_count": sum(len(fs) for _, _, fs in os.walk(dirpath)),
            "enabled": True,
        })
    return items


def _read_index():
    _ensure()
    if not os.path.exists(INDEX_PATH):
        return []
    try:
        with open(INDEX_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        items = data if isinstance(data, list) else []
        for x in items:
            if "enabled" not in x:
                x["enabled"] = True  # 老索引没有这个字段，默认开启
        return items
    except Exception:
        # 坏索引先备份再从目录重建；不重建的话下次写入会用空列表覆盖，技能全部消失
        try:
            os.replace(INDEX_PATH, INDEX_PATH + ".bad")
        except OSError:
            pass
        items = _rebuild_index()
        try:
            _write_index(items)   # 重建结果立刻落盘，否则下次读又是空库
        except Exception:
            pass
        return items


def _write_index(items):
    _ensure()
    tmp = INDEX_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, INDEX_PATH)
    except OSError:
        # 临时文件被占用时退化为直接写，至少保证功能可用
        with open(INDEX_PATH, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
        try:
            os.remove(tmp)
        except OSError:
            pass


def list_skills():
    items = _read_index()
    # 旧索引没有 file_count：列表里补算一下，用户能直接看出哪些技能只有 SKILL.md
    for x in items:
        if "file_count" not in x:
            d = os.path.join(SKILLS_DIR, x.get("folder", ""))
            x["file_count"] = sum(len(fs) for _, _, fs in os.walk(d)) if os.path.isdir(d) else 0
    return items


def import_items(items, mode="overwrite"):
    """批量导入技能目录。返回 {imported, failed}：单个失败不影响整批和其他索引。"""
    _ensure()
    index = _read_index()
    imported, failed = [], []
    for it in items or []:
        try:
            name = _safe_name(it.get("name", "skill"))
            cat = _safe_name(it.get("category") or "未分类")
            src = it.get("source", "")
            if not src or not os.path.isdir(src):
                failed.append({"name": it.get("name"), "message": "源目录不存在"})
                continue
            existing = any(x.get("name") == it.get("name") for x in index)
            if existing and mode == "skip":
                continue
            prev = next((x for x in index if x.get("name") == it.get("name")), None)
            dest = os.path.join(SKILLS_DIR, cat, name)
            # 源与目标互相包含时 copytree 会无限递归（例如把技能库目录本身导入回来）
            src_abs, dest_abs = os.path.abspath(src), os.path.abspath(dest)
            if src_abs == dest_abs or src_abs.startswith(dest_abs + os.sep) \
                    or dest_abs.startswith(src_abs + os.sep):
                failed.append({"name": it.get("name"), "message": "源目录与技能库目录重叠，已跳过"})
                continue
            if os.path.isdir(dest):
                shutil.rmtree(dest, ignore_errors=True)
            # 整个技能目录一起搬，references / templates / assets 不能丢
            shutil.copytree(src, dest)
            _normalize_md(dest)
            file_count = sum(len(fs) for _, _, fs in os.walk(dest))
            index = [x for x in index if x.get("name") != it.get("name")]
            index.append({
                "name": it.get("name"),
                "description": it.get("description", ""),
                "category": cat,
                "folder": os.path.join(cat, name),
                "imported_at": time.time(),
                "file_count": file_count,
                "enabled": (prev or {}).get("enabled", True),
            })
            imported.append(it.get("name"))
        except Exception as e:
            failed.append({"name": it.get("name"), "message": str(e)})
    _write_index(index)
    return {"imported": imported, "failed": failed}


def _normalize_md(dirpath):
    """导入后统一成 SKILL.md，后续读取/编辑只认这一个入口。"""
    if os.path.isfile(os.path.join(dirpath, "SKILL.md")):
        return
    for n in ("skill.md", "Skill.md"):
        p = os.path.join(dirpath, n)
        if os.path.isfile(p):
            try:
                os.replace(p, os.path.join(dirpath, "SKILL.md"))
            except OSError:
                pass
            return


def _inside_skills(path):
    """路径必须落在技能库内部（手改索引也不能让读写跑到库外）。"""
    base = os.path.abspath(SKILLS_DIR)
    p = os.path.abspath(path)
    return p != base and p.startswith(base + os.sep)


def _skill_dir(name):
    for x in _read_index():
        if x.get("name") == name:
            d = os.path.join(SKILLS_DIR, x.get("folder", ""))
            if _inside_skills(d) and os.path.isdir(d):
                return d
    return None


def list_files(name, limit=200):
    """技能目录附带的资源文件（不含 SKILL.md 本身），返回 [(相对路径, 字节数)]。"""
    d = _skill_dir(name)
    out = []
    if not d:
        return out
    for dp, dns, fns in os.walk(d):
        dns[:] = [x for x in dns if not x.startswith(".") and x != "__pycache__"]
        for f in fns:
            if f.lower() == "skill.md":
                continue
            p = os.path.join(dp, f)
            try:
                size = os.path.getsize(p)
            except OSError:
                continue
            out.append((os.path.relpath(p, d).replace(os.sep, "/"), size))
    out.sort()
    return out[:limit]


def files_info(name, limit=200):
    return [{"path": rel, "size": size} for rel, size in list_files(name, limit)]


def resource_text(name, limit=30):
    """返回给模型看的资源文件清单。"""
    files = list_files(name, 1000)
    if not files:
        return ""
    lines = ["本技能目录还附带以下文件（未随指令注入，指令提到它们时必须先用 read_skill_file 读取，不要凭空猜测内容）："]
    for rel, size in files[:limit]:
        lines.append("- %s（%.1f KB）" % (rel, size / 1024.0))
    if len(files) > limit:
        lines.append("- …等 %d 个文件" % len(files))
    if any(size > PAGE_CHARS for _, size in files):
        lines.append("较大的文件会分页返回并附章节索引：先读第 1 页拿到索引，再按 offset 只读当前任务需要的章节，"
                     "不要逐页通读；同一轮对话里整页读取最多提供 %d 页，超出后只返回章节索引，"
                     "必须改用 offset+limit≤3000 精确读取或直接作答。" % TURN_PAGES)
    return "\n".join(lines)


def _headings(text, cap=40):
    """提取 Markdown 标题 / 【小节】 / 短标题行的字符位置，供分页跳读。"""
    out = []
    pos = 0
    for line in text.split("\n"):
        s = line.strip()
        if s.startswith("#") or (s.startswith("===") and s.endswith("===")) or \
           (len(s) <= 48 and s[:1] in "【(" and s[-1:] in "】)") or \
           (len(s) <= 30 and s.endswith("：") and not s.startswith(("-", "*", "|"))):
            title = s.lstrip("#").strip(" =【】")
            if title:
                out.append((pos, title[:40]))
                if len(out) >= cap:
                    break
        pos += len(line) + 1
    return out


def read_skill_file(name, rel, offset=0, limit=0):
    """分页读取技能目录内的文本资源，路径不能越出技能目录。

    offset/limit 按字符计；首页附章节索引，便于模型只跳读需要的小节。
    """
    d = _skill_dir(name)
    if not d:
        return "未找到技能「%s」的文件夹。" % name
    rel = str(rel or "").strip().replace("\\", "/").lstrip("/")
    if not rel or rel.lower() == "skill.md":
        body = get_skill_body(name)
        return "技能「%s」的指令如下：\n\n%s" % (name, body or "（无正文）")
    base = os.path.abspath(d)
    target = os.path.abspath(os.path.join(base, rel.replace("/", os.sep)))
    if target != base and not target.startswith(base + os.sep):
        return "路径超出技能目录，已拒绝。"
    if os.path.isdir(target):
        prefix = rel.rstrip("/") + "/"
        rows = [r for r, _ in list_files(name, 500) if r.startswith(prefix)]
        if not rows:
            return "技能「%s」的目录 %s 下没有文件。" % (name, rel)
        lines = ["「%s」目录下的文件：" % rel]
        for r in rows:
            lines.append("- " + r)
        return "\n".join(lines)
    if not os.path.isfile(target):
        files = list_files(name, 40)
        hint = "\n".join("- " + r for r, _ in files) if files else "（该技能没有附带文件）"
        return "技能目录里没有这个文件：%s\n可用文件：\n%s" % (rel, hint)
    ext = os.path.splitext(target)[1].lower()
    if ext not in TEXT_EXTS:
        return ("该文件是 %s 类型，属于二进制资源，无法直接作为文本读取。"
                "可告诉用户文件在技能目录里，让其在资源管理器中查看。" % (ext or "无扩展名"))
    try:
        if os.path.getsize(target) > MAX_READ_BYTES:
            return "文件过大（超过 %d KB），无法直接读取。" % (MAX_READ_BYTES // 1024)
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except Exception as e:
        return "读取失败：%s" % e
    total = len(text)
    if total == 0:
        return "技能「%s」文件 %s 是空文件（0 字）。" % (name, rel)
    try:
        offset = max(0, min(int(offset or 0), total))
    except (TypeError, ValueError):
        offset = 0
    if offset >= total:
        return ("offset=%d 已到文件末尾（全文共 %d 字），没有更多内容。"
                "要从头重读请用 offset=0。" % (offset, total))
    try:
        limit = int(limit or 0)
    except (TypeError, ValueError):
        limit = 0
    if limit <= 0:
        limit = PAGE_CHARS
    limit = max(500, min(limit, MAX_READ_CHARS))
    chunk = text[offset:offset + limit]
    end = offset + len(chunk)
    chunk_len = len(chunk)
    st = _turn_budget(time.monotonic())
    is_big = chunk_len > BIG_PAGE
    if st["chars"] + chunk_len > TURN_CHARS or (is_big and st["pages"] >= TURN_PAGES):
        hs = _headings(text)
        idx = "\n".join("  第%d字：%s" % (p, t) for p, t in hs) or \
            "  （未识别到章节标题；请按大致位置用 offset + 小 limit 读取）"
        return ("技能「%s」文件 %s｜本轮已提供 %d 页、约 %d 字内容，"
                "继续整页读取会超出模型上下文窗口、导致本轮请求被拒，所以本次不再返回新内容。\n"
                "请从下面的章节索引中挑 1-2 个当前任务真正需要的段落，用 "
                "{\"skill\":\"%s\",\"path\":\"%s\",\"offset\":<第几字>,\"limit\":3000} 精确读取；"
                "或直接基于已读内容开始作答。\n【章节索引】\n%s"
                % (name, rel, st["pages"], st["chars"], name, rel, idx))
    st["chars"] += chunk_len
    if is_big:
        st["pages"] += 1
    head = "技能「%s」文件 %s｜本块 第 %d-%d 字，全文共 %d 字" % (
        name, rel, offset + 1, end, total)
    body = chunk
    if offset == 0 and total > limit:
        hs = _headings(text)
        if hs:
            idx = "\n".join("  第%d字：%s" % (p, t) for p, t in hs)
            body = "【章节索引，可按 offset 跳读】\n%s\n\n%s" % (idx, body)
    if end < total:
        out = ("%s\n\n%s\n\n还有 %d 字未读。需要续读时用 offset=%d；"
               "不要逐页通读大文件，按章节索引只读当前任务需要的部分。"
               % (head, body, total - end, end))
    else:
        out = "%s\n\n%s\n\n（本文件已完整读完）" % (head, body)
    if is_big and st["pages"] >= 2:
        out += ("\n\n【本轮已连续提供 %d 页（约 %d 字）；整页额度最多 %d 页，"
                "拿到够用的规则就立即作答，或按章节索引 offset+limit≤3000 跳读】"
                % (st["pages"], st["chars"], TURN_PAGES))
    return out


def delete_skill(name):
    index = _read_index()
    for x in [i for i in index if i.get("name") == name]:
        path = os.path.join(SKILLS_DIR, x.get("folder", ""))
        if _inside_skills(path) and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
    _write_index([i for i in index if i.get("name") != name])


def get_skill_body(name):
    d = _skill_dir(name)
    if d:
        md = _find_md(d)
        if md:
            with open(md, "r", encoding="utf-8", errors="ignore") as f:
                _, body = _parse_md(f.read())
            return body.strip()
    return None


def get_skill(name):
    for x in _read_index():
        if x.get("name") == name:
            entry = dict(x)
            entry["body"] = get_skill_body(name) or ""
            entry["files"] = files_info(name)
            entry["file_count"] = len(entry["files"]) + 1   # 含 SKILL.md 本身
            return entry
    return None


def save_skill(name, description, category, body, old_name=None):
    name = str(name or "").strip()
    if not name:
        raise ValueError("技能名称不能为空")
    cat = str(category or "").strip() or "未分类"
    desc = str(description or "").strip()
    folder = os.path.join(_safe_name(cat), _safe_name(name))
    dest = os.path.join(SKILLS_DIR, folder)

    index = _read_index()
    prev = next((x for x in index if x.get("name") == (old_name or name)), None)
    # 改名/改分类时整目录搬过去：直接删旧目录会把 references/templates 等资源一起删掉
    if prev:
        old_dir = os.path.join(SKILLS_DIR, prev.get("folder", ""))
        if os.path.normcase(old_dir) != os.path.normcase(dest) and os.path.isdir(old_dir):
            clash = next((x for x in index if x.get("name") == name and x is not prev), None)
            clash_dir = os.path.join(SKILLS_DIR, clash.get("folder", "")) if clash else ""
            if clash_dir and os.path.normcase(clash_dir) != os.path.normcase(old_dir) and os.path.isdir(clash_dir):
                shutil.rmtree(clash_dir, ignore_errors=True)
            if os.path.isdir(dest):
                shutil.rmtree(dest, ignore_errors=True)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                shutil.move(old_dir, dest)
            except OSError:
                pass
    os.makedirs(dest, exist_ok=True)

    # 保留原 front matter 中除名称/描述/分类以外的字段（license、allowed-tools 等）
    meta = {}
    md_path = os.path.join(dest, "SKILL.md")
    if os.path.isfile(md_path):
        try:
            with open(md_path, "r", encoding="utf-8", errors="ignore") as f:
                meta, _ = _parse_md(f.read())
        except Exception:
            meta = {}
    meta.update({"name": name, "description": desc, "category": cat})
    try:
        import yaml
        front = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False, default_flow_style=False).strip()
    except Exception:
        front = "name: %s\ndescription: %s\ncategory: %s" % (
            json.dumps(name, ensure_ascii=False),
            json.dumps(desc, ensure_ascii=False),
            json.dumps(cat, ensure_ascii=False),
        )
    text = "---\n%s\n---\n\n%s\n" % (front, str(body or "").strip())
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(text)

    index = [x for x in index if x.get("name") not in {name, old_name or name}]
    entry = {
        "name": name,
        "description": desc,
        "category": cat,
        "folder": folder,
        "imported_at": time.time(),
        "file_count": sum(len(fs) for _, _, fs in os.walk(dest)),
        "enabled": (prev or {}).get("enabled", True),
    }
    index.append(entry)
    _write_index(index)
    return entry


def set_skill_enabled(name, enabled):
    """控制某个技能是否允许 AI 自动调用。"""
    index = _read_index()
    hit = False
    for x in index:
        if x.get("name") == name:
            x["enabled"] = bool(enabled)
            hit = True
    if not hit:
        raise ValueError("技能不存在：%s" % name)
    _write_index(index)
    return bool(enabled)


def is_enabled(name):
    for x in _read_index():
        if x.get("name") == name:
            return x.get("enabled", True) is not False
    return False


def cleanup_import_tmp(items):
    """导入完成后清掉这次解压/复制产生的临时目录（只认 tmp 下 skillzip_/skillfile_ 前缀）。
    ZIP 里的技能可能在子目录，需要向上找到 tmp 下一级的临时根目录再删。"""
    tmp_root = os.path.abspath(os.path.join(DATA_DIR, "tmp"))
    roots = set()
    for it in items or []:
        try:
            src = os.path.abspath(str(it.get("source") or ""))
            if not src.startswith(tmp_root + os.sep):
                continue
            cur = src
            while os.path.dirname(cur) not in (tmp_root, cur):
                cur = os.path.dirname(cur)
            if os.path.dirname(cur) == tmp_root and os.path.basename(cur).startswith(("skillzip_", "skillfile_")):
                roots.add(cur)
        except Exception:
            continue
    for p in roots:
        shutil.rmtree(p, ignore_errors=True)


def cleanup_stale_tmp(max_age=86400):
    """清理 tmp 下超龄的导入临时目录/市场下载残留，返回删除数量。"""
    tmp_root = os.path.join(DATA_DIR, "tmp")
    if not os.path.isdir(tmp_root):
        return 0
    now = time.time()
    removed = 0
    try:
        names = os.listdir(tmp_root)
    except OSError:
        return 0
    for fn in names:
        if not (fn.startswith("skillzip_") or fn.startswith("skillfile_") or fn.startswith("market_")):
            continue
        fp = os.path.join(tmp_root, fn)
        try:
            if now - os.stat(fp).st_mtime <= max_age:
                continue
            if os.path.isdir(fp):
                shutil.rmtree(fp, ignore_errors=True)
            else:
                os.remove(fp)
            removed += 1
        except OSError:
            continue
    return removed


_FILES_COUNT_CACHE = {}


def _file_count(name):
    """技能附属文件数（不含 SKILL.md），带 15 秒缓存避免每轮对话重复扫盘。"""
    now = time.time()
    hit = _FILES_COUNT_CACHE.get(name)
    if hit and now - hit[0] < 15.0:
        return hit[1]
    n = len(list_files(name, 1000))
    _FILES_COUNT_CACHE[name] = (now, n)
    return n


def registry_text():
    items = [x for x in _read_index() if x.get("enabled", True) is not False]
    if not items:
        return ""
    lines = ["可用技能（需要时调用 load_skill 加载完整指令）："]
    for x in items:
        name = x.get("name")
        extra = _file_count(name)
        suffix = "（附 %d 个附属文件）" % extra if extra else ""
        lines.append("- %s：%s%s" % (name, (x.get("description") or "")[:120], suffix))
    return "\n".join(lines)
