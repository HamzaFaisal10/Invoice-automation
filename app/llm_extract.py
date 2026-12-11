"""Stage 2: turn raw invoice text into a validated Invoice object.

With GEMINI_API_KEY set, Gemini returns JSON constrained to the Pydantic
schema. Without a key, a small rule-based parser is used so the project still
runs end to end (it only understands simple, clearly labelled invoices).
"""
import re

from . import config
from .schemas import Invoice, LineItem

PROMPT = """You extract data from supplier invoices and purchase orders.
Return only what is printed in the document. Do not guess or calculate missing values:
use null for a missing date or PO number and 0 for a missing amount.
Dates must be YYYY-MM-DD. Amounts are plain numbers without currency symbols.

Document text:
---
{text}
---"""


def extract_invoice(text: str) -> tuple[Invoice, str]:
    """Return (invoice, extractor_name)."""
    if config.GEMINI_API_KEY:
        return _extract_with_gemini(text), f"gemini:{config.GEMINI_MODEL}"
    return _extract_with_rules(text), "rules (no API key)"


def _extract_with_gemini(text: str) -> Invoice:
    from google import genai

    client = genai.Client(api_key=config.GEMINI_API_KEY)
    response = client.models.generate_content(
        model=config.GEMINI_MODEL,
        contents=PROMPT.format(text=text[:30000]),
        config={
            "response_mime_type": "application/json",
            "response_schema": Invoice,
            "temperature": 0,
        },
    )
    return Invoice.model_validate_json(response.text)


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


def _extract_with_rules(text: str) -> Invoice:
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
