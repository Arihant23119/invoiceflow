"""HTTP API + static UI."""
import asyncio
import json
import threading
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db, extract, pipeline, rules
from .seed import POLICY

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
SAMPLES = ROOT / "samples"
MAX_BYTES = 15 * 1024 * 1024

SAMPLE_INFO = {
    "01_happy_path_apex.pdf": ("Happy path", "Clean digital invoice, PO referenced, everything matches.", "APPROVE"),
    "02_no_po_reference_cascade.pdf": ("Edge 1 · Missing PO", "No PO printed; different layout; one price 1% off PO.", "APPROVE with notes"),
    "03_split_po_overbilling_brightline.pdf": ("Edge 2 · Split PO", "Second invoice against a PO that was already part-billed.", "HOLD · Procurement"),
    "04_disguised_duplicate_apex.pdf": ("Edge 3 · Duplicate", "Re-sent 'second notice' of a paid invoice, number reformatted.", "REJECT"),
    "05_bank_change_delta.pdf": ("Edge 4 · Bank change", "Perfect PO match, but asks to pay a new bank account.", "HOLD · Fraud"),
    "06_scanned_cascade.pdf": ("Bonus · Scanned", "Photographed paper invoice, no text layer. Needs the LLM vision path.", "APPROVE"),
    "07_math_error_unknown_fields.pdf": ("Bonus · Bad math", "Totals don't reconcile and the invoice number is missing.", "REJECT + vendor email"),
}

app = FastAPI(title="InvoiceFlow")


@app.on_event("startup")
def _startup():
    db.init()


# ---------- runs ----------

def _start(data: bytes, filename: str, mode: str | None) -> str:
    if not data.startswith(b"%PDF"):
        raise HTTPException(400, "That file isn't a PDF. Upload the invoice as a PDF.")
    if len(data) > MAX_BYTES:
        raise HTTPException(400, "File is larger than 15 MB.")
    run_id = uuid.uuid4().hex[:10]
    (db.UPLOAD_DIR / f"{run_id}.pdf").write_bytes(data)
    db.create_run(run_id, filename, pipeline.file_hash(data))
    threading.Thread(target=pipeline.run, args=(run_id, data, filename, mode), daemon=True).start()
    return run_id


@app.post("/api/runs")
async def create_run(file: UploadFile = File(...), mode: str | None = Form(None)):
    data = await file.read()
    return {"run_id": _start(data, file.filename or "upload.pdf", mode)}


@app.post("/api/samples/{name}/run")
def run_sample(name: str, mode: str | None = None):
    path = SAMPLES / name
    if name not in SAMPLE_INFO or not path.exists():
        raise HTTPException(404, "Unknown sample")
    return {"run_id": _start(path.read_bytes(), name, mode)}


@app.get("/api/samples")
def samples():
    llm = extract.llm_available()
    out = []
    for n, (t, d, e) in SAMPLE_INFO.items():
        if not (SAMPLES / n).exists():
            continue
        if n.startswith("06") and not llm:
            d = "Photographed paper invoice with no text layer. The rule-based reader can't see images, so it must not guess."
            e = "HOLD · AP clerk (manual keying)"
        out.append({"name": n, "title": t, "description": d, "expected": e})
    return out


@app.get("/api/samples/{name}")
def sample_file(name: str):
    if name not in SAMPLE_INFO:
        raise HTTPException(404)
    return FileResponse(SAMPLES / name, media_type="application/pdf")


@app.get("/api/runs")
def list_runs():
    return db.list_runs()


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    r = db.get_run(run_id)
    if not r:
        raise HTTPException(404, "Run not found")
    r["events"] = db.events(run_id)
    return r


@app.get("/api/runs/{run_id}/file")
def run_file(run_id: str):
    p = db.UPLOAD_DIR / f"{run_id}.pdf"
    if not p.exists():
        raise HTTPException(404)
    return FileResponse(p, media_type="application/pdf")


@app.get("/api/runs/{run_id}/stream")
async def stream(run_id: str):
    if not db.get_run(run_id):
        raise HTTPException(404)

    async def gen():
        seq, waited = 0, 0.0
        while waited < 300:
            evs = db.events(run_id, seq)
            for e in evs:
                seq = e["seq"]
                yield f"data: {json.dumps(e)}\n\n"
                if e["stage"] == "done":
                    return
            await asyncio.sleep(0.2)
            waited += 0.2

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


class Review(BaseModel):
    action: str  # approve | reject
    reviewer: str = "AP reviewer"
    note: str = ""


@app.post("/api/runs/{run_id}/review")
def review(run_id: str, body: Review):
    r = db.get_run(run_id)
    if not r or r["decision"] != "HOLD":
        raise HTTPException(400, "Only invoices on hold can be reviewed")
    if body.action not in ("approve", "reject"):
        raise HTTPException(400, "action must be approve or reject")
    if not body.note.strip():
        raise HTTPException(400, "A note is required for the audit trail")
    rev = {"action": body.action, "reviewer": body.reviewer, "note": body.note, "at": db.now_iso(),
           "original_decision": r["decision"], "queue": r["queue"]}
    db.update_run(run_id, review=rev)
    db.set_ledger_status(run_id, "approved" if body.action == "approve" else "rejected")
    db.add_event(run_id, "review", "pass" if body.action == "approve" else "reject",
                 f"{body.reviewer} {'approved' if body.action == 'approve' else 'rejected'} after review", rev)
    return {"ok": True}


# ---------- dashboard & reference ----------

@app.get("/api/stats")
def stats():
    runs = db.list_runs(10000)
    done = [r for r in runs if r["status"] == "completed"]
    by = lambda d: [r for r in done if r["decision"] == d]  # noqa: E731
    open_holds = [r for r in by("HOLD") if not r["review"]]
    times = [r["duration_ms"] for r in done if r["duration_ms"]]
    return {
        "total_runs": len(runs),
        "completed": len(done),
        "failed": len([r for r in runs if r["status"] == "failed"]),
        "approved": len(by("APPROVE")),
        "held": len(by("HOLD")),
        "rejected": len(by("REJECT")),
        "open_holds": len(open_holds),
        "touchless_rate": round(len(by("APPROVE")) / len(done) * 100) if done else 0,
        "value_approved": round(sum(r["total"] or 0 for r in by("APPROVE")), 2),
        "value_blocked": round(sum(r["total"] or 0 for r in by("REJECT") + by("HOLD")), 2),
        "avg_seconds": round(sum(times) / len(times) / 1000, 1) if times else 0,
        "queues": {q: len([r for r in open_holds if r["queue"] == q]) for q in sorted({r["queue"] for r in open_holds})},
    }


@app.get("/api/reference")
def reference():
    vendors = [{k: v.get(k) for k in ("vendor_id", "name", "status", "payment_terms", "block_reason")}
               | {"bank_last4": v["bank_account"][-4:]} for v in db.vendors()]
    ledger = db.ledger()
    pos = []
    for po in db.purchase_orders():
        total = round(sum(l["qty"] * l["unit_price"] for l in po["lines"]), 2)
        used = round(sum(e["subtotal"] or 0 for e in ledger if e["po_number"] == po["po_number"] and e["status"] in rules.COUNTED), 2)
        pos.append({**po, "total": total, "invoiced": used, "remaining": round(total - used, 2)})
    return {"vendors": vendors, "purchase_orders": pos, "policy": POLICY,
            "ledger": [{k: e[k] for k in ("invoice_number", "vendor_id", "po_number", "total", "status", "invoice_date", "run_id")}
                       for e in ledger]}


@app.get("/api/health")
def health():
    return {"ok": True, "llm": extract.llm_available(), "model": extract.MODEL if extract.llm_available() else None,
            "stage_delay": pipeline.STAGE_DELAY}


@app.post("/api/reset")
def reset():
    db.init(reset=True)
    return {"ok": True}


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
