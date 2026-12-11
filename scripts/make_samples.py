"""Generate the sample invoices in samples/ (fictional vendors, for demos and tests).

    python scripts/make_samples.py
"""
from pathlib import Path

from pdf2image import convert_from_path
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.units import inch
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parent.parent / "samples"

SAMPLES = [
    {
        "file": "01_clean_northwind_packaging.pdf",
        "vendor": "Northwind Packaging Supplies",
        "address": "410 Harbor Road, Portland, OR 97203",
        "number": "INV-20417", "date": "2026-11-18", "due": "2026-12-18", "po": "PO-7731",
        "items": [("Corrugated mailer box 10x8x4", 500, 0.82), ("Kraft packing tape 2in", 36, 3.25), ("Bubble wrap roll 12in x 175ft", 10, 18.90)],
        "tax_rate": 0.0,
    },
    {
        "file": "02_clean_brightline_freight.pdf",
        "vendor": "Brightline Freight Services",
        "address": "88 Dockside Avenue, Long Beach, CA 90802",
        "number": "BF-88213", "date": "2026-11-25", "due": "2026-12-10", "po": "PO-7754",
        "items": [("LTL freight - 2 pallets LGB to DFW", 2, 245.00), ("Liftgate delivery fee", 1, 65.00), ("Fuel surcharge", 1, 38.50)],
        "tax_rate": 0.0,
    },
    {
        # The printed total is deliberately 100.00 too high: validation must catch it.
        "file": "03_total_mismatch_summit_labels.pdf",
        "vendor": "Summit Label & Print Co.",
        "address": "1290 Mesa Drive, Denver, CO 80216",
        "number": "SLP-5560", "date": "2026-11-28", "due": "2026-12-28", "po": "PO-7760",
        "items": [("Thermal shipping labels 4x6 (roll of 500)", 40, 11.75), ("Custom product stickers 2in round", 2000, 0.09)],
        "tax_rate": 0.08, "total_error": 100.00,
    },
    {
        # Same vendor + invoice number as sample 1: duplicate detection must catch it.
        "file": "04_duplicate_northwind_packaging.pdf",
        "vendor": "Northwind Packaging Supplies",
        "address": "410 Harbor Road, Portland, OR 97203",
        "number": "INV-20417", "date": "2026-11-18", "due": "2026-12-18", "po": "PO-7731",
        "items": [("Corrugated mailer box 10x8x4", 500, 0.82), ("Kraft packing tape 2in", 36, 3.25), ("Bubble wrap roll 12in x 175ft", 10, 18.90)],
        "tax_rate": 0.0, "stamp": "COPY",
    },
    {
        "file": "05_scanned_harbor_office.pdf",
        "vendor": "Harbor Office Outfitters",
        "address": "57 Canal Street, Boston, MA 02114",
        "number": "HOO-3098", "date": "2026-12-02", "due": "2027-01-01", "po": "PO-7772",
        "items": [("Label printer ribbon", 12, 14.50), ("Packing station shelf unit", 2, 129.00), ("Box cutter safety knives (10 pack)", 3, 21.40)],
        "tax_rate": 0.0625, "scan": True,
    },
]


def money(value: float) -> str:
    return f"${value:,.2f}"


def draw(sample: dict, path: Path) -> None:
    page = canvas.Canvas(str(path), pagesize=letter)
    width, height = letter
    left, right = 0.9 * inch, width - 0.9 * inch

    page.setFont("Helvetica-Bold", 18)
    page.drawString(left, height - 1.0 * inch, sample["vendor"])
    page.setFont("Helvetica", 10)
    page.drawString(left, height - 1.22 * inch, sample["address"])
    page.setFont("Helvetica-Bold", 22)
    page.drawRightString(right, height - 1.0 * inch, "INVOICE")

    page.setFont("Helvetica", 10.5)
    y = height - 1.9 * inch
    for label, value in (("Invoice Number:", sample["number"]), ("Invoice Date:", sample["date"]), ("Due Date:", sample["due"]), ("PO Number:", sample["po"])):
        page.drawString(left, y, f"{label} {value}")
        y -= 0.2 * inch

    page.setFont("Helvetica-Bold", 10.5)
    page.drawString(4.3 * inch, height - 1.9 * inch, "Bill To:")
    page.setFont("Helvetica", 10.5)
    for offset, line in enumerate(("Lumen Home Goods LLC", "2200 Commerce Street, Suite 300", "Dallas, TX 75201"), start=1):
        page.drawString(4.3 * inch, height - 1.9 * inch - offset * 0.2 * inch, line)

    y -= 0.35 * inch
    columns = (left, 4.6 * inch, 5.9 * inch, right)
    page.setFillColor(colors.HexColor("#eef1f4"))
    page.rect(left - 6, y - 6, right - left + 12, 20, stroke=0, fill=1)
    page.setFillColor(colors.black)
    page.setFont("Helvetica-Bold", 10)
    page.drawString(columns[0], y, "Description")
    page.drawRightString(columns[1], y, "Qty")
    page.drawRightString(columns[2], y, "Unit Price")
    page.drawRightString(columns[3], y, "Amount")

    page.setFont("Helvetica", 10.5)
    subtotal = 0.0
    for description, quantity, unit_price in sample["items"]:
        y -= 0.3 * inch
        amount = round(quantity * unit_price, 2)
        subtotal += amount
        page.drawString(columns[0], y, description)
        page.drawRightString(columns[1], y, f"{quantity}")
        page.drawRightString(columns[2], y, money(unit_price))
        page.drawRightString(columns[3], y, money(amount))

    tax = round(subtotal * sample["tax_rate"], 2)
    total = round(subtotal + tax + sample.get("total_error", 0), 2)
    y -= 0.2 * inch
    page.line(left, y, right, y)
    for label, value, bold in (("Subtotal", subtotal, False), ("Tax", tax, False), ("Total", total, True)):
        y -= 0.28 * inch
        page.setFont("Helvetica-Bold" if bold else "Helvetica", 11 if bold else 10.5)
        page.drawRightString(columns[2], y, label)
        page.drawRightString(columns[3], y, money(value))

    page.setFont("Helvetica", 9)
    page.drawString(left, 1.0 * inch, "Payment terms: Net 30. Please reference the invoice number with your payment.")
    if sample.get("stamp"):
        page.setFont("Helvetica-Bold", 60)
        page.setFillColor(colors.HexColor("#e0e0e0"))
        page.saveState()
        page.translate(width / 2, height / 3)
        page.rotate(30)
        page.drawCentredString(0, 0, sample["stamp"])
        page.restoreState()
    page.save()


def to_scan(path: Path) -> None:
    """Replace a PDF with an image-only version so it has no text layer (forces OCR)."""
    image = convert_from_path(str(path), dpi=200)[0].convert("L").rotate(0.6, expand=False, fillcolor=255)
    image.convert("RGB").save(path, "PDF", resolution=200)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for sample in SAMPLES:
        target = OUT / sample["file"]
        draw(sample, target)
        if sample.get("scan"):
            to_scan(target)
        print("wrote", target.name)
