"""
reconcile_clmreg.py
~~~~~~~~~~~~~~~~~~~
Reconcile the auto-pulled KPI Claims Registration report against the master
recap workbook.

Usage:
    python3 portal_scraper/reconcile_clmreg.py \
        --master "Final - Recap the claims portal - Report Claim Register - as of April2026.xlsx" \
        --report "portal_scraper/output/kpi_clmreg_1_April_2026_sd_30_April_2026.xlsx" \
        --period "April 2026" \
        --out "portal_scraper/output/reconcile_april2026.xlsx"
"""
from __future__ import annotations
import argparse, datetime, re, sys
from collections import defaultdict
from pathlib import Path

import openpyxl
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter

# ── normalisation helpers ──────────────────────────────────────────────────────

def norm_claim(x) -> str:
    """Strip trailing nbsp/spaces and upper-case."""
    return str(x).replace("\xa0", "").strip().upper() if x is not None else ""


_LABEL_MAP = {
    "livestream":   "Live Stream",
    "live stream":  "Live Stream",
    "live streaming": "Live Stream",
    "selfclaim":    "Self Claim",
    "self claim":   "Self Claim",
    "kiv":          "KIV",
    "pending adj.": "Pending Adj",
    "pending adj":  "Pending Adj",
    "stp":          "STP",
    "normal":       "Normal",
}

def norm_label(x) -> str:
    if x is None:
        return ""
    s = str(x).strip()
    return _LABEL_MAP.get(s.lower(), s)


def norm_date(x):
    """Return a date object or the original stripped string for comparison."""
    if isinstance(x, datetime.datetime):
        return x.date()
    if isinstance(x, datetime.date):
        return x
    if x is None:
        return None
    s = str(x).strip()
    # dd/mm/yy or dd/mm/yyyy
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})$", s)
    if m:
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if y < 100:
            y += 2000
        try:
            return datetime.date(y, mo, d)
        except ValueError:
            pass
    return s  # fallback: plain string


def norm_str(x) -> str:
    """Normalise string fields for comparison."""
    return str(x).replace("\xa0", "").strip().upper() if x is not None else ""


# ── workbook readers ───────────────────────────────────────────────────────────

MASTER_COLS = [
    "Claim_No", "claim_type", "internal_file_no", "policy_no", "vehicle_no",
    "date_of_loss", "PIC_name", "registered_by", "linked_by", "reported_date",
    "claim_reg_date", "days_diff", "label (motor)", "User_Regist",
    "Categories", "Period_generate",
]
# indices (0-based) for the 16-column layout
_IDX = {c: i for i, c in enumerate(MASTER_COLS)}


def load_master(path: Path, period_keyword: str) -> list[dict]:
    """Load all master rows whose Period_generate contains period_keyword."""
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    ws = wb.active
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[0] is None:
            continue
        per = str(r[_IDX["Period_generate"]] or "")
        if period_keyword not in per:
            continue
        row = {c: r[i] for c, i in _IDX.items()}
        rows.append(row)
    wb.close()
    return rows


def load_report(path: Path) -> list[dict]:
    """Load all data rows from the generated report (same 16-col schema)."""
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    ws = wb.active
    # read header to build column map
    header = [c for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True))]
    col_idx = {c: i for i, c in enumerate(header) if c is not None}
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if r[0] is None:
            continue
        row = {c: r[col_idx[c]] for c in header if c is not None and c in col_idx}
        rows.append(row)
    wb.close()
    return rows


# ── reconciliation logic ───────────────────────────────────────────────────────

COMPARE_FIELDS = [
    ("days_diff",       norm_str),
    ("claim_reg_date",  norm_date),
    ("reported_date",   norm_date),
    ("PIC_name",        norm_str),
    ("registered_by",   norm_str),
]

# Date fields where we want to detect DD/MM ↔ MM/DD Excel format swaps
DATE_FIELDS = {"claim_reg_date", "reported_date"}


def is_date_format_swap(mv, rv) -> bool:
    """True when master date == report date after swapping month ↔ day.
    This catches the common Excel MM/DD vs DD/MM confusion where the master
    spreadsheet interpreted Indonesian DD/MM dates as US MM/DD dates."""
    md = norm_date(mv)
    rd = norm_date(rv)
    if not isinstance(md, datetime.date) or not isinstance(rd, datetime.date):
        return False
    try:
        return datetime.date(md.year, md.day, md.month) == rd
    except ValueError:
        return False


def reconcile(master_rows: list[dict], report_rows: list[dict]):
    """
    Returns:
        matched   : list of (master_row, report_row)
        m_only    : list of master_row  (in master, missing from report)
        r_only    : list of report_row  (in report, not in master)
        field_diffs: list of diff-dicts for matched claims that diverge
    """
    # build lookup dicts keyed by normalised Claim_No
    # For master: keep the FIRST occurrence (earliest period in file) as canonical
    m_by_key: dict[str, dict] = {}
    for row in master_rows:
        k = norm_claim(row["Claim_No"])
        if k and k not in m_by_key:
            m_by_key[k] = row

    r_by_key: dict[str, dict] = {}
    for row in report_rows:
        k = norm_claim(row["Claim_No"])
        if k and k not in r_by_key:
            r_by_key[k] = row

    m_keys = set(m_by_key)
    r_keys = set(r_by_key)

    matched_keys   = m_keys & r_keys
    m_only_keys    = m_keys - r_keys
    r_only_keys    = r_keys - m_keys

    matched    = [(m_by_key[k], r_by_key[k]) for k in sorted(matched_keys)]
    m_only     = [m_by_key[k] for k in sorted(m_only_keys)]
    r_only     = [r_by_key[k] for k in sorted(r_only_keys)]

    field_diffs = []
    for mrow, rrow in matched:
        diffs = {}
        for field, nfn in COMPARE_FIELDS:
            mv = nfn(mrow.get(field))
            rv = nfn(rrow.get(field))
            if mv != rv:
                swap = (field in DATE_FIELDS and
                        is_date_format_swap(mrow.get(field), rrow.get(field)))
                diffs[field] = {
                    "master": mrow.get(field),
                    "report": rrow.get(field),
                    "format_swap": swap,   # True = DD/MM↔MM/DD Excel artefact
                }
        if diffs:
            genuine = any(not v["format_swap"] for v in diffs.values())
            field_diffs.append({
                "Claim_No":      norm_claim(mrow["Claim_No"]),
                "label (motor)": norm_label(mrow.get("label (motor)")),
                "diffs":         diffs,
                "has_genuine":   genuine,
            })

    return matched, m_only, r_only, field_diffs


# ── per-label breakdown ────────────────────────────────────────────────────────

def label_breakdown(master_rows, report_rows, matched, m_only, r_only):
    """
    Returns a list of dicts with keys:
      Label, Master_rows, Master_unique, Report_rows, Report_unique,
      Matched, Master_only, Report_only, Match_pct
    """
    from collections import Counter

    # Master: count rows and unique per label
    m_row_cnt  = Counter(norm_label(r["label (motor)"]) for r in master_rows)
    m_keys_lbl = defaultdict(set)
    for r in master_rows:
        m_keys_lbl[norm_label(r["label (motor)"])].add(norm_claim(r["Claim_No"]))

    # Report: count rows and unique per label
    r_row_cnt  = Counter(norm_label(r.get("label (motor)")) for r in report_rows)
    r_keys_lbl = defaultdict(set)
    for r in report_rows:
        r_keys_lbl[norm_label(r.get("label (motor)"))].add(norm_claim(r["Claim_No"]))

    # matched / m_only / r_only per label (based on master label for matched+m_only)
    matched_lbl  = defaultdict(set)
    for mrow, rrow in matched:
        matched_lbl[norm_label(mrow["label (motor)"])].add(norm_claim(mrow["Claim_No"]))

    m_only_lbl = defaultdict(set)
    for mrow in m_only:
        m_only_lbl[norm_label(mrow["label (motor)"])].add(norm_claim(mrow["Claim_No"]))

    r_only_lbl = defaultdict(set)
    for rrow in r_only:
        r_only_lbl[norm_label(rrow.get("label (motor)"))].add(norm_claim(rrow["Claim_No"]))

    all_labels = sorted(set(list(m_row_cnt) + list(r_row_cnt)))
    results = []
    for lbl in all_labels:
        mu = len(m_keys_lbl[lbl])
        ru = len(r_keys_lbl[lbl])
        ma = len(matched_lbl[lbl])
        pct = f"{ma/mu*100:.1f}%" if mu else "N/A"
        results.append({
            "Label":         lbl,
            "Master_rows":   m_row_cnt[lbl],
            "Master_unique": mu,
            "Report_rows":   r_row_cnt[lbl],
            "Report_unique": ru,
            "Matched":       ma,
            "Master_only":   len(m_only_lbl[lbl]),
            "Report_only":   len(r_only_lbl[lbl]),
            "Match_%":       pct,
        })
    return results


# ── Excel output helpers ───────────────────────────────────────────────────────

HDR_FILL   = PatternFill("solid", fgColor="1F4E79")
HDR_FONT   = Font(bold=True, color="FFFFFF")
ALT_FILL   = PatternFill("solid", fgColor="D9E1F2")
MATCH_FILL = PatternFill("solid", fgColor="E2EFDA")
DIFF_FILL  = PatternFill("solid", fgColor="FCE4D6")

def _write_header(ws, headers: list[str]):
    ws.append(headers)
    for cell in ws[1]:
        cell.fill = HDR_FILL
        cell.font = HDR_FONT
        cell.alignment = Alignment(horizontal="center", wrap_text=True)

def _autowidth(ws, max_w=50):
    for col in ws.columns:
        length = max(len(str(c.value or "")) for c in col)
        ws.column_dimensions[get_column_letter(col[0].column)].width = min(length + 2, max_w)


def write_summary(ws, period: str, master_rows, report_rows,
                  matched, m_only, r_only, field_diffs, breakdown):
    ws.title = "Summary"
    ws.append(["KPI Claims Registration — Reconciliation Report"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append(["Period:", period])
    ws.append(["Generated:", datetime.datetime.now().strftime("%Y-%m-%d %H:%M")])
    ws.append([])

    # Overall counts
    _write_header(ws, ["Metric", "Value"])
    total_m = len(set(norm_claim(r["Claim_No"]) for r in master_rows))
    total_r = len(set(norm_claim(r["Claim_No"]) for r in report_rows))
    pct = f"{len(matched)/total_m*100:.1f}%" if total_m else "N/A"
    genuine_diffs   = [d for d in field_diffs if d["has_genuine"]]
    formatswap_only = [d for d in field_diffs if not d["has_genuine"]]
    for row in [
        ["Master total rows",                        len(master_rows)],
        ["Master unique claims",                     total_m],
        ["Report total rows",                        len(report_rows)],
        ["Report unique claims",                     total_r],
        ["Matched (both sources)",                   len(matched)],
        ["Master-only (missing from report)",        len(m_only)],
        ["Report-only (not in master April)",        len(r_only)],
        ["Match rate (of master unique)",            pct],
        ["Matched — genuine data diffs",             len(genuine_diffs)],
        ["Matched — date format artefact only",      len(formatswap_only)],
        ["NOTE: Date artefact = master Excel stored DD/MM as MM/DD", ""],
    ]:
        ws.append(row)
    ws.append([])

    # Per-label breakdown
    _write_header(ws, ["Label", "Master rows", "Master unique", "Report rows",
                        "Report unique", "Matched", "Master-only",
                        "Report-only", "Match %"])
    for i, b in enumerate(breakdown):
        ws.append([
            b["Label"], b["Master_rows"], b["Master_unique"],
            b["Report_rows"], b["Report_unique"],
            b["Matched"], b["Master_only"], b["Report_only"], b["Match_%"],
        ])
        if i % 2 == 0:
            for cell in ws[ws.max_row]:
                cell.fill = ALT_FILL
    _autowidth(ws)


def write_master_only(ws, rows):
    ws.title = "Master_only"
    cols = ["Claim_No", "claim_type", "label (motor)", "claim_reg_date",
            "reported_date", "PIC_name", "registered_by", "days_diff",
            "Period_generate"]
    _write_header(ws, cols)
    for r in sorted(rows, key=lambda x: norm_label(x.get("label (motor)"))):
        ws.append([r.get(c) for c in cols])
    _autowidth(ws)


def write_report_only(ws, rows):
    ws.title = "Report_only"
    cols = ["Claim_No", "claim_type", "label (motor)", "claim_reg_date",
            "reported_date", "PIC_name", "registered_by", "days_diff",
            "Period_generate"]
    _write_header(ws, cols)
    for r in sorted(rows, key=lambda x: norm_claim(x.get("Claim_No", ""))):
        ws.append([r.get(c) for c in cols])
    _autowidth(ws)


def write_field_diffs(ws, field_diffs):
    ws.title = "Field_diffs"
    diff_fields = [f for f, _ in COMPARE_FIELDS]
    header = ["Claim_No", "label (motor)", "Diff_type"]
    for f in diff_fields:
        header += [f"master_{f}", f"report_{f}"]
    _write_header(ws, header)

    for d in sorted(field_diffs, key=lambda x: (not x["has_genuine"], x["Claim_No"])):
        if d["has_genuine"]:
            diff_type = "GENUINE"
        else:
            diff_type = "date-format (artefact)"
        row_vals = [d["Claim_No"], d["label (motor)"], diff_type]
        for f in diff_fields:
            if f in d["diffs"]:
                info = d["diffs"][f]
                row_vals += [info["master"], info["report"]]
            else:
                row_vals += ["", ""]
        ws.append(row_vals)
        fill = DIFF_FILL if d["has_genuine"] else ALT_FILL
        for cell in ws[ws.max_row]:
            cell.fill = fill
    _autowidth(ws)


# ── printing ──────────────────────────────────────────────────────────────────

def print_summary(period, master_rows, report_rows, matched, m_only, r_only,
                  field_diffs, breakdown):
    total_m = len(set(norm_claim(r["Claim_No"]) for r in master_rows))
    total_r = len(set(norm_claim(r["Claim_No"]) for r in report_rows))
    pct = f"{len(matched)/total_m*100:.1f}%" if total_m else "N/A"

    print()
    print("=" * 68)
    print(f"  RECONCILIATION — KPI Claims Registration | {period}")
    print("=" * 68)
    print(f"  Master unique claims  : {total_m:>6}  (rows: {len(master_rows)})")
    print(f"  Report unique claims  : {total_r:>6}  (rows: {len(report_rows)})")
    print(f"  ──────────────────────────────────────────────────────────")
    print(f"  Matched               : {len(matched):>6}  ({pct} of master)")
    print(f"  Master-only (missing) : {len(m_only):>6}")
    print(f"  Report-only (extra)   : {len(r_only):>6}")
    genuine_diffs   = [d for d in field_diffs if d["has_genuine"]]
    formatswap_only = [d for d in field_diffs if not d["has_genuine"]]
    print(f"  Matched w/ genuine diffs   : {len(genuine_diffs):>6}")
    print(f"  Matched w/ date-format only: {len(formatswap_only):>6}  "
          f"(DD/MM↔MM/DD Excel artefact — not real differences)")
    print()
    print(f"  {'Label':<18} {'M-rows':>7} {'M-uniq':>7} {'R-rows':>7} {'R-uniq':>7} "
          f"{'Matched':>8} {'M-only':>7} {'R-only':>7} {'Match%':>7}")
    print(f"  {'-'*18} {'-'*7} {'-'*7} {'-'*7} {'-'*7} {'-'*8} {'-'*7} {'-'*7} {'-'*7}")
    for b in breakdown:
        print(f"  {b['Label']:<18} {b['Master_rows']:>7} {b['Master_unique']:>7} "
              f"{b['Report_rows']:>7} {b['Report_unique']:>7} "
              f"{b['Matched']:>8} {b['Master_only']:>7} {b['Report_only']:>7} "
              f"{b['Match_%']:>7}")
    print("=" * 68)

    if field_diffs:
        from collections import Counter
        genuine_fcnt: Counter = Counter()
        swap_fcnt:    Counter = Counter()
        for d in field_diffs:
            for f, info in d["diffs"].items():
                if info["format_swap"]:
                    swap_fcnt[f] += 1
                else:
                    genuine_fcnt[f] += 1
        print()
        if genuine_fcnt:
            print("  Genuine field differences (real data mismatches):")
            for f, n in genuine_fcnt.most_common():
                print(f"    {f:<22}: {n} claim(s)")
        print("  Date format artefacts in master Excel (DD/MM read as MM/DD):")
        for f, n in swap_fcnt.most_common():
            print(f"    {f:<22}: {n} claim(s)  ← master Excel format issue, not a data error")
    print()


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="Reconcile KPI clmreg auto-pull vs master recap")
    p.add_argument("--master",  default="Final - Recap the claims portal - Report Claim Register - as of April2026.xlsx",
                   help="Path to master recap xlsx")
    p.add_argument("--report",  default="portal_scraper/output/kpi_clmreg_1_April_2026_sd_30_April_2026.xlsx",
                   help="Path to generated report xlsx")
    p.add_argument("--period",  default="April 2026",
                   help="Keyword to filter master Period_generate (default: 'April 2026')")
    p.add_argument("--out",     default="portal_scraper/output/reconcile_april2026.xlsx",
                   help="Output reconciliation workbook path")
    args = p.parse_args()

    master_path = Path(args.master)
    report_path = Path(args.report)
    out_path    = Path(args.out)

    if not master_path.exists():
        print(f"ERROR: master file not found: {master_path}", file=sys.stderr)
        sys.exit(1)
    if not report_path.exists():
        print(f"ERROR: report file not found: {report_path}", file=sys.stderr)
        sys.exit(1)

    print(f"Loading master: {master_path.name} …")
    master_rows = load_master(master_path, args.period)
    print(f"  {len(master_rows)} rows for period '{args.period}'")

    print(f"Loading report: {report_path.name} …")
    report_rows = load_report(report_path)
    print(f"  {len(report_rows)} rows")

    print("Reconciling …")
    matched, m_only, r_only, field_diffs = reconcile(master_rows, report_rows)
    breakdown = label_breakdown(master_rows, report_rows, matched, m_only, r_only)

    print_summary(args.period, master_rows, report_rows, matched, m_only, r_only,
                  field_diffs, breakdown)

    print(f"Writing output: {out_path} …")
    wb = Workbook()
    write_summary(wb.active, args.period, master_rows, report_rows,
                  matched, m_only, r_only, field_diffs, breakdown)
    write_master_only(wb.create_sheet(), m_only)
    write_report_only(wb.create_sheet(), r_only)
    write_field_diffs(wb.create_sheet(), field_diffs)
    wb.save(str(out_path))
    print(f"Done → {out_path}")


if __name__ == "__main__":
    main()
