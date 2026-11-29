"""Tests for the page-faithful ("exact") layout mode and the reflowable ("flow") mode."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import pymupdf
import pytest
from docx import Document
from docx.oxml.ns import qn

from pdf_to_docx import ConversionConfig, convert_pdf_to_docx
from pdf_to_docx.digital_extractor import extract_digital_page


def _frame_boxes(docx_path: Path) -> list[dict]:
    """Return every Word text frame with its page position in PDF points."""
    doc = Document(str(docx_path))
    boxes: list[dict] = []
    for paragraph in doc.element.body.iter(qn("w:p")):
        ppr = paragraph.find(qn("w:pPr"))
        if ppr is None:
            continue
        frame = ppr.find(qn("w:framePr"))
        if frame is None:
            continue
        text = "".join(node.text or "" for node in paragraph.iter(qn("w:t")))
        boxes.append(
            {
                "x": int(frame.get(qn("w:x"))) / 20.0,
                "y": int(frame.get(qn("w:y"))) / 20.0,
                "w": int(frame.get(qn("w:w"))) / 20.0,
                "h": int(frame.get(qn("w:h"))) / 20.0,
                "anchor_h": frame.get(qn("w:hAnchor")),
                "anchor_v": frame.get(qn("w:vAnchor")),
                "text": text,
            }
        )
    return boxes


def _assert_no_frame_overlap(frames: list[dict]) -> None:
    overlapping = []
    for i in range(len(frames)):
        for j in range(i + 1, len(frames)):
            a, b = frames[i], frames[j]
            if (
                a["x"] < b["x"] + b["w"]
                and b["x"] < a["x"] + a["w"]
                and a["y"] < b["y"] + b["h"]
                and b["y"] < a["y"] + a["h"]
            ):
                overlapping.append((a["text"][:30], b["text"][:30]))
    assert not overlapping, f"Word would reposition overlapping frames: {overlapping[:3]}"


def test_exact_mode_reproduces_page_geometry_and_line_positions(
    sample_digital_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "exact.docx"
    result = convert_pdf_to_docx(
        sample_digital_pdf, out_docx, config=ConversionConfig(layout_mode="exact")
    )
    assert result.layout_mode == "exact"

    doc = Document(str(out_docx))
    assert len(doc.sections) == 1
    section = doc.sections[0]
    assert abs(section.page_width.pt - 612.0) < 1.0
    assert abs(section.page_height.pt - 792.0) < 1.0
    assert section.left_margin.pt == 0
    assert section.top_margin.pt == 0

    frames = _frame_boxes(out_docx)
    assert len(frames) >= 5, "exact layout must place each visual line on the page"
    assert all(f["anchor_h"] == "page" and f["anchor_v"] == "page" for f in frames)
    assert all(0.0 <= f["x"] <= 612.0 for f in frames)
    assert all(0.0 <= f["y"] <= 792.0 for f in frames)
    _assert_no_frame_overlap(frames)

    # Every extracted line must land at (approximately) its original coordinates.
    source = pymupdf.open(str(sample_digital_pdf))
    try:
        ir = extract_digital_page(source, source[0], 1, ConversionConfig())
    finally:
        source.close()

    positions = {(round(f["x"]), round(f["y"])) for f in frames}
    missing = [
        (round(line.bbox.x0), round(line.bbox.y0), line.text[:30])
        for line in ir.text_lines
        if not any(
            abs(round(line.bbox.x0) - x) <= 2 and abs(round(line.bbox.y0) - y) <= 2
            for x, y in positions
        )
    ]
    assert not missing, f"lines were not placed at their PDF coordinates: {missing[:3]}"


def test_exact_mode_uses_one_section_per_page(
    sample_hybrid_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "hybrid_exact.docx"
    convert_pdf_to_docx(
        sample_hybrid_pdf, out_docx, config=ConversionConfig(layout_mode="exact")
    )
    doc = Document(str(out_docx))
    assert len(doc.sections) == 2
    for section in doc.sections:
        assert section.left_margin.pt == 0
        assert abs(section.page_width.pt - 612.0) < 1.0


def test_exact_mode_keeps_tables_floating_at_their_position(
    sample_digital_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "exact_table.docx"
    convert_pdf_to_docx(
        sample_digital_pdf, out_docx, config=ConversionConfig(layout_mode="exact")
    )
    doc = Document(str(out_docx))
    assert len(doc.tables) == 1

    source = pymupdf.open(str(sample_digital_pdf))
    try:
        ir = extract_digital_page(source, source[0], 1, ConversionConfig())
    finally:
        source.close()
    tables = [b for b in ir.blocks if type(b).__name__ == "TableBlock"]
    assert len(tables) == 1

    tbl_pr = doc.tables[0]._tbl.tblPr
    floating = tbl_pr.find(qn("w:tblpPr"))
    assert floating is not None, "tables must be positioned, not merely in the text flow"
    assert floating.get(qn("w:horzAnchor")) == "page"
    assert floating.get(qn("w:vertAnchor")) == "page"
    assert abs(int(floating.get(qn("w:tblpX"))) / 20.0 - tables[0].bbox.x0) < 3.0
    assert abs(int(floating.get(qn("w:tblpY"))) / 20.0 - tables[0].bbox.y0) < 3.0


def test_exact_mode_places_images_at_their_pdf_position(
    transparent_logo_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "logo_exact.docx"
    convert_pdf_to_docx(
        transparent_logo_pdf, out_docx, config=ConversionConfig(layout_mode="exact")
    )
    doc = Document(str(out_docx))
    assert len(doc.inline_shapes) == 1

    frames = [f for f in _frame_boxes(out_docx) if abs(f["w"] - 200.0) < 2.0]
    assert frames, "the image frame must keep the PDF width (200pt)"
    image_frame = frames[0]
    assert abs(image_frame["x"] - 100.0) < 2.0
    assert abs(image_frame["y"] - 100.0) < 2.0
    assert abs(image_frame["h"] - 200.0) < 2.0


def test_flow_mode_merges_paragraphs_and_uses_no_frames(
    sample_digital_pdf: Path,
    tmp_path: Path,
) -> None:
    out_docx = tmp_path / "flow.docx"
    convert_pdf_to_docx(sample_digital_pdf, out_docx, config=ConversionConfig(layout_mode="flow"))

    assert _frame_boxes(out_docx) == []
    with zipfile.ZipFile(out_docx) as zf:
        xml = zf.read("word/document.xml").decode()
    assert "<w:framePr" not in xml
    assert "<w:tblpPr" not in xml

    doc = Document(str(out_docx))
    assert len(doc.sections) == 1
    assert doc.sections[0].left_margin.pt > 0


def test_exact_and_flow_render_the_same_text(
    sample_digital_pdf: Path,
    tmp_path: Path,
) -> None:
    exact_path = tmp_path / "same_exact.docx"
    flow_path = tmp_path / "same_flow.docx"
    convert_pdf_to_docx(sample_digital_pdf, exact_path, config=ConversionConfig(layout_mode="exact"))
    convert_pdf_to_docx(sample_digital_pdf, flow_path, config=ConversionConfig(layout_mode="flow"))

    def normalise(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip().lower()

    exact_text = normalise(" ".join(f["text"] for f in _frame_boxes(exact_path)))
    flow_text = normalise(" ".join(p.text for p in Document(str(flow_path)).paragraphs))

    for needle in ("quarterly operations review", "key highlights", "reporting period"):
        assert needle in exact_text, needle
        assert needle in flow_text, needle


def test_split_ordered_lists_restart_numbering(tmp_path: Path) -> None:
    from pdf_to_docx.docx_writer import write_docx_document
    from pdf_to_docx.models import BBox, ListBlock, ListItem, PageIR, TextSpan

    def item(text: str) -> ListItem:
        return ListItem(
            spans=[TextSpan(text=text, bbox=BBox(0, 0, 10, 10), font_size=11.0)], ordered=True
        )

    page = PageIR(
        page_number=1,
        width_pt=612.0,
        height_pt=792.0,
        blocks=[
            ListBlock(bbox=BBox(0, 0, 10, 10), items=[item("Alpha"), item("Beta")], ordered=True),
            ListBlock(bbox=BBox(0, 0, 10, 10), items=[item("Gamma"), item("Delta")], ordered=True),
        ],
    )
    out = tmp_path / "lists.docx"
    write_docx_document([page], str(out), ConversionConfig(layout_mode="flow"))

    doc = Document(str(out))
    num_ids = []
    for paragraph in doc.element.body.iter(qn("w:p")):
        if paragraph.find(qn("w:pPr")) is None:
            continue
        num_pr = paragraph.find(qn("w:pPr")).find(qn("w:numPr"))
        if num_pr is not None:
            num_ids.append(num_pr.find(qn("w:numId")).get(qn("w:val")))
    assert len(num_ids) == 4
    # Each list owns its numbering definition, so the second list restarts at 1.
    assert num_ids[0] == num_ids[1]
    assert num_ids[2] == num_ids[3]
    assert num_ids[0] != num_ids[2]


@pytest.mark.parametrize("mode", ["exact", "flow"])
def test_output_is_a_readable_docx(mode: str, sample_digital_pdf: Path, tmp_path: Path) -> None:
    out_docx = tmp_path / f"readable_{mode}.docx"
    convert_pdf_to_docx(sample_digital_pdf, out_docx, config=ConversionConfig(layout_mode=mode))
    Document(str(out_docx))  # parses without error
    with zipfile.ZipFile(out_docx) as zf:
        assert zf.testzip() is None


def test_exact_two_column_output_keeps_every_line_in_place(
    two_column_pdf: Path,
    tmp_path: Path,
) -> None:
    """The strongest fidelity check: every PDF line becomes a frame at the same coordinates."""
    out_docx = tmp_path / "two_col_exact.docx"
    convert_pdf_to_docx(two_column_pdf, out_docx, config=ConversionConfig(layout_mode="exact"))
    frames = _frame_boxes(out_docx)
    _assert_no_frame_overlap(frames)

    by_text: dict[str, list[dict]] = {}
    for frame in frames:
        by_text.setdefault(frame["text"].strip(), []).append(frame)

    source = pymupdf.open(str(two_column_pdf))
    try:
        pdf_lines = [
            (line["bbox"], "".join(span["text"] for span in line["spans"]).strip())
            for block in source[0].get_text("dict")["blocks"]
            if block.get("type") == 0
            for line in block["lines"]
        ]
    finally:
        source.close()

    problems = []
    for (x0, y0, _x1, _y1), text in pdf_lines:
        if not text:
            continue
        candidates = by_text.get(text, [])
        if not candidates:
            problems.append(f"missing frame for {text[:40]!r}")
            continue
        best = min(candidates, key=lambda f: abs(f["x"] - x0) + abs(f["y"] - y0))
        if abs(best["x"] - x0) > 2.0 or abs(best["y"] - y0) > 2.0:
            problems.append(f"{text[:30]!r} at ({best['x']}, {best['y']}) instead of ({x0}, {y0})")
    assert not problems, problems[:5]

    # Same reading order in the document as on the page.
    assert [f["text"] for f in frames if f["text"].strip()] == [
        text for _bbox, text in pdf_lines if text
    ]


def test_exact_image_size_matches_the_pdf(transparent_logo_pdf: Path, tmp_path: Path) -> None:
    out_docx = tmp_path / "logo_exact.docx"
    convert_pdf_to_docx(transparent_logo_pdf, out_docx, config=ConversionConfig(layout_mode="exact"))

    source = pymupdf.open(str(transparent_logo_pdf))
    try:
        pdf_box = source[0].get_image_info()[0]["bbox"]
        page_size = (source[0].rect.width, source[0].rect.height)
    finally:
        source.close()

    doc = Document(str(out_docx))
    assert len(doc.inline_shapes) == 1
    shape = doc.inline_shapes[0]
    pdf_w, pdf_h = pdf_box[2] - pdf_box[0], pdf_box[3] - pdf_box[1]
    assert abs(shape.width.pt - pdf_w) < 2.0
    assert abs(shape.height.pt - pdf_h) < 2.0

    section = doc.sections[0]
    assert (section.page_width.pt, section.page_height.pt) == (
        pytest.approx(page_size[0], abs=1.0),
        pytest.approx(page_size[1], abs=1.0),
    )
