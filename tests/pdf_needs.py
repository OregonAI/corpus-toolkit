"""What the PDF reader's tests need (corpus-toolkit#267): the `pdf` extra (pypdf) and poppler-utils. A module that calls
`require_pdf_reader()` is skipped without them on a developer machine only: in CI (CI=true) nothing is skipped, so a runner that
lost one FAILS and the reader's tests cannot pass unread. tests.yml installs both."""
import os
import shutil

import pytest


def require_pdf_reader() -> None:
    if os.environ.get("CI"):
        return
    pytest.importorskip("pypdf", reason="the pdf extra (pypdf) is not installed")
    if not (shutil.which("pdftotext") and shutil.which("pdftohtml")):
        pytest.skip("poppler-utils (pdftotext, pdftohtml) is not installed", allow_module_level=True)
