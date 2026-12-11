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


def extract_text(path: Path) -> tuple[str, str]:
    """Return (text, method) where method is 'pdf-text', 'ocr' or 'pdf-text+ocr'."""
    if path.suffix.lower() in IMAGE_SUFFIXES:
        return pytesseract.image_to_string(Image.open(path), config=OCR_CONFIG), "ocr"

    pages: list[str] = []
    used_text = used_ocr = False
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            text = page.extract_text() or ""
            if len(text.strip()) >= MIN_CHARS_PER_PAGE:
                used_text = True
            else:
                image = page.to_image(resolution=300).original
                text = pytesseract.image_to_string(image, config=OCR_CONFIG)
                used_ocr = True
            pages.append(text)

    method = "pdf-text+ocr" if used_text and used_ocr else "ocr" if used_ocr else "pdf-text"
    return "\n\n".join(pages).strip(), method
