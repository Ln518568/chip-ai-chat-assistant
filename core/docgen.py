# -*- coding: utf-8 -*-
"""把模型产出的 Markdown / 文本转换成真正的 Office 文件（docx / pptx / xlsx）。

只依赖 python-docx、python-pptx、openpyxl（随 runtime 安装），
生成结果写到内存再交给 sandbox 落盘，不碰用户电脑上的真实目录。
"""
import io
import re

MAX_CHARS = 200000       # 防止模型一次塞进超长内容把内存撑爆
FONT_CN = "Microsoft YaHei"


def _clip(content):
    content = str(content or "")
    if len(content) > MAX_CHARS:
        content = content[:MAX_CHARS] + "\n\n（内容过长，已截断）"
    return content.replace("\r\n", "\n").replace("\r", "\n")


# ---------------- docx ----------------

def _set_style_font(style, name=FONT_CN, size=None, color=None):
    from docx.shared import Pt, RGBColor
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement
    style.font.name = name
    if size:
        style.font.size = Pt(size)
    if color:
        style.font.color.rgb = RGBColor(*color)
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), name)


def _add_runs(paragraph, text, size=None):
    """处理 **粗体**、*斜体*、`代码` 三种行内标记。"""
    from docx.shared import Pt
    from docx.oxml.ns import qn
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                 # 图片语法直接去掉
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)             # 链接只留文字
    parts = re.split(r"(\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`)", text)
    for part in parts:
        if not part:
            continue
        bold = italic = mono = False
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            part, bold = part[2:-2], True
        elif part.startswith("*") and part.endswith("*") and len(part) > 2:
            part, italic = part[1:-1], True
        elif part.startswith("`") and part.endswith("`") and len(part) > 2:
            part, mono = part[1:-1], True
        run = paragraph.add_run(part)
        run.bold = bold
        run.italic = italic
        if mono:
            run.font.name = "Consolas"
            run._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Consolas")
            run.font.size = Pt((size or 10.5) - 0.5)
        elif size:
            run.font.size = Pt(size)


def _table_rows(lines):
    rows = []
    for line in lines:
        s = line.strip()
        if re.fullmatch(r"\|?[\s:|-]+\|?", s) and "-" in s:
            continue                      # 分隔行 |---|:--:|
        s = s.strip("|")
        cells = [c.strip() for c in s.split("|")]
        if cells:
            rows.append(cells)
    return rows


def _add_docx_table(doc, lines):
    rows = _table_rows(lines)
    if not rows:
        return
    cols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=cols)
    try:
        table.style = "Table Grid"
    except Exception:
        pass
    for i, row in enumerate(rows):
        for j in range(cols):
            cell = table.cell(i, j)
            cell.text = ""
            p = cell.paragraphs[0]
            _add_runs(p, row[j] if j < len(row) else "", size=9.5)
            if i == 0:
                for run in p.runs:
                    run.bold = True
    doc.add_paragraph()


def build_docx(title, content):
    from docx import Document
    from docx.shared import Pt
    doc = Document()
    sec = doc.sections[0]
    sec.left_margin = sec.right_margin = Pt(72)
    for name in ("Normal", "Heading 1", "Heading 2", "Heading 3", "Heading 4",
                 "List Bullet", "List Number"):
        try:
            _set_style_font(doc.styles[name], size=10.5 if name == "Normal" else None,
                            color=(0x1F, 0x2A, 0x27) if name.startswith("Heading") else None)
        except Exception:
            pass
    if title:
        h = doc.add_heading("", level=0)
        _add_runs(h, title)
    lines = _clip(content).split("\n")
    i = 0
    code_mode = False
    while i < len(lines):
        s = lines[i].rstrip()
        if s.strip().startswith("```"):
            code_mode = not code_mode
            i += 1
            continue
        if code_mode:
            p = doc.add_paragraph()
            run = p.add_run(s)
            run.font.name = "Consolas"
            run.font.size = Pt(9)
            i += 1
            continue
        if not s.strip():
            i += 1
            continue
        if s.lstrip().startswith("|") and i + 1 < len(lines) and "|" in lines[i + 1]:
            block = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                block.append(lines[i])
                i += 1
            _add_docx_table(doc, block)
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", s.strip())
        if m:
            h = doc.add_heading("", level=min(4, len(m.group(1))))
            _add_runs(h, m.group(2))
            i += 1
            continue
        m = re.match(r"^\s*[-*+]\s+(.*)$", s)
        if m:
            p = doc.add_paragraph(style="List Bullet")
            _add_runs(p, m.group(1))
            i += 1
            continue
        m = re.match(r"^\s*\d+[.、)]\s+(.*)$", s)
        if m:
            p = doc.add_paragraph(style="List Number")
            _add_runs(p, m.group(1))
            i += 1
            continue
        if s.lstrip().startswith(">"):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Pt(18)
            _add_runs(p, s.lstrip("> ").strip(), size=10)
            for run in p.runs:
                run.italic = True
            i += 1
            continue
        if re.fullmatch(r"\s*-{3,}\s*", s):
            doc.add_paragraph()
            i += 1
            continue
        p = doc.add_paragraph()
        _add_runs(p, s.strip())
        i += 1
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------- pptx ----------------

def _pptx_textbox(slide, left, top, width, height):
    box = slide.shapes.add_textbox(left, top, width, height)
    tf = box.text_frame
    tf.word_wrap = True
    return tf


def _pptx_slide(prs, title, lines, page_no=None):
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    dark = RGBColor(0x1B, 0x2A, 0x27)
    accent = RGBColor(0x2F, 0x8F, 0x74)
    # 标题
    tf = _pptx_textbox(slide, Inches(0.7), Inches(0.42), Inches(11.9), Inches(0.95))
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    r = p.add_run()
    r.text = title or " "
    r.font.size = Pt(27)
    r.font.bold = True
    r.font.name = FONT_CN
    r.font.color.rgb = dark
    # 强调线
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.72), Inches(1.38), Inches(1.1), Inches(0.055))
    bar.fill.solid()
    bar.fill.fore_color.rgb = accent
    bar.line.fill.background()
    # 正文
    body = _pptx_textbox(slide, Inches(0.75), Inches(1.62), Inches(11.8), Inches(5.35))
    first = True
    for text, level, is_bullet in lines:
        p = body.paragraphs[0] if first else body.add_paragraph()
        first = False
        p.level = level
        p.space_after = Pt(9)
        r = p.add_run()
        r.text = ("• " if is_bullet and level == 0 else ("– " if is_bullet else "")) + text
        r.font.size = Pt(19 if level == 0 else 16)
        r.font.name = FONT_CN
        r.font.color.rgb = dark
    # 页码
    if page_no:
        tf = _pptx_textbox(slide, Inches(11.9), Inches(6.95), Inches(1.0), Inches(0.35))
        p = tf.paragraphs[0]
        p.alignment = PP_ALIGN.RIGHT
        r = p.add_run()
        r.text = str(page_no)
        r.font.size = Pt(10)
        r.font.color.rgb = RGBColor(0x88, 0x92, 0x8E)
    return slide


def _pptx_cover(prs, title, subtitle=""):
    from pptx.util import Inches, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    dark = RGBColor(0x13, 0x1F, 0x1C)
    accent = RGBColor(0x2F, 0x8F, 0x74)
    tf = _pptx_textbox(slide, Inches(0.9), Inches(2.1), Inches(11.5), Inches(1.5))
    tf.vertical_anchor = MSO_ANCHOR.BOTTOM
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.LEFT
    r = p.add_run()
    r.text = title or "演示文稿"
    r.font.size = Pt(38)
    r.font.bold = True
    r.font.name = FONT_CN
    r.font.color.rgb = dark
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.95), Inches(3.75), Inches(1.6), Inches(0.07))
    bar.fill.solid()
    bar.fill.fore_color.rgb = accent
    bar.line.fill.background()
    if subtitle:
        tf = _pptx_textbox(slide, Inches(0.95), Inches(4.0), Inches(11.3), Inches(0.8))
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = subtitle
        r.font.size = Pt(16)
        r.font.name = FONT_CN
        r.font.color.rgb = RGBColor(0x60, 0x6E, 0x69)
    return slide


def _strip_inline(text):
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    return text.replace("**", "").replace("__", "").replace("`", "").strip()


def build_pptx(title, content):
    from pptx import Presentation
    from pptx.util import Inches
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    lines = _clip(content).split("\n")
    deck_title = (title or "").strip()
    skip_line = -1
    if not deck_title:
        for idx, line in enumerate(lines):
            m = re.match(r"^#\s+(.+)$", line.strip())
            if m:
                deck_title = _strip_inline(m.group(1))
                skip_line = idx
                break
    if not deck_title:
        deck_title = "演示文稿"

    blocks, cur = [], []
    for idx, line in enumerate(lines):
        if idx == skip_line:
            continue                       # 封面标题不当正文
        s = line.strip()
        if re.match(r"^#{1,4}\s+", s) or re.fullmatch(r"-{3,}", s):
            if cur:
                blocks.append(cur)
            cur = [line]
        else:
            cur.append(line)
    if cur:
        blocks.append(cur)

    slides = []                            # [(title, [(text, level, is_bullet)])]
    for block in blocks:
        block_title = ""
        items = []
        in_code = False
        for line in block:
            s = line.strip()
            if s.startswith("```"):
                in_code = not in_code
                continue
            if not s:
                continue
            m = re.match(r"^#{1,4}\s+(.*)$", s)
            if m and not block_title:
                block_title = _strip_inline(m.group(1))
                continue
            if re.fullmatch(r"-{2,}", s):
                continue
            if s.startswith(">"):
                items.append((_strip_inline(s.lstrip(">").strip()), 0, False))
                continue
            if s.lstrip().startswith("|") and "|" in s:
                if re.fullmatch(r"\|?[\s:|-]+\|?", s) and "-" in s:
                    continue
                cells = [c.strip() for c in s.strip("|").split("|")]
                items.append((" · ".join(c for c in cells if c), 0, True))
                continue
            m = re.match(r"^(\s*)[-*+]\s+(.*)$", line)
            if m:
                level = min(2, len(m.group(1).replace("\t", "  ")) // 2)
                items.append((_strip_inline(m.group(2)), level, True))
                continue
            m = re.match(r"^\s*\d+[.、)]\s+(.*)$", s)
            if m:
                items.append((_strip_inline(m.group(1)), 0, True))
                continue
            if in_code:
                items.append((s, 0, False))
                continue
            items.append((_strip_inline(s), 0, False))

        if not block_title and not items:
            continue
        if not block_title:
            block_title = deck_title
        chunks = [items[i:i + 9] for i in range(0, len(items), 9)] or [[]]
        for k, chunk in enumerate(chunks):
            t = block_title if k == 0 else (block_title + "（续）")
            slides.append((t, chunk))

    _pptx_cover(prs, deck_title, "AI 生成 · %d 页" % (len(slides) + 1))
    for idx, (t, items) in enumerate(slides, start=2):
        _pptx_slide(prs, t, items, idx)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()


# ---------------- xlsx ----------------

def _sheet_title(name, used):
    name = re.sub(r"[\[\]:*?/\\]", "", str(name or "").strip()) or "Sheet"
    name = name[:31]
    if name in used:
        n = 2
        while ("%s_%d" % (name[:26], n)) in used:
            n += 1
        name = "%s_%d" % (name[:26], n)
    used.add(name)
    return name


def _fill_sheet(ws, rows):
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter
    for r in rows:
        ws.append([("" if c is None else c) for c in r])
    if not rows:
        return
    head_fill = PatternFill("solid", fgColor="1F6F5C")
    for cell in ws[1]:
        cell.font = Font(name=FONT_CN, bold=True, color="FFFFFF", size=11)
        cell.fill = head_fill
        cell.alignment = Alignment(vertical="center")
    widths = {}
    for row in rows:
        for j, c in enumerate(row, start=1):
            ln = max(4, min(40, len(str(c or "")) * 2 + 2))
            widths[j] = max(widths.get(j, 8), ln)
    for j, w in widths.items():
        ws.column_dimensions[get_column_letter(j)].width = w
    ws.freeze_panes = "A2"


def build_xlsx(title, content):
    from openpyxl import Workbook
    lines = _clip(content).split("\n")
    tables = []          # [(sheet_name, rows)]
    loose = []           # 非表格行（CSV/纯文本）
    cur_heading = title or ""
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        m = re.match(r"^#{1,4}\s+(.*)$", s)
        if m:
            cur_heading = _strip_inline(m.group(1))
            i += 1
            continue
        if s.startswith("|") and i + 1 < len(lines) and "|" in lines[i + 1]:
            block = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                block.append(lines[i])
                i += 1
            rows = _table_rows(block)
            if rows:
                tables.append((cur_heading, rows))
            continue
        if s and not re.fullmatch(r"-{3,}", s) and not s.startswith("```"):
            loose.append(s)
        i += 1

    wb = Workbook()
    used = set()
    if tables:
        first = True
        for name, rows in tables:
            if first:
                ws = wb.active
                ws.title = _sheet_title(name or "Sheet1", used)
                first = False
            else:
                ws = wb.create_sheet(_sheet_title(name or "Sheet1", used))
            _fill_sheet(ws, rows)
        if loose:
            ws = wb.create_sheet(_sheet_title("说明", used))
            _fill_sheet(ws, [[ln] for ln in loose])
    else:
        ws = wb.active
        ws.title = _sheet_title(title or "Sheet1", used)
        rows = []
        for ln in loose:
            if "\t" in ln:
                rows.append([c.strip() for c in ln.split("\t")])
            elif ln.count(",") >= 1:
                rows.append([c.strip() for c in ln.split(",")])
            else:
                rows.append([ln])
        _fill_sheet(ws, rows)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def build(kind, title, content):
    kind = str(kind or "").lower().lstrip(".")
    if kind == "docx":
        return build_docx(title, content)
    if kind == "pptx":
        return build_pptx(title, content)
    if kind == "xlsx":
        return build_xlsx(title, content)
    raise ValueError("不支持的文档格式：%s" % kind)
