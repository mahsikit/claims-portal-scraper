"""
the claims portal / Fermion claim scraper — CLI entry point.

Usage:
    python portal_scraper/scrape.py [--env uat|prod] [--stat N | --all-stats]
                                     [--no-detail] [--no-offer] [--workers N]
    python portal_scraper/scrape.py [--env uat|prod] --check-login
    python portal_scraper/scrape.py [--env uat|prod] --search TERM
    python portal_scraper/scrape.py [--env uat|prod] --kpi-clmreg [--from DD/MM/YYYY --to DD/MM/YYYY]

Examples:
    # Test login only
    python portal_scraper/scrape.py --check-login --env prod

    # KPI Claims Registration report (default: last calendar month)
    python portal_scraper/scrape.py --kpi-clmreg --env prod
    python portal_scraper/scrape.py --kpi-clmreg --env prod --current-month
    python portal_scraper/scrape.py --kpi-clmreg --env prod --from 01/04/2026 --to 30/04/2026

    # All statuses, 4 parallel workers for detail+offer
    python portal_scraper/scrape.py --all-stats --env uat --workers 4

Credentials are read from the environment or a .env file:
    PORTAL_UAT_USER / PORTAL_UAT_PASS   (for --env uat)
    PORTAL_PROD_USER / PORTAL_PROD_PASS (for --env prod)

If --env is omitted, PORTAL_ENV from .env is used (default: uat).
"""

import argparse
import calendar
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from dotenv import load_dotenv

import config
from config import (
    OUTPUT_DIR, STAT_LABELS,
    KPI_CLMREG_LABELS, KPI_CLMREG_CHUNK_VALUES, KPI_CLMREG_DEFAULTS, ID_MONTHS,
)
from endpoints import (
    url_claim_list, url_claim_list_cursor, url_claim_detail, url_offer_print,
    url_search, url_kpi_clmreg_detail, url_kpi_clmreg_process,
    url_documents, url_doc_getfile,
)
from parsers import (
    parse_claim_list, parse_pagination_cursor, parse_claim_detail, parse_offer,
    parse_kpi_clmreg_detail, parse_document_list, is_image,
)
from session import PortalSession


load_dotenv()

# Parallel workers for document/photo downloads (auth is in URL, safe to parallelise)
_DOC_WORKERS = 4


# ---------------------------------------------------------------------------
# Credential helper
# ---------------------------------------------------------------------------

def _credentials(env: str) -> tuple[str, str]:
    """
    Return (userid, password) for the given env.
    Reads PORTAL_{ENV}_USER / PORTAL_{ENV}_PASS from the environment,
    prompting interactively for any that are missing.
    """
    prefix = f"PORTAL_{env.upper()}"
    userid   = os.getenv(f"{prefix}_USER") or _prompt(f"the claims portal {env.upper()} User ID: ")
    password = os.getenv(f"{prefix}_PASS") or _prompt(f"the claims portal {env.upper()} Password: ", secret=True)
    return userid, password


# ---------------------------------------------------------------------------
# Login check
# ---------------------------------------------------------------------------

def check_login(env: str) -> None:
    """
    Log into the chosen environment and report success or failure.
    Exits with code 1 on failure.
    """
    print(f"[check-login] Testing login to {env.upper()} ({config.get_base_url()}) ...")
    userid, password = _credentials(env)
    sess = PortalSession()
    try:
        sess.login(userid, password)
        print(f"[OK] {env.upper()} login — USID={sess.usid}  CFID={sess.cfid}  RID={sess._rid}")
    except Exception as exc:
        print(f"[FAIL] {env.upper()} login failed: {exc}")
        sys.exit(1)


# ---------------------------------------------------------------------------
# Search
# ---------------------------------------------------------------------------

SRCH_LABELS = {
    0: "Multi-Search",
    1: "Vehicle Reg. No.",
    2: "Ins/Clmt Name",
    3: "Ins/Clmt NRIC",
    4: "Ins Claim No",
    5: "Certificate No",
    6: "Ins Policy No",
    29: "Claim Notification No.",
    33: "Case ID",
}


def run_search(
    term: str,
    srchtype: int,
    fetch_detail: bool,
    fetch_offer: bool,
    workers: int,
) -> None:
    env = config.get_active_env()
    userid, password = _credentials(env)

    out = Path(OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)

    type_label = SRCH_LABELS.get(srchtype, f"type_{srchtype}")
    print(f"\n[Search] env={env.upper()}  srchtype={srchtype} ({type_label})  term={term!r}")

    sess = PortalSession()
    sess.login(userid, password)

    url = url_search(term, srchtype, sess.params)
    resp = sess.get(url)
    rows, _ = parse_claim_list(resp.text)

    if not rows:
        print("No matching claims found.")
        return

    print(f"Found {len(rows)} matching claim(s):")
    for r in rows:
        print(f"  caseid={r.get('caseid')}  claim_no={r.get('Claim No')}  claimant={r.get('Claimant')}")

    if not (fetch_detail or fetch_offer):
        _write_json(rows, out / "claims_list.json")
        _write_csv(rows, out / "claims_list.csv")
        return

    t_start = time.time()
    claim_jobs = [{"caseid": r["caseid"], "stat": None, "stat_label": "search"} for r in rows if r.get("caseid")]

    effective_workers = min(workers, len(claim_jobs))
    chunks = _split(claim_jobs, effective_workers)

    all_details: list[dict] = []
    all_offers:  list[dict] = []

    def worker_fn(chunk: list[dict], worker_id: int) -> tuple[list[dict], list[dict]]:
        wsess = PortalSession()
        wsess.login(userid, password)
        details, offers = [], []
        for job in chunk:
            caseid = job["caseid"]
            if fetch_detail:
                d = _scrape_detail(wsess, caseid, worker_id)
                d["caseid"] = caseid
                details.append(d)
            if fetch_offer:
                o = _scrape_offer(wsess, caseid, worker_id)
                o["caseid"] = caseid
                offers.append(o)
        return details, offers

    with ThreadPoolExecutor(max_workers=effective_workers) as pool:
        futures = {pool.submit(worker_fn, chunk, i + 1): i for i, chunk in enumerate(chunks)}
        for future in as_completed(futures):
            wid = futures[future] + 1
            try:
                details, offers = future.result()
                all_details.extend(details)
                all_offers.extend(offers)
            except Exception as exc:
                print(f"  [W{wid}] ERROR: {exc}")

    _write_json(rows, out / "claims_list.json")
    _write_csv(rows, out / "claims_list.csv")
    if all_details:
        _write_json(all_details, out / "claims_detail.json")
    if all_offers:
        _write_json(all_offers, out / "claims_offer.json")

    elapsed = time.time() - t_start
    print(f"\nDone in {elapsed:.0f}s. Output → {out}/")


# ---------------------------------------------------------------------------
# KPI Claims Registration report
# ---------------------------------------------------------------------------

def run_kpi_clmreg(args) -> None:
    """
    Pull the KPI Claims Registration detail report for one calendar month.

    Per-label flow:
      - Full-month labels: one request covering the whole date range.
      - Chunked labels (Normal/Empty): 3-day windows; on Timeout re-split to 1-day.
    Outputs:
      - output/kpi_clmreg_raw/  — raw .xls per response
      - output/kpi_clmreg_<Period>.xlsx + .csv  — standalone period file (16 cols)
      - output/kpi_clmreg_combined.xlsx         — tool-maintained cumulative file
    """
    env = config.get_active_env()
    userid, password = _credentials(env)

    from_date, to_date = _resolve_month_range(args)
    period_text = _period_text(from_date, to_date)
    chunk_days  = getattr(args, "chunk_days",   KPI_CLMREG_DEFAULTS["chunk_days"])
    hang_to     = getattr(args, "hang_timeout", KPI_CLMREG_DEFAULTS["hang_timeout"])
    targetval   = KPI_CLMREG_DEFAULTS["targetval"]

    out = Path(OUTPUT_DIR)
    raw_dir = out / "kpi_clmreg_raw"
    out.mkdir(parents=True, exist_ok=True)
    raw_dir.mkdir(parents=True, exist_ok=True)

    safe_period = period_text.replace(" ", "_").replace("/", "-")

    # Optionally restrict to a subset of labels
    label_filter = None
    if getattr(args, "labels", None):
        label_filter = {s.strip() for s in args.labels.split(",")}

    active_labels = {
        v: n for v, n in KPI_CLMREG_LABELS.items()
        if label_filter is None or n in label_filter
    }
    if not active_labels:
        print(f"[KPI-ClmReg] No labels matched {label_filter}. Available: {list(KPI_CLMREG_LABELS.values())}")
        return

    include_non_complied = getattr(args, "non_complied", False)

    print(f"\n[KPI-ClmReg] env={env.upper()}  period={period_text}")
    print(f"             from={from_date.strftime('%d/%m/%Y')}  to={to_date.strftime('%d/%m/%Y')}")
    print(f"             labels={list(active_labels.values())}")
    print(f"             chunk_days={'disabled' if chunk_days == 0 else chunk_days}  hang_timeout={hang_to}s")
    if include_non_complied:
        print(f"             non-complied details: ON (ctype=2)")

    # Single session for all labels — more natural browsing pattern.
    sess = PortalSession()
    sess.login(userid, password)
    _needs_process_prime = False

    cols = [
        "Claim_No", "claim_type", "internal_file_no", "policy_no", "vehicle_no",
        "date_of_loss", "PIC_name", "registered_by", "linked_by",
        "reported_date", "claim_reg_date", "days_diff",
        "label (motor)", "User_Regist", "Categories", "Period_generate",
    ]

    all_rows: list[dict] = []     # accumulates across all labels (ctype=1 only)
    total_labels = len(active_labels)

    for idx, (label_val, label_name) in enumerate(active_labels.items(), 1):
        is_chunked = chunk_days > 0
        windows = (
            _date_windows(from_date, to_date, chunk_days)
            if is_chunked
            else [(from_date, to_date)]
        )

        t_label = time.time()
        print(f"\n[{idx}/{total_labels}] {label_name} — {'chunked x'+str(len(windows)) if is_chunked else 'full month'}")

        label_rows: list[dict] = []
        expected_total = 0

        label_raw_html: str = ""   # raw HTML for single-window fetches
        for win_from, win_to in windows:
            rows, total, raw_html = _fetch_kpi_window(
                sess, label_val, label_name, win_from, win_to,
                targetval=targetval, hang_timeout=hang_to,
                needs_prime=_needs_process_prime,
                raw_dir=raw_dir, safe_period=safe_period,
            )

            label_rows.extend(rows)
            if total:
                expected_total = total
            if raw_html:
                label_raw_html = raw_html  # keep last non-empty (single-window = only one)

        # Stamp derived columns
        for r in label_rows:
            r["label (motor)"]   = label_name
            r["User_Regist"]     = r.pop("user_regist", "")
            r["Categories"]      = ""
            r["Period_generate"] = period_text

        if is_chunked:
            print(f"    → {len(label_rows)} rows  (across {len(windows)} windows)")
        else:
            print(f"    → {len(label_rows)} rows  (footer total: {expected_total})")
            if expected_total and len(label_rows) != expected_total:
                print(f"    ⚠️  mismatch — parsed {len(label_rows)} vs expected {expected_total}")

        # Save this label's file immediately — don't wait for all labels to finish
        if label_rows:
            safe_label = re.sub(r"[^a-zA-Z0-9]+", "_", label_name)
            label_xlsx = out / f"kpi_clmreg_{safe_period}_{safe_label}.xlsx"
            label_csv  = out / f"kpi_clmreg_{safe_period}_{safe_label}.csv"
            ordered_label = [{c: r.get(c, "") for c in cols} for r in label_rows]
            _write_xlsx(ordered_label, cols, label_xlsx)
            _write_csv(ordered_label, label_csv, fieldnames=cols)
            if label_raw_html:
                label_xls = out / f"kpi_clmreg_{safe_period}_{safe_label}.xls"
                label_xls.write_text(label_raw_html, encoding="utf-8")
            print(f"    → saved {label_xlsx.name}")

        all_rows.extend(label_rows)
        elapsed_label = time.time() - t_label
        print(f"[{idx}/{total_labels}] {label_name} done — {len(label_rows)} rows in {elapsed_label:.0f}s. Running total: {len(all_rows)}")

        # --- % Non-Complied details (ctype=2) for the same label ---
        if include_non_complied:
            print(f"    → fetching % Non-Complied details (ctype=2)…")
            nc_rows: list[dict] = []
            nc_raw_html: str = ""
            for win_from, win_to in windows:
                rows, _, raw_html = _fetch_kpi_window(
                    sess, label_val, label_name, win_from, win_to,
                    targetval=targetval, hang_timeout=hang_to,
                    needs_prime=_needs_process_prime,
                    raw_dir=raw_dir, safe_period=safe_period,
                    ctype=2, raw_prefix="ncmpl_",
                )
                nc_rows.extend(rows)
                if raw_html:
                    nc_raw_html = raw_html
            for r in nc_rows:
                r["label (motor)"]   = label_name
                r["User_Regist"]     = r.pop("user_regist", "")
                r["Categories"]      = ""
                r["Period_generate"] = period_text
            if nc_rows:
                safe_label = re.sub(r"[^a-zA-Z0-9]+", "_", label_name)
                nc_xlsx = out / f"kpi_clmreg_ncmpl_{safe_period}_{safe_label}.xlsx"
                nc_csv  = out / f"kpi_clmreg_ncmpl_{safe_period}_{safe_label}.csv"
                ordered_nc = [{c: r.get(c, "") for c in cols} for r in nc_rows]
                _write_xlsx(ordered_nc, cols, nc_xlsx)
                _write_csv(ordered_nc, nc_csv, fieldnames=cols)
                if nc_raw_html:
                    nc_xls = out / f"kpi_clmreg_ncmpl_{safe_period}_{safe_label}.xls"
                    nc_xls.write_text(nc_raw_html, encoding="utf-8")
                print(f"    → saved {nc_xlsx.name} ({len(nc_rows)} non-complied rows)")
            else:
                print(f"    → 0 non-complied rows for {label_name}")

        # Polite pause between labels — looks like natural page navigation
        if idx < total_labels:
            time.sleep(3)

    print(f"\n  All labels done. Total rows: {len(all_rows)}")

    # Build combined ordered rows
    ordered = [{c: r.get(c, "") for c in cols} for r in all_rows]

    # --- Standalone period file (all labels merged) ---
    period_path_xlsx = out / f"kpi_clmreg_{safe_period}.xlsx"
    period_path_csv  = out / f"kpi_clmreg_{safe_period}.csv"
    _write_xlsx(ordered, cols, period_path_xlsx)
    _write_csv(ordered, period_path_csv, fieldnames=cols)
    print(f"  Merged standalone → {period_path_xlsx.name}")

    # --- Tool-maintained combined workbook ---
    combined_path = out / "kpi_clmreg_combined.xlsx"
    _append_xlsx(ordered, cols, combined_path, dedup_keys=("Period_generate", "label (motor)"))
    print(f"  Combined   → {combined_path.name}")

    print(f"\n[KPI-ClmReg] Done. Output → {out}/")


def _fetch_kpi_window(
    sess: PortalSession,
    label_val: int,
    label_name: str,
    win_from: date,
    win_to: date,
    *,
    targetval: int,
    hang_timeout: float,
    needs_prime: bool,
    raw_dir: Path,
    safe_period: str,
    ctype: int = 1,
    raw_prefix: str = "",
) -> tuple[list[dict], int, str]:
    """
    Fetch one date window for one label.  Returns (rows, total_cases, raw_html).
    ctype=1 → Average Days detail; ctype=2 → % Non-Complied detail.
    On Timeout, splits into 1-day windows and retries each.
    """
    import requests as _req

    safe_label = re.sub(r"[^a-zA-Z0-9]+", "_", label_name)
    safe_from  = win_from.strftime("%Y%m%d")
    safe_to    = win_to.strftime("%Y%m%d")
    days_span  = (win_to - win_from).days + 1

    def _single_fetch(f: date, t: date) -> tuple[str, int]:
        """One HTTP GET with a heartbeat ticker. Returns (html, _). May raise Timeout."""
        import threading as _threading

        label_str = f"{f.strftime('%d/%m')}–{t.strftime('%d/%m')}" if f != t else f.strftime("%d/%m")
        print(f"    {label_str}: fetching...", end="", flush=True)

        # Heartbeat: print " still waiting (Xs)..." every 10 s while blocking
        _stop = _threading.Event()
        _start_ts = time.time()

        def _heartbeat():
            while not _stop.wait(10):
                elapsed = int(time.time() - _start_ts)
                print(f"\n    {label_str}: still waiting ({elapsed}s)...", end="", flush=True)

        _ticker = _threading.Thread(target=_heartbeat, daemon=True)
        _ticker.start()

        try:
            if needs_prime:
                prime_url = url_kpi_clmreg_process(label_val, f, t, sess.params, targetval=targetval)
                sess.get(prime_url)

            url = url_kpi_clmreg_detail(label_val, label_name, f, t, sess.params,
                                        targetval=targetval, ctype=ctype)
            resp = sess.get(url, timeout=hang_timeout)
            return resp.text, 0
        finally:
            _stop.set()
            _ticker.join(timeout=0.1)

    try:
        html, _ = _single_fetch(win_from, win_to)
        rows, total = parse_kpi_clmreg_detail(html)
        # Save raw response
        suffix = f"_{safe_from}_{safe_to}" if days_span > 1 else f"_{safe_from}"
        raw_path = raw_dir / f"{raw_prefix}{safe_period}_{safe_label}{suffix}.xls"
        raw_path.write_text(html, encoding="utf-8")
        print(f" {len(rows)} rows", end="")
        if total: print(f"  (footer={total})", end="")
        print()
        return rows, total, html

    except Exception as exc:  # noqa: BLE001
        is_timeout = "Timeout" in type(exc).__name__ or "timeout" in str(exc).lower()
        is_504 = hasattr(exc, "response") and getattr(exc.response, "status_code", 0) == 504

        if is_timeout or is_504:
            reason = "504 Gateway Timeout" if is_504 else "TIMEOUT"
            if days_span == 1:
                print(f"\n    {win_from.strftime('%d/%m')}: {reason} on 1-day window — skipping")
                return [], 0, ""
            print(f"\n    {win_from.strftime('%d/%m')}–{win_to.strftime('%d/%m')}: {reason} — splitting to 1-day windows...")
            all_rows: list[dict] = []
            last_total = 0
            for d_from, d_to in _date_windows(win_from, win_to, 1):
                sub_rows, sub_total, _ = _fetch_kpi_window(
                    sess, label_val, label_name, d_from, d_to,
                    targetval=targetval, hang_timeout=hang_timeout,
                    needs_prime=needs_prime, raw_dir=raw_dir, safe_period=safe_period,
                    ctype=ctype, raw_prefix=raw_prefix,
                )
                all_rows.extend(sub_rows)
                if sub_total:
                    last_total = sub_total
            return all_rows, last_total, ""
        else:
            print(f"\n    {win_from.strftime('%d/%m')}–{win_to.strftime('%d/%m')}: ERROR {exc}")
            return [], 0, ""


def _resolve_month_range(args) -> tuple[date, date]:
    """
    Return (from_date, to_date) based on CLI args.
    Default: last complete calendar month.
    """
    if getattr(args, "from_date", None) and getattr(args, "to_date", None):
        f = _parse_date(args.from_date)
        t = _parse_date(args.to_date)
        return f, t

    today = date.today()
    if getattr(args, "current_month", False):
        return today.replace(day=1), today.replace(day=calendar.monthrange(today.year, today.month)[1])

    # Last calendar month
    first_of_this = today.replace(day=1)
    last_of_prev  = first_of_this - timedelta(days=1)
    return last_of_prev.replace(day=1), last_of_prev


def _period_text(from_date: date, to_date: date) -> str:
    """Return Indonesian period string, e.g. '1 Mei 2026 sd 31 Mei 2026'."""
    def _fmt(d: date) -> str:
        return f"{d.day} {ID_MONTHS[d.month]} {d.year}"
    return f"{_fmt(from_date)} sd {_fmt(to_date)}"


def _date_windows(from_date: date, to_date: date, chunk_days: int) -> list[tuple[date, date]]:
    """Split [from_date, to_date] into windows of at most chunk_days each."""
    windows = []
    cur = from_date
    while cur <= to_date:
        end = min(cur + timedelta(days=chunk_days - 1), to_date)
        windows.append((cur, end))
        cur = end + timedelta(days=1)
    return windows


def _parse_date(s: str) -> date:
    """Parse DD/MM/YYYY."""
    d, m, y = s.strip().split("/")
    return date(int(y), int(m), int(d))


# ---------------------------------------------------------------------------
# xlsx helpers (openpyxl)
# ---------------------------------------------------------------------------

def _write_xlsx(rows: list[dict], cols: list[str], path: Path) -> None:
    """Write rows to a new xlsx file with a header row."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(cols)
    for r in rows:
        ws.append([r.get(c, "") for c in cols])
    wb.save(path)
    print(f"  Wrote {path} ({len(rows)} rows)")


def _append_xlsx(
    rows: list[dict],
    cols: list[str],
    path: Path,
    dedup_keys: tuple[str, ...],
) -> None:
    """
    Append a block of rows to the combined xlsx.

    Dedup is block-level: if ALL dedup_keys values of the first row already exist
    as a combination in the file, the entire block is assumed already present and
    skipped.  This prevents double-counting when the same period+label is re-run.
    Creates the file (with header) if it doesn't exist.
    """
    import openpyxl

    if not rows:
        return

    if path.exists():
        wb = openpyxl.load_workbook(path)
        ws = wb.active
        hdr = [c.value for c in ws[1]]
        key_idxs = [hdr.index(k) for k in dedup_keys if k in hdr]
        # Collect all existing (period, label) combos
        existing_blocks: set[tuple] = set()
        for row in ws.iter_rows(min_row=2, values_only=True):
            existing_blocks.add(tuple(row[i] for i in key_idxs))
    else:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(cols)
        existing_blocks = set()
        key_idxs = [cols.index(k) for k in dedup_keys if k in cols]

    # Check if this block already exists
    first_row_vals = [rows[0].get(c, "") for c in cols]
    block_key = tuple(first_row_vals[i] for i in key_idxs)

    if block_key in existing_blocks:
        print(f"  Combined  {path.name}: block {block_key} already present — skipped")
        return

    for r in rows:
        ws.append([r.get(c, "") for c in cols])

    wb.save(path)
    print(f"  Combined  {path.name}: +{len(rows)} new rows ({ws.max_row - 1} total)")


# ---------------------------------------------------------------------------
# Main orchestration
# ---------------------------------------------------------------------------

def run(stats: list[int], fetch_detail: bool, fetch_offer: bool, workers: int) -> None:
    env = config.get_active_env()
    userid, password = _credentials(env)

    out = Path(OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)

    t_start = time.time()

    # ------------------------------------------------------------------
    # Phase 1: list scraping — sequential (RID dependency chain)
    # ------------------------------------------------------------------
    print(f"\n[Phase 1] Scraping claim lists — env={env.upper()} ({config.get_base_url()}) ...")
    list_sess = PortalSession()
    list_sess.login(userid, password)

    all_list_rows: list[dict] = []
    claim_jobs: list[dict] = []          # {caseid, stat, stat_label}

    for stat in stats:
        label = STAT_LABELS.get(stat, f"stat_{stat}")
        print(f"\n{'='*60}\n  Status {stat}: {label}\n{'='*60}")

        list_rows, _ = _scrape_list(list_sess, stat)
        for row in list_rows:
            row["stat"]       = stat
            row["stat_label"] = label
        all_list_rows.extend(list_rows)

        if fetch_detail or fetch_offer:
            for row in list_rows:
                if row.get("caseid"):
                    claim_jobs.append({"caseid": row["caseid"], "stat": stat, "stat_label": label})

    _write_csv(all_list_rows,  out / "claims_list.csv")
    _write_json(all_list_rows, out / "claims_list.json")

    t_list_done = time.time()
    print(f"\n[Phase 1 done] {len(all_list_rows)} claims listed in {t_list_done - t_start:.0f}s")

    if not claim_jobs or not (fetch_detail or fetch_offer):
        _print_summary(out, all_list_rows, [], [], t_start)
        return

    # ------------------------------------------------------------------
    # Phase 2: detail + offer — parallel workers, each with own session
    # ------------------------------------------------------------------
    effective_workers = min(workers, len(claim_jobs))
    chunks = _split(claim_jobs, effective_workers)

    print(f"\n[Phase 2] Fetching detail/offer for {len(claim_jobs)} claims "
          f"across {effective_workers} worker(s)...")

    all_details: list[dict] = []
    all_offers:  list[dict] = []

    def worker_fn(chunk: list[dict], worker_id: int) -> tuple[list[dict], list[dict]]:
        sess = PortalSession()
        sess.login(userid, password)
        print(f"  [W{worker_id}] logged in, processing {len(chunk)} claims")
        details, offers = [], []
        for job in chunk:
            caseid, stat = job["caseid"], job["stat"]
            if fetch_detail:
                d = _scrape_detail(sess, caseid, worker_id)
                d["caseid"] = caseid
                d["stat"]   = stat
                details.append(d)
            if fetch_offer:
                o = _scrape_offer(sess, caseid, worker_id)
                o["caseid"] = caseid
                o["stat"]   = stat
                offers.append(o)
        return details, offers

    with ThreadPoolExecutor(max_workers=effective_workers) as pool:
        futures = {
            pool.submit(worker_fn, chunk, i + 1): i
            for i, chunk in enumerate(chunks)
        }
        for future in as_completed(futures):
            wid = futures[future] + 1
            try:
                details, offers = future.result()
                all_details.extend(details)
                all_offers.extend(offers)
                print(f"  [W{wid}] done — {len(details)} details, {len(offers)} offers")
            except Exception as exc:
                print(f"  [W{wid}] ERROR: {exc}")

    if all_details:
        _write_json(all_details, out / "claims_detail.json")
    if all_offers:
        _write_json(all_offers,  out / "claims_offer.json")

    _print_summary(out, all_list_rows, all_details, all_offers, t_start)


def _print_summary(out, list_rows, details, offers, t_start):
    elapsed = time.time() - t_start
    print(f"\nDone in {elapsed:.0f}s ({elapsed/60:.1f} min). Output → {out}/")
    print(f"  {len(list_rows):4d} claim list rows")
    print(f"  {len(details):4d} claim details")
    print(f"  {len(offers):4d} offer/DV breakdowns")


# ---------------------------------------------------------------------------
# List scraper (sequential — cursor-based pagination)
# ---------------------------------------------------------------------------

def _scrape_list(sess: PortalSession, stat: int) -> tuple[list[dict], int]:
    all_rows: list[dict] = []
    seen_caseids: set[str] = set()
    page_num = 1

    url = url_claim_list(stat, 1, sess.params)
    print(f"  GET list page=1  url={url[:100]}...")
    resp = sess.get(url)
    rows, _ = parse_claim_list(resp.text)

    if not rows:
        return [], 0

    for r in rows:
        if r.get("caseid"):
            seen_caseids.add(r["caseid"])
    all_rows.extend(rows)
    print(f"  Page 1: {len(rows)} rows (running total: {len(all_rows)})")

    cursor = parse_pagination_cursor(resp.text)

    while cursor:
        page_num += 1
        url = url_claim_list_cursor(stat, page_num, cursor, sess.params)
        print(f"  GET list page={page_num}  url={url[:100]}...")
        resp = sess.get(url)
        rows, _ = parse_claim_list(resp.text)

        if not rows:
            break

        new_rows = [r for r in rows if r.get("caseid") not in seen_caseids]
        if not new_rows:
            break

        for r in new_rows:
            if r.get("caseid"):
                seen_caseids.add(r["caseid"])
        all_rows.extend(new_rows)
        print(f"  Page {page_num}: {len(new_rows)} new rows (running total: {len(all_rows)})")

        cursor = parse_pagination_cursor(resp.text)

    return all_rows, len(all_rows)


# ---------------------------------------------------------------------------
# Per-claim scrapers (called from worker threads)
# ---------------------------------------------------------------------------

def _scrape_detail(sess: PortalSession, caseid: str, wid: int = 0) -> dict:
    prefix = f"[W{wid}] " if wid else ""
    print(f"    {prefix}detail caseid={caseid}")
    return parse_claim_detail(sess.get(url_claim_detail(caseid, sess.params)).text)


def _scrape_offer(sess: PortalSession, caseid: str, wid: int = 0) -> dict:
    prefix = f"[W{wid}] " if wid else ""
    print(f"    {prefix}offer  caseid={caseid}")
    return parse_offer(sess.get(url_offer_print(caseid, sess.params)).text)


def _scrape_documents_meta(sess: PortalSession, caseid: str) -> list[dict]:
    """
    Fast: fetch the Documents page and return the doc list metadata only.
    No file downloads.  Each dict has: docid, desc, fileext, finalized_on,
    co_name, doc_prefix, revoked_on, thumb.
    Takes ~2-3s (one HTTP request + parse).
    """
    resp = sess.get(url_documents(caseid, sess.params))
    return parse_document_list(resp.text)


def _scrape_documents(
    sess: PortalSession,
    caseid: str,
    dest_dir: Path,
) -> list[dict]:
    """
    Fetch the Documents page for a claim, then download every attached file.

    Returns a manifest: one dict per document with keys:
        docid, desc, fileext, finalized_on, co_name,
        filename (saved name), size (bytes), error (empty on success)

    Files are saved as  <dest_dir>/<NN>_<slug>.<ext>  (NN = 1-based index).
    The dest_dir is created if needed.
    RID does NOT rotate on binary file fetches — get_binary() is used instead
    of get(), preserving the token from the doc-list page for all downloads.
    """
    import re as _re
    import urllib.parse as _up

    dest_dir.mkdir(parents=True, exist_ok=True)
    print(f"    documents caseid={caseid} → {dest_dir}")

    doc_list_url = url_documents(caseid, sess.params)
    resp = sess.get(doc_list_url)          # rotates RID once
    docs = parse_document_list(resp.text)

    if not docs:
        print(f"      (no documents found for caseid={caseid})")
        return []

    print(f"      {len(docs)} document(s) listed — downloading with {_DOC_WORKERS} workers")

    # Build pre-computed URLs (all auth is in the URL; RID does not rotate for
    # binary downloads, so all workers safely share the same session params).
    jobs: list[tuple[int, dict, str]] = [
        (idx, doc, url_doc_getfile(doc["docid"], sess.params, prefix=doc.get("doc_prefix", "")))
        for idx, doc in enumerate(docs, 1)
    ]

    def _download_one(job: tuple[int, dict, str]) -> tuple[int, dict, bytes, dict]:
        idx, doc, file_url = job
        # Use the underlying requests.Session directly — thread-safe for GET.
        # No RID update needed for binary responses.
        r = sess._http.get(file_url, allow_redirects=True, timeout=30)
        r.raise_for_status()
        return idx, doc, r.content, dict(r.headers)

    # Allocate manifest slots in original order
    manifest: list[dict | None] = [None] * len(docs)

    with ThreadPoolExecutor(max_workers=_DOC_WORKERS) as ex:
        future_map = {ex.submit(_download_one, job): job for job in jobs}
        done = 0
        for future in as_completed(future_map):
            done += 1
            job = future_map[future]
            idx, doc, _ = job
            docid    = doc["docid"]
            desc     = doc["desc"]
            fileext  = doc["fileext"]

            slug = _re.sub(r"[^A-Za-z0-9_-]", "_", desc)[:40].strip("_") or f"doc_{docid}"
            fallback = f"{idx:02d}_{slug}.{fileext.lower()}" if fileext else f"{idx:02d}_{slug}"

            entry: dict = {
                "docid":        docid,
                "desc":         desc,
                "fileext":      fileext,
                "finalized_on": doc.get("finalized_on", ""),
                "co_name":      doc.get("co_name", ""),
                "filename":     fallback,
                "size":         0,
                "error":        "",
            }

            try:
                _, _, content, headers = future.result()
                cd = headers.get("Content-Disposition", "")
                cd_name = ""
                if cd:
                    m = _re.search(r"filename\*=UTF-8''([^\s;]+)", cd, _re.IGNORECASE)
                    if m:
                        cd_name = _up.unquote(m.group(1))
                    else:
                        m = _re.search(r'filename=["\']?([^"\';\r\n]+)["\']?', cd, _re.IGNORECASE)
                        if m:
                            cd_name = _up.unquote(m.group(1).strip())
                if cd_name:
                    safe_name = _re.sub(r'[\\/:*?"<>|]', "_", cd_name)
                    entry["filename"] = f"{idx:02d}_{safe_name}"

                save_path = dest_dir / entry["filename"]
                save_path.write_bytes(content)
                entry["size"] = len(content)
                print(f"      [{done}/{len(docs)}] {entry['filename']} ({entry['size']} B)")
            except Exception as exc:
                entry["error"] = str(exc)
                print(f"      [{done}/{len(docs)}] ERROR docid={docid}: {exc}")

            manifest[idx - 1] = entry

    return [e for e in manifest if e is not None]


def _scrape_documents_subset(
    sess: PortalSession,
    caseid: str,
    docs: list[dict],
    dest_dir: Path,
) -> list[dict]:
    """
    Download a pre-filtered subset of documents (from _scrape_documents_meta).
    Skips the doc-list fetch — use this when the caller already has metadata
    and wants to download only images, only non-images, or any other subset.
    """
    import re as _re
    import urllib.parse as _up

    dest_dir.mkdir(parents=True, exist_ok=True)

    if not docs:
        return []

    print(f"    documents (subset {len(docs)}) caseid={caseid} → {dest_dir}")
    print(f"      {len(docs)} document(s) — downloading with {_DOC_WORKERS} workers")

    # RID comes from the doc-list page loaded in _scrape_documents_meta during search.
    # For the subset download we use a fresh session (re-login in the caller), so
    # we need to prime the RID by loading the doc list page once.
    doc_list_resp = sess.get(url_documents(caseid, sess.params))  # rotates RID
    _ = parse_document_list(doc_list_resp.text)                   # parse to check OK

    jobs = [
        (idx, doc, url_doc_getfile(doc["docid"], sess.params, prefix=doc.get("doc_prefix", "")))
        for idx, doc in enumerate(docs, 1)
    ]

    def _download_one(job):
        idx, doc, file_url = job
        r = sess._http.get(file_url, allow_redirects=True, timeout=30)
        r.raise_for_status()
        return idx, doc, r.content, dict(r.headers)

    manifest: list[dict | None] = [None] * len(docs)

    with ThreadPoolExecutor(max_workers=_DOC_WORKERS) as ex:
        future_map = {ex.submit(_download_one, job): job for job in jobs}
        done = 0
        for future in as_completed(future_map):
            done += 1
            job = future_map[future]
            idx, doc, _ = job
            docid   = doc["docid"]
            desc    = doc["desc"]
            fileext = doc["fileext"]

            slug = _re.sub(r"[^A-Za-z0-9_-]", "_", desc)[:40].strip("_") or f"doc_{docid}"
            fallback = f"{idx:02d}_{slug}.{fileext.lower()}" if fileext else f"{idx:02d}_{slug}"

            entry: dict = {
                "docid": docid, "desc": desc, "fileext": fileext,
                "finalized_on": doc.get("finalized_on", ""),
                "co_name": doc.get("co_name", ""),
                "filename": fallback, "size": 0, "error": "",
            }
            try:
                _, _, content, headers = future.result()
                cd = headers.get("Content-Disposition", "")
                cd_name = ""
                if cd:
                    m = _re.search(r"filename\*=UTF-8''([^\s;]+)", cd, _re.IGNORECASE)
                    if m:
                        cd_name = _up.unquote(m.group(1))
                    else:
                        m = _re.search(r'filename=["\']?([^"\';\r\n]+)["\']?', cd, _re.IGNORECASE)
                        if m:
                            cd_name = _up.unquote(m.group(1).strip())
                if cd_name:
                    safe_name = _re.sub(r'[\\/:*?"<>|]', "_", cd_name)
                    entry["filename"] = f"{idx:02d}_{safe_name}"
                (dest_dir / entry["filename"]).write_bytes(content)
                entry["size"] = len(content)
                print(f"      [{done}/{len(docs)}] {entry['filename']} ({entry['size']} B)")
            except Exception as exc:
                entry["error"] = str(exc)
                print(f"      [{done}/{len(docs)}] ERROR {docid}: {exc}")

            manifest[idx - 1] = entry

    return [e for e in manifest if e is not None]


def run_documents(term: str, srchtype: int) -> None:
    """
    Search for claims by term, then download all documents for each result.

    Output: output/documents/<claim_no>/<files>  + manifest.json
    """
    env = config.get_active_env()
    userid, password = _credentials(env)

    out_base = Path(OUTPUT_DIR) / "documents"
    out_base.mkdir(parents=True, exist_ok=True)

    type_label = SRCH_LABELS.get(srchtype, f"type_{srchtype}")
    print(f"\n[Documents] env={env.upper()}  srchtype={srchtype} ({type_label})  term={term!r}")

    sess = PortalSession()
    sess.login(userid, password)

    url = url_search(term, srchtype, sess.params)
    resp = sess.get(url)
    rows, _ = parse_claim_list(resp.text)

    if not rows:
        print("No matching claims found.")
        return

    print(f"Found {len(rows)} matching claim(s).")
    for row in rows:
        caseid   = str(row.get("caseid", ""))
        claim_no = row.get("Claim No", "") or caseid
        if not caseid:
            continue

        dest = out_base / claim_no
        manifest = _scrape_documents(sess, caseid, dest)

        manifest_path = dest / "manifest.json"
        manifest_path.write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8"
        )
        n_ok = sum(1 for m in manifest if not m["error"])
        print(f"  Saved {n_ok}/{len(manifest)} file(s) → {dest}  (manifest.json written)")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _split(items: list, n: int) -> list[list]:
    """Split items into n roughly equal chunks."""
    k, r = divmod(len(items), n)
    chunks, i = [], 0
    for _ in range(n):
        size = k + (1 if r > 0 else 0)
        chunks.append(items[i:i + size])
        i += size
        r -= 1
    return [c for c in chunks if c]


def _write_json(data: list[dict], path: Path) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"  Wrote {path} ({len(data)} records)")


def _write_csv(data: list[dict], path: Path, fieldnames: list[str] | None = None) -> None:
    if not data:
        return
    import csv
    keys = fieldnames or list(data[0].keys())
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore")
        w.writeheader()
        w.writerows(data)
    print(f"  Wrote {path} ({len(data)} rows)")


def _prompt(msg: str, secret: bool = False) -> str:
    if secret:
        import getpass
        return getpass.getpass(msg)
    return input(msg).strip()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="the claims portal claims scraper")

    p.add_argument(
        "--env",
        choices=["uat", "prod"],
        default=None,
        help="Target environment (default: PORTAL_ENV in .env, or 'uat')",
    )
    p.add_argument(
        "--check-login",
        action="store_true",
        help="Test login to the chosen environment and exit (no scraping)",
    )

    group = p.add_mutually_exclusive_group()
    group.add_argument("--stat",       type=int, help="Single stat code (e.g. 8)")
    group.add_argument("--all-stats",  action="store_true",
                       help="Scrape all stat codes in config.STAT_LABELS")
    group.add_argument("--search",     type=str, metavar="TERM",
                       help="Search for a claim (e.g. --search FA02211400026)")
    group.add_argument("--documents",  type=str, metavar="TERM",
                       help="Download all documents/photos for a claim (e.g. --documents AN02312500027)")
    group.add_argument("--kpi-clmreg", action="store_true",
                       help="Pull KPI Claims Registration detail report for one month")

    p.add_argument("--srchtype", type=int, default=4,
                   help="Search type: 0=Multi, 4=Ins Claim No (default), 6=Policy No, 33=Case ID, etc.")

    # KPI report date range
    p.add_argument("--from",          dest="from_date", metavar="DD/MM/YYYY",
                   help="Report range start (default: first day of last month)")
    p.add_argument("--to",            dest="to_date",   metavar="DD/MM/YYYY",
                   help="Report range end (default: last day of last month)")
    p.add_argument("--current-month", action="store_true",
                   help="Use current month instead of last month")
    p.add_argument("--chunk-days",    type=int, default=KPI_CLMREG_DEFAULTS["chunk_days"],
                   help=f"Date window for chunked labels (default {KPI_CLMREG_DEFAULTS['chunk_days']})")
    p.add_argument("--hang-timeout",  type=float, default=KPI_CLMREG_DEFAULTS["hang_timeout"],
                   help=f"Per-request read timeout in seconds (default {KPI_CLMREG_DEFAULTS['hang_timeout']})")
    p.add_argument("--labels",        type=str, default=None, metavar="NAMES",
                   help="Comma-separated label names to pull, e.g. 'Live Stream,Self Claim' (default: all)")
    p.add_argument("--non-complied",  action="store_true", dest="non_complied",
                   help="Also pull '%% Non-Complied' details (ctype=2) for each label")

    p.add_argument("--no-detail", action="store_true", help="Skip per-claim detail fetch")
    p.add_argument("--no-offer",  action="store_true", help="Skip per-claim offer/DV fetch")
    p.add_argument("--workers",   type=int, default=4,
                   help="Parallel workers for detail+offer fetching (default: 4)")
    return p.parse_args()


if __name__ == "__main__":
    args = _parse_args()

    # Apply env override before any URL is built
    if args.env:
        config.set_env(args.env)

    env = config.get_active_env()

    if args.check_login:
        check_login(env)
        sys.exit(0)

    if args.search:
        run_search(
            term=args.search,
            srchtype=args.srchtype,
            fetch_detail=not args.no_detail,
            fetch_offer=not args.no_offer,
            workers=args.workers,
        )
        sys.exit(0)

    if args.documents:
        run_documents(term=args.documents, srchtype=args.srchtype)
        sys.exit(0)

    if args.kpi_clmreg:
        run_kpi_clmreg(args)
        sys.exit(0)

    # Require a stat selector when not doing a login check, search, or report
    if args.stat is None and not args.all_stats:
        print("error: one of --stat N, --all-stats, --search TERM, or --kpi-clmreg is required (or use --check-login)")
        sys.exit(2)

    stats = list(STAT_LABELS.keys()) if args.all_stats else [args.stat]
    run(
        stats=stats,
        fetch_detail=not args.no_detail,
        fetch_offer=not args.no_offer,
        workers=args.workers,
    )
