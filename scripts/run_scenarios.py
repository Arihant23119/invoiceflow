"""Regression check: run every sample through the pipeline against a fresh database.

    python scripts/run_scenarios.py            # LLM extraction if ANTHROPIC_API_KEY is set, else rule-based
    python scripts/run_scenarios.py --rules    # force the rule-based extractor

Uses a throwaway data directory, so it never touches the app's real run history.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="invoiceflow-test-")
os.environ["STAGE_DELAY"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, pipeline  # noqa: E402

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
EXPECTED = {
    "01_happy_path_apex.pdf": "APPROVE",
    "02_no_po_reference_cascade.pdf": "APPROVE",
    "03_split_po_overbilling_brightline.pdf": "HOLD",
    "04_disguised_duplicate_apex.pdf": "REJECT",
    "05_bank_change_delta.pdf": "HOLD",
    "06_scanned_cascade.pdf": "APPROVE",  # HOLD (manual keying) without the LLM
    "07_math_error_unknown_fields.pdf": "REJECT",
    "01_happy_path_apex.pdf#again": "REJECT",  # same file twice -> duplicate
}


def main():
    mode = "rules" if "--rules" in sys.argv else None
    db.init(reset=True)
    failures = 0
    for i, (name, want) in enumerate(EXPECTED.items()):
        fname = name.split("#")[0]
        run_id = f"t{i}"
        data = (SAMPLES / fname).read_bytes()
        db.create_run(run_id, fname, pipeline.file_hash(data))
        pipeline.run(run_id, data, fname, mode)
        r = db.get_run(run_id)
        got = r["decision"] or r["status"]
        if got != want and not (fname.startswith("06") and r["extraction_mode"] == "rules" and got == "HOLD"):
            failures += 1
            flag = "FAIL"
        else:
            flag = "ok  "
        print(f"{flag} {name:44s} {got:8s} [{r['extraction_mode']}] {r['headline']}")
        if flag == "FAIL" or "-v" in sys.argv:
            for c in (r["result"] or {}).get("checks", []):
                if c["outcome"] != "pass":
                    print(f"       {c['outcome']:6s} {c['label']}: {c['message']}")
    print(f"\n{len(EXPECTED) - failures}/{len(EXPECTED)} scenarios behaved as expected")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
