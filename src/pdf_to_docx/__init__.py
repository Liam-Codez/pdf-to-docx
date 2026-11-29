"""pdf_to_docx — Clean, editable PDF-to-DOCX converter supporting digital and image/scanned PDFs."""

from .config import ConversionConfig, OCREngineType, OCRMode
from .converter import PDFToDocxConverter, convert_pdf_to_docx
from .models import ConversionResult

__all__ = [
    "ConversionConfig",
    "ConversionResult",
    "OCREngineType",
    "OCRMode",
    "PDFToDocxConverter",
    "convert_pdf_to_docx",
]

__version__ = "1.0.0"
