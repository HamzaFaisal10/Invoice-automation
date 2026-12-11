"""Stage 3: business checks. Any issue sends the invoice to human review."""
from datetime import date

from . import config
from .schemas import Invoice, Issue


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= config.TOTAL_TOLERANCE


def validate_invoice(invoice: Invoice, duplicate_of: int | None = None) -> list[Issue]:
    issues: list[Issue] = []

    if not invoice.vendor_name.strip():
        issues.append(Issue(code="missing_vendor", message="Vendor name is missing."))
    if not invoice.invoice_number.strip():
        issues.append(Issue(code="missing_invoice_number", message="Invoice number is missing."))
    if not invoice.invoice_date:
        issues.append(Issue(code="missing_date", message="Invoice date is missing or unreadable."))
    if invoice.total <= 0:
        issues.append(Issue(code="missing_total", message="Total is missing or zero."))
    if not invoice.line_items:
        issues.append(Issue(code="no_line_items", message="No line items were found."))

    for number, item in enumerate(invoice.line_items, start=1):
        if item.unit_price and not _close(item.quantity * item.unit_price, item.amount):
            issues.append(
                Issue(
                    code="line_math",
                    message=f"Line {number}: {item.quantity:g} x {item.unit_price:.2f} "
                    f"is not {item.amount:.2f}.",
                )
            )

    uncategorised = [str(n) for n, item in enumerate(invoice.line_items, start=1) if not item.category]
    if uncategorised:
        issues.append(Issue(code="no_category", message=f"No category chosen for line {', '.join(uncategorised)}."))

    if invoice.line_items and invoice.total > 0:
        items_sum = round(sum(item.amount for item in invoice.line_items), 2)
        if invoice.subtotal and not _close(items_sum, invoice.subtotal):
            issues.append(
                Issue(
                    code="subtotal_mismatch",
                    message=f"Line items add up to {items_sum:.2f} but subtotal says {invoice.subtotal:.2f}.",
                )
            )
        expected = round(items_sum + invoice.tax, 2)
        if not _close(expected, invoice.total):
            issues.append(
                Issue(
                    code="total_mismatch",
                    message=f"Line items + tax = {expected:.2f} but total says {invoice.total:.2f}.",
                )
            )

    for label, value in (("Invoice date", invoice.invoice_date), ("Due date", invoice.due_date)):
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                issues.append(Issue(code="bad_date", message=f"{label} '{value}' is not a valid date."))
    if invoice.invoice_date and invoice.due_date and invoice.due_date < invoice.invoice_date:
        issues.append(Issue(code="due_before_invoice", message="Due date is before the invoice date."))

    if duplicate_of is not None:
        issues.append(
            Issue(
                code="duplicate",
                message=f"Possible duplicate of invoice #{duplicate_of} (same vendor and invoice number).",
            )
        )
    return issues
