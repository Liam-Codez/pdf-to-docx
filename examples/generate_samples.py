"""Generate a realistic image-based (scanned) sample PDF and convert it to DOCX.

    python examples/generate_samples.py                # flow layout (editable prose)
    python examples/generate_samples.py --layout exact --no-save-pdf
"""

from __future__ import annotations

import argparse
from pathlib import Path

import cv2
import numpy as np
import pymupdf
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from pdf_to_docx import ConversionConfig, convert_pdf_to_docx


def create_sample_scanned_pdf(scanned_pdf_path: Path) -> None:
    """Render a 2-page document to raster images (tilted + shadowed) with ZERO PDF text layer."""
    tmp_digital = scanned_pdf_path.with_name("_tmp_source_digital.pdf")

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle(
        "H1",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=20,
        leading=25,
        spaceAfter=12,
    )
    h2 = ParagraphStyle(
        "H2",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=14,
        leading=18,
        spaceBefore=12,
        spaceAfter=6,
    )
    body = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15.5,
        spaceAfter=9,
    )
    bullet = ParagraphStyle(
        "BulletItem",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        leftIndent=14,
        spaceAfter=4,
    )

    doc = SimpleDocTemplate(
        str(tmp_digital),
        pagesize=letter,
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54,
    )

    story = [
        Paragraph("Enterprise Cloud Migration Proposal", h1),
        Paragraph(
            "This proposal outlines a phased modernization strategy for transitioning legacy "
            "document workflows and transactional databases onto a resilient cloud architecture. "
            "Every milestone has been designed to preserve operational continuity while reducing "
            "infrastructure maintenance overhead across regional offices.",
            body,
        ),
        Paragraph("Core Project Objectives", h2),
        Paragraph("• Consolidate twelve regional application servers into three high-availability clusters", bullet),
        Paragraph("• Reduce end-to-end document processing latency by sixty-five percent", bullet),
        Paragraph("• Enforce automated encryption and zero-downtime backup verification", bullet),
        Spacer(1, 8),
        Paragraph("Phase Budget Breakdown", h2),
    ]

    budget_table = Table(
        [
            ["Workstream", "Timeline", "Lead Team", "Estimated Cost"],
            ["Discovery & Audit", "Weeks 1 - 3", "Architecture", "$28,500"],
            ["Core Data Migration", "Weeks 4 - 8", "Platform Eng", "$74,000"],
            ["Security Hardening", "Weeks 9 - 10", "SecOps", "$31,200"],
            ["Cutover & Training", "Weeks 11 - 12", "Operations", "$19,800"],
        ],
        colWidths=[150, 105, 115, 115],
    )
    budget_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 10.5),
                ("GRID", (0, 0), (-1, -1), 1.0, colors.black),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]
        )
    )
    story.extend(
        [
            budget_table,
            PageBreak(),
            Paragraph("Service Level Targets & Governance", h1),
            Paragraph(
                "Post-migration production environments will adhere to strict availability and "
                "incident-response guarantees. Automated observability dashboards provide real-time "
                "telemetry across compute nodes, storage volumes, and API gateways.",
                body,
            ),
            Paragraph("Operational Commitments", h2),
            Paragraph("1. Monthly disaster-recovery drills across primary and secondary availability zones", bullet),
            Paragraph("2. Automated rollback triggers on deployment health-check anomalies", bullet),
            Paragraph("3. Quarterly compliance reviews with independent security auditors", bullet),
        ]
    )

    doc.build(story)

    # Rasterize every page to an image with slight scan skew & lighting gradient, zero text layer
    src = pymupdf.open(str(tmp_digital))
    scanned = pymupdf.open()
    try:
        for idx, page in enumerate(src):
            pix = page.get_pixmap(dpi=260, alpha=False)
            img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
            h, w = img.shape[:2]

            # Subtle paper illumination shading + 1.6-degree scan tilt
            x_grad = np.linspace(0.90, 1.0, w, dtype=np.float32)[None, :, None]
            img = np.clip(img.astype(np.float32) * x_grad, 0, 255).astype(np.uint8)
            skew = -1.6 if idx % 2 == 0 else 1.4
            mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), skew, 1.0)
            img = cv2.warpAffine(img, mat, (w, h), flags=cv2.INTER_CUBIC, borderValue=(248, 248, 248))

            ok, jpg_bytes = cv2.imencode(
                ".jpg",
                cv2.cvtColor(img, cv2.COLOR_RGB2BGR),
                [int(cv2.IMWRITE_JPEG_QUALITY), 85],
            )
            assert ok
            out_page = scanned.new_page(width=page.rect.width, height=page.rect.height)
            out_page.insert_image(out_page.rect, stream=jpg_bytes.tobytes())

        scanned.save(str(scanned_pdf_path), garbage=4, deflate=True)
    finally:
        src.close()
        scanned.close()
        tmp_digital.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--layout", choices=["exact", "flow"], default="flow", help="output layout mode")
    parser.add_argument("--out-dir", type=Path, default=None, help="where to write the outputs")
    parser.add_argument("--dpi", type=int, default=300, help="OCR render resolution")
    parser.add_argument("--no-save-pdf", action="store_true", help="only write the .docx")
    args = parser.parse_args(argv)

    examples_dir = args.out_dir or Path(__file__).resolve().parent
    examples_dir.mkdir(parents=True, exist_ok=True)
    scanned_pdf = examples_dir / "sample_scanned_input.pdf"
    editable_docx = examples_dir / "sample_converted_editable.docx"

    create_sample_scanned_pdf(scanned_pdf)
    result = convert_pdf_to_docx(
        scanned_pdf,
        editable_docx,
        config=ConversionConfig(
            layout_mode=args.layout,
            ocr_mode="auto",
            dpi=args.dpi,
            deskew=True,
            detect_tables=True,
        ),
    )
    if args.no_save_pdf:
        scanned_pdf.unlink(missing_ok=True)
        created_label = "(discarded)"
    else:
        created_label = str(scanned_pdf)
    print(f"Layout mode             : {result.layout_mode}")
    print(f"Created image-based PDF : {created_label}")
    print(f"Converted editable DOCX : {editable_docx}")
    print(
        f"Stats -> pages={result.total_pages} (scanned={result.scanned_pages}), "
        f"headings={result.headings_created}, paragraphs={result.paragraphs_created}, "
        f"lists={result.lists_created}, tables={result.tables_extracted}, "
        f"avg_ocr_conf={result.average_ocr_confidence:.1%}"
    )


if __name__ == "__main__":
    main()
