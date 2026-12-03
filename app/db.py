"""SQLite persistence: reference data, invoice ledger, runs and their event log."""
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import seed

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
UPLOAD_DIR = DATA_DIR / "uploads"
DB_PATH = DATA_DIR / "invoiceflow.db"

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS vendors (
    vendor_id TEXT PRIMARY KEY, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    po_number TEXT PRIMARY KEY, vendor_id TEXT NOT NULL, data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    vendor_id TEXT,
    invoice_number TEXT,
    invoice_number_norm TEXT,
    invoice_date TEXT,
    po_number TEXT,
    subtotal REAL,
    total REAL,
    status TEXT,           -- paid | approved | on_hold | rejected
    lines TEXT,
    file_hash TEXT,
    created_at TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    created_at TEXT,
    finished_at TEXT,
    filename TEXT,
    file_hash TEXT,
    status TEXT,           -- running | completed | failed
    decision TEXT,         -- APPROVE | HOLD | REJECT
    queue TEXT,
    vendor TEXT,
    invoice_number TEXT,
    total REAL,
    currency TEXT,
    extraction_mode TEXT,
    duration_ms INTEGER,
    headline TEXT,
    result TEXT,
    review TEXT
);
CREATE TABLE IF NOT EXISTS run_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT,
    seq INTEGER,
    stage TEXT,
    status TEXT,
    title TEXT,
    detail TEXT,
    ts TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_run ON run_events(run_id, seq);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def conn() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        _conn = sqlite3.connect(DB_PATH, check_same_thread=False)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
    return _conn


def init(reset: bool = False) -> None:
    from .rules import normalize_invoice_number  # avoid import cycle at module load

    with _lock:
        c = conn()
        if reset:
            for t in ("vendors", "purchase_orders", "ledger", "runs", "run_events"):
                c.execute(f"DELETE FROM {t}")
            for f in UPLOAD_DIR.glob("*"):
                f.unlink(missing_ok=True)
        if c.execute("SELECT COUNT(*) FROM vendors").fetchone()[0] == 0:
            for v in seed.VENDORS:
                c.execute("INSERT INTO vendors VALUES (?, ?)", (v["vendor_id"], json.dumps(v)))
            for po in seed.PURCHASE_ORDERS:
                c.execute("INSERT INTO purchase_orders VALUES (?, ?, ?)",
                          (po["po_number"], po["vendor_id"], json.dumps(po)))
            for inv in seed.LEDGER:
                c.execute(
                    """INSERT INTO ledger (run_id, vendor_id, invoice_number, invoice_number_norm,
                       invoice_date, po_number, subtotal, total, status, lines, file_hash, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (None, inv["vendor_id"], inv["invoice_number"],
                     normalize_invoice_number(inv["invoice_number"]), inv["invoice_date"],
                     inv["po_number"], inv["subtotal"], inv["total"], inv["status"],
                     json.dumps(inv["lines"]), None, inv["invoice_date"]),
                )
        c.commit()


# ---------- reference data ----------

def vendors() -> list[dict]:
    with _lock:
        return [json.loads(r["data"]) for r in conn().execute("SELECT data FROM vendors ORDER BY vendor_id")]


def purchase_orders(vendor_id: str | None = None) -> list[dict]:
    with _lock:
        if vendor_id:
            rows = conn().execute("SELECT data FROM purchase_orders WHERE vendor_id=? ORDER BY po_number", (vendor_id,))
        else:
            rows = conn().execute("SELECT data FROM purchase_orders ORDER BY po_number")
        return [json.loads(r["data"]) for r in rows]


def get_po(po_number: str) -> dict | None:
    with _lock:
        r = conn().execute("SELECT data FROM purchase_orders WHERE po_number=?", (po_number,)).fetchone()
        return json.loads(r["data"]) if r else None


def ledger(statuses: tuple[str, ...] | None = None, exclude_run: str | None = None) -> list[dict]:
    with _lock:
        rows = [dict(r) for r in conn().execute("SELECT * FROM ledger ORDER BY id")]
    out = []
    for r in rows:
        if statuses and r["status"] not in statuses:
            continue
        if exclude_run and r["run_id"] == exclude_run:
            continue
        r["lines"] = json.loads(r["lines"] or "[]")
        out.append(r)
    return out


def add_ledger(entry: dict) -> None:
    with _lock:
        c = conn()
        c.execute(
            """INSERT INTO ledger (run_id, vendor_id, invoice_number, invoice_number_norm, invoice_date,
               po_number, subtotal, total, status, lines, file_hash, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (entry["run_id"], entry["vendor_id"], entry["invoice_number"], entry["invoice_number_norm"],
             entry["invoice_date"], entry["po_number"], entry["subtotal"], entry["total"],
             entry["status"], json.dumps(entry["lines"]), entry["file_hash"], now_iso()),
        )
        c.commit()


def set_ledger_status(run_id: str, status: str) -> None:
    with _lock:
        c = conn()
        c.execute("UPDATE ledger SET status=? WHERE run_id=?", (status, run_id))
        c.commit()


# ---------- runs ----------

def create_run(run_id: str, filename: str, file_hash: str) -> None:
    with _lock:
        c = conn()
        c.execute(
            "INSERT INTO runs (run_id, created_at, filename, file_hash, status) VALUES (?,?,?,?,?)",
            (run_id, now_iso(), filename, file_hash, "running"),
        )
        c.commit()


def update_run(run_id: str, **fields) -> None:
    if not fields:
        return
    for k in ("result", "review"):
        if k in fields and not isinstance(fields[k], str):
            fields[k] = json.dumps(fields[k])
    cols = ", ".join(f"{k}=?" for k in fields)
    with _lock:
        c = conn()
        c.execute(f"UPDATE runs SET {cols} WHERE run_id=?", (*fields.values(), run_id))
        c.commit()


def _run_row(r: sqlite3.Row) -> dict:
    d = dict(r)
    d["result"] = json.loads(d["result"]) if d.get("result") else None
    d["review"] = json.loads(d["review"]) if d.get("review") else None
    return d


def get_run(run_id: str) -> dict | None:
    with _lock:
        r = conn().execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    return _run_row(r) if r else None


def list_runs(limit: int = 200) -> list[dict]:
    with _lock:
        rows = conn().execute(
            """SELECT run_id, created_at, finished_at, filename, status, decision, queue, vendor,
                      invoice_number, total, currency, extraction_mode, duration_ms, headline, review
               FROM runs ORDER BY created_at DESC LIMIT ?""", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["review"] = json.loads(d["review"]) if d.get("review") else None
        out.append(d)
    return out


def add_event(run_id: str, stage: str, status: str, title: str, detail: dict | None = None) -> None:
    with _lock:
        c = conn()
        seq = c.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM run_events WHERE run_id=?", (run_id,)).fetchone()[0]
        c.execute(
            "INSERT INTO run_events (run_id, seq, stage, status, title, detail, ts) VALUES (?,?,?,?,?,?,?)",
            (run_id, seq, stage, status, title, json.dumps(detail or {}), now_iso()),
        )
        c.commit()


def events(run_id: str, after_seq: int = 0) -> list[dict]:
    with _lock:
        rows = conn().execute(
            "SELECT seq, stage, status, title, detail, ts FROM run_events WHERE run_id=? AND seq>? ORDER BY seq",
            (run_id, after_seq),
        ).fetchall()
    return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]
