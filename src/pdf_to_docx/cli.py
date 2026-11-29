"""Command-line interface for pdf-to-docx."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pymupdf
from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn
from rich.table import Table

from . import __version__
from .config import LAYOUT_MODES, ConversionConfig
from .converter import PDFToDocxConverter
from .models import ConversionResult


def parse_page_selection(spec: str) -> list[int]:
    """Parse a 1-based page specification such as '1-3,5,8-10' into sorted page numbers."""
    pages: set[int] = set()
    for part in spec.split(","):
        token = part.strip()
        if not token:
            continue
        try:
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
        except ValueError as exc:
            raise ValueError(f"Invalid page selection {spec!r}: {exc}") from None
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
        "--layout",
        choices=list(LAYOUT_MODES),
        default="exact",
        help=(
            "Layout strategy: 'exact' reproduces the PDF page geometry (text, images and tables "
            "placed at their original coordinates), 'flow' produces reflowable Word paragraphs "
            "(default: exact)."
        ),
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
        "--min-confidence",
        type=float,
        default=0.30,
        help="Minimum OCR token confidence in [0, 1] (default: 0.30).",
    )
    parser.add_argument(
        "--ocr-timeout",
        type=float,
        default=60.0,
        help="Per-OCR-call timeout in seconds (default: 60).",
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
        "--no-shadow-normalization",
        action="store_true",
        help="Disable scan shadow/illumination normalization.",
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
        "--keep-page-furniture",
        action="store_true",
        help=(
            "Keep running headers/footers/page numbers as body text instead of moving them into "
            "real Word headers and footers."
        ),
    )
    parser.add_argument(
        "--no-page-breaks",
        action="store_true",
        help="Flow all pages continuously without inserting Word page breaks (flow layout only).",
    )
    parser.add_argument(
        "--quiet",
        "-q",
        action="store_true",
        help="Suppress progress bar and summary output.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _build_config(args: argparse.Namespace) -> ConversionConfig:
    selected_pages = parse_page_selection(args.pages) if args.pages else None
    return ConversionConfig(
        layout_mode=args.layout,
        ocr_mode=args.ocr_mode,
        ocr_engine=args.ocr_engine,
        dpi=args.dpi,
        language=args.lang,
        deskew=not args.no_deskew,
        normalize_illumination=not args.no_shadow_normalization,
        detect_tables=not args.no_tables,
        preserve_figures=not args.no_figures,
        detect_page_furniture=not args.keep_page_furniture,
        page_breaks=not args.no_page_breaks,
        default_font=args.font,
        default_font_size_pt=args.font_size,
        min_ocr_confidence=args.min_confidence,
        ocr_timeout_s=args.ocr_timeout,
        pages=selected_pages,
        password=args.password,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    console = Console(quiet=args.quiet)

    try:
        config = _build_config(args)
    except ValueError as exc:
        console.print(f"[bold red]Configuration error:[/bold red] {exc}")
        return 2

    in_path = Path(args.input).expanduser().resolve()
    if not in_path.exists():
        console.print(f"[bold red]Error:[/bold red] Input path does not exist: {in_path}")
        return 1

    converter = PDFToDocxConverter(config=config)
    results: list[ConversionResult] = []
    failures: list[tuple[Path, str]] = []

    if in_path.is_dir():
        pdf_files = sorted(in_path.glob("*.pdf"))
        if not pdf_files:
            console.print(f"[yellow]No PDF files found in directory:[/yellow] {in_path}")
            return 1
        out_dir = Path(args.output).expanduser().resolve() if args.output else in_path
        if out_dir.suffix.lower() == ".docx":
            console.print(
                "[bold red]Error:[/bold red] -o must be a directory when converting a directory."
            )
            return 2
        out_dir.mkdir(parents=True, exist_ok=True)

        for pdf_file in pdf_files:
            dest = out_dir / f"{pdf_file.stem}.docx"
            try:
                res = _run_single_with_progress(converter, pdf_file, dest, console)
            except Exception as exc:  # keep converting the remaining files
                failures.append((pdf_file, str(exc)))
                console.print(f"[bold red]Failed:[/bold red] {pdf_file.name}: {exc}")
                continue
            results.append(res)
    else:
        if in_path.suffix.lower() != ".pdf":
            console.print(
                f"[bold red]Error:[/bold red] Input is not a .pdf file: {in_path}"
            )
            return 1
        dest = Path(args.output).expanduser().resolve() if args.output else in_path.with_suffix(".docx")
        if dest.is_dir():
            console.print("[bold red]Error:[/bold red] -o must be a .docx file path, not a directory.")
            return 2
        try:
            results.append(_run_single_with_progress(converter, in_path, dest, console))
        except pymupdf.FileDataError as exc:
            console.print(f"[bold red]Error:[/bold red] Not a readable PDF: {exc}")
            return 1
        except (ValueError, PermissionError, FileNotFoundError) as exc:
            console.print(f"[bold red]Error:[/bold red] {exc}")
            return 1
        except RuntimeError as exc:
            console.print(f"[bold red]OCR error:[/bold red] {exc}")
            return 1

    if not args.quiet:
        if results:
            _print_summary_table(results, console)
        for res in results:
            for warning in res.warnings:
                console.print(f"[yellow]warning:[/yellow] {Path(res.output_path).name}: {warning}")
        if failures:
            console.print(
                f"[bold red]{len(failures)} of {len(failures) + len(results)} file(s) failed.[/bold red]"
            )

    return 1 if failures else 0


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
    table.add_column("Layout")
    table.add_column("Pages (Dig/OCR)", justify="right")
    table.add_column("Headings", justify="right")
    table.add_column("Paragraphs", justify="right")
    table.add_column("Lists", justify="right")
    table.add_column("Tables", justify="right")
    table.add_column("Images", justify="right")
    table.add_column("OCR Conf.", justify="right")
    table.add_column("Warnings", justify="right")

    for r in results:
        conf_str = f"{r.average_ocr_confidence * 100:.1f}%" if r.average_ocr_confidence is not None else "—"
        table.add_row(
            Path(r.output_path).name,
            r.layout_mode,
            f"{r.total_pages} ({r.digital_pages}/{r.scanned_pages})",
            str(r.headings_created),
            str(r.paragraphs_created),
            str(r.lists_created),
            str(r.tables_extracted),
            str(r.images_preserved),
            conf_str,
            str(len(r.warnings)),
        )
    console.print(table)


def launch_ui() -> int:
    """Launch the Streamlit visual web interface (`pdf-to-docx-ui`)."""
    import subprocess

    entry = Path(__file__).resolve().parent / "_ui_entry.py"
    cmd = [sys.executable, "-m", "streamlit", "run", str(entry), *sys.argv[1:]]
    return subprocess.call(cmd)


if __name__ == "__main__":
    sys.exit(main())
