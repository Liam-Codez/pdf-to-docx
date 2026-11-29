"""pdf_to_docx — page-faithful PDF-to-DOCX conversion for digital and image/scanned PDFs."""

from importlib.metadata import PackageNotFoundError, version

from .config import ConversionConfig, LayoutMode, OCREngineType, OCRMode
from .converter import PDFToDocxConverter, convert_pdf_to_docx
from .models import ConversionResult

__all__ = [
    "ConversionConfig",
    "ConversionResult",
    "LayoutMode",
    "OCREngineType",
    "OCRMode",
    "PDFToDocxConverter",
    "convert_pdf_to_docx",
    "__version__",
]

try:  # single source of truth: the installed distribution metadata
    __version__ = version("pdf-to-docx-clean")
except PackageNotFoundError:  # running from a source checkout that is not installed
    __version__ = "1.1.0"
