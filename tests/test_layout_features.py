"""Tests for de-hyphenation, two-column reading order, and borderless table reconstruction."""

from __future__ import annotations

from pdf_to_docx.layout import build_page_blocks, ocr_boxes_to_lines
from pdf_to_docx.models import BBox, ParagraphBlock, TableBlock, TextLine, TextSpan
from pdf_to_docx.ocr import OCRBox


def test_dehyphenation_merges_soft_wraps_and_preserves_compounds() -> None:
    lines = [
        TextLine(
            spans=[TextSpan(text="Automated docu-", bbox=BBox(54, 100, 520, 112), font_size=11.0)],
            bbox=BBox(54, 100, 520, 112),
        ),
        TextLine(
            spans=[
                TextSpan(
                    text="ment processing uses self-",
                    bbox=BBox(54, 116, 522, 128),
                    font_size=11.0,
                )
            ],
            bbox=BBox(54, 116, 522, 128),
        ),
        TextLine(
            spans=[TextSpan(text="contained modules.", bbox=BBox(54, 132, 220, 144), font_size=11.0)],
            bbox=BBox(54, 132, 220, 144),
        ),
    ]
    blocks, _ = build_page_blocks(
        lines=lines,
        tables=[],
        images=[],
        page_width_pt=612.0,
        page_height_pt=792.0,
    )
    assert len(blocks) == 1
    assert isinstance(blocks[0], ParagraphBlock)
    assert blocks[0].text == "Automated document processing uses self-contained modules."


def test_borderless_aligned_table_detection() -> None:
    rows = [
        ("Region", "Active Nodes", "Uptime"),
        ("West Africa", "48", "99.98%"),
        ("Europe North", "112", "99.99%"),
        ("US East", "95", "99.97%"),
    ]
    lines: list[TextLine] = []
    for idx, (col1, col2, col3) in enumerate(rows):
        y0 = 140.0 + idx * 18.0
        y1 = y0 + 11.0
        s1 = TextSpan(text=col1, bbox=BBox(60, y0, 150, y1), font_size=10.5, bold=(idx == 0))
        s2 = TextSpan(text=col2, bbox=BBox(260, y0, 330, y1), font_size=10.5, bold=(idx == 0))
        s3 = TextSpan(text=col3, bbox=BBox(430, y0, 490, y1), font_size=10.5, bold=(idx == 0))
        lines.append(TextLine(spans=[s1, s2, s3], bbox=BBox(60, y0, 490, y1)))

    blocks, _ = build_page_blocks(
        lines=lines,
        tables=[],
        images=[],
        page_width_pt=612.0,
        page_height_pt=792.0,
        detect_borderless_tables=True,
    )
    assert len(blocks) == 1
    assert isinstance(blocks[0], TableBlock)
    assert blocks[0].has_borders is False
    assert blocks[0].num_rows == 4
    assert blocks[0].num_cols == 3


def test_two_column_ocr_reading_order() -> None:
    boxes: list[OCRBox] = []
    # 6 prose lines in left column (x = 60..260 pt -> at 72 dpi px_to_pt=1.0) and 6 in right column (x = 340..540)
    for i in range(6):
        y0 = 120.0 + i * 20.0
        y1 = y0 + 11.0
        for w_idx, w_txt in enumerate(["Left", f"col{i}", "alpha", "bravo"]):
            wx0 = 60.0 + w_idx * 48.0
            boxes.append(OCRBox(text=w_txt, x0=wx0, y0=y0, x1=wx0 + 40.0, y1=y1, confidence=0.95))
        for w_idx, w_txt in enumerate(["Right", f"col{i}", "charlie", "delta"]):
            wx0 = 340.0 + w_idx * 48.0
            boxes.append(OCRBox(text=w_txt, x0=wx0, y0=y0, x1=wx0 + 40.0, y1=y1, confidence=0.95))

    ordered_lines = ocr_boxes_to_lines(boxes, px_to_pt=1.0, page_width_pt=612.0)
    texts = [ln.text for ln in ordered_lines]
    assert len(texts) == 12
    # Every left-column line comes before every right-column line!
    assert all(t.startswith("Left") for t in texts[:6])
    assert all(t.startswith("Right") for t in texts[6:])
