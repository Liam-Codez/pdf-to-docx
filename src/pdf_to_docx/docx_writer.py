"""Clean, native Microsoft Word (.docx) writer built on python-docx."""

from __future__ import annotations

import io

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from .config import ConversionConfig
from .models import (
    HeadingBlock,
    ImageBlock,
    ListBlock,
    PageIR,
    ParagraphBlock,
    TableBlock,
    TextAlignment,
    TextSpan,
)


_ALIGN_MAP = {
    TextAlignment.LEFT: WD_ALIGN_PARAGRAPH.LEFT,
    TextAlignment.CENTER: WD_ALIGN_PARAGRAPH.CENTER,
    TextAlignment.RIGHT: WD_ALIGN_PARAGRAPH.RIGHT,
    TextAlignment.JUSTIFY: WD_ALIGN_PARAGRAPH.JUSTIFY,
}


def write_docx_document(pages: list[PageIR], output_path: str, config: ConversionConfig) -> None:
    """Render reconstructed ``PageIR`` pages into a clean, editable ``.docx`` file."""
    doc = Document()
    _configure_document_styles(doc, config)

    if not pages:
        doc.save(output_path)
        return

    first_section = doc.sections[0]
    _apply_page_geometry(first_section, pages[0])

    prev_page: PageIR | None = None
    wrote_any_content_on_prev = False

    for idx, page_ir in enumerate(pages):
        if idx > 0 and prev_page is not None:
            size_changed = (
                abs(page_ir.width_pt - prev_page.width_pt) > 12.0
                or abs(page_ir.height_pt - prev_page.height_pt) > 12.0
            )
            if size_changed:
                new_sec = doc.add_section(WD_SECTION.NEW_PAGE)
                _apply_page_geometry(new_sec, page_ir)
            elif config.page_breaks and wrote_any_content_on_prev and page_ir.blocks:
                doc.add_page_break()

        printable_w = max(144.0, page_ir.width_pt - page_ir.margin_left - page_ir.margin_right)
        printable_h = max(144.0, page_ir.height_pt - page_ir.margin_top - page_ir.margin_bottom)

        for block in page_ir.blocks:
            if isinstance(block, HeadingBlock):
                _write_heading(doc, block, config)
            elif isinstance(block, ParagraphBlock):
                _write_paragraph(doc, block, config)
            elif isinstance(block, ListBlock):
                _write_list(doc, block, config)
            elif isinstance(block, TableBlock):
                _write_table(doc, block, printable_w, config)
            elif isinstance(block, ImageBlock):
                _write_image(doc, block, printable_w, printable_h)

        prev_page = page_ir
        wrote_any_content_on_prev = bool(page_ir.blocks)

    doc.save(output_path)


def _configure_document_styles(doc: Document, config: ConversionConfig) -> None:
    """Configure clean, modern built-in styles without garish default colors."""
    styles = doc.styles

    normal = styles["Normal"]
    normal.font.name = config.default_font
    normal.font.size = Pt(config.default_font_size_pt)
    normal.font.color.rgb = RGBColor(0x1A, 0x1A, 0x1A)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.15

    heading_specs = {
        "Heading 1": (18.0, 12.0, 4.0),
        "Heading 2": (14.5, 10.0, 3.5),
        "Heading 3": (12.5, 8.0, 3.0),
    }
    for style_name, (fsize, sb, sa) in heading_specs.items():
        if style_name in styles:
            st = styles[style_name]
            st.font.name = config.default_font
            st.font.size = Pt(fsize)
            st.font.bold = True
            st.font.color.rgb = RGBColor(0x11, 0x18, 0x27)
            st.paragraph_format.space_before = Pt(sb)
            st.paragraph_format.space_after = Pt(sa)
            st.paragraph_format.keep_with_next = True


def _apply_page_geometry(section, page_ir: PageIR) -> None:
    if page_ir.width_pt > page_ir.height_pt:
        section.orientation = WD_ORIENT.LANDSCAPE
    else:
        section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Pt(page_ir.width_pt)
    section.page_height = Pt(page_ir.height_pt)
    section.left_margin = Pt(page_ir.margin_left)
    section.right_margin = Pt(page_ir.margin_right)
    section.top_margin = Pt(page_ir.margin_top)
    section.bottom_margin = Pt(page_ir.margin_bottom)


def _write_heading(doc: Document, block: HeadingBlock, config: ConversionConfig) -> None:
    lvl = max(1, min(3, block.level))
    p = doc.add_heading(level=lvl)
    p.alignment = _ALIGN_MAP.get(block.alignment, WD_ALIGN_PARAGRAPH.LEFT)
    p.paragraph_format.space_before = Pt(block.space_before)
    p.paragraph_format.space_after = Pt(block.space_after)

    default_h_size = {1: 18.0, 2: 14.5, 3: 12.5}[lvl]
    for sp in block.spans:
        run = p.add_run(sp.text)
        run.font.name = sp.font_name or config.default_font
        # Allow explicit heading font sizes if larger than body, otherwise use clean heading scale
        sz = sp.font_size if (sp.font_size and sp.font_size >= default_h_size - 1.0) else default_h_size
        run.font.size = Pt(sz)
        run.bold = True
        run.italic = sp.italic
        run.underline = sp.underline
        if sp.color_rgb is not None:
            run.font.color.rgb = RGBColor(*sp.color_rgb)
        else:
            run.font.color.rgb = RGBColor(0x11, 0x18, 0x27)


def _write_paragraph(doc: Document, block: ParagraphBlock, config: ConversionConfig) -> None:
    if not block.spans:
        return
    p = doc.add_paragraph(style="Normal")
    p.alignment = _ALIGN_MAP.get(block.alignment, WD_ALIGN_PARAGRAPH.LEFT)
    pf = p.paragraph_format
    pf.space_before = Pt(block.space_before)
    pf.space_after = Pt(block.space_after)
    pf.line_spacing = block.line_spacing
    if block.left_indent >= 6.0:
        pf.left_indent = Pt(block.left_indent)
    if block.first_line_indent >= 6.0:
        pf.first_line_indent = Pt(block.first_line_indent)

    _append_spans_to_paragraph(p, block.spans, config)


def _write_list(doc: Document, block: ListBlock, config: ConversionConfig) -> None:
    style_name = "List Number" if block.ordered else "List Bullet"
    for idx, item in enumerate(block.items):
        if not item.spans:
            continue
        p = doc.add_paragraph(style=style_name)
        pf = p.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(3 if idx < len(block.items) - 1 else 6)
        pf.line_spacing = 1.15
        if item.level > 0:
            pf.left_indent = Pt(18.0 * (item.level + 1))
        _append_spans_to_paragraph(p, item.spans, config)


def _append_spans_to_paragraph(p, spans: list[TextSpan], config: ConversionConfig) -> None:
    for sp in spans:
        if not sp.text:
            continue
        run = p.add_run(sp.text)
        run.font.name = sp.font_name or config.default_font
        run.font.size = Pt(sp.font_size or config.default_font_size_pt)
        run.bold = sp.bold
        run.italic = sp.italic
        run.underline = sp.underline
        if sp.color_rgb is not None:
            run.font.color.rgb = RGBColor(*sp.color_rgb)


def _write_table(
    doc: Document,
    block: TableBlock,
    printable_width_pt: float,
    config: ConversionConfig,
) -> None:
    if block.num_rows < 1 or block.num_cols < 1:
        return

    table = doc.add_table(rows=block.num_rows, cols=block.num_cols)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False

    _set_table_borders(table, bordered=block.has_borders)

    # Scale column widths so total table width fits cleanly inside printable margins
    raw_total_w = sum(block.col_widths) if block.col_widths else printable_width_pt
    target_total_w = min(printable_width_pt, max(0.50 * printable_width_pt, raw_total_w))
    scale = target_total_w / max(1.0, raw_total_w)
    scaled_widths = [
        max(24.0, w * scale)
        for w in (
            block.col_widths
            if len(block.col_widths) == block.num_cols
            else [target_total_w / block.num_cols] * block.num_cols
        )
    ]

    for c_idx, w_pt in enumerate(scaled_widths):
        table.columns[c_idx].width = Pt(w_pt)

    # Populate cells and apply horizontal/vertical spans
    for cell_data in block.cells:
        r = cell_data.row
        c = cell_data.col
        if r >= block.num_rows or c >= block.num_cols:
            continue
        target_cell = table.cell(r, c)
        end_r = min(block.num_rows - 1, r + max(1, cell_data.row_span) - 1)
        end_c = min(block.num_cols - 1, c + max(1, cell_data.col_span) - 1)
        if end_r > r or end_c > c:
            target_cell = target_cell.merge(table.cell(end_r, end_c))

        cell_w = sum(scaled_widths[c : end_c + 1])
        target_cell.width = Pt(cell_w)
        _set_cell_padding(target_cell, top_dxa=80, bottom_dxa=80, left_dxa=110, right_dxa=110)

        if cell_data.is_header and block.has_borders:
            _set_cell_shading(target_cell, "F1F5F9")

        p = target_cell.paragraphs[0]
        p.alignment = _ALIGN_MAP.get(cell_data.alignment, WD_ALIGN_PARAGRAPH.LEFT)
        p.paragraph_format.space_before = Pt(1)
        p.paragraph_format.space_after = Pt(1)
        p.paragraph_format.line_spacing = 1.08

        if cell_data.spans:
            _append_spans_to_paragraph(p, cell_data.spans, config)

    # Small breathing space paragraph after table
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(4)


def _set_table_borders(table, bordered: bool) -> None:
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)

    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        if bordered:
            el.set(qn("w:val"), "single")
            el.set(qn("w:sz"), "6")  # 0.75 pt crisp subtle border
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), "CBD5E1")
        else:
            el.set(qn("w:val"), "none")
            el.set(qn("w:sz"), "0")
            el.set(qn("w:space"), "0")
            el.set(qn("w:color"), "auto")
        borders.append(el)
    tbl_pr.append(borders)


def _set_cell_shading(cell, hex_color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_color)
    tc_pr.append(shd)


def _set_cell_padding(
    cell,
    top_dxa: int = 80,
    bottom_dxa: int = 80,
    left_dxa: int = 110,
    right_dxa: int = 110,
) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = OxmlElement("w:tcMar")
    for side, val in (
        ("top", top_dxa),
        ("bottom", bottom_dxa),
        ("left", left_dxa),
        ("right", right_dxa),
    ):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tc_mar.append(node)
    tc_pr.append(tc_mar)


def _write_image(
    doc: Document,
    block: ImageBlock,
    printable_width_pt: float,
    printable_height_pt: float,
) -> None:
    if not block.image_bytes:
        return

    w_pt = max(18.0, block.width_pt)
    h_pt = max(18.0, block.height_pt)

    max_w = printable_width_pt * 0.96
    max_h = printable_height_pt * 0.78
    scale = min(1.0, max_w / w_pt, max_h / h_pt)
    final_w = w_pt * scale
    final_h = h_pt * scale

    p = doc.add_paragraph()
    p.alignment = _ALIGN_MAP.get(block.alignment, WD_ALIGN_PARAGRAPH.CENTER)
    p.paragraph_format.space_before = Pt(4)
    p.paragraph_format.space_after = Pt(6)
    run = p.add_run()
    run.add_picture(io.BytesIO(block.image_bytes), width=Pt(final_w), height=Pt(final_h))
