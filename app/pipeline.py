"""Runs one invoice through the seven stages and records every step.

Each stage writes a 'running' event and then a finished event with its
details. The browser streams those events (SSE), which is what drives the
live run view, and the same log replays any past run from the dashboard.
"""
import hashlib
import os
import time
import traceback

from . import db, extract, rules

# A short pause between stages so a person can follow the live view.
# Set STAGE_DELAY=0 to run at full speed.
STAGE_DELAY = float(os.environ.get("STAGE_DELAY", "0.6"))

STAGES = [
    ("intake", "Intake"),
    ("extract", "Extract fields"),
    ("validate", "Validate"),
    ("vendor", "Verify vendor"),
    ("duplicate", "Duplicate check"),
    ("po", "Match PO & receipts"),
    ("decision", "Decision"),
]


def _summary(checks):
    worst = "pass"
    for c in checks:
        if ["pass", "warn", "hold", "reject"].index(c["outcome"]) > ["pass", "warn", "hold", "reject"].index(worst):
            worst = c["outcome"]
    return worst


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run(run_id: str, pdf_bytes: bytes, filename: str, force_mode: str | None = None) -> None:
    t0 = time.time()
    ev = lambda stage, status, title, detail=None: db.add_event(run_id, stage, status, title, detail)  # noqa: E731
    pause = lambda: time.sleep(STAGE_DELAY)  # noqa: E731
    checks: list[dict] = []
    fhash = file_hash(pdf_bytes)

    try:
        # 1. intake
        ev("intake", "running", "Reading file")
        info = extract.probe(pdf_bytes)
        pause()
        ev("intake", "pass", f"{info['pages']}-page {info['kind']} PDF",
           {**info, "filename": filename, "sha256": fhash[:16], "size_kb": round(len(pdf_bytes) / 1024, 1)})

        # 2. extraction
        use_llm = extract.llm_available() and force_mode != "rules"
        ev("extract", "running", "Reading with LLM (text + page images)" if use_llm else "Parsing text layer (rule-based fallback)")
        mode, meta, degraded = "rules", {}, False
        inv = None
        if use_llm:
            try:
                inv, meta = extract.llm_extract(pdf_bytes)
                mode = "llm"
            except Exception as e:  # network, auth, refusal... fall back rather than fail the run
                meta = {"llm_error": f"{type(e).__name__}: {e}"[:300]}
        if inv is None:
            inv = extract.rules_extract(pdf_bytes)
            if meta.get("llm_error"):
                inv["extraction_warnings"].append("LLM extraction failed, used fallback: " + meta["llm_error"])
            if info["kind"] == "scanned":
                degraded = True
                inv["extraction_warnings"].append("Scanned image with no text layer: the fallback parser cannot read it.")
        pause()
        n_fields = sum(1 for k in ("vendor_name", "invoice_number", "invoice_date", "po_number", "total") if inv.get(k))
        ev("extract", "warn" if degraded else "pass",
           f"{n_fields}/5 key fields, {len(inv.get('line_items') or [])} line items ({'LLM' if mode == 'llm' else 'rule-based'})",
           {"mode": mode, "meta": meta, "invoice": inv})

        # 3. validation
        ev("validate", "running", "Checking arithmetic, dates and completeness")
        c = rules.validate(inv, degraded)
        checks += c
        pause()
        ev("validate", _summary(c), _stage_title(c), {"checks": c})

        # 4. vendor
        ev("vendor", "running", "Matching vendor master and bank details")
        vendor, c = rules.verify_vendor(inv)
        checks += c
        pause()
        ev("vendor", _summary(c), _stage_title(c), {"checks": c, "vendor": _public_vendor(vendor)})

        # 5. duplicates
        ev("duplicate", "running", "Searching invoice ledger")
        c = rules.find_duplicates(inv, vendor, fhash, run_id)
        checks += c
        pause()
        ev("duplicate", _summary(c), _stage_title(c), {"checks": c})

        # 6. PO match
        ev("po", "running", "Matching against purchase orders and goods receipts")
        po, c, po_info = rules.match_po(inv, vendor, run_id)
        checks += c
        pause()
        ev("po", _summary(c), _stage_title(c), {"checks": c, "po_number": po["po_number"] if po else None, **po_info})

        # 7. decision
        ev("decision", "running", "Applying approval policy")
        result = rules.decide(checks, inv, vendor, po)
        pause()
        outcome = {"APPROVE": "pass", "HOLD": "hold", "REJECT": "reject"}[result["decision"]]
        ev("decision", outcome, result["headline"], result)

        # Record in the ledger so later invoices see it (duplicates, PO consumption).
        status = {"APPROVE": "approved", "HOLD": "on_hold", "REJECT": "rejected"}[result["decision"]]
        db.add_ledger({
            "run_id": run_id, "vendor_id": vendor["vendor_id"] if vendor else None,
            "invoice_number": inv.get("invoice_number"),
            "invoice_number_norm": rules.normalize_invoice_number(inv.get("invoice_number")),
            "invoice_date": inv.get("invoice_date"), "po_number": po["po_number"] if po else None,
            "subtotal": inv.get("subtotal") or sum(l.get("amount") or 0 for l in inv.get("line_items") or []),
            "total": inv.get("total"), "status": status, "file_hash": fhash,
            "lines": [{"sku": l["po_sku"], "qty": l["qty"] or 0, "unit_price": l["unit_price"]}
                      for l in (po_info or {}).get("lines", []) if l.get("po_sku")],
        })
        db.update_run(
            run_id, status="completed", finished_at=db.now_iso(), decision=result["decision"], queue=result["queue"],
            vendor=vendor["name"] if vendor else inv.get("vendor_name"), invoice_number=inv.get("invoice_number"),
            total=inv.get("total"), currency=inv.get("currency") or "USD", extraction_mode=mode,
            duration_ms=int((time.time() - t0) * 1000), headline=result["headline"],
            result={"invoice": inv, "checks": checks, "decision": result, "po_number": po["po_number"] if po else None,
                    "po_info": po_info, "intake": info, "extraction_meta": meta},
        )
        ev("done", "done", "Run complete")
    except Exception as e:
        db.add_event(run_id, "error", "error", f"Run failed: {type(e).__name__}: {e}", {"trace": traceback.format_exc()[-2000:]})
        db.update_run(run_id, status="failed", finished_at=db.now_iso(), headline=f"Run failed: {e}",
                      duration_ms=int((time.time() - t0) * 1000))
        db.add_event(run_id, "done", "done", "Run ended with an error")


def _stage_title(checks):
    bad = [c for c in checks if c["outcome"] in ("reject", "hold")]
    if bad:
        return bad[0]["label"] + ": " + bad[0]["message"].split(". ")[0].rstrip(".")
    warn = [c for c in checks if c["outcome"] == "warn"]
    if warn:
        return f"Passed with {len(warn)} note{'s' if len(warn) > 1 else ''}"
    return f"All {len(checks)} checks passed"


def _public_vendor(v):
    if not v:
        return None
    return {k: v[k] for k in ("vendor_id", "name", "status", "payment_terms", "remit_email")} | {
        "bank_account_last4": v["bank_account"][-4:], "routing": v["routing"]}
