from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, store
from app.main import app
from app.schemas import Invoice, LineItem
from app.validate import validate_invoice

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_data():
    for path in (config.DB_PATH, config.DATA_DIR / "approved_invoices.csv"):
        path.unlink(missing_ok=True)


def upload(name: str) -> dict:
    with (SAMPLES / name).open("rb") as handle:
        response = client.post("/api/invoices", files={"file": (name, handle, "application/pdf")})
    assert response.status_code == 200, response.text
    return response.json()


def make_invoice(**overrides) -> Invoice:
    base = dict(
        vendor_name="Acme",
        invoice_number="A-1",
        invoice_date="2026-11-01",
        due_date="2026-12-01",
        line_items=[LineItem(description="Widget", quantity=2, unit_price=10, amount=20, category="Supplies")],
        subtotal=20,
        tax=2,
        total=22,
    )
    return Invoice(**{**base, **overrides})


def codes(invoice: Invoice, duplicate_of=None) -> set[str]:
    return {issue.code for issue in validate_invoice(invoice, duplicate_of)}


def test_valid_invoice_has_no_issues():
    assert codes(make_invoice()) == set()


def test_validation_catches_problems():
    assert "total_mismatch" in codes(make_invoice(total=30))
    assert "subtotal_mismatch" in codes(make_invoice(subtotal=25))
    assert "missing_invoice_number" in codes(make_invoice(invoice_number=""))
    assert "due_before_invoice" in codes(make_invoice(due_date="2026-10-01"))
    assert "line_math" in codes(make_invoice(line_items=[LineItem(description="W", quantity=2, unit_price=10, amount=25, category="Supplies")], subtotal=25, total=27))
    assert "duplicate" in codes(make_invoice(), duplicate_of=7)
    assert "no_category" in codes(make_invoice(line_items=[LineItem(description="Widget", quantity=2, unit_price=10, amount=20)]))


def test_clean_invoice_is_extracted_and_posted():
    record = upload("01_clean_northwind_packaging.pdf")
    data = record["data"]
    assert record["status"] == "posted"
    assert data["vendor_name"] == "Northwind Packaging Supplies"
    assert data["invoice_number"] == "INV-20417"
    assert data["invoice_date"] == "2026-11-18"
    assert len(data["line_items"]) == 3
    assert {item["category"] for item in data["line_items"]} == {"Supplies"}
    assert data["total"] == pytest.approx(716.00)
    assert "INV-20417" in (config.DATA_DIR / "approved_invoices.csv").read_text()


def test_total_mismatch_goes_to_review_and_can_be_fixed():
    record = upload("03_total_mismatch_summit_labels.pdf")
    assert record["status"] == "needs_review"
    assert "total_mismatch" in {issue["code"] for issue in record["issues"]}

    fixed = {**record["data"], "total": 702.00}
    saved = client.put(f"/api/invoices/{record['id']}", json=fixed).json()
    assert saved["status"] == "ready" and saved["issues"] == []

    posted = client.post(f"/api/invoices/{record['id']}/approve").json()
    assert posted["status"] == "posted"
    assert client.post(f"/api/invoices/{record['id']}/approve").status_code == 409


def test_duplicate_is_held_for_review():
    first = upload("01_clean_northwind_packaging.pdf")
    second = upload("04_duplicate_northwind_packaging.pdf")
    assert second["status"] == "needs_review"
    assert any(issue["code"] == "duplicate" and f"#{first['id']}" in issue["message"] for issue in second["issues"])

    rejected = client.post(f"/api/invoices/{second['id']}/reject").json()
    assert rejected["status"] == "rejected"


def test_scanned_invoice_uses_ocr():
    record = upload("05_scanned_harbor_office.pdf")
    assert record["extraction"].startswith("ocr")
    assert record["data"]["invoice_number"] == "HOO-3098"
    assert record["data"]["total"] == pytest.approx(527.21)


def test_rejects_unsupported_file_type():
    response = client.post("/api/invoices", files={"file": ("notes.txt", b"hello", "text/plain")})
    assert response.status_code == 400
    assert store.list_invoices() == []


def test_ai_failure_falls_back_and_holds_for_review(monkeypatch):
    def broken(prompt, file_path=None, model=None):
        raise RuntimeError("quota exceeded")

    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("app.llm_extract._extract_with_gemini", broken)

    record = upload("02_clean_brightline_freight.pdf")
    assert record["status"] == "needs_review"
    assert record["extraction"].endswith("rules (AI unavailable)")
    assert [issue["code"] for issue in record["issues"]] == ["ai_unavailable"]
    assert record["data"]["invoice_number"] == "BF-88213"


def test_corrected_category_is_remembered_for_the_vendor():
    from app.connectors.base import DEFAULT_CATEGORIES
    from app.pipeline import _apply_memory

    record = upload("03_total_mismatch_summit_labels.pdf")
    corrected = {**record["data"], "total": 702.00}
    for item in corrected["line_items"]:
        item["category"] = "Inventory / Cost of Goods"
    client.put(f"/api/invoices/{record['id']}", json=corrected)
    assert client.post(f"/api/invoices/{record['id']}/approve").json()["status"] == "posted"

    next_invoice = make_invoice(
        vendor_name="Summit Label & Print Co.",
        line_items=[
            LineItem(description="Custom product stickers 2in round", amount=20, category="Supplies"),
            LineItem(description="Something new", amount=5),
        ],
    )
    _apply_memory(next_invoice, DEFAULT_CATEGORIES)
    assert [item.category for item in next_invoice.line_items] == ["Inventory / Cost of Goods"] * 2


def test_scan_without_ocr_is_sent_to_gemini_as_a_file(monkeypatch):
    seen = {}

    def fake_gemini(prompt, file_path=None, model=None):
        seen["file"] = file_path
        return make_invoice(vendor_name="Harbor Office Outfitters", invoice_number="HOO-3098")

    monkeypatch.setattr("app.text_extract._ocr", lambda image: None)
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("app.llm_extract._extract_with_gemini", fake_gemini)

    record = upload("05_scanned_harbor_office.pdf")
    assert seen["file"] is not None and seen["file"].suffix == ".pdf"
    assert record["extraction"].startswith("no-text / gemini-vision")
    assert record["data"]["invoice_number"] == "HOO-3098"


def test_overloaded_model_falls_back_to_the_next_gemini_model(monkeypatch):
    calls = []

    def flaky(prompt, file_path, model):
        calls.append(model)
        if model == config.GEMINI_MODEL:
            error = RuntimeError("503 UNAVAILABLE")
            error.code = 503
            raise error
        return make_invoice(invoice_number="BF-88213")

    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("app.llm_extract._gemini_call", flaky)
    monkeypatch.setattr("app.llm_extract.time.sleep", lambda seconds: None)

    record = upload("02_clean_brightline_freight.pdf")
    assert calls == [config.GEMINI_MODEL, config.GEMINI_MODEL, "gemini-3.1-flash-lite"]
    assert record["extraction"].endswith("gemini:gemini-3.1-flash-lite")
    assert record["issues"] == []


def test_remove_from_list():
    record = upload("01_clean_northwind_packaging.pdf")
    assert client.delete(f"/api/invoices/{record['id']}").status_code == 200
    assert store.list_invoices() == []
    assert client.delete(f"/api/invoices/{record['id']}").status_code == 404
