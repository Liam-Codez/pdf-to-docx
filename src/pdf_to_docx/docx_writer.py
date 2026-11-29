"""Clean, native Microsoft Word (.docx) writer built on python-docx.

Two layout strategies are supported:

``flow``
    Structure-first: wrapped lines are merged into flowing paragraphs, headings and lists use
    native Word styles, images are inline and tables are in the text flow. Best for editing.

``exact``
    Page-faithful: one Word section per PDF page with the original page size and zero margins.
    Every visual text line and image is placed at its original page coordinates (Word "frame"
    paragraphs, which keep the text in the normal document story) and tables are emitted as
    floating Word tables at their original coordinates. Best when the DOCX must look like the PDF.
"""

from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path

from docx import Document
from docx.document import Document as WordDocument
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

from .config import ConversionConfig
from .layout import RunningFurniture
from .models import (
    Block,
    HeadingBlock,
    ImageBlock,
    ListBlock,
    PageIR,
    ParagraphBlock,
    TableBlock,
    TextAlignment,
    TextLine,
    TextSpan,
)

_ALIGN_MAP = {
    TextAlignment.LEFT: WD_ALIGN_PARAGRAPH.LEFT,
    TextAlignment.CENTER: WD_ALIGN_PARAGRAPH.CENTER,
    TextAlignment.RIGHT: WD_ALIGN_PARAGRAPH.RIGHT,
    TextAlignment.JUSTIFY: WD_ALIGN_PARAGRAPH.JUSTIFY,
}

#: Extra horizontal room given to a frame so font substitution cannot force wrapping.
_FRAME_WIDTH_FACTOR = 1.10
_FRAME_MIN_PAD_PT = 3.0


def write_docx_document(
    pages: list[PageIR],
    output_path: str,
    config: ConversionConfig,
    furniture: list[RunningFurniture] | None = None,
) -> None:
    """Render reconstructed ``PageIR`` pages into a clean, editable ``.docx`` file."""
    doc = Document()
    _configure_document_styles(doc, config)

    if pages:
        if config.layout_mode == "exact":
            _write_exact_pages(doc, pages, config)
        else:
            _write_flow_pages(doc, pages, config)

        if config.emit_headers_footers and furniture:
            _write_running_headers_footers(doc, furniture, config)

    _save_atomically(doc, output_path)


def _save_atomically(doc: WordDocument, output_path: str) -> None:
    """Write to a temporary file next to the target, then rename.

    A crash or a full disk must never leave a truncated .docx where a previously good file
    used to be.
    """
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=".docx.tmp", dir=str(target.parent)
    )
    os.close(fd)
    try:
        doc.save(tmp_name)
        os.replace(tmp_name, target)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# Styles
# ---------------------------------------------------------------------------


def _configure_document_styles(doc: WordDocument, config: ConversionConfig) -> None:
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


def _apply_page_geometry(section, page_ir: PageIR, zero_margins: bool = False) -> None:
    if page_ir.width_pt > page_ir.height_pt:
        section.orientation = WD_ORIENT.LANDSCAPE
    else:
        section.orientation = WD_ORIENT.PORTRAIT
    section.page_width = Pt(page_ir.width_pt)
    section.page_height = Pt(page_ir.height_pt)
    if zero_margins:
        section.left_margin = Pt(0)
        section.right_margin = Pt(0)
        section.top_margin = Pt(0)
        section.bottom_margin = Pt(0)
        section.header_distance = Pt(0)
        section.footer_distance = Pt(0)
        section.gutter = Pt(0)
    else:
        section.left_margin = Pt(page_ir.margin_left)
        section.right_margin = Pt(page_ir.margin_right)
        section.top_margin = Pt(page_ir.margin_top)
        section.bottom_margin = Pt(page_ir.margin_bottom)


# ---------------------------------------------------------------------------
# Flow layout (structure first)
# ---------------------------------------------------------------------------


def _write_flow_pages(doc: WordDocument, pages: list[PageIR], config: ConversionConfig) -> None:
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
            margins_changed = (
                abs(page_ir.margin_left - prev_page.margin_left) > 8.0
                or abs(page_ir.margin_right - prev_page.margin_right) > 8.0
                or abs(page_ir.margin_top - prev_page.margin_top) > 8.0
                or abs(page_ir.margin_bottom - prev_page.margin_bottom) > 8.0
            )
            if size_changed or margins_changed:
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


def _write_heading(doc: WordDocument, block: HeadingBlock, config: ConversionConfig) -> None:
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


def _write_paragraph(doc: WordDocument, block: ParagraphBlock, config: ConversionConfig) -> None:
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


def _write_list(doc: WordDocument, block: ListBlock, config: ConversionConfig) -> None:
    """Write a native Word list.

    Ordered lists get their own numbering definition so that every list restarts at 1
    (Word otherwise shares one continuous sequence across the whole document).
    """
    num_id = _create_numbering_definition(doc, ordered=block.ordered) if block.ordered else None

    for idx, item in enumerate(block.items):
        if not item.spans:
            continue
        p = doc.add_paragraph(style="List Number" if block.ordered else "List Bullet")
        pf = p.paragraph_format
        pf.space_before = Pt(0)
        pf.space_after = Pt(3 if idx < len(block.items) - 1 else 6)
        pf.line_spacing = 1.15
        if item.level > 0:
            pf.left_indent = Pt(18.0 * (item.level + 1))
        if num_id is not None:
            _apply_num_pr(p, num_id, level=min(2, max(0, item.level)))
        _append_spans_to_paragraph(p, item.spans, config)


def _create_numbering_definition(doc: WordDocument, ordered: bool = True) -> int:
    """Create a fresh ``w:num``/``w:abstractNum`` pair and return its ``numId``."""
    numbering = doc.part.numbering_part.element
    abstract_ids = [
        int(a.get(qn("w:abstractNumId")))
        for a in numbering.findall(qn("w:abstractNum"))
        if a.get(qn("w:abstractNumId")) is not None
    ]
    num_ids = [
        int(n.get(qn("w:numId")))
        for n in numbering.findall(qn("w:num"))
        if n.get(qn("w:numId")) is not None
    ]
    new_abs_id = (max(abstract_ids) if abstract_ids else 0) + 1
    new_num_id = (max(num_ids) if num_ids else 0) + 1

    abstract = OxmlElement("w:abstractNum")
    abstract.set(qn("w:abstractNumId"), str(new_abs_id))
    multi = OxmlElement("w:multiLevelType")
    multi.set(qn("w:val"), "singleLevel")
    abstract.append(multi)

    lvl = OxmlElement("w:lvl")
    lvl.set(qn("w:ilvl"), "0")
    start = OxmlElement("w:start")
    start.set(qn("w:val"), "1")
    lvl.append(start)
    num_fmt = OxmlElement("w:numFmt")
    num_fmt.set(qn("w:val"), "decimal" if ordered else "bullet")
    lvl.append(num_fmt)
    lvl_text = OxmlElement("w:lvlText")
    lvl_text.set(qn("w:val"), "%1." if ordered else "•")
    lvl.append(lvl_text)
    lvl_jc = OxmlElement("w:lvlJc")
    lvl_jc.set(qn("w:val"), "left")
    lvl.append(lvl_jc)
    lvl_ppr = OxmlElement("w:pPr")
    ind = OxmlElement("w:ind")
    ind.set(qn("w:left"), "720")
    ind.set(qn("w:hanging"), "360")
    lvl_ppr.append(ind)
    lvl.append(lvl_ppr)
    abstract.append(lvl)

    # All abstractNum elements must precede all num elements.
    first_num = numbering.find(qn("w:num"))
    if first_num is not None:
        first_num.addprevious(abstract)
    else:
        numbering.append(abstract)

    num = OxmlElement("w:num")
    num.set(qn("w:numId"), str(new_num_id))
    abs_ref = OxmlElement("w:abstractNumId")
    abs_ref.set(qn("w:val"), str(new_abs_id))
    num.append(abs_ref)
    numbering.append(num)
    return new_num_id


def _apply_num_pr(paragraph, num_id: int, level: int = 0) -> None:
    ppr = paragraph._p.get_or_add_pPr()
    num_pr = OxmlElement("w:numPr")
    ilvl = OxmlElement("w:ilvl")
    ilvl.set(qn("w:val"), str(level))
    num_pr.append(ilvl)
    num_id_el = OxmlElement("w:numId")
    num_id_el.set(qn("w:val"), str(num_id))
    num_pr.append(num_id_el)
    ppr.append(num_pr)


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


# ---------------------------------------------------------------------------
# Exact (page-faithful) layout
# ---------------------------------------------------------------------------


def _write_exact_pages(doc: WordDocument, pages: list[PageIR], config: ConversionConfig) -> None:
    """Place every line, image and table at its original PDF page coordinates."""
    for idx, page_ir in enumerate(pages):
        if idx == 0:
            section = doc.sections[0]
        else:
            section = doc.add_section(WD_SECTION.NEW_PAGE)
        _apply_page_geometry(section, page_ir, zero_margins=True)

        page_width = page_ir.width_pt
        page_height = page_ir.height_pt

        lines = page_ir.text_lines or _lines_from_blocks(page_ir.blocks)
        tables = [b for b in page_ir.blocks if isinstance(b, TableBlock)]
        images = [b for b in page_ir.blocks if isinstance(b, ImageBlock)]

        # Images first so text (later in the story) paints on top of background artwork.
        for image in images:
            _write_absolute_image(doc, image, page_width, page_height)

        for table in tables:
            _write_table(
                doc,
                table,
                printable_width_pt=page_width,
                config=config,
                floating_position=(table.bbox.x0, table.bbox.y0),
            )

        width_caps = _row_width_caps(lines)
        for line, cap in zip(lines, width_caps, strict=True):
            _write_absolute_line(doc, line, page_width, page_height, config, max_width=cap)


def _lines_from_blocks(blocks: list[Block]) -> list[TextLine]:
    """Fallback for pages that carry semantic blocks but no raw lines."""
    lines: list[TextLine] = []
    for block in blocks:
        if isinstance(block, (ParagraphBlock, HeadingBlock)):
            lines.append(TextLine(spans=block.spans, bbox=block.bbox))
        elif isinstance(block, ListBlock):
            for item in block.items:
                lines.append(TextLine(spans=item.spans, bbox=block.bbox))
    return sorted(lines, key=lambda ln: (ln.bbox.y0, ln.bbox.x0))


def _row_width_caps(lines: list[TextLine]) -> list[float]:
    """Maximum frame width per line so side-by-side text (columns, label/value pairs) never overlaps.

    Word moves a frame down when it overlaps another frame, so a frame must stop before the next
    element that shares its baseline.
    """
    caps = [float("inf")] * len(lines)
    for i, line in enumerate(lines):
        for j, other in enumerate(lines):
            if i == j or other.bbox.x0 <= line.bbox.x1:
                continue
            same_row = abs(line.bbox.cy - other.bbox.cy) <= 0.5 * min(
                line.bbox.height, other.bbox.height
            )
            if same_row:
                caps[i] = min(caps[i], other.bbox.x0 - line.bbox.x0 - 0.5)
    return caps


def _twips(points: float) -> int:
    return int(round(max(0.0, points) * 20.0))


def _add_frame(paragraph, x: float, y: float, w: float, h: float) -> None:
    """Absolutely position ``paragraph`` on the page using a Word text frame."""
    ppr = paragraph._p.get_or_add_pPr()
    frame = OxmlElement("w:framePr")
    frame.set(qn("w:w"), str(max(120, _twips(w))))
    frame.set(qn("w:h"), str(max(60, _twips(h))))
    frame.set(qn("w:x"), str(_twips(x)))
    frame.set(qn("w:y"), str(_twips(y)))
    frame.set(qn("w:hAnchor"), "page")
    frame.set(qn("w:vAnchor"), "page")
    frame.set(qn("w:wrap"), "none")
    frame.set(qn("w:hRule"), "atLeast")
    frame.set(qn("w:hSpace"), "0")
    frame.set(qn("w:vSpace"), "0")
    ppr.insert(0, frame)


def _line_runs(line: TextLine) -> list[TextSpan]:
    """Join a line's spans into runs, inserting spaces where the PDF has visual gaps."""
    runs: list[TextSpan] = []
    for idx, sp in enumerate(line.spans):
        text = sp.text
        if not text:
            continue
        if runs:
            prev_sp = line.spans[idx - 1]
            gap = sp.bbox.x0 - prev_sp.bbox.x1
            avg_h = max(6.0, 0.5 * (prev_sp.bbox.height + sp.bbox.height))
            needs_space = (
                gap > 0.12 * avg_h
                and not runs[-1].text.endswith((" ", "-", "/", "("))
                and not text.startswith((" ", ",", ".", ";", ":", "!", "?", ")", "]"))
            )
            if needs_space:
                text = " " + text
        runs.append(
            TextSpan(
                text=text,
                bbox=sp.bbox,
                font_name=sp.font_name,
                font_size=sp.font_size,
                bold=sp.bold,
                italic=sp.italic,
                underline=sp.underline,
                color_rgb=sp.color_rgb,
                confidence=sp.confidence,
            )
        )
    return runs


def _write_absolute_line(
    doc: WordDocument,
    line: TextLine,
    page_width: float,
    page_height: float,
    config: ConversionConfig,
    max_width: float | None = None,
) -> None:
    runs = _line_runs(line)
    if not runs:
        return

    font_size = max(
        [sp.font_size for sp in runs if sp.font_size] or [config.default_font_size_pt]
    )
    x = min(max(0.0, line.bbox.x0), page_width)
    y = min(max(0.0, line.bbox.y0), page_height)
    # Word moves a text frame down when it would overlap the previous one, so the frame box is
    # kept slightly smaller than the PDF line box (which includes extra leading). ``hRule`` is
    # "atLeast", so the frame still grows if the substituted font needs more room.
    height = max(font_size * 1.10, line.bbox.height * 0.82, 6.0)

    width = max(line.bbox.width * _FRAME_WIDTH_FACTOR, line.bbox.width + _FRAME_MIN_PAD_PT, 12.0)
    if max_width is not None:
        width = max(12.0, min(width, max_width))
    width = min(width, max(12.0, page_width - x))

    p = doc.add_paragraph()
    _add_frame(p, x, y, width, height)
    pf = p.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.line_spacing = 1.0
    pf.left_indent = Pt(0)
    pf.first_line_indent = Pt(0)
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT

    for sp in runs:
        run = p.add_run(sp.text)
        run.font.name = sp.font_name or config.default_font
        run.font.size = Pt(sp.font_size or config.default_font_size_pt)
        run.bold = sp.bold
        run.italic = sp.italic
        run.underline = sp.underline
        if sp.color_rgb is not None:
            run.font.color.rgb = RGBColor(*sp.color_rgb)


def _write_absolute_image(
    doc: WordDocument,
    block: ImageBlock,
    page_width: float,
    page_height: float,
) -> None:
    if not block.image_bytes:
        return

    w = max(6.0, block.width_pt)
    h = max(6.0, block.height_pt)
    # Never let an image bleed off the page.
    w = min(w, max(6.0, page_width - max(0.0, block.bbox.x0)))
    h = min(h, max(6.0, page_height - max(0.0, block.bbox.y0)))

    p = doc.add_paragraph()
    _add_frame(p, block.bbox.x0, block.bbox.y0, w, h)
    pf = p.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(0)
    pf.line_spacing = 1.0
    run = p.add_run()
    run.add_picture(io.BytesIO(block.image_bytes), width=Pt(w), height=Pt(h))


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def _write_table(
    doc: WordDocument,
    block: TableBlock,
    printable_width_pt: float,
    config: ConversionConfig,
    floating_position: tuple[float, float] | None = None,
) -> None:
    if block.num_rows < 1 or block.num_cols < 1:
        return

    table = doc.add_table(rows=block.num_rows, cols=block.num_cols)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    table.autofit = False

    _set_table_borders(table, bordered=block.has_borders)

    if floating_position is not None:
        _set_table_floating(table, floating_position[0], floating_position[1])

    # Scale column widths so total table width fits cleanly inside printable margins.
    # In exact mode the table is positioned from the PDF, so widths are used verbatim.
    raw_total_w = sum(block.col_widths) if block.col_widths else printable_width_pt
    if floating_position is not None:
        scaled_widths = [
            max(12.0, w)
            for w in (
                block.col_widths
                if len(block.col_widths) == block.num_cols
                else [raw_total_w / block.num_cols] * block.num_cols
            )
        ]
    else:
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

    if floating_position is None:
        # Small breathing space paragraph after an in-flow table
        spacer = doc.add_paragraph()
        spacer.paragraph_format.space_before = Pt(0)
        spacer.paragraph_format.space_after = Pt(4)


def _set_table_floating(table, x_pt: float, y_pt: float) -> None:
    """Position a table at absolute page coordinates (``w:tblpPr``)."""
    tbl_pr = table._tbl.tblPr
    tblp_pr = OxmlElement("w:tblpPr")
    tblp_pr.set(qn("w:leftFromText"), "0")
    tblp_pr.set(qn("w:rightFromText"), "0")
    tblp_pr.set(qn("w:topFromText"), "0")
    tblp_pr.set(qn("w:bottomFromText"), "0")
    tblp_pr.set(qn("w:vertAnchor"), "page")
    tblp_pr.set(qn("w:horzAnchor"), "page")
    tblp_pr.set(qn("w:tblpX"), str(_twips(x_pt)))
    tblp_pr.set(qn("w:tblpY"), str(_twips(y_pt)))

    overlap = OxmlElement("w:tblOverlap")
    overlap.set(qn("w:val"), "overlap")

    # tblpPr/tblOverlap must be the first children of tblPr, in this order.
    tbl_pr.insert(0, overlap)
    tbl_pr.insert(0, tblp_pr)


def _insert_tblpr_child(tbl_pr, element) -> None:
    """Insert a tblBorders element before the children that must follow it."""
    after_tags = {
        qn("w:shd"),
        qn("w:tblLayout"),
        qn("w:tblCellMar"),
        qn("w:tblLook"),
        qn("w:tblCaption"),
        qn("w:tblDescription"),
    }
    for child in tbl_pr:
        if child.tag in after_tags:
            child.addprevious(element)
            return
    tbl_pr.append(element)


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
    _insert_tblpr_child(tbl_pr, borders)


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


# ---------------------------------------------------------------------------
# Inline images (flow layout)
# ---------------------------------------------------------------------------


def _write_image(
    doc: WordDocument,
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


# ---------------------------------------------------------------------------
# Running headers / footers
# ---------------------------------------------------------------------------


def _append_page_field(paragraph, instruction: str) -> None:
    fld = OxmlElement("w:fldSimple")
    fld.set(qn("w:instr"), instruction)
    inner_run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "1"
    inner_run.append(text)
    fld.append(inner_run)
    paragraph._p.append(fld)


def _write_running_headers_footers(
    doc: WordDocument,
    furniture: list[RunningFurniture],
    config: ConversionConfig,
) -> None:
    """Materialize detected running headers/footers as real Word headers and footers."""
    section = doc.sections[0]

    header_texts = [f.text for f in furniture if f.band == "header" and not f.is_page_number]
    if header_texts:
        paragraph = section.header.paragraphs[0]
        paragraph.text = "  |  ".join(dict.fromkeys(t.strip() for t in header_texts if t.strip()))
        paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for run in paragraph.runs:
            run.font.size = Pt(max(8.0, config.default_font_size_pt - 2.0))
            run.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)

    footer_parts = [f for f in furniture if f.band == "footer"]
    static_footer = [f.text for f in footer_parts if not f.is_page_number]
    has_page_number = any(f.is_page_number for f in footer_parts)

    if static_footer or has_page_number:
        footer_p = section.footer.paragraphs[0]
        footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        text = "  |  ".join(dict.fromkeys(t.strip() for t in static_footer if t.strip()))
        if text:
            run = footer_p.add_run(text)
            run.font.size = Pt(max(8.0, config.default_font_size_pt - 2.0))
            run.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
        if has_page_number:
            if text:
                footer_p.add_run("   ")
            _append_page_field(footer_p, " PAGE ")
            footer_p.add_run(" / ")
            _append_page_field(footer_p, " NUMPAGES ")
