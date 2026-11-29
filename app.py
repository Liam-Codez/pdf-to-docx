"""Root Streamlit entry point (`streamlit run app.py`)."""

from __future__ import annotations

import sys
from pathlib import Path

# Allow running `streamlit run app.py` directly from a fresh repo checkout even before `pip install -e .`
_SRC_DIR = Path(__file__).resolve().parent / "src"
if _SRC_DIR.exists() and str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from pdf_to_docx.webapp import run_app

if __name__ == "__main__":
    run_app()
