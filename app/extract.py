"""Stage 1-2: look at the PDF, then turn it into structured invoice data.

Primary path: an LLM reads the PDF directly (text layer *and* page images, so
scanned invoices work) and returns JSON constrained to INVOICE_SCHEMA.
Fallback path: a deterministic parser over the PDF text layer. It only handles
digital PDFs, which is exactly the point: when it cannot read something the
pipeline routes the invoice to a human instead of guessing.
"""
import base64
import json
import os
import re
from datetime import datetime

import fitz  # PyMuPDF

from . import db

MODEL = os.environ.get("LLM_MODEL", "claude-opus-5-5")

_NUM = {"type": "number"}
_STR = {"type": "string"}


def _nullable(t: dict) -> dict:
    return {"anyOf": [t, {"type": "null"}]}


INVOICE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "vendor_name", "vendor_address", "invoice_number", "invoice_date", "due_date", "po_number",
        "currency", "bill_to", "line_items", "subtotal", "tax_amount", "shipping_amount",
        "discount_amount", "total", "bank", "remit_email", "notes", "confidence", "extraction_warnings",
    ],
    "properties": {
        "vendor_name": _nullable(_STR),
        "vendor_address": _nullable(_STR),
        "invoice_number": _nullable(_STR),
        "invoice_date": _nullable(_STR),
        "due_date": _nullable(_STR),
        "po_number": _nullable(_STR),
        "currency": _nullable(_STR),
        "bill_to": _nullable(_STR),
        "line_items": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["description", "sku", "quantity", "unit_price", "amount"],
                "properties": {
                    "description": _STR,
                    "sku": _nullable(_STR),
                    "quantity": _nullable(_NUM),
                    "unit_price": _nullable(_NUM),
                    "amount": _nullable(_NUM),
                },
            },
        },
        "subtotal": _nullable(_NUM),
        "tax_amount": _nullable(_NUM),
        "shipping_amount": _nullable(_NUM),
        "discount_amount": _nullable(_NUM),
        "total": _nullable(_NUM),
        "bank": {
            "type": "object",
            "additionalProperties": False,
            "required": ["bank_name", "account_number", "routing_number"],
            "properties": {
                "bank_name": _nullable(_STR),
                "account_number": _nullable(_STR),
                "routing_number": _nullable(_STR),
            },
        },
        "remit_email": _nullable(_STR),
        "notes": _nullable(_STR),
        "confidence": {
            "type": "object",
            "additionalProperties": False,
            "required": ["vendor_name", "invoice_number", "invoice_date", "po_number", "total", "line_items"],
            "properties": {k: _NUM for k in
                           ["vendor_name", "invoice_number", "invoice_date", "po_number", "total", "line_items"]},
        },
        "extraction_warnings": {"type": "array", "items": _STR},
    },
}

SYSTEM_PROMPT = """You are the data-capture step of an accounts-payable pipeline. You read one vendor \
invoice and return its contents as JSON. A separate rules engine makes every payment decision, so your \
only job is faithful transcription.

Rules:
- Copy values exactly as printed. If a field is not on the document, return null. Never infer or invent \
a value; a null is far more useful downstream than a plausible guess.
- po_number: only a purchase-order reference that is printed on the invoice. Do not derive one.
- Dates: convert to YYYY-MM-DD. If the day/month order is ambiguous, use the vendor's country \
convention and add a warning.
- Amounts: plain numbers without currency symbols or thousands separators. currency: ISO code (USD, EUR...).
- line_items: one entry per billed line as printed. If lines are bundled into a single lump sum, return \
that one line and add a warning.
- If tax looks embedded in line prices rather than shown separately, say so in extraction_warnings.
- bank: the remit-to / payment details printed on the invoice, if any.
- notes: copy verbatim any free text that affects payment, such as changed bank details, "second \
notice", "duplicate", "credit memo", or a request to pay a different account.
- confidence: 0 to 1 for each listed field, reflecting how legible and unambiguous it was (use 0 when null).
- extraction_warnings: short notes on anything unclear, damaged, handwritten or inconsistent."""


# ---------------- stage 1: intake probe ----------------

def probe(pdf_bytes: bytes) -> dict:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    text = "".join(p.get_text() for p in doc)
    images = sum(len(p.get_images()) for p in doc)
    chars = len(text.strip())
    return {
        "pages": len(doc),
        "text_chars": chars,
        "images": images,
        "kind": "digital" if chars > 80 else "scanned",
    }


# ---------------- stage 2a: LLM extraction ----------------

def llm_available() -> bool:
    if os.environ.get("DISABLE_LLM") == "1":
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def llm_extract(pdf_bytes: bytes) -> tuple[dict, dict]:
    import anthropic

    client = anthropic.Anthropic()
    b64 = base64.standard_b64encode(pdf_bytes).decode()
    messages = [{
        "role": "user",
        "content": [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": b64}},
            {"type": "text", "text": "Extract this invoice."},
        ],
    }]
    output_config = {"effort": "medium", "format": {"type": "json_schema", "schema": INVOICE_SCHEMA}}

    try:
        # Server-side fallback: if the primary model declines, the API retries on a fallback model.
        resp = client.beta.messages.create(
            model=MODEL, max_tokens=16000, system=SYSTEM_PROMPT, messages=messages,
            output_config=output_config,
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
        )
    except anthropic.BadRequestError:
        # Older accounts/regions may not accept the fallback beta: retry as a plain request.
        resp = client.messages.create(
            model=MODEL, max_tokens=16000, system=SYSTEM_PROMPT, messages=messages,
            output_config=output_config,
        )

    if resp.stop_reason == "refusal":
        raise RuntimeError("Model declined to process this document")
    if resp.stop_reason == "max_tokens":
        raise RuntimeError("Extraction output was truncated")
    text = next(b.text for b in resp.content if b.type == "text")
    data = json.loads(text)
    meta = {
        "model": resp.model,
        "input_tokens": resp.usage.input_tokens,
        "output_tokens": resp.usage.output_tokens,
    }
    return data, meta


# ---------------- stage 2b: rule-based fallback ----------------

_MONEY = r"\$?\s?(-?[\d,]+\.\d{2})"


def _lines(pdf_bytes: bytes) -> list[str]:
    """Rebuild visual lines from word boxes (cells on one baseline become one line)."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    out = []
    for page in doc:
        rows: dict[int, list] = {}
        for x0, y0, x1, y1, word, *_ in page.get_text("words"):
            key = round(y1 / 3)
            rows.setdefault(key, []).append((x0, word))
        for key in sorted(rows):
            out.append(" ".join(w for _, w in sorted(rows[key])))
    return out


def _money(s: str | None) -> float | None:
    if s is None:
        return None
    return float(s.replace(",", "").replace("$", "").strip())


_DATE_FORMATS = ["%Y-%m-%d", "%m/%d/%Y", "%d %b %Y", "%b %d, %Y", "%B %d, %Y", "%d %B %Y", "%b %d %Y"]


def parse_date(s: str | None) -> str | None:
    if not s:
        return None
    s = s.strip().rstrip(".,")
    for f in _DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date().isoformat()
        except ValueError:
            continue
    return None


_DATE_RE = r"(\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|[A-Z][a-z]{2,8}\.? \d{1,2},? \d{4}|\d{1,2} [A-Z][a-z]{2,8} \d{4})"


def _find(pattern: str, text: str, flags=re.I) -> str | None:
    m = re.search(pattern, text, flags)
    return m.group(1).strip() if m else None


def rules_extract(pdf_bytes: bytes) -> dict:
    lines = _lines(pdf_bytes)
    text = "\n".join(lines)
    warnings: list[str] = ["Parsed by rule-based fallback. Layout-dependent; lower confidence."]

    vendor = None
    for v in db.vendors():
        for name in [v["name"], *v.get("aliases", [])]:
            if name.lower() in text.lower():
                vendor = v["name"]
                break
        if vendor:
            break
    if not vendor and lines:
        vendor = lines[0]
        warnings.append("Vendor not recognised; used first line of document.")

    inv_no = _find(r"invoice\s*(?:no\.?|number|#)[ \t]*[:#]?[ \t]*([A-Z0-9][A-Z0-9\-/]*\d[A-Z0-9\-/]*)", text)
    po = _find(r"\b(?:P\.?O\.?|purchase order)\s*(?:no\.?|number|#|ref\.?)?\s*[:#]?\s*(PO[-\s]?\d{4}[-\s]?\d{3,4})", text) \
        or _find(r"\b(PO-\d{4}-\d{3,4})\b", text)
    inv_date = parse_date(_find(r"(?:invoice\s*date|date\s*of\s*issue|issued)\s*[:]?\s*" + _DATE_RE, text))
    if not inv_date:
        inv_date = parse_date(_find(r"(?<!due )date\s*[:]?\s*" + _DATE_RE, text))
    due = parse_date(_find(r"due\s*(?:date)?\s*[:]?\s*" + _DATE_RE, text))

    def label_amount(pattern: str, last: bool = False) -> float | None:
        """Right-most amount on a line carrying the label (totals sit in the right column)."""
        hits = [ln for ln in lines if re.search(pattern, ln, re.I)]
        for ln in (reversed(hits) if last else hits):
            nums = re.findall(r"(-?\d[\d,]*\.\d{2})(?![\d%])", ln)
            if nums:
                return _money(nums[-1])
        return None

    subtotal = label_amount(r"\bsub-?\s?total\b")
    tax = label_amount(r"\b(sales\s*)?tax\b(?!\s*id)")
    shipping = label_amount(r"\b(shipping|freight charge|delivery charge|s&h)\b")
    total = label_amount(r"\b(total\s*(amount\s*)?due|amount\s*due|balance\s*due|invoice\s*total|grand\s*total)\b", last=True) \
        or label_amount(r"\btotal\b", last=True)

    item_re = re.compile(
        r"^(?:(?P<sku>[A-Z]{2,4}-[A-Z0-9]+(?:-[A-Z0-9]+)?)\s+)?(?P<desc>.*?[A-Za-z].*?)\s+"
        r"(?P<qty>\d+(?:\.\d+)?)\s+\$?(?P<unit>[\d,]+\.\d{2,3})\s+\$?(?P<amt>[\d,]+\.\d{2})$")
    items = []
    for ln in lines:
        m = item_re.match(ln.strip())
        if m and not re.search(r"total|tax|shipping|freight charge|balance", m.group("desc"), re.I):
            items.append({
                "description": m.group("desc").strip(),
                "sku": m.group("sku"),
                "quantity": float(m.group("qty")),
                "unit_price": _money(m.group("unit")),
                "amount": _money(m.group("amt")),
            })

    acct = _find(r"(?:account|acct)\s*(?:no\.?|number|#)?\s*[:#]?\s*([\dX*][\dX*\s-]{5,}\d)", text)
    routing = _find(r"(?:routing|ABA)\s*(?:no\.?|number|#)?\s*[:#]?\s*(\d{9})", text)
    bank_name = _find(r"bank\s*(?:name)?\s*:\s*([^\n]+)", text)
    email = _find(r"([\w.+-]+@[\w-]+\.[\w.]+)", text)
    notes_lines = [ln for ln in lines if re.search(r"changed|new bank|update your records|reminder|second notice|duplicate", ln, re.I)]

    found = lambda v: 0.7 if v else 0.0  # noqa: E731
    return {
        "vendor_name": vendor,
        "vendor_address": None,
        "invoice_number": inv_no,
        "invoice_date": inv_date,
        "due_date": due,
        "po_number": po.replace(" ", "-") if po else None,
        "currency": "USD" if "$" in text or "USD" in text else None,
        "bill_to": None,
        "line_items": items,
        "subtotal": subtotal,
        "tax_amount": tax,
        "shipping_amount": shipping,
        "discount_amount": None,
        "total": total,
        "bank": {"bank_name": bank_name, "account_number": acct, "routing_number": routing},
        "remit_email": email,
        "notes": " | ".join(notes_lines) or None,
        "confidence": {
            "vendor_name": found(vendor), "invoice_number": found(inv_no), "invoice_date": found(inv_date),
            "po_number": found(po), "total": found(total), "line_items": 0.7 if items else 0.0,
        },
        "extraction_warnings": warnings,
    }
