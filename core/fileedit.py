# -*- coding: utf-8 -*-
"""通用文件编辑：在用户提供的文件上做就地修改，产出新版本，保留原件。

支持两类操作：
  1. 文本/代码/配置（txt/md/csv/json/html/py/js…）：精确搜索替换，或整份重写。
  2. Office（docx/pptx/xlsx）：按段落 / 文本框 / 单元格替换，保留原有排版样式。

设计原则（参考 Claude Code Edit / OpenAI apply_patch / MCP edit_file 的通行做法）：
  - old 必须精确匹配且默认唯一；匹配 0 处或重复处会明确报错，让模型补充上下文重试。
  - 不整篇重写大文件：默认只输出改动的替换对，成本与改动量成正比。
  - dry_run 预览：先返回改了几处与前后片段，不产出文件。
  - 原文件字节只读，编辑结果由调用方写入沙盒的新版本，原件永远保留可撤销。

只依赖标准库 + python-docx / python-pptx / openpyxl（随 runtime 安装）。
"""
import io

MAX_BYTES = 200 * 1024 * 1024     # 单文件上限，与 sandbox 一致
MAX_REPLACEMENTS = 200            # 一次调用最多替换对数，防止滥用
MAX_PREVIEW = 240                 # 预览片段长度


class EditError(Exception):
    """编辑失败，消息会回填给模型作为下一轮提示。"""


# ---------------- 文本编解码 ----------------

def decode_text(raw):
    """尽量按常见编码解出文本，返回 (text, encoding)。"""
    raw = bytes(raw or b"")
    for enc in ("utf-8", "utf-8-sig", "gbk", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace"), "utf-8"


def encode_text(text, encoding):
    if encoding == "utf-8-sig":
        encoding = "utf-8"
    try:
        return str(text).encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return str(text).encode("utf-8")


# ---------------- 替换对校验 ----------------

def _normalize_replacements(replacements):
    if not isinstance(replacements, list) or not replacements:
        raise EditError("缺少 replacements（要替换的 [{\"old\",\"new\"}] 列表）。")
    if len(replacements) > MAX_REPLACEMENTS:
        raise EditError("一次最多 %d 处替换，请分批。" % MAX_REPLACEMENTS)
    out = []
    for i, r in enumerate(replacements):
        if not isinstance(r, dict):
            raise EditError("第 %d 处替换格式错误，应是 {\"old\",\"new\"} 对象。" % (i + 1))
        old = r.get("old")
        if old is None or str(old) == "":
            raise EditError("第 %d 处替换的 old 为空；要新增内容请用整份重写。" % (i + 1))
        out.append((str(old), str(r.get("new") or ""), bool(r.get("all"))))
    return out


def _preview_snippet(text, pos, old, new, width=MAX_PREVIEW):
    left = max(0, pos - width // 2)
    before = text[left:pos]
    after = text[pos + len(old): pos + len(old) + width // 2]
    return (("…" if left > 0 else "") + before + "【-" + old + "+】" + new + after
            + ("…" if pos + len(old) + width // 2 < len(text) else ""))


# ---------------- 文本编辑 ----------------

def edit_text(raw, replacements=None, rewrite=None, dry_run=False):
    """编辑文本类文件。返回 dict：ok / data / encoding / changes / previews。"""
    if len(bytes(raw or b"")) > MAX_BYTES:
        raise EditError("文件超过 %dMB，无法编辑。" % (MAX_BYTES // 1048576))
    text, enc = decode_text(raw)

    if rewrite is not None:
        new_text = str(rewrite)
        changes = [{"old_len": len(text), "new_len": len(new_text), "all": True, "count": 1}]
        previews = ["整份重写：%d 字 → %d 字" % (len(text), len(new_text))]
        if dry_run:
            previews.append(new_text[:MAX_PREVIEW])
        return {"ok": True, "data": encode_text(new_text, enc), "encoding": enc,
                "changes": changes, "previews": previews}

    pairs = _normalize_replacements(replacements)
    cur = text
    changes, previews = [], []
    for old, new, replace_all in pairs:
        cnt = cur.count(old)
        if cnt == 0:
            raise EditError("找不到要替换的内容：%r。请核对原文（含空格/换行），或先读取文件。" % old[:60])
        if cnt > 1 and not replace_all:
            raise EditError("内容 %r 在文件中出现 %d 次，不唯一。请带上更多上下文，或设 all=true 全部替换。" % (old[:40], cnt))
        pos = cur.find(old)
        previews.append(_preview_snippet(cur, pos, old, new))
        cur = cur.replace(old, new) if replace_all else cur.replace(old, new, 1)
        changes.append({"old": old, "new": new, "all": replace_all, "count": cnt if replace_all else 1})
    return {"ok": True, "data": encode_text(cur, enc), "encoding": enc,
            "changes": changes, "previews": previews}


# ---------------- run 级替换（docx / pptx 共用） ----------------

def _replace_paragraph(paragraph, pairs):
    """在一个段落里替换，尽量保留 run 样式。返回成功替换的次数。"""
    runs = list(paragraph.runs)
    texts = [r.text for r in runs]
    full = "".join(texts)
    if not full:
        return 0, {}

    hits = 0
    unmatched = {}
    for old, new, replace_all in pairs:
        cnt = full.count(old)
        if cnt == 0:
            unmatched[old] = 0
            continue
        if cnt > 1 and not replace_all:
            unmatched[old] = cnt
            continue

        # 1) old 完整落在单个 run 内：直接改该 run，样式无损
        changed = False
        for idx, rt in enumerate(texts):
            if old in rt:
                texts[idx] = rt.replace(old, new) if replace_all else rt.replace(old, new, 1)
                changed = True
                break
        if changed:
            hits += 1
            full = "".join(texts)
            continue

        # 2) old 跨多个 run：把覆盖到的首个 run 承载替换结果，其余清空（保留首个 run 样式）
        start = full.find(old)
        end = start + len(old)
        cursor = 0
        spans = []
        for idx, rt in enumerate(texts):
            r_start, r_end = cursor, cursor + len(rt)
            if r_end > start and r_start < end:
                spans.append(idx)
            cursor = r_end
        if not spans:
            unmatched[old] = 0
            continue
        first = spans[0]
        # 该 run 在 old 之前的本地前缀 + 替换文本 + 最后一个 run 在 old 之后的本地后缀
        prefix_len = max(0, start - sum(len(texts[i]) for i in range(first)))
        prefix = texts[first][:prefix_len]
        last = spans[-1]
        consumed_upto = 0
        for i in range(first, last + 1):
            consumed_upto += len(texts[i])
        global_last_end = sum(len(texts[i]) for i in range(last + 1))
        suffix = texts[last][max(0, end - (global_last_end - len(texts[last]))):]
        texts[first] = prefix + new + suffix
        for i in spans[1:]:
            texts[i] = ""
        hits += 1
        full = "".join(texts)

    # 写回 run
    for run, rt in zip(runs, texts):
        if run.text != rt:
            run.text = rt
    return hits, unmatched


def _scan_paragraphs(paragraphs, pairs):
    """遍历段落做替换，汇总未匹配/不唯一，供上层给出精确错误。"""
    total = 0
    unmatched = {}
    for p in paragraphs:
        hit, un = _replace_paragraph(p, pairs)
        total += hit
        for k, v in un.items():
            unmatched[k] = v
    return total, unmatched


# ---------------- docx 编辑 ----------------

def edit_docx(raw, replacements=None, dry_run=False):
    from docx import Document
    doc = Document(io.BytesIO(bytes(raw or b"")))
    pairs = _normalize_replacements(replacements)

    paras = list(doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                paras.extend(cell.paragraphs)

    total, unmatched = _scan_paragraphs(paras, pairs)
    if total == 0:
        detail = []
        for old, cnt in unmatched.items():
            detail.append("%r 出现 %d 处" % (old[:30], cnt) if cnt else "找不到 %r" % old[:30])
        raise EditError("Word 文档里没有可替换的内容（%s）。请核对原文。" % "；".join(detail[:5]))

    previews = ["Word 文档共替换 %d 处" % total]
    if dry_run:
        for old, new, _ in pairs[:5]:
            previews.append("【-%s +%s】" % (old[:60], new[:60]))
    buf = io.BytesIO()
    doc.save(buf)
    return {"ok": True, "data": buf.getvalue(), "changes": [{"count": total}], "previews": previews}


# ---------------- pptx 编辑 ----------------

def edit_pptx(raw, replacements=None, dry_run=False):
    from pptx import Presentation
    prs = Presentation(io.BytesIO(bytes(raw or b"")))
    pairs = _normalize_replacements(replacements)

    paras = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if not shape.has_text_frame:
                continue
            paras.extend(shape.text_frame.paragraphs)
            if shape.has_table:
                for row in shape.table.rows:
                    for cell in row.cells:
                        paras.extend(cell.text_frame.paragraphs)

    total, unmatched = _scan_paragraphs(paras, pairs)
    if total == 0:
        detail = []
        for old, cnt in unmatched.items():
            detail.append("%r 出现 %d 处" % (old[:30], cnt) if cnt else "找不到 %r" % old[:30])
        raise EditError("PPT 里没有可替换的内容（%s）。请核对原文。" % "；".join(detail[:5]))

    previews = ["PPT 共替换 %d 处" % total]
    if dry_run:
        for old, new, _ in pairs[:5]:
            previews.append("【-%s +%s】" % (old[:60], new[:60]))
    buf = io.BytesIO()
    prs.save(buf)
    return {"ok": True, "data": buf.getvalue(), "changes": [{"count": total}], "previews": previews}


# ---------------- xlsx 编辑 ----------------

def edit_xlsx(raw, replacements=None, dry_run=False):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(bytes(raw or b"")))
    pairs = _normalize_replacements(replacements)

    total = 0
    unmatched = {}
    for ws in wb.worksheets:
        for row in ws.iter_rows():
            for cell in row:
                if not isinstance(cell.value, str) or not cell.value:
                    continue
                cur = cell.value
                for old, new, replace_all in pairs:
                    cnt = cur.count(old)
                    if cnt == 0:
                        unmatched[old] = 0
                        continue
                    if cnt > 1 and not replace_all:
                        unmatched[old] = cnt
                        continue
                    cur = cur.replace(old, new) if replace_all else cur.replace(old, new, 1)
                    total += 1
                if cur != cell.value:
                    cell.value = cur

    if total == 0:
        detail = []
        for old, cnt in unmatched.items():
            detail.append("%r 出现 %d 处" % (old[:30], cnt) if cnt else "找不到 %r" % old[:30])
        raise EditError("Excel 里没有可替换的内容（%s）。请核对原文。" % "；".join(detail[:5]))

    previews = ["Excel 共替换 %d 处单元格" % total]
    if dry_run:
        for old, new, _ in pairs[:5]:
            previews.append("【-%s +%s】" % (old[:60], new[:60]))
    buf = io.BytesIO()
    wb.save(buf)
    return {"ok": True, "data": buf.getvalue(), "changes": [{"count": total}], "previews": previews}


# ---------------- 统一入口 ----------------

TEXT_EXTS = {"txt", "md", "markdown", "csv", "json", "html", "htm", "py", "js",
             "ts", "jsx", "tsx", "css", "xml", "yaml", "yml", "ini", "toml", "sql",
             "log", "bat", "ps1", "sh", "rst", "ini"}
OFFICE_EDITORS = {"docx": edit_docx, "pptx": edit_pptx, "xlsx": edit_xlsx}


def edit_bytes(kind, raw, replacements=None, rewrite=None, dry_run=False):
    """按文件格式分发编辑。kind 为扩展名；返回统一结果 dict。"""
    kind = str(kind or "").lower().lstrip(".")
    if kind in OFFICE_EDITORS:
        if rewrite is not None:
            raise EditError("Office 文件（%s）不支持整份重写，请用 replacements 指定替换。" % kind)
        return OFFICE_EDITORS[kind](raw, replacements=replacements, dry_run=dry_run)
    if kind in TEXT_EXTS or not kind:
        return edit_text(raw, replacements=replacements, rewrite=rewrite, dry_run=dry_run)
    raise EditError("暂不支持编辑 .%s 文件；当前支持文本/代码/配置和 docx/pptx/xlsx。" % kind)


def can_edit(kind):
    kind = str(kind or "").lower().lstrip(".")
    return kind in OFFICE_EDITORS or kind in TEXT_EXTS or not kind
