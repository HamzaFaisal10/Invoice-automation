"""The pipeline: file -> text -> structured data -> validation -> review or post."""
import hashlib
from pathlib import Path

from . import config, store
from .connectors import ConnectorError, get_connector
from .llm_extract import extract_invoice
from .schemas import Invoice
from .text_extract import extract_text
from .validate import validate_invoice


def process_file(path: Path, filename: str) -> dict:
    """Run a newly uploaded file through every stage and store the result."""
    file_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    same_file = store.find_by_hash(file_hash)

    connector = get_connector()
    categories = connector.categories()
    text, method = extract_text(path)
    invoice, extractor, warning = extract_invoice(text, categories, path)
    _apply_memory(invoice, categories)

    duplicate_of = store.find_duplicate(invoice.vendor_name, invoice.invoice_number)
    issues = [issue.model_dump() for issue in validate_invoice(invoice, duplicate_of)]
    if warning:
        issues.append({"code": "ai_unavailable", "message": warning})
    if same_file and duplicate_of is None:
        issues.append({"code": "duplicate", "message": f"This exact file was already uploaded as invoice #{same_file['id']}."})

    record = store.create_invoice(
        filename=filename,
        file_hash=file_hash,
        status="needs_review" if issues else "ready",
        data=invoice.model_dump(),
        issues=issues,
        extraction=f"{method} / {extractor}",
    )
    if not issues and config.AUTO_POST and connector.status()["connected"]:
        record = post_invoice(record["id"])
    return record


def _apply_memory(invoice: Invoice, categories: list[str]) -> None:
    """Categories a person approved before for this vendor win over the model's choice."""
    known = store.recall_categories(invoice.vendor_name)
    if not known:
        return
    usual = max(set(known.values()), key=list(known.values()).count)
    for item in invoice.line_items:
        remembered = known.get(item.description.strip().lower()) or (None if item.category else usual)
        if remembered in categories:
            item.category = remembered


def save_review(invoice_id: int, data: dict) -> dict:
    """Store a reviewer's corrections and re-run the checks on them."""
    invoice = Invoice.model_validate(data)
    categories = get_connector().categories()
    for item in invoice.line_items:  # e.g. chosen before QuickBooks was connected
        if item.category not in categories:
            item.category = None
    duplicate_of = store.find_duplicate(invoice.vendor_name, invoice.invoice_number, exclude_id=invoice_id)
    issues = [issue.model_dump() for issue in validate_invoice(invoice, duplicate_of)]
    return store.update_invoice(
        invoice_id, data=invoice.model_dump(), issues=issues, status="needs_review" if issues else "ready", error=None
    )


def post_invoice(invoice_id: int) -> dict:
    """Send an invoice to the configured destination. A person approving it overrides open issues."""
    record = store.get_invoice(invoice_id)
    try:
        result = get_connector().post(Invoice.model_validate(record["data"]))
    except ConnectorError as exc:
        return store.update_invoice(invoice_id, status="failed", error=str(exc))
    store.remember_categories(record["data"]["vendor_name"], record["data"]["line_items"])
    return store.update_invoice(
        invoice_id, status="posted", external_id=result.external_id, external_url=result.url, error=None
    )
