"""Google Sheets connector: one row per invoice in 'Invoices', one per line in 'Line Items'.

Needs a Google service-account JSON file (SHEETS_CREDENTIALS_FILE) and a
spreadsheet shared with that service account (SHEETS_SPREADSHEET_ID).
"""
from .. import config
from ..schemas import Invoice
from .base import Connector, ConnectorError, PostResult

INVOICE_HEADER = ["Vendor", "Invoice #", "Invoice date", "Due date", "PO #", "Currency", "Subtotal", "Tax", "Total"]
LINE_HEADER = ["Vendor", "Invoice #", "Description", "Qty", "Unit price", "Amount", "Category"]


class SheetsConnector(Connector):
    name = "sheets"

    def _configured(self) -> bool:
        return bool(config.SHEETS_CREDENTIALS_FILE and config.SHEETS_SPREADSHEET_ID)

    def status(self) -> dict:
        return {
            "name": "Google Sheets",
            "connected": self._configured(),
            "detail": "" if self._configured() else "Set SHEETS_CREDENTIALS_FILE and SHEETS_SPREADSHEET_ID in .env",
        }

    def _worksheet(self, book, title: str, header: list[str]):
        import gspread

        try:
            return book.worksheet(title)
        except gspread.WorksheetNotFound:
            sheet = book.add_worksheet(title=title, rows=1000, cols=len(header))
            sheet.append_row(header)
            return sheet

    def post(self, invoice: Invoice) -> PostResult:
        if not self._configured():
            raise ConnectorError("Google Sheets is not configured.")
        import gspread

        try:
            book = gspread.service_account(filename=config.SHEETS_CREDENTIALS_FILE).open_by_key(
                config.SHEETS_SPREADSHEET_ID
            )
            self._worksheet(book, "Invoices", INVOICE_HEADER).append_row(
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
                ]
            )
            self._worksheet(book, "Line Items", LINE_HEADER).append_rows(
                [
                    [invoice.vendor_name, invoice.invoice_number, i.description, i.quantity, i.unit_price, i.amount, i.category]
                    for i in invoice.line_items
                ]
            )
        except Exception as exc:  # gspread raises several unrelated error types
            raise ConnectorError(f"Google Sheets error: {exc}") from exc
        return PostResult(external_id=f"sheets:{invoice.invoice_number}", url=book.url)
