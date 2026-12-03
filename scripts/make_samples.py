"""Generate the demo invoice PDFs in ./samples.

Three deliberately different vendor layouts, plus one invoice rendered as a
noisy, slightly rotated image to mimic a phone scan of paper.
Run: python scripts/make_samples.py
"""
import io
import random
from pathlib import Path

import fitz
from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parent.parent / "samples"
OUT.mkdir(exist_ok=True)
W, H = LETTER
BILL_TO = ["Northwind Manufacturing Ltd.", "Attn: Accounts Payable", "400 Harbor Blvd", "Oakland, CA 94607"]


def m(x):
    return f"${x:,.2f}"


def totals(lines, tax_rate=0.0825, shipping=0.0, total_override=None):
    sub = round(sum(q * p for _, _, q, p in lines), 2)
    tax = round(sub * tax_rate + 1e-9, 2)
    total = round(sub + tax + shipping, 2) if total_override is None else total_override
    return sub, tax, total


# ---------------------------------------------------------------- layout A
def layout_classic(path, v, inv):
    """Apex style: logo bar, two-column header, SKU column, bank block bottom-left."""
    c = canvas.Canvas(str(path), pagesize=LETTER)
    c.setFillColor(colors.HexColor("#1f3a5f"))
    c.rect(0, H - 90, W, 90, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 20)
    c.drawString(40, H - 50, v["name"])
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 68, v["address"])
    c.setFont("Helvetica-Bold", 26)
    c.drawRightString(W - 40, H - 55, "INVOICE")
    if inv.get("banner"):
        c.setFillColor(colors.HexColor("#c0392b"))
        c.setFont("Helvetica-Bold", 13)
        c.drawCentredString(W / 2, H - 112, inv["banner"])

    c.setFillColor(colors.black)
    y = H - 140
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, "BILL TO")
    c.setFont("Helvetica", 10)
    for i, ln in enumerate(BILL_TO):
        c.drawString(40, y - 14 - i * 13, ln)
    meta = [("Invoice No.:", inv["number"]), ("Invoice Date:", inv["date"]), ("Due Date:", inv["due"]),
            ("PO Number:", inv.get("po", "")), ("Terms:", inv.get("terms", "Net 30"))]
    for i, (k, val) in enumerate(meta):
        c.setFont("Helvetica-Bold", 10)
        c.drawString(360, y - i * 15, k)
        c.setFont("Helvetica", 10)
        c.drawString(450, y - i * 15, val)

    y = H - 250
    c.setFillColor(colors.HexColor("#e8eef5"))
    c.rect(36, y - 6, W - 72, 20, fill=1, stroke=0)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 9)
    for x, t in [(42, "SKU"), (120, "Description"), (400, "Qty"), (460, "Unit Price"), (535, "Amount")]:
        c.drawString(x, y, t) if t not in ("Qty", "Unit Price", "Amount") else c.drawRightString(x + 30, y, t)
    c.setFont("Helvetica", 9)
    for sku, desc, q, p in inv["lines"]:
        y -= 20
        c.drawString(42, y, sku)
        c.drawString(120, y, desc)
        c.drawRightString(430, y, f"{q:g}")
        c.drawRightString(490, y, f"{p:,.2f}")
        c.drawRightString(565, y, f"{q * p:,.2f}")
        c.setStrokeColor(colors.HexColor("#dddddd"))
        c.line(36, y - 6, W - 36, y - 6)

    sub, tax, total = inv["sub"], inv["tax"], inv["total"]
    y -= 40
    for k, val in [("Subtotal", m(sub)), ("Sales Tax (8.25%)", m(tax)), ("Total Due (USD)", m(total))]:
        c.setFont("Helvetica-Bold" if "Total" in k else "Helvetica", 10)
        c.drawString(400, y, k)
        c.drawRightString(565, y, val)
        y -= 16

    by = 150
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, by, "REMIT TO")
    c.setFont("Helvetica", 9)
    for i, ln in enumerate(inv["remit"]):
        c.drawString(40, by - 13 - i * 12, ln)
    c.setFont("Helvetica-Oblique", 8)
    c.setFillColor(colors.grey)
    c.drawCentredString(W / 2, 40, f"Thank you for your business. Questions: {v['email']}")
    c.save()


# ---------------------------------------------------------------- layout B
def layout_industrial(path, v, inv):
    """Cascade style: plain, left-aligned, no SKU column, textual dates, 'Amount Due'."""
    c = canvas.Canvas(str(path), pagesize=LETTER)
    c.setFont("Times-Bold", 22)
    c.drawString(50, H - 60, v["name"].upper())
    c.setFont("Times-Roman", 10)
    c.drawString(50, H - 76, v["address"])
    c.drawString(50, H - 89, f"Tel {v['phone']}  ·  {v['email']}")
    c.setLineWidth(2)
    c.line(50, H - 100, W - 50, H - 100)

    c.setFont("Times-Bold", 16)
    c.drawString(50, H - 130, "Tax Invoice")
    c.setFont("Times-Roman", 11)
    rows = [f"Invoice Number: {inv['number']}" if inv["number"] else "Invoice Number:",
            f"Date of Issue: {inv['date']}", f"Payment Due: {inv['due']}", f"Customer No.: NW-1180"]
    if inv.get("po"):
        rows.append(f"Purchase Order: {inv['po']}")
    else:
        rows.append(f"Your Ref: {inv.get('ref', 'J. Alvarez')}")
    for i, r in enumerate(rows):
        c.drawString(330, H - 130 - i * 15, r)
    c.setFont("Times-Bold", 10)
    c.drawString(50, H - 150, "Sold To:")
    c.setFont("Times-Roman", 10)
    for i, ln in enumerate(BILL_TO):
        c.drawString(50, H - 164 - i * 13, ln)

    y = H - 260
    c.setFont("Times-Bold", 10)
    c.drawString(50, y, "Item")
    c.drawRightString(400, y, "Quantity")
    c.drawRightString(480, y, "Rate")
    c.drawRightString(560, y, "Line Total")
    c.setLineWidth(0.7)
    c.line(50, y - 5, W - 50, y - 5)
    c.setFont("Times-Roman", 10)
    for _, desc, q, p in inv["lines"]:
        y -= 18
        c.drawString(50, y, desc)
        c.drawRightString(400, y, f"{q:g}")
        c.drawRightString(480, y, f"{p:,.2f}")
        c.drawRightString(560, y, f"{q * p:,.2f}")
    c.line(50, y - 8, W - 50, y - 8)
    y -= 30
    rows = [("Subtotal", inv["sub"])]
    if inv.get("shipping"):
        rows.append(("Freight charge", inv["shipping"]))
    rows += [("Sales tax 8.25%", inv["tax"]), ("Amount Due", inv["total"])]
    for k, val in rows:
        c.setFont("Times-Bold" if k == "Amount Due" else "Times-Roman", 11)
        c.drawString(380, y, k)
        c.drawRightString(560, y, m(val))
        y -= 16
    c.setFont("Times-Italic", 9)
    c.drawString(50, 90, "Payment by ACH to the account on file. Late payments subject to 1.5% monthly charge.")
    if inv.get("footer"):
        c.drawString(50, 76, inv["footer"])
    c.save()


# ---------------------------------------------------------------- layout C
def layout_modern(path, v, inv):
    """Brightline/Delta style: sidebar accent, MM/DD/YYYY dates, 'Invoice #', notice box."""
    c = canvas.Canvas(str(path), pagesize=LETTER)
    c.setFillColor(colors.HexColor(inv.get("accent", "#0f766e")))
    c.rect(0, 0, 14, H, fill=1, stroke=0)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(40, H - 55, v["name"])
    c.setFont("Helvetica", 9)
    c.drawString(40, H - 70, v["address"])
    c.drawString(40, H - 82, v["email"])
    c.setFont("Helvetica", 28)
    c.setFillColor(colors.HexColor("#555555"))
    c.drawRightString(W - 40, H - 60, "Invoice")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 10)
    meta = [f"Invoice # {inv['number']}", f"Date: {inv['date']}", f"Due: {inv['due']}", f"P.O. # {inv['po']}"]
    for i, r in enumerate(meta):
        c.drawRightString(W - 40, H - 85 - i * 14, r)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, H - 120, "BILLED TO")
    c.setFont("Helvetica", 10)
    for i, ln in enumerate(BILL_TO):
        c.drawString(40, H - 134 - i * 13, ln)
    if inv.get("memo"):
        c.setFont("Helvetica-Oblique", 9)
        c.drawString(40, H - 200, inv["memo"])

    y = H - 240
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, y, "SKU")
    c.drawString(110, y, "Description")
    c.drawRightString(420, y, "Qty")
    c.drawRightString(490, y, "Unit")
    c.drawRightString(570, y, "Amount")
    c.setFont("Helvetica", 9)
    for sku, desc, q, p in inv["lines"]:
        y -= 18
        c.drawString(40, y, sku)
        c.drawString(110, y, desc)
        c.drawRightString(420, y, f"{q:g}")
        c.drawRightString(490, y, f"{p:,.2f}")
        c.drawRightString(570, y, f"{q * p:,.2f}")
    y -= 34
    rows = [("Subtotal", inv["sub"])]
    if inv["tax"]:
        rows.append(("Tax (8.25%)", inv["tax"]))
    rows.append(("Balance Due", inv["total"]))
    for k, val in rows:
        c.setFont("Helvetica-Bold" if k == "Balance Due" else "Helvetica", 10)
        c.drawString(420, y, k)
        c.drawRightString(570, y, m(val))
        y -= 16

    if inv.get("notice"):
        c.setStrokeColor(colors.HexColor("#b45309"))
        c.setFillColor(colors.HexColor("#fff7ed"))
        c.rect(40, 175, W - 80, 52, fill=1, stroke=1)
        c.setFillColor(colors.HexColor("#7c2d12"))
        c.setFont("Helvetica-Bold", 10)
        c.drawString(50, 210, "IMPORTANT NOTICE")
        c.setFont("Helvetica", 9)
        for i, ln in enumerate(inv["notice"]):
            c.drawString(50, 196 - i * 12, ln)
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 9)
    c.drawString(40, 150, "PAYMENT DETAILS (ACH)")
    c.setFont("Helvetica", 9)
    for i, ln in enumerate(inv["remit"]):
        c.drawString(40, 136 - i * 12, ln)
    c.save()


def scanify(src: Path, dst: Path, seed=7):
    """Rasterise, rotate, blur and add noise, then wrap the image in a PDF with no text layer."""
    random.seed(seed)
    pix = fitz.open(src)[0].get_pixmap(dpi=110)
    img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")
    img = img.rotate(-1.3, expand=True, fillcolor=245, resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(0.6))
    px = img.load()
    w, h = img.size
    for _ in range(w * h // 60):
        x, y = random.randrange(w), random.randrange(h)
        px[x, y] = max(0, px[x, y] - random.randint(40, 120))
    img = img.point(lambda p: int(p * 0.93 + 8))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=55)
    doc = fitz.open()
    page = doc.new_page(width=W, height=H)
    page.insert_image(page.rect, stream=buf.getvalue())
    doc.save(dst)


APEX = {"name": "Apex Office Supplies Inc.", "address": "1250 Industrial Way, San Leandro, CA 94577",
        "email": "billing@apexoffice.example", "phone": "+1 (510) 555-0142"}
CASCADE = {"name": "Cascade Industrial Parts Co.", "address": "88 Riverside Ave, Portland, OR 97211",
           "email": "invoices@cascadeparts.example", "phone": "+1 (503) 555-0110"}
BRIGHT = {"name": "Brightline IT Solutions LLC", "address": "455 Market St, Suite 900, San Francisco, CA 94105",
          "email": "ar@brightline-it.example", "phone": "+1 (415) 555-0188"}
DELTA = {"name": "Delta Logistics Partners", "address": "7020 Commerce Pkwy, Dallas, TX 75247",
         "email": "billing@deltalogistics.example", "phone": "+1 (214) 555-0167"}


def build():
    # 01 happy path
    lines = [("PAP-A4-500", "Copy paper A4, 80gsm (box of 5 reams)", 200, 42.50),
             ("TON-58A", "Toner cartridge HP 58A black", 40, 89.00),
             ("CHR-ERG-02", "Ergonomic office chair, mesh back", 10, 245.00)]
    sub, tax, total = totals(lines)
    layout_classic(OUT / "01_happy_path_apex.pdf", APEX, {
        "number": "INV-AOS-20931", "date": "2026-11-26", "due": "2026-12-26", "po": "PO-2026-1001",
        "lines": lines, "sub": sub, "tax": tax, "total": total,
        "remit": ["First Republic Commerce Bank", "Account: 000182004821", "Routing (ABA): 021000089"]})

    # 02 no PO reference, reworded descriptions, +1% price on bearings, freight line
    lines = [("", "Ball bearing 6204-2RS, deep groove", 500, 4.85),
             ("", "Hydraulic hose assy 3/4in x 2m", 60, 38.50),
             ("", "Classical V-belt A42", 200, 6.25)]
    sub, tax, _ = totals(lines)
    ship = 85.00
    layout_industrial(OUT / "02_no_po_reference_cascade.pdf", CASCADE, {
        "number": "CIP-55213", "date": "Nov 24, 2026", "due": "Dec 24, 2026", "ref": "J. Alvarez (plant maint.)",
        "lines": lines, "sub": sub, "tax": tax, "shipping": ship, "total": round(sub + tax + ship, 2)})

    # 03 second invoice on a part-billed PO; laptops push past ordered qty
    lines = [("LAP-5450", "Dell Latitude 5450 laptop 16GB/512GB", 15, 1480.00),
             ("DCK-WD19", "Dell WD19S USB-C dock", 10, 210.00),
             ("SVC-IMG", "Imaging & asset tagging (per device)", 25, 30.00)]
    sub, tax, total = totals(lines)
    layout_modern(OUT / "03_split_po_overbilling_brightline.pdf", BRIGHT, {
        "number": "BIT-INV-7829", "date": "11/27/2026", "due": "01/11/2027", "po": "PO-2026-1002",
        "memo": "Shipment 2 of 2 - remaining devices for Q4 refresh", "lines": lines, "sub": sub, "tax": tax,
        "total": total, "accent": "#1d4ed8",
        "remit": ["Pacific Western Bank", "Account: 4410097734", "Routing: 121000358"]})

    # 04 disguised duplicate of INV-AOS-20877 (already paid in ledger)
    lines = [("WTB-48", "Mobile whiteboard 48x36in", 5, 389.00),
             ("MRK-SET", "Dry-erase marker set (12 colours)", 40, 12.50),
             ("PRJ-SCR", "Pull-down projector screen 100in", 2, 410.00)]
    sub, tax, total = totals(lines)
    layout_classic(OUT / "04_disguised_duplicate_apex.pdf", APEX, {
        "number": "AOS/020877", "date": "2026-11-28", "due": "2026-12-05", "po": "PO-2026-1005",
        "banner": "SECOND NOTICE - PAYMENT REMINDER", "lines": lines, "sub": sub, "tax": tax, "total": total,
        "remit": ["First Republic Commerce Bank", "Account: 000182004821", "Routing (ABA): 021000089"]})

    # 05 perfect match, new bank details + look-alike email domain
    lines = [("FRT-FTL", "Full truckload Oakland, CA to Dallas, TX", 6, 2150.00),
             ("FRT-DET", "Detention / liftgate accessorial", 4, 175.00)]
    sub = round(sum(q * p for _, _, q, p in lines), 2)
    layout_modern(OUT / "05_bank_change_delta.pdf", DELTA, {
        "number": "DLP-2026-0457", "date": "11/25/2026", "due": "12/10/2026", "po": "PO-2026-1004",
        "lines": lines, "sub": sub, "tax": 0, "total": sub, "accent": "#b45309",
        "notice": ["We have changed banks. Please update your records and remit all payments to the",
                   "new account below effective immediately. Direct questions to accounts@deltalogistics-pay.example"],
        "remit": ["Horizon Digital Bank", "Account: 9910049934", "Routing: 026009593",
                  "Remittance advice: accounts@deltalogistics-pay.example"]})

    # 06 scanned invoice against PO-2026-1006
    lines = [("", "Electric motor 2HP 3-phase TEFC", 8, 1150.00),
             ("", "Jaw coupling L-100 w/ spider", 16, 48.00),
             ("", "EP2 lithium grease cartridge 400g", 96, 7.20)]
    sub, tax, total = totals(lines)
    tmp = OUT / "_tmp_scan.pdf"
    layout_industrial(tmp, CASCADE, {
        "number": "CIP-55240", "date": "Nov 28, 2026", "due": "Dec 28, 2026", "po": "PO-2026-1006",
        "lines": lines, "sub": sub, "tax": tax, "total": total})
    scanify(tmp, OUT / "06_scanned_cascade.pdf")
    tmp.unlink()

    # 07 missing invoice number + total that doesn't reconcile
    lines = [("", "Electric motor 2HP 3-phase TEFC", 2, 1150.00),
             ("", "Jaw coupling L-100 w/ spider", 4, 48.00)]
    sub, tax, _ = totals(lines)
    layout_industrial(OUT / "07_math_error_unknown_fields.pdf", CASCADE, {
        "number": "", "date": "Nov 29, 2026", "due": "Dec 29, 2026", "po": "PO-2026-1006",
        "lines": lines, "sub": sub, "tax": tax, "total": round(sub + tax + 100, 2)})
    print("Wrote", sorted(p.name for p in OUT.glob("*.pdf")))


if __name__ == "__main__":
    build()
