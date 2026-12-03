"""Reference data the AP process checks invoices against.

Everything here is fictional. It stands in for what would normally live in an
ERP: the approved vendor master, open purchase orders (with goods-receipt
quantities for 3-way matching) and the ledger of invoices already processed.
"""

BUYER = {
    "name": "Northwind Manufacturing Ltd.",
    "address": "400 Harbor Blvd, Oakland, CA 94607",
}

VENDORS = [
    {
        "vendor_id": "V001",
        "name": "Apex Office Supplies Inc.",
        "aliases": ["Apex Office Supplies", "Apex Office", "AOS"],
        "status": "active",
        "tax_id": "94-3318820",
        "bank_name": "First Republic Commerce Bank",
        "bank_account": "000182004821",
        "routing": "021000089",
        "remit_email": "billing@apexoffice.example",
        "phone_on_file": "+1 (510) 555-0142",
        "payment_terms": "Net 30",
    },
    {
        "vendor_id": "V002",
        "name": "Brightline IT Solutions LLC",
        "aliases": ["Brightline IT", "Brightline IT Solutions", "Brightline"],
        "status": "active",
        "tax_id": "82-1149073",
        "bank_name": "Pacific Western Bank",
        "bank_account": "4410097734",
        "routing": "121000358",
        "remit_email": "ar@brightline-it.example",
        "phone_on_file": "+1 (415) 555-0188",
        "payment_terms": "Net 45",
    },
    {
        "vendor_id": "V003",
        "name": "Cascade Industrial Parts Co.",
        "aliases": ["Cascade Industrial", "Cascade Industrial Parts", "Cascade Parts"],
        "status": "active",
        "tax_id": "91-2287765",
        "bank_name": "Columbia Trust Bank",
        "bank_account": "7730021190",
        "routing": "123006800",
        "remit_email": "invoices@cascadeparts.example",
        "phone_on_file": "+1 (503) 555-0110",
        "payment_terms": "Net 30",
    },
    {
        "vendor_id": "V004",
        "name": "Delta Logistics Partners",
        "aliases": ["Delta Logistics", "Delta Logistics Partners LLC"],
        "status": "active",
        "tax_id": "75-3301948",
        "bank_name": "Lone Star National Bank",
        "bank_account": "3008815562",
        "routing": "111000025",
        "remit_email": "billing@deltalogistics.example",
        "phone_on_file": "+1 (214) 555-0167",
        "payment_terms": "Net 15",
    },
    {
        "vendor_id": "V005",
        "name": "Evergreen Facilities Services",
        "aliases": ["Evergreen Facilities"],
        "status": "blocked",
        "block_reason": "W-9 expired and insurance certificate lapsed (2026-09-30)",
        "tax_id": "68-0094421",
        "bank_name": "Golden State Bank",
        "bank_account": "5500123377",
        "routing": "122000247",
        "remit_email": "ar@evergreenfs.example",
        "phone_on_file": "+1 (916) 555-0139",
        "payment_terms": "Net 30",
    },
]

# qty_received = goods receipt (GRN) quantity, used for the 3-way match.
PURCHASE_ORDERS = [
    {
        "po_number": "PO-2026-1001",
        "vendor_id": "V001",
        "issued": "2026-10-28",
        "currency": "USD",
        "status": "open",
        "requester": "Facilities - M. Chen",
        "lines": [
            {"sku": "PAP-A4-500", "description": "Copy paper A4, 80gsm, 500 sheets x 5 reams (box)", "qty": 200, "unit_price": 42.50, "qty_received": 200},
            {"sku": "TON-58A", "description": "Toner cartridge HP 58A black", "qty": 40, "unit_price": 89.00, "qty_received": 40},
            {"sku": "CHR-ERG-02", "description": "Ergonomic office chair, mesh back", "qty": 10, "unit_price": 245.00, "qty_received": 10},
        ],
    },
    {
        "po_number": "PO-2026-1002",
        "vendor_id": "V002",
        "issued": "2026-10-15",
        "currency": "USD",
        "status": "open",
        "requester": "IT - R. Okafor",
        "lines": [
            {"sku": "LAP-5450", "description": "Dell Latitude 5450 laptop, 16GB/512GB", "qty": 25, "unit_price": 1480.00, "qty_received": 25},
            {"sku": "DCK-WD19", "description": "Dell WD19S USB-C docking station", "qty": 25, "unit_price": 210.00, "qty_received": 25},
            {"sku": "SVC-IMG", "description": "Imaging & asset tagging service (per device)", "qty": 25, "unit_price": 30.00, "qty_received": 25},
        ],
    },
    {
        "po_number": "PO-2026-1003",
        "vendor_id": "V003",
        "issued": "2026-11-02",
        "currency": "USD",
        "status": "open",
        "requester": "Plant Maintenance - J. Alvarez",
        "lines": [
            {"sku": "BRG-6204", "description": "Deep groove ball bearing 6204-2RS", "qty": 500, "unit_price": 4.80, "qty_received": 500},
            {"sku": "HYD-075", "description": "Hydraulic hose assembly 3/4in x 2m", "qty": 60, "unit_price": 38.50, "qty_received": 60},
            {"sku": "BLT-A42", "description": "V-belt A42 classical section", "qty": 200, "unit_price": 6.25, "qty_received": 200},
        ],
    },
    {
        "po_number": "PO-2026-1004",
        "vendor_id": "V004",
        "issued": "2026-11-05",
        "currency": "USD",
        "status": "open",
        "requester": "Supply Chain - P. Novak",
        "lines": [
            {"sku": "FRT-FTL", "description": "Full truckload freight Oakland, CA to Dallas, TX", "qty": 6, "unit_price": 2150.00, "qty_received": 6},
            {"sku": "FRT-DET", "description": "Detention / liftgate accessorial", "qty": 4, "unit_price": 175.00, "qty_received": 4},
        ],
    },
    {
        "po_number": "PO-2026-1005",
        "vendor_id": "V001",
        "issued": "2026-10-20",
        "currency": "USD",
        "status": "open",
        "requester": "Admin - L. Patel",
        "lines": [
            {"sku": "WTB-48", "description": "Mobile whiteboard 48x36in", "qty": 5, "unit_price": 389.00, "qty_received": 5},
            {"sku": "MRK-SET", "description": "Dry-erase marker set (12 colours)", "qty": 40, "unit_price": 12.50, "qty_received": 40},
            {"sku": "PRJ-SCR", "description": "Pull-down projector screen 100in", "qty": 2, "unit_price": 410.00, "qty_received": 2},
        ],
    },
    {
        "po_number": "PO-2026-1006",
        "vendor_id": "V003",
        "issued": "2026-11-10",
        "currency": "USD",
        "status": "open",
        "requester": "Plant Maintenance - J. Alvarez",
        "lines": [
            {"sku": "MTR-2HP", "description": "Electric motor 2HP 3-phase TEFC", "qty": 8, "unit_price": 1150.00, "qty_received": 8},
            {"sku": "CPL-JAW", "description": "Jaw coupling L-100 with spider", "qty": 16, "unit_price": 48.00, "qty_received": 16},
            {"sku": "GRS-EP2", "description": "EP2 lithium grease cartridge 400g", "qty": 120, "unit_price": 7.20, "qty_received": 96},
        ],
    },
]

# Invoices already in the system before the demo starts.
LEDGER = [
    {
        "vendor_id": "V002",
        "invoice_number": "BIT-INV-7781",
        "invoice_date": "2026-11-12",
        "po_number": "PO-2026-1002",
        "subtotal": 25350.00,
        "total": 27441.38,
        "status": "paid",
        "lines": [
            {"sku": "LAP-5450", "qty": 15, "unit_price": 1480.00},
            {"sku": "DCK-WD19", "qty": 15, "unit_price": 210.00},
        ],
    },
    {
        "vendor_id": "V001",
        "invoice_number": "INV-AOS-20877",
        "invoice_date": "2026-11-04",
        "po_number": "PO-2026-1005",
        "subtotal": 3265.00,
        "total": 3534.36,
        "status": "paid",
        "lines": [
            {"sku": "WTB-48", "qty": 5, "unit_price": 389.00},
            {"sku": "MRK-SET", "qty": 40, "unit_price": 12.50},
            {"sku": "PRJ-SCR", "qty": 2, "unit_price": 410.00},
        ],
    },
]

POLICY = {
    "price_tolerance_pct": 2.0,       # unit price may differ from PO by up to 2%
    "po_overrun_tolerance_pct": 2.0,  # cumulative invoiced may exceed PO by up to 2%
    "math_tolerance": 0.05,           # rounding slack in dollars
    "max_invoice_age_days": 120,
    "max_tax_rate_pct": 15.0,
    "low_confidence_threshold": 0.6,
    "auto_approve_limit": 50000.00,   # above this, a human signs off even if clean
}
