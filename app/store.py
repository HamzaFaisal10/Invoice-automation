"""SQLite storage for invoices and connector tokens."""
import json
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    file_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    data TEXT NOT NULL,
    issues TEXT NOT NULL DEFAULT '[]',
    extraction TEXT NOT NULL DEFAULT '',
    external_id TEXT,
    external_url TEXT,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# needs_review -> approved by a person -> posted | failed ; ready = clean but not sent yet
STATUSES = ("needs_review", "ready", "posted", "failed", "rejected")


def _connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _row(row: sqlite3.Row) -> dict:
    record = dict(row)
    record["data"] = json.loads(record["data"])
    record["issues"] = json.loads(record["issues"])
    return record


def create_invoice(filename: str, file_hash: str, status: str, data: dict, issues: list, extraction: str) -> dict:
    with _connect() as conn:
        cursor = conn.execute(
            "INSERT INTO invoices (filename, file_hash, status, data, issues, extraction, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                filename,
                file_hash,
                status,
                json.dumps(data),
                json.dumps(issues),
                extraction,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        return get_invoice(cursor.lastrowid, conn)


def get_invoice(invoice_id: int, conn: sqlite3.Connection | None = None) -> dict | None:
    conn = conn or _connect()
    row = conn.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,)).fetchone()
    return _row(row) if row else None


def list_invoices() -> list[dict]:
    with _connect() as conn:
        return [_row(row) for row in conn.execute("SELECT * FROM invoices ORDER BY id DESC")]


def update_invoice(invoice_id: int, **fields) -> dict:
    for key in ("data", "issues"):
        if key in fields:
            fields[key] = json.dumps(fields[key])
    assignments = ", ".join(f"{key} = ?" for key in fields)
    with _connect() as conn:
        conn.execute(f"UPDATE invoices SET {assignments} WHERE id = ?", (*fields.values(), invoice_id))
        return get_invoice(invoice_id, conn)


def delete_invoice(invoice_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM invoices WHERE id = ?", (invoice_id,))


def find_by_hash(file_hash: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM invoices WHERE file_hash = ? AND status != 'rejected' ORDER BY id LIMIT 1",
            (file_hash,),
        ).fetchone()
        return _row(row) if row else None


def find_duplicate(vendor: str, invoice_number: str, exclude_id: int | None = None) -> int | None:
    """Earliest non-rejected invoice with the same vendor + invoice number."""
    if not vendor.strip() or not invoice_number.strip():
        return None
    for record in reversed(list_invoices()):
        if record["id"] == exclude_id or record["status"] == "rejected":
            continue
        data = record["data"]
        if (
            data.get("vendor_name", "").strip().lower() == vendor.strip().lower()
            and data.get("invoice_number", "").strip().lower() == invoice_number.strip().lower()
        ):
            return record["id"]
    return None


def kv_get(key: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None


def kv_set(key: str, value: dict) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value)),
        )


def kv_delete(key: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM kv WHERE key = ?", (key,))


MEMORY_KEY = "vendor_categories"


def remember_categories(vendor: str, line_items: list[dict]) -> None:
    """Record which category each of a vendor's items was approved under."""
    memory = kv_get(MEMORY_KEY) or {}
    known = memory.setdefault(vendor.strip().lower(), {})
    for item in line_items:
        if item.get("category"):
            known[item["description"].strip().lower()] = item["category"]
    kv_set(MEMORY_KEY, memory)


def recall_categories(vendor: str) -> dict[str, str]:
    """{item description (lowercase): category} approved earlier for this vendor."""
    return (kv_get(MEMORY_KEY) or {}).get(vendor.strip().lower(), {})
