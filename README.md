# InvoiceFlow: invoice PDF to reasoned AP decision

Zamp ASA case study, **PS-1 (Finance / AP)**.

Upload a vendor invoice PDF, digital or scanned. The process extracts it, checks it against the vendor master, the purchase orders, goods receipts and the invoice ledger, and returns **APPROVE / HOLD / REJECT**. Every check behind the decision is visible, and the invoice is routed to the right person with a drafted message.

## Process map

```
PDF ──► 1 Intake ──► 2 Extract ──► 3 Validate ──► 4 Vendor ──► 5 Duplicate ──► 6 PO match ──► 7 Decide
        hash, pages   LLM reads       required      master match   same file      2-way price    reject > hold > approve
        digital vs    PDF → strict    fields, line  status, bank   normalised #   3-way qty vs   route to queue
        scanned       JSON schema     & total math  vs master      amount+date    receipts, PO   draft vendor email /
                      (fallback:      tax sanity,                  window         balance, infer internal note,
                      rule parser)    dates, conf.                                PO if missing  schedule payment
                                                                                                      │
                                     human review queue (approve/reject + note) ◄── HOLD ─────────────┘
                                     ledger updated ─► later invoices see it (duplicates, PO consumption)
```

## Design decisions (the "why")

| Decision | Why |
|---|---|
| **The LLM reads, rules decide.** The LLM only turns the PDF into data. Every approve/hold/reject comes from deterministic Python rules. | An AP decision must be explainable and repeatable. The same invoice always gets the same decision, and an auditor can trace it to a named rule. LLMs are great at messy layouts and scans, but not at being an approval policy. |
| **Strict JSON schema plus "null, never guess"** | A missing PO number must stay missing so the rules can *infer* it visibly and score their confidence. If the model silently invented one, that would hide the problem. |
| **Per-field confidence** → low confidence routes to the AP clerk | Extraction errors should go to a human, not turn into payment errors. |
| **Three outcomes, not two.** HOLD is routed to a specific queue (Fraud, Procurement, Vendor mgmt, AP clerk, Approver) | Most real exceptions aren't "bad invoices". They need a specific person. Routing them is most of the value. |
| **The ledger is the memory.** Each decision is written back. | Duplicate detection and split-PO balances only work if the process remembers what it has already approved. |
| **Graceful degradation.** No API key, or an API error → rule-based parser. A scanned PDF with no LLM → HOLD for manual keying. | The process never crashes, and it never pretends to have read something it couldn't. |
| **Severity order: reject > hold > approve.** Bank-detail mismatch is *always* a hold, even when everything else is perfect. | A perfect-looking invoice with new bank details is exactly what payment-redirection fraud looks like. |

## Edge cases built (and what they prove)

| # | Scenario | What the process does |
|---|---|---|
| Happy | Clean Apex invoice, PO referenced, exact match | **APPROVE**: posts to ledger, schedules payment to the account on file |
| 1 | **Missing PO reference**: different vendor layout, reworded descriptions, one price +1.04% | Infers **PO-2026-1003** by line overlap and amount fit (100% vs 17% for the other open PO). The price is within the 2% tolerance, so it's logged as a note → **APPROVE with notes** |
| 2 | **Split PO overbilling**: 2nd invoice on a PO already part-billed | Cumulative check: 15 + 15 laptops > 25 ordered; $50,400 > $43,000 PO → **HOLD → Procurement**, with a PO balance bar |
| 3 | **Disguised duplicate**: "Second notice", re-dated, number reformatted `AOS/020877` vs paid `INV-AOS-20877` | Number normalisation catches it → **REJECT**, drafts a "no action needed, already paid" email |
| 4 | **Bank change (BEC fraud)**: perfect PO match, "we changed banks", look-alike email domain | Account and routing ≠ vendor master → **HOLD → Treasury/Fraud**, "call back on the number on file, not the invoice" |
| Bonus | Scanned image invoice (no text layer) | LLM vision reads it → **APPROVE**. Without the LLM → **HOLD for manual keying** |
| Bonus | Missing invoice number and total that doesn't add up | **REJECT** with a drafted email listing exactly what to fix |
| Free | Run the same PDF twice | File-hash duplicate → **REJECT** |

## Assumptions (to state in the interview)

- One buyer entity (Northwind Manufacturing), USD, US sales tax. PO prices are pre-tax, so the PO is compared with the invoice **subtotal**.
- Tolerances: unit price ±2%, cumulative PO overrun 2%, $0.05 rounding, invoices above $50k always need an approver. All of these live in `app/seed.py → POLICY`.
- Goods-receipt quantities live on the PO lines (`qty_received`). A real system would read GRNs from the ERP.
- Held and approved invoices both count against PO balances. Rejected ones don't.
- Vendor emails are **drafted, never sent**. A human sends them.

## Run locally

```powershell
cd invoiceflow
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
$env:ANTHROPIC_API_KEY = "sk-ant-..."      # optional: without it the app runs in rule-based mode
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```
Open http://localhost:8000.

- Regenerate the sample invoices: `python scripts/make_samples.py`
- Regression test of all scenarios: `python scripts/run_scenarios.py` (add `--rules` to force the parser, `-v` for details)
- Env vars: `ANTHROPIC_API_KEY`, `LLM_MODEL` (model ID override), `STAGE_DELAY` (seconds between stages so the live view can be followed; `0` = full speed), `DISABLE_LLM=1`.

## Deploy (Render, free)

1. Push this folder to a GitHub repo.
2. Render → New → Blueprint → pick the repo (it reads `render.yaml`).
3. Set `ANTHROPIC_API_KEY` in the service's Environment tab.
4. The URL is your "live and runnable" link. The free tier sleeps after ~15 min idle, so open it a minute before any demo.

The SQLite data is ephemeral on the free tier and resets on redeploy, which suits a demo. There is also a **Reset demo data** button under Reference data.

## Stack

FastAPI · SQLite · PyMuPDF · Anthropic SDK for LLM extraction (PDF input + structured JSON output) · vanilla JS + Server-Sent Events for the live view. No build step.

## What I'd build next

Email-inbox intake (an invoices@ mailbox → run); ERP connectors for POs and GRNs instead of seed data; per-vendor learning of layouts and tolerances; GL coding suggestions; an evaluation set of real invoices to measure extraction accuracy per field.
