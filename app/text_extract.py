"""Stage 1: get text out of a PDF or image.

Digital PDFs are read directly with pdfplumber. Pages with no text layer
(scans, photos) fall back to Tesseract OCR.
"""
from pathlib import Path

import pdfplumber
import pytesseract
from PIL import Image

MIN_CHARS_PER_PAGE = 40
# psm 6 reads the page as one block, which keeps table rows on one line.
OCR_CONFIG = "--psm 6"
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


def _ocr(image) -> str | None:
    """OCR one image; None when Tesseract is not installed on this machine."""
    try:
        return pytesseract.image_to_string(image, config=OCR_CONFIG)
    except (pytesseract.TesseractNotFoundError, OSError):
        return None


def extract_text(path: Path) -> tuple[str, str]:
    """Return (text, method): 'pdf-text', 'ocr', 'pdf-text+ocr', or 'no-text' when a scan could not be read locally."""
    if path.suffix.lower() in IMAGE_SUFFIXES:
        text = _ocr(Image.open(path))
        return (text, "ocr") if text is not None else ("", "no-text")

    pages: list[str] = []
    used_text = used_ocr = False
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            if len(text.strip()) >= MIN_CHARS_PER_PAGE:
                used_text = True
            else:
                text = _ocr(page.to_image(resolution=300).original)
                if text is None:
                    return "", "no-text"
                used_ocr = True
            pages.append(text)

    method = "pdf-text+ocr" if used_text and used_ocr else "ocr" if used_ocr else "pdf-text"
    return "\n\n".join(pages).strip(), method
