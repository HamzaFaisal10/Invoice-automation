"""Zero-setup connector: appends approved invoices to data/approved_invoices.csv."""
import csv

from .. import config
from ..schemas import Invoice
from .base import Connector, PostResult

HEADER = ["vendor", "invoice_number", "invoice_date", "due_date", "po_number", "currency", "subtotal", "tax", "total", "line_items"]


class CsvConnector(Connector):
    name = "csv"

    @property
    def path(self):
        return config.DATA_DIR / "approved_invoices.csv"

    def status(self) -> dict:
        return {"name": "CSV file", "connected": True, "detail": str(self.path)}

    def post(self, invoice: Invoice) -> PostResult:
        config.ensure_dirs()
        new_file = not self.path.exists()
        with self.path.open("a", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            if new_file:
                writer.writerow(HEADER)
            writer.writerow(
                [
                    invoice.vendor_name,
                    invoice.invoice_number,
                    invoice.invoice_date,
                    invoice.due_date,
                    invoice.po_number,
                    invoice.currency,
                    invoice.subtotal,
                    invoice.tax,
                    invoice.total,
                    "; ".join(f"{i.description} x{i.quantity:g} = {i.amount:.2f} [{i.category}]" for i in invoice.line_items),
                ]
            )
        return PostResult(external_id=f"csv:{invoice.invoice_number}")
