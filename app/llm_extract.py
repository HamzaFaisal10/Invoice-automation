"""Stage 2: turn raw invoice text into a validated Invoice object.

Providers are tried in order: Gemini, then Groq, then a small rule-based
parser. If every AI provider fails, the invoice is still parsed by the rules
and flagged, so it is held for a person instead of being lost.
"""
import json
import logging
import re
import time
from pathlib import Path

import httpx

from . import config
from .schemas import Invoice, LineItem

log = logging.getLogger(__name__)

PROMPT = """You extract data from supplier invoices and purchase orders.
Return only what is printed in the document. Do not guess or calculate missing values:
use null for a missing date or PO number and 0 for a missing amount.
Dates must be YYYY-MM-DD. Amounts are plain numbers without currency symbols.

For each line item, set "category" to the best matching bookkeeping category from this
list, copied exactly. Use null if none of them fits.
{categories}

Document text:
---
{text}
---"""


MIME_TYPES = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
              ".tif": "image/tiff", ".tiff": "image/tiff", ".webp": "image/webp"}


def extract_invoice(text: str, categories: list[str], file_path: Path | None = None) -> tuple[Invoice, str, str | None]:
    """Return (invoice, extractor_name, warning). warning is set when AI extraction failed.

    When there is no usable text (a scan, and no local OCR), the file itself is sent to
    Gemini, which reads PDFs and images directly.
    """
    category_list = "\n".join(f"- {name}" for name in categories)
    providers = []
    if not text.strip():
        if not (config.GEMINI_API_KEY and file_path):
            raise RuntimeError("This is a scanned document. Add a GEMINI_API_KEY or install Tesseract to read it.")
        prompt = PROMPT.format(text="(see the attached document)", categories=category_list)
        for model in _gemini_models():
            providers.append((f"gemini-vision:{model}", lambda p, m=model: _extract_with_gemini(p, file_path, m)))
    else:
        prompt = PROMPT.format(text=text[:30000], categories=category_list)
        if config.GEMINI_API_KEY:
            for model in _gemini_models():
                providers.append((f"gemini:{model}", lambda p, m=model: _extract_with_gemini(p, None, m)))
        if config.GROQ_API_KEY:
            providers.append((f"groq:{config.GROQ_MODEL}", _extract_with_groq))

    errors = []
    for name, provider in providers:
        try:
            return _clean(provider(prompt), categories), name, None
        except Exception as exc:  # quota, network, bad JSON: move on to the next provider
            log.warning("%s failed: %s", name, exc)
            errors.append(f"{name}: {str(exc)[:300]}")

    invoice = _clean(_extract_with_rules(text, categories), categories)
    if providers:
        return (
            invoice,
            "rules (AI unavailable)",
            "AI extraction failed, so a basic parser read this invoice. Check every field. Reason: " + " | ".join(errors),
        )
    return invoice, "rules (no API key)", None


def _clean(invoice: Invoice, categories: list[str]) -> Invoice:
    """Drop any category the model invented."""
    by_lower = {name.lower(): name for name in categories}
    for item in invoice.line_items:
        item.category = by_lower.get((item.category or "").strip().lower())
    return invoice


def _gemini_models() -> list[str]:
    return list(dict.fromkeys([config.GEMINI_MODEL, *config.GEMINI_FALLBACK_MODELS]))


def _extract_with_gemini(prompt: str, file_path: Path | None = None, model: str | None = None) -> Invoice:
    """One Gemini call, retried once after a short wait if the model is temporarily overloaded (503)."""
    try:
        return _gemini_call(prompt, file_path, model)
    except Exception as exc:
        if getattr(exc, "code", None) != 503:
            raise
        time.sleep(3)
        return _gemini_call(prompt, file_path, model)


def _gemini_call(prompt: str, file_path: Path | None, model: str | None) -> Invoice:
    from google import genai
    from google.genai import types

    contents = [prompt]
    if file_path:
        mime_type = MIME_TYPES.get(file_path.suffix.lower(), "application/pdf")
        contents.insert(0, types.Part.from_bytes(data=file_path.read_bytes(), mime_type=mime_type))

    client = genai.Client(api_key=config.GEMINI_API_KEY)
    response = client.models.generate_content(
        model=model or config.GEMINI_MODEL,
        contents=contents,
        config={"response_mime_type": "application/json", "response_schema": Invoice, "temperature": 0},
    )
    return Invoice.model_validate_json(response.text)


def _extract_with_groq(prompt: str) -> Invoice:
    schema = json.dumps(Invoice.model_json_schema())
    response = httpx.post(
        "https://api.groq.com/openai/v1/chat/completions",
        headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
        json={
            "model": config.GROQ_MODEL,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": f"Reply with one JSON object matching this JSON schema:\n{schema}"},
                {"role": "user", "content": prompt},
            ],
        },
        timeout=60,
    )
    response.raise_for_status()
    return Invoice.model_validate_json(response.json()["choices"][0]["message"]["content"])


# --- fallback parser -------------------------------------------------------

_MONEY = r"\$?\s*(-?[\d,]+\.\d{2})"
_DATE = r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|[A-Za-z]+ \d{1,2}, \d{4}|\d{1,2} [A-Za-z]+ \d{4})"


def _money(value: str) -> float:
    return float(value.replace(",", ""))


def _find(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
    return match.group(1).strip() if match else None


def _date(value: str | None) -> str | None:
    if not value:
        return None
    from datetime import datetime

    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(value.strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


# Keyword hints for the offline parser only; the AI providers choose categories themselves.
_CATEGORY_HINTS = {
    "suppl": ("box", "tape", "wrap", "label", "sticker", "ribbon", "packing", "knives", "mailer"),
    "ship": ("freight", "shipping", "delivery", "surcharge", "postage", "courier"),
    "office": ("shelf", "desk", "chair", "printer", "paper"),
}


def _guess_category(description: str, categories: list[str]) -> str | None:
    text = description.lower()
    for stem, keywords in _CATEGORY_HINTS.items():
        if any(keyword in text for keyword in keywords):
            match = next((name for name in categories if stem in name.lower()), None)
            if match:
                return match
    return None


def _extract_with_rules(text: str, categories: list[str]) -> Invoice:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    headings = {"invoice", "tax invoice", "bill", "purchase order"}
    vendor = _find(r"^(?:from|vendor|supplier)\s*[:\-]\s*(.+)$", text) or next(
        (line for line in lines if line.lower() not in headings), ""
    )
    vendor = re.sub(r"\s+(?:tax\s+)?invoice$", "", vendor, flags=re.IGNORECASE)

    items: list[LineItem] = []
    row = re.compile(rf"^(.+?)\s+(\d+(?:\.\d+)?)\s+{_MONEY}\s+{_MONEY}$")
    for line in lines:
        match = row.match(line)
        if match and not re.match(r"(sub)?total|tax|vat|amount due", line, re.IGNORECASE):
            items.append(
                LineItem(
                    description=match.group(1).strip(),
                    quantity=float(match.group(2)),
                    unit_price=_money(match.group(3)),
                    amount=_money(match.group(4)),
                    category=_guess_category(match.group(1), categories),
                )
            )

    subtotal = _find(rf"^sub\s*-?total\s*[:\-]?\s*{_MONEY}", text)
    tax = _find(rf"^(?:sales\s+)?(?:tax|vat|gst)[^\d$\n]*(?:\(?[\d.]+%\)?)?\s*[:\-]?\s*{_MONEY}", text)
    total = _find(rf"^(?:total(?:\s+due)?|amount\s+due|balance\s+due)\s*[:\-]?\s*{_MONEY}", text)

    return Invoice(
        vendor_name=vendor,
        invoice_number=_find(r"invoice[ \t]*(?:number|no\.?|#)[ \t]*[:\-#]?[ \t]*([A-Z0-9\-/]*\d[\w\-/]*)", text) or "",
        invoice_date=_date(_find(rf"^(?:invoice[ \t]+)?date[ \t]*[:\-][ \t]*{_DATE}", text)),
        due_date=_date(_find(rf"due(?:[ \t]+date)?[ \t]*[:\-][ \t]*{_DATE}", text)),
        po_number=_find(r"(?:po|purchase\s+order)\s*(?:no\.?|number|#)?\s*[:\-]\s*([\w\-/]+)", text),
        currency="USD",
        line_items=items,
        subtotal=_money(subtotal) if subtotal else 0,
        tax=_money(tax) if tax else 0,
        total=_money(total) if total else 0,
    )
