"""FastAPI app: upload, review and QuickBooks connection endpoints."""
import uuid
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from . import config, pipeline, store
from .connectors import ConnectorError, get_connector
from .connectors.quickbooks import QuickBooksConnector

ALLOWED_SUFFIXES = {".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
MAX_BYTES = 15 * 1024 * 1024
STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Invoice Automation")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/status")
def status():
    return {
        "connector": get_connector().status(),
        "extractor": (
            f"Gemini ({config.GEMINI_MODEL})" + (" + Groq backup" if config.GROQ_API_KEY else "")
            if config.GEMINI_API_KEY
            else f"Groq ({config.GROQ_MODEL})" if config.GROQ_API_KEY else "Rule-based (no API key)"
        ),
        "auto_post": config.AUTO_POST,
    }


@app.get("/api/categories")
def categories():
    return get_connector().categories()


@app.get("/api/invoices")
def list_invoices():
    return store.list_invoices()


def _get(invoice_id: int) -> dict:
    record = store.get_invoice(invoice_id)
    if not record:
        raise HTTPException(404, "Invoice not found")
    return record


@app.post("/api/invoices")
async def upload(file: UploadFile = File(...)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise HTTPException(400, "Upload a PDF or an image (PNG, JPG, TIFF, WEBP).")
    content = await file.read()
    if len(content) > MAX_BYTES:
        raise HTTPException(400, "File is larger than 15 MB.")

    config.ensure_dirs()
    path = config.UPLOAD_DIR / f"{uuid.uuid4().hex}{suffix}"
    path.write_bytes(content)
    try:
        return pipeline.process_file(path, file.filename)
    except Exception as exc:
        path.unlink(missing_ok=True)
        raise HTTPException(422, f"Could not process this file: {exc}") from exc


@app.put("/api/invoices/{invoice_id}")
def save_review(invoice_id: int, data: dict):
    _get(invoice_id)
    try:
        return pipeline.save_review(invoice_id, data)
    except ValidationError as exc:
        raise HTTPException(422, exc.errors(include_url=False)) from exc


@app.post("/api/invoices/{invoice_id}/approve")
def approve(invoice_id: int):
    if _get(invoice_id)["status"] == "posted":
        raise HTTPException(409, "This invoice was already posted.")
    return pipeline.post_invoice(invoice_id)


@app.post("/api/invoices/{invoice_id}/reject")
def reject(invoice_id: int):
    if _get(invoice_id)["status"] == "posted":
        raise HTTPException(409, "This invoice was already posted.")
    return store.update_invoice(invoice_id, status="rejected")


@app.delete("/api/invoices/{invoice_id}")
def remove(invoice_id: int):
    """Remove a record from this app's list. A bill already posted to the destination is not touched."""
    _get(invoice_id)
    store.delete_invoice(invoice_id)
    return {"ok": True}


# --- QuickBooks OAuth --------------------------------------------------------


@app.get("/quickbooks/connect")
def quickbooks_connect():
    connector = QuickBooksConnector()
    if not connector.configured():
        raise HTTPException(400, "Add QBO_CLIENT_ID and QBO_CLIENT_SECRET to .env and restart.")
    return RedirectResponse(connector.authorize_url())


@app.get("/quickbooks/callback")
def quickbooks_callback(code: str = "", realmId: str = "", state: str = "", error: str = ""):
    if error or not code:
        raise HTTPException(400, f"QuickBooks did not authorize the connection: {error or 'no code returned'}")
    try:
        QuickBooksConnector().handle_callback(code, realmId, state)
    except ConnectorError as exc:
        raise HTTPException(400, str(exc)) from exc
    return RedirectResponse("/")


@app.post("/quickbooks/disconnect")
def quickbooks_disconnect():
    QuickBooksConnector().disconnect()
    return {"ok": True}
