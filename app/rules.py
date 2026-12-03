"""Stages 3-7: validation, vendor verification, duplicate detection, PO matching, decision.

Every check returns the same shape so the UI and the decision step can treat
them uniformly:
    {id, stage, label, outcome: pass|warn|hold|reject, message, queue?}

The LLM never decides anything here. It only supplied the extracted fields;
these rules are deterministic, so the same invoice always gets the same
decision and every decision can be explained line by line.
"""
import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher

from . import db
from .seed import POLICY

QUEUES = {
    "fraud": "Treasury / Fraud review",
    "vendor": "Vendor management",
    "procurement": "Procurement",
    "ap": "AP clerk",
    "approver": "Budget approver",
}
QUEUE_PRIORITY = ["fraud", "vendor", "procurement", "approver", "ap"]
COUNTED = ("paid", "approved", "on_hold")  # ledger states that consume a PO / count as already received


def check(cid, stage, label, outcome, message, queue=None, **extra):
    d = {"id": cid, "stage": stage, "label": label, "outcome": outcome, "message": message}
    if queue:
        d["queue"] = queue
    d.update(extra)
    return d


def money(x) -> str:
    return "n/a" if x is None else f"${x:,.2f}"


# ---------------- helpers ----------------

def normalize_invoice_number(s: str | None) -> str | None:
    """INV-AOS-020877, 'Invoice # AOS 20877' and 'aos20877' all become AOS20877."""
    if not s:
        return None
    s = re.sub(r"[^A-Z0-9]", "", s.upper())
    s = re.sub(r"^(INVOICE|INV)(NO|NUM|NUMBER)?", "", s)
    s = re.sub(r"(?<![0-9])0+(?=[0-9])", "", s)
    return s or None


def _norm_name(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    s = re.sub(r"\b(inc|llc|ltd|co|corp|corporation|company|the)\b", " ", s)
    return " ".join(s.split())


def _digits(s: str | None) -> str:
    return re.sub(r"\D", "", s or "")


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, _norm_name(a), _norm_name(b)).ratio()


def _iso(s: str | None) -> date | None:
    try:
        return datetime.strptime(s, "%Y-%m-%d").date() if s else None
    except ValueError:
        return None


def _close(a, b, tol=None) -> bool:
    tol = POLICY["math_tolerance"] if tol is None else tol
    return a is not None and b is not None and abs(a - b) <= tol


# ---------------- stage 3: validation ----------------

def validate(inv: dict, degraded: bool) -> list[dict]:
    """degraded = we could not read the document properly (our problem, not the vendor's)."""
    out = []
    missing = [f.replace("_name", "").replace("_", " ")
               for f in ("vendor_name", "invoice_number", "invoice_date", "total") if not inv.get(f)]
    if missing:
        if degraded:
            out.append(check("required", "validate", "Required fields", "hold",
                             f"Could not read {', '.join(missing)} from the document. Needs manual keying.", "ap"))
        else:
            out.append(check("required", "validate", "Required fields", "reject",
                             f"Invoice is missing {', '.join(missing)}. Cannot be posted; request a corrected invoice.",
                             missing=missing))
    else:
        out.append(check("required", "validate", "Required fields", "pass",
                         "Vendor, invoice number, date and total are all present."))

    # line arithmetic
    lines = inv.get("line_items") or []
    bad_lines = []
    for i, ln in enumerate(lines, 1):
        q, p, a = ln.get("quantity"), ln.get("unit_price"), ln.get("amount")
        if q is not None and p is not None and a is not None and not _close(q * p, a, max(0.05, abs(a) * 0.001)):
            bad_lines.append(f"line {i}: {q:g} x {money(p)} = {money(q * p)}, invoice says {money(a)}")
    if bad_lines:
        out.append(check("line_math", "validate", "Line arithmetic", "reject",
                         "Line totals don't add up: " + "; ".join(bad_lines)))
    elif lines:
        out.append(check("line_math", "validate", "Line arithmetic", "pass", f"All {len(lines)} lines compute correctly."))

    sub, tax, ship, disc, total = (inv.get(k) for k in ("subtotal", "tax_amount", "shipping_amount", "discount_amount", "total"))
    line_sum = round(sum(ln.get("amount") or 0 for ln in lines), 2)
    if lines and sub is not None and not _close(line_sum, sub):
        out.append(check("subtotal", "validate", "Subtotal", "reject",
                         f"Lines sum to {money(line_sum)} but subtotal printed is {money(sub)}."))
    if total is not None:
        base = sub if sub is not None else line_sum
        computed = round(base + (tax or 0) + (ship or 0) - (disc or 0), 2)
        if not _close(computed, total):
            out.append(check("total_math", "validate", "Total reconciles", "reject",
                             f"Subtotal {money(base)} + tax {money(tax or 0)} + shipping {money(ship or 0)}"
                             f" = {money(computed)}, but invoice total is {money(total)}."))
        else:
            out.append(check("total_math", "validate", "Total reconciles", "pass",
                             f"Subtotal + tax + shipping = {money(total)}."))
        if tax and base:
            rate = tax / base * 100
            if rate > POLICY["max_tax_rate_pct"]:
                out.append(check("tax_rate", "validate", "Tax rate", "hold",
                                 f"Tax is {rate:.1f}% of subtotal, above the {POLICY['max_tax_rate_pct']:.0f}% sanity limit.", "ap"))
            else:
                out.append(check("tax_rate", "validate", "Tax rate", "pass", f"Tax rate {rate:.2f}% is plausible."))

    d = _iso(inv.get("invoice_date"))
    if d:
        today = date.today()
        if d > today + timedelta(days=1):
            out.append(check("date", "validate", "Invoice date", "hold", f"Invoice is dated in the future ({d}).", "ap"))
        elif (today - d).days > POLICY["max_invoice_age_days"]:
            out.append(check("date", "validate", "Invoice date", "warn",
                             f"Invoice is {(today - d).days} days old; confirm it hasn't been paid another way."))
        else:
            out.append(check("date", "validate", "Invoice date", "pass", f"Dated {d}."))

    # extraction confidence on the fields a decision depends on
    conf = inv.get("confidence") or {}
    low = [k for k, v in conf.items() if inv.get(k) not in (None, [], "") and v < POLICY["low_confidence_threshold"]]
    if low:
        out.append(check("confidence", "validate", "Extraction confidence", "hold",
                         f"Low read confidence on {', '.join(low)}. A person should confirm these against the PDF.", "ap"))
    return out


# ---------------- stage 4: vendor verification ----------------

def match_vendor(name: str | None) -> tuple[dict | None, str, float]:
    if not name:
        return None, "none", 0.0
    best, best_score = None, 0.0
    for v in db.vendors():
        for cand in [v["name"], *v.get("aliases", [])]:
            if _norm_name(cand) == _norm_name(name):
                return v, "exact" if cand == v["name"] else "alias", 1.0
            s = _similar(cand, name)
            if s > best_score:
                best, best_score = v, s
    if best_score >= 0.82:
        return best, "fuzzy", round(best_score, 2)
    return None, "none", round(best_score, 2)


def verify_vendor(inv: dict) -> tuple[dict | None, list[dict]]:
    out = []
    if not inv.get("vendor_name"):
        out.append(check("vendor_master", "vendor", "Approved vendor", "hold",
                         "Vendor name could not be read, so the vendor cannot be verified.", "ap"))
        return None, out
    vendor, method, score = match_vendor(inv.get("vendor_name"))
    if not vendor:
        out.append(check("vendor_master", "vendor", "Approved vendor", "hold",
                         f"'{inv.get('vendor_name')}' is not in the approved vendor master. Route to onboarding before any payment.",
                         "vendor"))
        return None, out

    how = {"exact": "exact name", "alias": "known alias", "fuzzy": f"fuzzy match ({score:.0%})"}[method]
    out.append(check("vendor_master", "vendor", "Approved vendor", "pass",
                     f"Matched {vendor['name']} ({vendor['vendor_id']}) by {how}.", vendor_id=vendor["vendor_id"]))

    if vendor["status"] != "active":
        out.append(check("vendor_status", "vendor", "Vendor status", "reject",
                         f"Vendor is {vendor['status'].upper()}: {vendor.get('block_reason', 'no reason recorded')}."))
    else:
        out.append(check("vendor_status", "vendor", "Vendor status", "pass", "Vendor is active."))

    bank = inv.get("bank") or {}
    acct, routing = _digits(bank.get("account_number")), _digits(bank.get("routing_number"))
    notes = inv.get("notes") or ""
    bank_change_language = bool(re.search(r"(new|changed|updated?)\s+(bank|account|remit|payment)|update your records", notes, re.I))
    if acct or routing:
        acct_ok = not acct or vendor["bank_account"].endswith(acct[-4:]) and (len(acct) < 6 or acct == vendor["bank_account"])
        routing_ok = not routing or routing == vendor["routing"]
        if not (acct_ok and routing_ok):
            out.append(check("bank", "vendor", "Bank details", "hold",
                             f"Remit-to account on invoice (acct ending {acct[-4:] or '?'}, routing {routing or '?'}) "
                             f"does not match vendor master (acct ending {vendor['bank_account'][-4:]}, routing {vendor['routing']}). "
                             "Classic payment-redirection pattern: do not pay or update the master until verified by "
                             f"call-back to the number on file ({vendor['phone_on_file']}).",
                             "fraud", severity="critical"))
        else:
            out.append(check("bank", "vendor", "Bank details", "pass",
                             f"Remit-to account matches vendor master (ending {vendor['bank_account'][-4:]})."))
    else:
        out.append(check("bank", "vendor", "Bank details", "pass",
                         "No bank details on invoice; payment goes to the account on file."))
    inv_email = (inv.get("remit_email") or "").lower()
    if inv_email and "@" in inv_email:
        dom, known = inv_email.split("@")[-1], vendor["remit_email"].split("@")[-1].lower()
        if dom != known:
            out.append(check("email_domain", "vendor", "Remit email domain", "warn",
                             f"Invoice asks for correspondence to @{dom}, but the vendor's domain on file is @{known}"
                             f"{' (look-alike domain)' if _similar(dom, known) > 0.6 else ''}."))
    if bank_change_language and not any(c["id"] == "bank" and c["outcome"] == "hold" for c in out):
        out.append(check("bank_notice", "vendor", "Payment-change language", "hold",
                         f"Invoice text asks for payment changes: \"{notes[:160]}\". Verify by call-back.", "fraud"))
    return vendor, out


# ---------------- stage 5: duplicates ----------------

def find_duplicates(inv: dict, vendor: dict | None, file_hash: str, run_id: str) -> list[dict]:
    out = []
    prior = db.ledger(exclude_run=run_id)
    same_file = [p for p in prior if p["file_hash"] == file_hash and p["status"] != "rejected"]
    if same_file:
        p = same_file[0]
        out.append(check("dup_file", "duplicate", "Same file", "reject",
                         f"This exact file was already processed (invoice {p['invoice_number']}, status {p['status']}).",
                         original_run=p["run_id"]))
        return out

    norm = normalize_invoice_number(inv.get("invoice_number"))
    vid = vendor["vendor_id"] if vendor else None
    live = [p for p in prior if p["status"] in COUNTED]
    if vid and norm:
        hits = [p for p in live if p["vendor_id"] == vid and p["invoice_number_norm"] == norm]
        if hits:
            p = hits[0]
            same_amt = _close(p["total"], inv.get("total"), 0.01)
            out.append(check("dup_number", "duplicate", "Invoice number", "reject",
                             f"'{inv.get('invoice_number')}' is the same invoice as {p['invoice_number']} "
                             f"(normalised: {norm}), already {p['status']} on {p['created_at'][:10]}"
                             f"{' for the same amount' if same_amt else ''}. Paying again would be a double payment.",
                             original_run=p["run_id"]))
            return out
    if vid and inv.get("total") is not None:
        d = _iso(inv.get("invoice_date"))
        near = [p for p in live if p["vendor_id"] == vid and _close(p["total"], inv["total"], 0.01)
                and d and _iso(p["invoice_date"]) and abs((_iso(p["invoice_date"]) - d).days) <= 14]
        if near:
            p = near[0]
            out.append(check("dup_fuzzy", "duplicate", "Same amount, same vendor", "hold",
                             f"Different number but identical amount {money(inv['total'])} to {p['invoice_number']} "
                             f"within 14 days. Possible re-issue; confirm with vendor.", "ap"))
            return out
    out.append(check("dup", "duplicate", "Duplicate check", "pass",
                     f"No prior invoice with this number{' (' + norm + ')' if norm else ''}, file, or amount from this vendor."))
    return out


# ---------------- stage 6: PO matching (2-way + 3-way) ----------------

def _tokens(s: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", s.lower()) if len(t) > 1 or t.isdigit()}


def _desc_similarity(a: str, b: str) -> float:
    """Vendors reword descriptions ('Ball bearing 6204-2RS' vs 'Deep groove ball bearing 6204-2RS'),
    so take the better of character similarity and word overlap."""
    ta, tb = _tokens(a), _tokens(b)
    overlap = len(ta & tb) / max(len(ta), len(tb)) if ta and tb else 0
    return max(SequenceMatcher(None, a.lower(), b.lower()).ratio(), overlap)


def _match_line(ln: dict, po_lines: list[dict]) -> tuple[dict | None, str, float]:
    sku = (ln.get("sku") or "").upper().replace(" ", "")
    if sku:
        for pl in po_lines:
            if pl["sku"].upper() == sku:
                return pl, "sku", 1.0
    best, score = None, 0.0
    for pl in po_lines:
        s = _desc_similarity(ln.get("description") or "", pl["description"])
        if s > score:
            best, score = pl, s
    return (best, "description", round(score, 2)) if score >= 0.5 else (None, "none", round(score, 2))


def _po_total(po):
    return round(sum(l["qty"] * l["unit_price"] for l in po["lines"]), 2)


def _prior_on_po(po_number: str, run_id: str):
    return [p for p in db.ledger(statuses=COUNTED, exclude_run=run_id) if p["po_number"] == po_number]


def _infer_po(inv: dict, vendor: dict, run_id: str):
    lines = inv.get("line_items") or []
    sub = inv.get("subtotal") or sum(l.get("amount") or 0 for l in lines)
    scored = []
    for po in db.purchase_orders(vendor["vendor_id"]):
        if po["status"] != "open":
            continue
        matched = sum(1 for l in lines if _match_line(l, po["lines"])[0])
        overlap = matched / len(lines) if lines else 0
        remaining = _po_total(po) - sum(p["subtotal"] or 0 for p in _prior_on_po(po["po_number"], run_id))
        fit = 1 - min(abs(remaining - sub) / max(remaining, 1), 1) if remaining > 0 else 0
        scored.append((round(0.7 * overlap + 0.3 * fit, 2), po, matched))
    scored.sort(key=lambda t: t[0], reverse=True)
    return scored


def match_po(inv: dict, vendor: dict | None, run_id: str) -> tuple[dict | None, list[dict], dict]:
    out, info = [], {"lines": [], "balance": None, "inferred": False, "candidates": []}
    if not vendor:
        out.append(check("po", "po", "PO match", "hold", "Skipped: vendor not verified.", "ap"))
        return None, out, info

    raw = inv.get("po_number")
    po = None
    if raw:
        key = re.sub(r"\s+", "-", raw.strip().upper())
        po = db.get_po(key) or next((p for p in db.purchase_orders() if _digits(p["po_number"]) == _digits(key)), None)
        if not po:
            out.append(check("po", "po", "PO reference", "hold",
                             f"PO '{raw}' printed on the invoice does not exist.", "procurement"))
            return None, out, info
        if po["vendor_id"] != vendor["vendor_id"]:
            out.append(check("po", "po", "PO reference", "hold",
                             f"{po['po_number']} belongs to a different vendor ({po['vendor_id']}).", "fraud"))
            return None, out, info
        out.append(check("po", "po", "PO reference", "pass", f"{po['po_number']} found, issued {po['issued']} to {vendor['name']}."))
    else:
        scored = _infer_po(inv, vendor, run_id)
        info["candidates"] = [{"po_number": p["po_number"], "score": s, "lines_matched": m} for s, p, m in scored]
        top = scored[0] if scored else None
        runner_up = scored[1][0] if len(scored) > 1 else 0
        if top and top[0] >= 0.6 and top[0] - runner_up >= 0.15:
            po = top[1]
            info["inferred"] = True
            out.append(check("po", "po", "PO reference", "warn",
                             f"No PO printed on invoice. Inferred {po['po_number']} (confidence {top[0]:.0%}: "
                             f"{top[2]}/{len(inv.get('line_items') or [])} lines match, amount fits remaining balance). "
                             f"Next best candidate scored {runner_up:.0%}.", confidence=top[0]))
        else:
            out.append(check("po", "po", "PO reference", "hold",
                             "No PO on the invoice and no open PO for this vendor matches confidently. "
                             "Needs a PO or budget-owner approval as a non-PO invoice.", "procurement"))
            return None, out, info

    if inv.get("currency") and inv["currency"].upper() != po["currency"]:
        out.append(check("currency", "po", "Currency", "hold",
                         f"Invoice in {inv['currency']} but PO is in {po['currency']}.", "procurement"))

    # line level
    prior = _prior_on_po(po["po_number"], run_id)
    billed_before = {}
    for p in prior:
        for l in p["lines"]:
            billed_before[l["sku"]] = billed_before.get(l["sku"], 0) + l["qty"]
    tol = POLICY["price_tolerance_pct"]
    price_issues, qty_issues, unmatched, variances = [], [], [], []
    for ln in inv.get("line_items") or []:
        pl, how, score = _match_line(ln, po["lines"])
        row = {"description": ln.get("description"), "qty": ln.get("quantity"), "unit_price": ln.get("unit_price"),
               "amount": ln.get("amount"), "po_sku": pl["sku"] if pl else None, "matched_by": how, "score": score}
        if not pl:
            unmatched.append(ln.get("description"))
            row["status"] = "unmatched"
            info["lines"].append(row)
            continue
        q, p = ln.get("quantity") or 0, ln.get("unit_price") or 0
        var = (p - pl["unit_price"]) / pl["unit_price"] * 100 if pl["unit_price"] else 0
        prev = billed_before.get(pl["sku"], 0)
        row.update(po_qty=pl["qty"], po_price=pl["unit_price"], received=pl["qty_received"],
                   billed_before=prev, variance_pct=round(var, 2))
        status = "ok"
        if abs(var) > tol:
            price_issues.append(f"{pl['sku']} billed at {money(p)} vs PO {money(pl['unit_price'])} ({var:+.1f}%)")
            status = "price"
        elif abs(var) > 0.001:
            variances.append(f"{pl['sku']} {var:+.2f}%")
        if prev + q > pl["qty"]:
            qty_issues.append(f"{pl['sku']}: {prev:g} already billed + {q:g} now = {prev + q:g}, but only {pl['qty']:g} ordered")
            status = "over-billed"
        elif prev + q > pl["qty_received"]:
            qty_issues.append(f"{pl['sku']}: billing {prev + q:g} total but only {pl['qty_received']:g} received so far")
            status = "not received"
        row["status"] = status
        info["lines"].append(row)

    if unmatched:
        out.append(check("po_lines", "po", "Lines vs PO", "hold",
                         f"{len(unmatched)} invoice line(s) are not on {po['po_number']}: {'; '.join(unmatched)}.", "procurement"))
    else:
        out.append(check("po_lines", "po", "Lines vs PO", "pass", f"Every invoice line maps to a line on {po['po_number']}."))
    if price_issues:
        out.append(check("price", "po", "Unit prices (2-way)", "hold",
                         f"Outside the {tol:g}% price tolerance: " + "; ".join(price_issues) + ".", "procurement"))
    elif variances:
        out.append(check("price", "po", "Unit prices (2-way)", "warn",
                         f"Small price differences within the {tol:g}% tolerance: " + ", ".join(variances) + ". Accepted and logged."))
    else:
        out.append(check("price", "po", "Unit prices (2-way)", "pass", "Unit prices match the PO exactly."))
    if qty_issues:
        out.append(check("qty", "po", "Quantities vs receipts (3-way)", "hold", "; ".join(qty_issues) + ".", "procurement"))
    else:
        out.append(check("qty", "po", "Quantities vs receipts (3-way)", "pass",
                         "Billed quantities are within ordered and received quantities."))

    # header level: cumulative spend against PO
    po_total = _po_total(po)
    prev_amt = round(sum(p["subtotal"] or 0 for p in prior), 2)
    this_amt = inv.get("subtotal") or round(sum(l.get("amount") or 0 for l in inv.get("line_items") or []), 2)
    limit = po_total * (1 + POLICY["po_overrun_tolerance_pct"] / 100)
    info["balance"] = {"po_total": po_total, "previously_invoiced": prev_amt, "this_invoice": this_amt,
                       "remaining_after": round(po_total - prev_amt - this_amt, 2),
                       "prior_invoices": [p["invoice_number"] for p in prior]}
    if prev_amt + this_amt > limit + 0.01:
        out.append(check("po_balance", "po", "PO balance", "hold",
                         f"{po['po_number']} is for {money(po_total)}. Already invoiced {money(prev_amt)} "
                         f"({', '.join(info['balance']['prior_invoices'])}); this invoice adds {money(this_amt)}, "
                         f"exceeding the PO by {money(prev_amt + this_amt - po_total)}.", "procurement"))
    else:
        out.append(check("po_balance", "po", "PO balance", "pass",
                         f"{money(prev_amt + this_amt)} of {money(po_total)} used after this invoice "
                         f"({money(po_total - prev_amt - this_amt)} remaining)."))
    return po, out, info


# ---------------- stage 7: decision ----------------

def decide(checks: list[dict], inv: dict, vendor: dict | None, po: dict | None) -> dict:
    rejects = [c for c in checks if c["outcome"] == "reject"]
    holds = [c for c in checks if c["outcome"] == "hold"]
    warns = [c for c in checks if c["outcome"] == "warn"]
    total = inv.get("total")
    who = vendor["name"] if vendor else (inv.get("vendor_name") or "Unknown vendor")
    ref = inv.get("invoice_number") or "(no number)"

    if rejects:
        decision, queue = "REJECT", None
        headline = f"Reject {ref} from {who}: {rejects[0]['message'].split('. ')[0].rstrip('.')}."
    elif holds:
        decision = "HOLD"
        queue_keys = {c.get("queue", "ap") for c in holds}
        queue = QUEUES[next(k for k in QUEUE_PRIORITY if k in queue_keys)]
        headline = f"Hold {ref} for {queue}: {holds[0]['message'].split('.')[0]}."
    elif total and total > POLICY["auto_approve_limit"]:
        decision, queue = "HOLD", QUEUES["approver"]
        holds = [check("limit", "decision", "Auto-approval limit", "hold",
                       f"Clean invoice, but {money(total)} is above the {money(POLICY['auto_approve_limit'])} auto-approval limit.",
                       "approver")]
        checks.append(holds[0])
        headline = f"Clean match, but {money(total)} needs budget-approver sign-off."
    else:
        decision, queue = "APPROVE", None
        headline = f"Approve {ref} from {who} for {money(total)}" + (" (with notes)." if warns else ".")

    reasons = [c["message"] for c in (rejects or holds)] or ["All checks passed."]
    notes = [c["message"] for c in warns]

    actions = []
    pay_date = None
    if decision == "APPROVE" and vendor:
        terms = int(re.sub(r"\D", "", vendor["payment_terms"]) or 30)
        d = _iso(inv.get("invoice_date")) or date.today()
        due = _iso(inv.get("due_date")) or d + timedelta(days=terms)
        pay_date = due.isoformat()
        actions = [f"Post to ledger against {po['po_number'] if po else 'n/a'}.",
                   f"Schedule {money(total)} for {pay_date} ({vendor['payment_terms']}) to account on file ending {vendor['bank_account'][-4:]}."]
    elif decision == "HOLD":
        actions = [f"Assign to {queue}."] + [f"Resolve: {c['label']}" for c in holds]
    else:
        actions = ["Do not post. Return to vendor with the reason below."]

    email = None
    if decision == "REJECT" or any(c.get("queue") == "ap" and c["id"] in ("dup_fuzzy",) for c in holds):
        email = _vendor_email(inv, vendor, rejects or holds)
    internal = None
    if decision == "HOLD":
        internal = _internal_note(inv, vendor, po, holds, queue)

    return {"decision": decision, "queue": queue, "headline": headline, "reasons": reasons, "notes": notes,
            "next_actions": actions, "payment_date": pay_date, "vendor_email": email, "internal_note": internal}


def _vendor_email(inv, vendor, issues):
    to = (vendor or {}).get("remit_email") or inv.get("remit_email") or "vendor"
    name = (vendor or {}).get("name") or inv.get("vendor_name") or "there"
    bullet = "\n".join(f"  - {c['message']}" for c in issues)
    dup = any(c["id"].startswith("dup") for c in issues)
    ask = ("No action is needed if this was a reminder; the original has already been processed."
           if dup else "Please send a corrected invoice so we can process payment without delay.")
    return {
        "to": to,
        "subject": f"Invoice {inv.get('invoice_number') or '(no number)'}: action needed",
        "body": f"Hello {name} team,\n\nWe could not process invoice {inv.get('invoice_number') or '(no number)'} "
                f"for {money(inv.get('total'))} for the following reason(s):\n{bullet}\n\n{ask}\n\n"
                "Thank you,\nAccounts Payable, Northwind Manufacturing",
    }


def _internal_note(inv, vendor, po, holds, queue):
    lines = [f"{queue}: please review invoice {inv.get('invoice_number')} "
             f"({(vendor or {}).get('name') or inv.get('vendor_name')}, {money(inv.get('total'))}"
             f"{', ' + po['po_number'] if po else ''})."]
    lines += [f"- {c['label']}: {c['message']}" for c in holds]
    if any(c.get("severity") == "critical" for c in holds):
        lines.append("Do NOT contact the vendor using details on the invoice. Use the phone number in the vendor master.")
    return "\n".join(lines)
