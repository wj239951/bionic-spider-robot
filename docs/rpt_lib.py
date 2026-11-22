# -*- coding: utf-8 -*-
"""DOCX 排版助手：中文报告样式（宋体正文 / 黑体标题 / 深蓝强调）"""
from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT, WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor, Emu

SONG = "宋体"
HEI = "黑体"
NAVY = RGBColor(0x1F, 0x3A, 0x5F)
GREY = RGBColor(0x59, 0x59, 0x59)
RED = RGBColor(0xA6, 0x2A, 0x2A)
GREEN = RGBColor(0x1E, 0x6B, 0x45)
ORANGE = RGBColor(0xB4, 0x6A, 0x00)


def sf(run, name=SONG, size=12, bold=False, color=None, italic=False):
    run.font.name = name
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    if color is not None:
        run.font.color.rgb = color
    rPr = run._element.get_or_add_rPr()
    rf = rPr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts")
        rPr.append(rf)
    for a in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rf.set(qn(a), name)


def shade(cell, hexfill):
    tcPr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hexfill)
    tcPr.append(shd)


def set_borders(table, sz=4, color="BFBFBF"):
    tbl = table._tbl
    tblPr = tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement("w:" + edge)
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), str(sz))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tblPr.append(borders)


def cell_margins(table, top=60, bottom=60, left=90, right=90):
    tblPr = table._tbl.tblPr
    mar = OxmlElement("w:tblCellMar")
    for k, v in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        el = OxmlElement("w:" + k)
        el.set(qn("w:w"), str(v))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    tblPr.append(mar)


def no_split(table):
    for row in table.rows:
        trPr = row._tr.get_or_add_trPr()
        el = OxmlElement("w:cantSplit")
        trPr.append(el)


def repeat_header(row):
    trPr = row._tr.get_or_add_trPr()
    el = OxmlElement("w:tblHeader")
    trPr.append(el)


def fit_columns(table, widths):
    """同时写 tblGrid 与每个单元格宽度，避免渲染器按等宽处理。"""
    tbl = table._tbl
    grid = tbl.tblGrid
    for gc in list(grid.findall(qn("w:gridCol"))):
        grid.remove(gc)
    for w in widths:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(round(w * 566.93))))
        grid.append(gc)
    tblPr = tbl.tblPr
    for old in list(tblPr.findall(qn("w:tblW"))):
        tblPr.remove(old)
    tw = OxmlElement("w:tblW")
    tw.set(qn("w:w"), str(int(round(sum(widths) * 566.93))))
    tw.set(qn("w:type"), "dxa")
    tblPr.append(tw)
    for row in table.rows:
        for i, c in enumerate(row.cells):
            if i < len(widths):
                c.width = Cm(widths[i])


def md_runs(p, text, size=12, name=SONG, color=None, bold=False):
    """把 **加粗** 标记解析成 run。"""
    segs = str(text).split("**")
    for k, seg in enumerate(segs):
        if not seg:
            continue
        is_bold = bold or (k % 2 == 1)
        r = p.add_run(seg)
        sf(r, name, size, is_bold, NAVY if (k % 2 == 1 and color is None) else color)


def H1(doc, text, num=None):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(16)
    p.paragraph_format.space_after = Pt(7)
    p.paragraph_format.keep_with_next = True
    r = p.add_run("▍")
    sf(r, HEI, 15, True, NAVY)
    r2 = p.add_run(text)
    sf(r2, HEI, 15, True, NAVY)
    # 下划细线
    pPr = p._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:space"), "3")
    bottom.set(qn("w:color"), "1F3A5F")
    pbdr.append(bottom)
    pPr.append(pbdr)
    return p


def H2(doc, text):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(10)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(text)
    sf(r, HEI, 12.5, True, RGBColor(0x2B, 0x2B, 0x2B))
    return p


def P(doc, text, indent=True, size=12, color=None, before=0, after=4, lead=None):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_before = Pt(before)
    pf.space_after = Pt(after)
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    if indent:
        pf.first_line_indent = Pt(size * 2)
    if lead:
        r0 = p.add_run(lead)
        sf(r0, SONG, size, True, color or RGBColor(0x1F, 0x1F, 0x1F))
    md_runs(p, text, size, SONG, color)
    return p


def BULLET(doc, text, size=12, level=0):
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_before = Pt(0)
    pf.space_after = Pt(2)
    pf.left_indent = Pt(size * (2 + 1.2 * level))
    pf.first_line_indent = Pt(-size)
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    mark = "·  " if level == 0 else "–  "
    r = p.add_run(mark)
    sf(r, SONG, size, True, NAVY)
    md_runs(p, text, size, SONG)
    return p


def RICH(doc, parts, size=12, indent=True, after=4):
    """parts: [(text, bold, color)]"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_before = Pt(0)
    pf.space_after = Pt(after)
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    if indent:
        pf.first_line_indent = Pt(size * 2)
    for text, bold, color in parts:
        r = p.add_run(text)
        sf(r, SONG, size, bold, color)
    return p


def VERDICT(doc, label, text, tone="ok"):
    # 一行判断：竖线 + 粗体标签 + 结论
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_before = Pt(4)
    pf.space_after = Pt(8)
    pf.left_indent = Cm(0.4)
    pf.first_line_indent = Cm(0)
    color = {"ok": GREEN, "warn": ORANGE, "bad": RED, "info": NAVY}[tone]
    r0 = p.add_run("判断  ")
    sf(r0, HEI, 11, True, color)
    md_runs(p, text, 11.5, SONG, color)
    pPr = p._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    left = OxmlElement("w:left")
    left.set(qn("w:val"), "single")
    left.set(qn("w:sz"), "18")
    left.set(qn("w:space"), "8")
    left.set(qn("w:color"), "1F3A5F" if tone == "info" else ("1E6B45" if tone == "ok" else ("B46A00" if tone == "warn" else "A62A2A")))
    pbdr.append(left)
    pPr.append(pbdr)
    return p


def callout(doc, lines, fill="EAF0F7", border="1F3A5F"):
    t = doc.add_table(rows=1, cols=1)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    cell = t.cell(0, 0)
    cell.width = Cm(16.4)
    shade(cell, fill)
    tcPr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for edge, sz in (("left", 24), ("top", 4), ("bottom", 4), ("right", 4)):
        el = OxmlElement("w:" + edge)
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), str(sz))
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), border)
        borders.append(el)
    tcPr.append(borders)
    cell_margins(t, 120, 120, 170, 150)
    p0 = cell.paragraphs[0]
    p0.paragraph_format.space_after = Pt(0)
    first = True
    for item in lines:
        if isinstance(item, tuple):
            text, bold, color, sz = item
        else:
            text, bold, color, sz = item, False, None, 11
        p = p0 if first else cell.add_paragraph()
        first = False
        pf = p.paragraph_format
        pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
        pf.space_before = Pt(0)
        pf.space_after = Pt(2)
        pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        md_runs(p, text, sz, SONG, color, bold)
    fit_columns(t, [16.4])
    doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def table(doc, caption, header, rows, widths, note=None, fs=9.5, hfs=9.5,
          align=None, zebra=True, header_fill="1F3A5F", first_col_bold=False):
    if caption:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(caption)
        sf(r, HEI, 10.5, True, RGBColor(0x1F, 0x1F, 0x1F))

    t = doc.add_table(rows=1, cols=len(header))
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    set_borders(t)
    cell_margins(t)
    tblPr = t._tbl.tblPr
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)

    hdr = t.rows[0]
    for i, txt in enumerate(header):
        c = hdr.cells[i]
        c.width = Cm(widths[i])
        shade(c, header_fill)
        c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = c.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.0
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(txt)
        sf(r, HEI, hfs, True, RGBColor(0xFF, 0xFF, 0xFF))
    repeat_header(hdr)

    for ri, row in enumerate(rows):
        cells = t.add_row().cells
        for i, txt in enumerate(row):
            c = cells[i]
            c.width = Cm(widths[i])
            c.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if zebra and ri % 2 == 1:
                shade(c, "F4F6F9")
            p = c.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.0
            if align and align[i] == "c":
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            elif align and align[i] == "r":
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            else:
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT
            # 支持 **粗体** 片段
            segs = str(txt).split("**")
            for k, seg in enumerate(segs):
                if not seg:
                    continue
                r = p.add_run(seg)
                bold = (k % 2 == 1) or (first_col_bold and i == 0)
                color = None
                if bold and k % 2 == 1:
                    color = RGBColor(0x1F, 0x3A, 0x5F)
                sf(r, SONG, fs, bold, color)
    no_split(t)
    fit_columns(t, widths)

    if note:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(8)
        p.paragraph_format.line_spacing = 1.0
        r = p.add_run(note)
        sf(r, SONG, 9, False, GREY)
    else:
        doc.add_paragraph().paragraph_format.space_after = Pt(2)
    return t


def add_page_footer(section, left_text):
    footer = section.footer
    p = footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(0)
    r = p.add_run(left_text + "     ")
    sf(r, SONG, 8.5, False, GREY)
    r2 = p.add_run("— ")
    sf(r2, SONG, 8.5, False, GREY)
    run = p.add_run()
    fld1 = OxmlElement("w:fldChar"); fld1.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText"); instr.set(qn("xml:space"), "preserve"); instr.text = " PAGE "
    fld2 = OxmlElement("w:fldChar"); fld2.set(qn("w:fldCharType"), "end")
    run._r.append(fld1); run._r.append(instr); run._r.append(fld2)
    sf(run, SONG, 8.5, False, GREY)
    r3 = p.add_run(" —")
    sf(r3, SONG, 8.5, False, GREY)


def new_doc():
    doc = Document()
    sec = doc.sections[0]
    sec.page_width = Cm(21.0)
    sec.page_height = Cm(29.7)
    sec.top_margin = Cm(2.2)
    sec.bottom_margin = Cm(2.0)
    sec.left_margin = Cm(2.3)
    sec.right_margin = Cm(2.3)

    st = doc.styles["Normal"]
    st.font.name = SONG
    st.font.size = Pt(12)
    rpr = st.element.get_or_add_rPr()
    rf = rpr.find(qn("w:rFonts"))
    if rf is None:
        rf = OxmlElement("w:rFonts"); rpr.append(rf)
    for a in ("w:ascii", "w:hAnsi", "w:eastAsia"):
        rf.set(qn(a), SONG)
    return doc
