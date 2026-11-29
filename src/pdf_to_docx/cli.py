"""Command-line interface for pdf-to-docx."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from .config import ConversionConfig
from .converter import PDFToDocxConverter
from .models import ConversionResult


def parse_page_selection(spec: str) -> list[int]:
    """Parse a 1-based page specification such as '1-3,5,8-10' into sorted page numbers."""
    pages: set[int] = set()
    for part in spec.split(","):
        token = part.strip()
        if not token:
            continue
        if "-" in token:
            start_s, end_s = token.split("-", 1)
            start_p = int(start_s.strip())
            end_p = int(end_s.strip())
            if start_p <= 0 or end_p < start_p:
                raise ValueError(f"Invalid page range: {token!r}")
            pages.update(range(start_p, end_p + 1))
        else:
            p = int(token)
            if p <= 0:
                raise ValueError(f"Page numbers must be >= 1, got {p}")
            pages.add(p)
    if not pages:
        raise ValueError(f"Empty page selection: {spec!r}")
    return sorted(pages)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pdf-to-docx",
        description=(
            "Convert native digital and image-based/scanned PDFs into clean, "
            "genuinely editable Microsoft Word (.docx) documents."
        ),
    )
    parser.add_argument(
        "input",
        help="Path to an input PDF file or a directory of PDF files (batch mode).",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output .docx path (for a single PDF) or output directory (for batch directory input).",
    )
    parser.add_argument(
        "--ocr-mode",
        choices=["auto", "always", "never"],
        default="auto",
        help="OCR strategy: 'auto' detects scanned pages automatically (default: auto).",
    )
    parser.add_argument(
        "--ocr-engine",
        choices=["auto", "tesseract", "rapidocr"],
        default="auto",
        help="OCR engine to use for image/scanned pages (default: auto).",
    )
    parser.add_argument(
        "--dpi",
        type=int,
        default=300,
        help="Rendering DPI for scanned/image pages (default: 300).",
    )
    parser.add_argument(
        "--lang",
        default="eng",
        help="Tesseract OCR language code, e.g. 'eng' or 'eng+fra' (default: eng).",
    )
    parser.add_argument(
        "--pages",
        default=None,
        help="Optional 1-based page selection, e.g. '1-5,8'.",
    )
    parser.add_argument(
        "--font",
        default="Calibri",
        help="Base font family for reconstructed Word text (default: Calibri).",
    )
    parser.add_argument(
        "--font-size",
        type=float,
        default=11.0,
        help="Base body font size in points (default: 11.0).",
    )
    parser.add_argument(
        "--password",
        default=None,
        help="Password for encrypted PDF documents.",
    )
    parser.add_argument(
        "--no-deskew",
        action="store_true",
        help="Disable automatic deskewing on scanned pages.",
    )
    parser.add_argument(
        "--no-tables",
        action="store_true",
        help="Disable automatic table grid and borderless table reconstruction.",
    )
    parser.add_argument(
        "--no-figures",
        action="store_true",
        help="Skip extracting embedded non-text figures/illustrations.",
    )
    parser.add_argument(
        "--no-page-breaks",
        action="store_true",
        help="Flow all pages continuously without inserting Word page breaks.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Suppress progress bar and summary output.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console(quiet=args.quiet)

    try:
        selected_pages = parse_page_selection(args.pages) if args.pages else None
        config = ConversionConfig(
            ocr_mode=args.ocr_mode,
            ocr_engine=args.ocr_engine,
            dpi=args.dpi,
            language=args.lang,
            deskew=not args.no_deskew,
            detect_tables=not args.no_tables,
            preserve_figures=not args.no_figures,
            page_breaks=not args.no_page_breaks,
            default_font=args.font,
            default_font_size_pt=args.font_size,
            pages=selected_pages,
            password=args.password,
        )
    except ValueError as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        return 2

    in_path = Path(args.input).expanduser().resolve()
    if not in_path.exists():
        console.print(f"[bold red]Error:[/bold red] Input path does not exist: {in_path}")
        return 1

    converter = PDFToDocxConverter(config=config)
    results: list[ConversionResult] = []

    if in_path.is_dir():
        pdf_files = sorted(in_path.glob("*.pdf"))
        if not pdf_files:
            console.print(f"[yellow]No PDF files found in directory:[/yellow] {in_path}")
            return 1
        out_dir = Path(args.output).expanduser().resolve() if args.output else in_path
        out_dir.mkdir(parents=True, exist_ok=True)

        for pdf_file in pdf_files:
            dest = out_dir / f"{pdf_file.stem}.docx"
            res = _run_single_with_progress(converter, pdf_file, dest, console)
            results.append(res)
    else:
        dest = Path(args.output).expanduser().resolve() if args.output else in_path.with_suffix(".docx")
        res = _run_single_with_progress(converter, in_path, dest, console)
        results.append(res)

    if not args.quiet:
        _print_summary_table(results, console)

    return 0


def _run_single_with_progress(
    converter: PDFToDocxConverter,
    pdf_path: Path,
    docx_path: Path,
    console: Console,
) -> ConversionResult:
    if console.quiet:
        return converter.convert(pdf_path, docx_path)

    with Progress(
        SpinnerColumn(),
        TextColumn("[bold cyan]{task.description}"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total} pages"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    ) as progress:
        task_id = progress.add_task(f"Converting {pdf_path.name}", total=1)

        def on_progress(done: int, total: int, page_num: int, is_ocr: bool) -> None:
            mode_tag = "OCR+Layout" if is_ocr else "Digital"
            progress.update(
                task_id,
                total=total,
                completed=done - 1,
                description=f"Converting {pdf_path.name} (p.{page_num} [{mode_tag}])",
            )

        res = converter.convert(pdf_path, docx_path, progress_callback=on_progress)
        progress.update(task_id, completed=res.total_pages, total=res.total_pages)
        return res


def _print_summary_table(results: list[ConversionResult], console: Console) -> None:
    table = Table(title="PDF to Editable DOCX — Conversion Summary", show_lines=False)
    table.add_column("Output File", style="bold green")
    table.add_column("Pages (Dig/OCR)", justify="right")
    table.add_column("Headings", justify="right")
    table.add_column("Paragraphs", justify="right")
    table.add_column("Lists", justify="right")
    table.add_column("Tables", justify="right")
    table.add_column("OCR Conf.", justify="right")

    for r in results:
        conf_str = f"{r.average_ocr_confidence * 100:.1f}%" if r.average_ocr_confidence is not None else "—"
        table.add_row(
            Path(r.output_path).name,
            f"{r.total_pages} ({r.digital_pages}/{r.scanned_pages})",
            str(r.headings_created),
            str(r.paragraphs_created),
            str(r.lists_created),
            str(r.tables_extracted),
            conf_str,
        )
    console.print(table)


def launch_ui() -> int:
    """Launch the Streamlit visual web interface (`pdf-to-docx-ui`)."""
    import subprocess

    webapp_file = Path(__file__).resolve().parent / "webapp.py"
    cmd = [sys.executable, "-m", "streamlit", "run", str(webapp_file), *sys.argv[1:]]
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())
