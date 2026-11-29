"""Streamlit entry point used by the ``pdf-to-docx-ui`` console script.

Streamlit executes this file as ``__main__`` rather than importing it as part of the package,
so it must use *absolute* imports and make sure the package is importable.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parents[1]
if (_SRC_DIR / "pdf_to_docx" / "__init__.py").exists() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from pdf_to_docx.webapp import run_app  # noqa: E402

run_app()
