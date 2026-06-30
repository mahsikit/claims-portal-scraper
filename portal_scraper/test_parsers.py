"""
Offline parser tests — run against saved fixture HTML files.

Place your saved HTML pages in portal_scraper/fixtures/:
  fixtures/claim_list.html    → the "Pending for Payment" list page
  fixtures/claim_detail.html  → the dsp_clmheader page for caseid=6506
  fixtures/offer.html         → the offer/DV print page for caseid=6506

Then run:
  cd /Users/Syifa/Documents/the claims portal
  python portal_scraper/test_parsers.py

Known ground-truth values (from screenshots) that the parsers must reproduce:
  Claim list:   21 total rows, caseid 6506 present, claim no FA02211400026
  Claim detail: insured "alan kamarullah", repairer "Chung Service",
                vehicle_reg_no "B1120FKJ", claim_status "Pending for Payment"
  Offer:        approved_gross_amount "Rp3,465,000", wht_pph "Rp3,600",
                nett_after_wht "Rp3,461,400"
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from parsers import parse_claim_list, parse_claim_detail, parse_offer, parse_kpi_clmreg_detail, parse_document_list, is_image

FIXTURES = Path(__file__).parent / "fixtures"
PASS = "\033[32mPASS\033[0m"
FAIL = "\033[31mFAIL\033[0m"


def check(label: str, got, expected) -> bool:
    ok = str(expected).lower() in str(got).lower()
    status = PASS if ok else FAIL
    print(f"  {status}  {label}")
    if not ok:
        print(f"         expected to contain: {expected!r}")
        print(f"         got:                 {got!r}")
    return ok


def test_claim_list():
    p = FIXTURES / "claim_list.html"
    if not p.exists():
        print(f"[SKIP] claim_list.html not found in {FIXTURES}")
        return
    print("\n--- parse_claim_list ---")
    rows, total = parse_claim_list(p.read_text(encoding="utf-8"))
    check("total count == 21", total, 21)
    check("row count == 21", len(rows), 21)
    caseids = [r.get("caseid") for r in rows]
    check("caseid 6506 present", "6506" in caseids, True)
    claim_nos = " ".join(r.get("Claim No.", "") for r in rows)
    check("claim FA02211400026 present", "FA02211400026" in claim_nos, True)


def test_claim_detail():
    p = FIXTURES / "claim_detail.html"
    if not p.exists():
        print(f"[SKIP] claim_detail.html not found in {FIXTURES}")
        return
    print("\n--- parse_claim_detail ---")
    d = parse_claim_detail(p.read_text(encoding="utf-8"))
    check("insured", d.get("insured", ""), "alan kamarullah")
    check("vehicle_reg_no", d.get("vehicle_reg_no", ""), "B1120FKJ")
    check("claim_reg_status is OPEN", d.get("claim_status", ""), "OPEN")
    check("subfolder_status Pending for Payment", d.get("subfolder_status", ""), "Pending for Payment")
    check("mrm_case_id", d.get("mrm_case_id", ""), "ID6506")


def test_offer():
    p = FIXTURES / "offer.html"
    if not p.exists():
        print(f"[SKIP] offer.html not found in {FIXTURES}")
        return
    print("\n--- parse_offer ---")
    o = parse_offer(p.read_text(encoding="utf-8"))
    check("claim_no FA02211400026", o.get("claim_no", ""), "FA02211400026")
    check("approved_gross_amount 3,465,000", o.get("approved_gross_amount", ""), "3,465,000")
    check("nett_after_wht 3,461,400", o.get("nett_after_wht", ""), "3,461,400")
    check("insured ALAN KAMARULLAH", o.get("insured", ""), "ALAN KAMARULLAH")


def test_kpi_clmreg_detail():
    print("\n--- parse_kpi_clmreg_detail ---")

    # Fixture 1: Live Streaming pull (94 cases)
    p1 = FIXTURES / "kpi_clmreg_livestream.xls"
    if not p1.exists():
        print(f"  [SKIP] {p1.name} not found")
    else:
        rows, total = parse_kpi_clmreg_detail(p1.read_text(encoding="utf-8"))
        check("livestream: total_cases footer == 94", total, 94)
        check("livestream: row count == 94", len(rows), 94)
        # Spot-check first row has the expected columns
        check("livestream: Claim_No present", bool(rows[0].get("Claim_No")), True)
        check("livestream: user_regist present", bool(rows[0].get("user_regist")), True)

    # Fixture 2: Normal/Empty pull (11 cases)
    p2 = FIXTURES / "kpi_clmreg_normal.xls"
    if not p2.exists():
        print(f"  [SKIP] {p2.name} not found")
    else:
        rows, total = parse_kpi_clmreg_detail(p2.read_text(encoding="utf-8"))
        check("normal: total_cases footer == 11", total, 11)
        check("normal: row count == 11", len(rows), 11)


def test_document_list():
    p = FIXTURES / "document_list.html"
    if not p.exists():
        print(f"[SKIP] document_list.html not found in {FIXTURES}")
        return
    print("\n--- parse_document_list ---")
    docs = parse_document_list(p.read_text(encoding="utf-8"))
    imgs = [d for d in docs if is_image(d.get("fileext"))]

    check("total docs > 0", len(docs) > 0, True)
    check("image count > 0", len(imgs) > 0, True)

    # Tampak Depan — docid 311026042, confirmed from HAR (caseid 6724673)
    tampak = next((d for d in docs if d["docid"] == "311026042"), None)
    check("Tampak Depan docid 311026042 found", tampak is not None, True)
    if tampak:
        check("Tampak Depan fileext is JPG", tampak.get("fileext"), "JPG")
        check("Tampak Depan is_image", is_image(tampak.get("fileext")), True)
        check("Tampak Depan co_name is Sapphire", tampak.get("co_name", ""), "Sapphire Body & Paint (HQ)")

    # Non-image docs should also parse
    non_imgs = [d for d in docs if not is_image(d.get("fileext"))]
    check("non-image docs present (HTM reports)", len(non_imgs) > 0, True)
    if non_imgs:
        check("first non-image ext is HTM", non_imgs[0].get("fileext"), "HTM")


if __name__ == "__main__":
    test_claim_list()
    test_claim_detail()
    test_offer()
    test_kpi_clmreg_detail()
    test_document_list()
    print()
