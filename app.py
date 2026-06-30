"""
the claims portal Scraper — Streamlit UI
Wraps the existing scraper: KPI report pull + claim search.
"""
from __future__ import annotations

import io
import os
import sys
import types
from datetime import date, timedelta
from pathlib import Path

import streamlit as st

# ---------------------------------------------------------------------------
# Path setup — scraper modules use bare `import config` internally,
# so portal_scraper/ must be on sys.path before any scraper import.
# ---------------------------------------------------------------------------
ROOT        = Path(__file__).parent
SCRAPER_DIR = ROOT / "portal_scraper"
sys.path.insert(0, str(SCRAPER_DIR))
sys.path.insert(0, str(ROOT))

import config  # noqa: E402  (portal_scraper/config.py)
from config import KPI_CLMREG_LABELS, ENVIRONMENTS, STAT_LABELS  # noqa: E402
from scrape import (  # noqa: E402
    run_kpi_clmreg,
    SRCH_LABELS,
    _credentials,
    _scrape_detail,
    _scrape_offer,
    _scrape_documents,
    _scrape_documents_meta,
    _scrape_documents_subset,
    _scrape_list,
)
from session import PortalSession  # noqa: E402
from endpoints import url_search    # noqa: E402
from parsers import parse_claim_list, is_image  # noqa: E402

OUTPUT_DIR = ROOT / "portal_scraper" / "output"

# ---------------------------------------------------------------------------
# Page config
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="the claims portal Scraper",
    page_icon="📋",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ---------------------------------------------------------------------------
# Stdout capture — feeds scraper print() output to Streamlit in real time
# ---------------------------------------------------------------------------

class _LogCapture(io.StringIO):
    """Captures print() output and streams it to a Streamlit placeholder."""

    def __init__(self, placeholder):
        super().__init__()
        self._ph = placeholder
        self._lines: list[str] = []

    def write(self, s: str) -> int:
        for line in s.splitlines():
            stripped = line.rstrip()
            if stripped:
                self._lines.append(stripped)
        self._ph.code("\n".join(self._lines[-80:]), language="")
        return len(s)

    def flush(self):
        pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _last_complete_month() -> tuple[date, date]:
    today = date.today()
    first_of_this = today.replace(day=1)
    last_of_prev  = first_of_this - timedelta(days=1)
    first_of_prev = last_of_prev.replace(day=1)
    return first_of_prev, last_of_prev


def _set_env(env: str) -> None:
    config.set_env(env)
    # Ensure dotenv credentials are loaded
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass


def _check_credentials(env: str) -> tuple[bool, str]:
    try:
        u, p = _credentials(env)
        if not u or not p:
            return False, "Credentials not set — check your environment variables."
        return True, f"Credentials found for {env.upper()} ({u})"
    except Exception as exc:
        return False, str(exc)


# ---------------------------------------------------------------------------
# Sidebar — environment selector
# ---------------------------------------------------------------------------

with st.sidebar:
    st.title("⚙️ Settings")
    env = st.radio("Environment", ["prod", "uat"], index=0,
                   format_func=lambda x: "🟢 Production" if x == "prod" else "🟡 UAT")
    _set_env(env)

    ok, msg = _check_credentials(env)
    if ok:
        st.success(msg, icon="✅")
    else:
        st.error(msg, icon="🔴")
        st.info("Set environment variables:\n"
                f"`PORTAL_{env.upper()}_USER`\n"
                f"`PORTAL_{env.upper()}_PASS`")

    st.divider()
    st.caption(f"Output folder: `{OUTPUT_DIR}`")


# ---------------------------------------------------------------------------
# Main tabs
# ---------------------------------------------------------------------------

tab_kpi, tab_search, tab_open = st.tabs(["📊 KPI Report Pull", "🔍 Claim Search", "📋 Open Claims by Status"])


# ══════════════════════════════════════════════════════════════════════════════
# TAB 1 — KPI Claims Registration report
# ══════════════════════════════════════════════════════════════════════════════

with tab_kpi:
    st.header("KPI Claims Registration")
    st.caption("Pulls the `dsp_kpi_clmreg_dtl` report directly from the claims portal for each label.")

    col_from, col_to = st.columns(2)
    default_from, default_to = _last_complete_month()
    with col_from:
        from_date = st.date_input("From date", value=default_from,
                                  min_value=date(2020, 1, 1), max_value=date.today())
    with col_to:
        to_date = st.date_input("To date", value=default_to,
                                min_value=date(2020, 1, 1), max_value=date.today())

    all_labels = list(KPI_CLMREG_LABELS.values())  # order from config
    # Put Normal first, then the rest
    ordered_labels = ["Normal"] + [l for l in all_labels if l != "Normal"]

    st.markdown("**Labels to pull**")
    label_cols = st.columns(len(ordered_labels))
    selected_labels = [
        lbl for lbl, col in zip(ordered_labels, label_cols)
        if col.checkbox(lbl, value=(lbl == "Normal"), key=f"lbl_{lbl}")
    ]

    include_non_complied = st.checkbox(
        "Also pull % Non-Complied details",
        value=True,
        help="Fetches the '% Non-Complied' detail per label (ctype=2) and saves as kpi_clmreg_ncmpl_… files",
    )

    with st.expander("Advanced options"):
        chunk_days  = st.number_input("Chunk days (0 = disabled, use if Normal hangs)", value=0, min_value=0, max_value=31)
        hang_timeout = st.number_input("Hang timeout (seconds)", value=60, min_value=10, max_value=300)

    pull_btn = st.button("▶ Pull Report", type="primary", disabled=not ok or not selected_labels)

    if from_date > to_date:
        st.warning("'From' date must be before 'To' date.")
        pull_btn = False

    if pull_btn:
        from_str = from_date.strftime("%d/%m/%Y")
        to_str   = to_date.strftime("%d/%m/%Y")
        labels_str = ",".join(selected_labels)

        args = types.SimpleNamespace(
            from_date    = from_str,
            to_date      = to_str,
            labels       = labels_str,
            chunk_days   = int(chunk_days),
            hang_timeout = float(hang_timeout),
            current_month = False,
            non_complied = include_non_complied,
        )

        st.info(f"Pulling `{labels_str}` from **{from_str}** to **{to_str}** on **{env.upper()}**…")
        log_ph = st.empty()
        log_capture = _LogCapture(log_ph)

        with st.spinner("Logging in and fetching…"):
            old_stdout = sys.stdout
            sys.stdout = log_capture
            try:
                run_kpi_clmreg(args)
                st.success("Pull complete!", icon="✅")
            except Exception as exc:
                st.error(f"Error: {exc}", icon="🔴")
            finally:
                sys.stdout = old_stdout

    # ── Output files ──────────────────────────────────────────────────────────
    st.divider()
    st.subheader("📂 Output files")

    _lbl_slugs = {"Normal", "Live_Stream", "Self_Claim", "KIV", "Pending_Adj", "STP"}

    def _file_buttons(files: list, key_prefix: str) -> None:
        if not files:
            st.caption("No files yet.")
            return
        cols = st.columns(min(len(files), 4))
        for i, fpath in enumerate(files):
            with cols[i % 4]:
                size_kb = fpath.stat().st_size // 1024
                mime = (
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                    if fpath.suffix == ".xlsx" else "application/vnd.ms-excel"
                )
                st.download_button(
                    label=f"{fpath.name}\n({size_kb} KB)",
                    data=fpath.read_bytes(),
                    file_name=fpath.name,
                    mime=mime,
                    key=f"{key_prefix}_{fpath.name}",
                )

    if OUTPUT_DIR.exists():
        all_per_label = sorted([
            f for f in OUTPUT_DIR.glob("kpi_clmreg_*")
            if f.parent == OUTPUT_DIR
            and f.suffix in (".xls", ".xlsx")
            and not f.stem.startswith("kpi_clmreg_ncmpl_")
            and any(lbl in f.stem for lbl in _lbl_slugs)
        ])
        ncmpl_files = sorted([
            f for f in OUTPUT_DIR.glob("kpi_clmreg_ncmpl_*")
            if f.parent == OUTPUT_DIR
            and f.suffix in (".xls", ".xlsx")
            and any(lbl in f.stem for lbl in _lbl_slugs)
        ])

        col_all, col_nc = st.columns(2)
        with col_all:
            st.markdown("**📋 All Claims**")
            _file_buttons(all_per_label, "all")
        with col_nc:
            st.markdown("**⚠️ % Non-Complied**")
            _file_buttons(ncmpl_files, "nc")
    else:
        st.caption("Output directory not found.")


# ══════════════════════════════════════════════════════════════════════════════
# TAB 2 — Claim Search
# ══════════════════════════════════════════════════════════════════════════════

import json, pandas as pd

# Persist results across reruns (download button clicks trigger reruns)
if "search_results" not in st.session_state:
    st.session_state.search_results = None   # dict: list_rows, details, offers, raw bytes

with tab_search:
    st.header("Claim Search")
    st.caption("Searches the claims portal by claim number, policy, vehicle, or name.")

    srch_options = {v: k for k, v in SRCH_LABELS.items()}
    srch_label_sel = st.selectbox(
        "Search by",
        options=list(srch_options.keys()),
        index=list(srch_options.keys()).index("Ins Claim No"),
    )
    srchtype = srch_options[srch_label_sel]

    search_term = st.text_input(
        "Search term",
        placeholder="e.g. FA02211400026",
        help="Enter the value to search for.",
    )

    col_d, col_o, col_ph = st.columns(3)
    with col_d:
        fetch_detail = st.checkbox("Fetch claim detail", value=True)
    with col_o:
        fetch_offer  = st.checkbox("Fetch offer / insurer report", value=True)
    with col_ph:
        fetch_docs   = st.checkbox("Fetch documents / photos", value=False)

    search_btn = st.button("🔍 Search", type="primary",
                           disabled=not ok or not search_term.strip())

    if search_btn and search_term.strip():
        st.session_state.search_results = None  # clear previous
        st.info(f"Searching for **{srch_label_sel}** = `{search_term}` on **{env.upper()}**…")
        log_ph2 = st.empty()
        log_lines: list[str] = []

        def _log(msg: str):
            log_lines.append(msg)
            log_ph2.code("\n".join(log_lines[-60:]), language="")

        with st.spinner("Searching…"):
            try:
                userid, password = _credentials(env)
                sess = PortalSession()
                _log(f"Logging in to {env.upper()}…")
                sess.login(userid, password)
                _log(f"Logged in — USID={sess.params.get('USID')}")

                url = url_search(search_term.strip(), srchtype, sess.params)
                resp = sess.get(url)
                list_rows, _ = parse_claim_list(resp.text)
                _log(f"Found {len(list_rows)} claim(s).")

                details: list[dict] = []
                offers:  list[dict] = []
                # docs_meta_by_caseid: caseid str → list of doc metadata dicts (no bytes)
                # Actual file bytes are loaded on-demand via "Load photos" button.
                docs_meta_by_caseid: dict[str, list[dict]] = {}

                for i, row in enumerate(list_rows, 1):
                    caseid = row.get("caseid")
                    if not caseid:
                        continue
                    if fetch_detail:
                        _log(f"  [{i}/{len(list_rows)}] Fetching detail caseid={caseid}…")
                        d = _scrape_detail(sess, caseid)
                        d["caseid"] = str(caseid)
                        details.append(d)
                    if fetch_offer:
                        _log(f"  [{i}/{len(list_rows)}] Fetching offer  caseid={caseid}…")
                        o = _scrape_offer(sess, caseid)
                        o["caseid"] = str(caseid)
                        offers.append(o)
                    if fetch_docs:
                        _log(f"  [{i}/{len(list_rows)}] Loading doc list caseid={caseid}…")
                        meta = _scrape_documents_meta(sess, str(caseid))
                        docs_meta_by_caseid[str(caseid)] = meta
                        n_img = sum(1 for d in meta if is_image(d.get("fileext")))
                        _log(f"    → {len(meta)} doc(s) listed ({n_img} images). Use 'Load photos' to download.")

                # Normalise list row caseids to str
                for r in list_rows:
                    r["caseid"] = str(r.get("caseid", ""))

                st.session_state.search_results = {
                    "list":          list_rows,
                    "detail":        details,
                    "offer":         offers,
                    "docs_meta":     docs_meta_by_caseid,
                    "list_csv":      "\n".join(
                                         [",".join(str(v) for v in list_rows[0].keys())] +
                                         [",".join(str(v) for v in r.values()) for r in list_rows]
                                     ).encode() if list_rows else b"",
                    "list_json":     json.dumps(list_rows, ensure_ascii=False, indent=2).encode(),
                    "detail_json":   json.dumps(details,   ensure_ascii=False, indent=2).encode(),
                    "offer_json":    json.dumps(offers,    ensure_ascii=False, indent=2).encode(),
                }
                st.success(f"Done — {len(list_rows)} claim(s) found.", icon="✅")
            except Exception as exc:
                st.error(f"Error: {exc}", icon="🔴")

    # ── Display results (persists across reruns) ────────────────────────────
    res = st.session_state.search_results
    if res and res["list"]:
        st.divider()

        # Build offer / detail / docs lookups by caseid
        offer_by_caseid    = {str(o.get("caseid")): o for o in res["offer"]}
        detail_by_caseid   = {str(d.get("caseid")): d for d in res["detail"]}
        docs_meta_by_caseid = res.get("docs_meta") or {}

        for claim in res["list"]:
            caseid    = str(claim.get("caseid", ""))
            detail    = detail_by_caseid.get(caseid, {})
            offer     = offer_by_caseid.get(caseid, {})
            docs_meta = docs_meta_by_caseid.get(caseid, [])

            # Title: always use list data (reliable)
            claim_no  = claim.get("Claim No") or caseid
            claimant  = claim.get("Claimant", "").strip("[]").split("(")[0].strip()

            with st.expander(f"📋 {claim_no}  —  {claimant}", expanded=True):

                if not detail:
                    st.warning("Detail not loaded — showing summary from search results.", icon="⚠️")

                # ── Key fields grid ────────────────────────────────────────
                # Prefer detail fields; fall back to list fields
                def _d(detail_key, list_key=None, default="-"):
                    v = detail.get(detail_key) if detail else None
                    if not v and list_key:
                        v = claim.get(list_key)
                    return v or default

                c1, c2, c3 = st.columns(3)
                with c1:
                    st.markdown("**Insured**")
                    st.write(_d("insured", "Claimant"))
                    st.markdown("**Vehicle Reg**")
                    st.write(_d("vehicle_reg_no", "Vehicle Reg No"))
                    st.markdown("**Claim Type**")
                    st.write((_d("claim_type", "Claim Type")).split("...")[0].strip())
                with c2:
                    st.markdown("**Date of Loss**")
                    st.write(_d("date_of_loss", "Date of Loss"))
                    st.markdown("**Policy No**")
                    st.write(_d("policy_no", "Policy No"))
                    st.markdown("**Own Retention**")
                    st.write(_d("own_retention"))
                with c3:
                    st.markdown("**Claim Status**")
                    st.write(_d("claim_status"))
                    st.markdown("**Subfolder Status**")
                    st.write(_d("subfolder_status"))
                    st.markdown("**Ins. Auth. Amount**")
                    st.write(_d("ins_authed_amount"))

                st.markdown("**Repairer**")
                st.write(_d("repairer", "Repairer"))
                st.markdown("**Handling Insurer**")
                st.write(_d("handling_insurer"))
                pic = ""
                if detail:
                    raw = detail.get("handling_insurer", "")
                    if "[Handled by" in raw:
                        pic = raw.split("[Handled by")[-1].strip(" ]")
                if not pic:
                    pic = claim.get("Person in Charge", "-")
                st.markdown("**Person in Charge**")
                st.write(pic)

                # ── Offer / Insurer Report ─────────────────────────────────
                if offer:
                    st.divider()
                    st.markdown("### 📄 Insurer Report")

                    # Header info
                    h1, h2, h3 = st.columns(3)
                    with h1:
                        st.markdown("**Workshop**")
                        st.write(offer.get("workshop") or "-")
                        st.markdown("**Date**")
                        st.write(offer.get("date") or "-")
                    with h2:
                        st.markdown("**Make / Model**")
                        st.write(offer.get("make_model") or "-")
                        st.markdown("**Colour**")
                        st.write(offer.get("colour") or "-")
                    with h3:
                        st.markdown("**Chassis No**")
                        st.write(offer.get("chassis_no") or "-")
                        st.markdown("**Engine No**")
                        st.write(offer.get("engine_no") or "-")

                    # ── Cost of Claims table ───────────────────────────────
                    cost_rows = [r for r in offer.get("cost_of_claims", [])
                                 if r.get("COST OF CLAIMS")]
                    if cost_rows:
                        st.markdown("#### Cost of Claims")
                        cost_df = pd.DataFrame(cost_rows)
                        # Highlight total rows
                        def _highlight(row):
                            lbl = str(row.get("COST OF CLAIMS", ""))
                            if any(t in lbl for t in ("Total", "Gross Amount", "VAT")):
                                return ["font-weight: bold"] * len(row)
                            return [""] * len(row)
                        st.dataframe(
                            cost_df.style.apply(_highlight, axis=1),
                            use_container_width=True,
                            hide_index=True,
                        )

                    # Labour cost footer
                    lc1, lc2 = st.columns(2)
                    if offer.get("labour_cost_repairer"):
                        lc1.metric("Labour Cost (Repairer)", offer["labour_cost_repairer"])
                    if offer.get("labour_cost_jumlah"):
                        lc2.metric("Labour Cost (Approved)", offer["labour_cost_jumlah"])

                    # ── Repair Details ─────────────────────────────────────
                    for section, label in [
                        ("recommended_parts",     "🔩 Recommended Parts"),
                        ("recommended_jasa",      "🔧 Recommended Jasa (Labour)"),
                        ("recommended_lain_lain", "📦 Recommended Lain-lain"),
                    ]:
                        rows = offer.get(section, [])
                        if rows:
                            st.markdown(f"#### {label}")
                            df_section = pd.DataFrame(rows)
                            # Append subtotal row for numeric money columns
                            num_cols = [c for c in ("Repairer's", "Jumlah") if c in df_section.columns]
                            if num_cols:
                                def _parse_num(v):
                                    try:
                                        return float(str(v).replace(",", "").replace(".", ""))
                                    except Exception:
                                        return 0.0
                                subtotal = {c: "" for c in df_section.columns}
                                subtotal["Particulars"] = "Subtotal"
                                for nc in num_cols:
                                    total_val = sum(_parse_num(r.get(nc, 0)) for r in rows)
                                    subtotal[nc] = f"{total_val:,.0f}"
                                df_section = pd.concat(
                                    [df_section, pd.DataFrame([subtotal])],
                                    ignore_index=True,
                                )
                            st.dataframe(df_section, use_container_width=True, hide_index=True)

                # ── Photos / Documents ─────────────────────────────────────
                if docs_meta:
                    st.divider()
                    st.markdown("### 📷 Photos / Documents")

                    n_img_meta = sum(1 for d in docs_meta if is_image(d.get("fileext")))
                    n_doc_meta = len(docs_meta) - n_img_meta
                    st.caption(f"{n_img_meta} photo(s)  ·  {n_doc_meta} other document(s)")

                    loaded_key = f"docs_loaded_{caseid}"

                    # ── Phase 2: show loaded files ─────────────────────────
                    if loaded_key in st.session_state:
                        loaded = st.session_state[loaded_key]
                        images  = [d for d in loaded if is_image(d.get("fileext")) and d.get("bytes") and not d.get("error")]
                        nonimgs = [d for d in loaded if not is_image(d.get("fileext")) and d.get("bytes") and not d.get("error")]
                        errors  = [d for d in loaded if d.get("error")]

                        if images:
                            st.markdown(f"**Photos ({len(images)})**")
                            img_cols = st.columns(min(3, len(images)))
                            for img_i, img_doc in enumerate(images):
                                col = img_cols[img_i % 3]
                                label_txt = img_doc.get("desc") or img_doc.get("filename", "")
                                with col:
                                    st.image(img_doc["bytes"], caption=label_txt, use_container_width=True)
                                    st.download_button(
                                        f"⬇ {img_doc['filename']}",
                                        img_doc["bytes"],
                                        file_name=img_doc["filename"],
                                        key=f"img_{caseid}_{img_doc['docid']}",
                                    )

                        if nonimgs:
                            st.markdown(f"**Other documents ({len(nonimgs)})**")
                            for ni_doc in nonimgs:
                                st.download_button(
                                    f"⬇ {ni_doc.get('desc') or ni_doc['filename']}  ({ni_doc['fileext']})",
                                    ni_doc["bytes"],
                                    file_name=ni_doc["filename"],
                                    key=f"doc_{caseid}_{ni_doc['docid']}",
                                )

                        all_ok = [d for d in loaded if d.get("bytes") and not d.get("error")]
                        if all_ok:
                            import zipfile as _zf
                            zip_buf = io.BytesIO()
                            with _zf.ZipFile(zip_buf, "w", _zf.ZIP_DEFLATED) as zf:
                                for zdoc in all_ok:
                                    zf.writestr(zdoc["filename"], zdoc["bytes"])
                            zip_buf.seek(0)
                            safe_cn = claim_no.replace("/", "_")
                            st.download_button(
                                f"⬇️ Download all ({len(all_ok)} files, ZIP)",
                                zip_buf.getvalue(),
                                file_name=f"{safe_cn}_documents.zip",
                                mime="application/zip",
                                key=f"zip_{caseid}",
                            )

                        if errors:
                            st.warning(f"{len(errors)} file(s) failed: "
                                       + ", ".join(e.get("desc") or e["docid"] for e in errors))

                    # ── Phase 1: category load buttons ────────────────────
                    else:
                        st.caption("Choose what to load first (4 parallel downloads):")
                        btn_col1, btn_col2, btn_col3 = st.columns(3)

                        img_meta  = [d for d in docs_meta if is_image(d.get("fileext"))]
                        doc_meta  = [d for d in docs_meta if not is_image(d.get("fileext"))]

                        load_filter = None
                        if btn_col1.button(
                            f"📷 Photos only ({n_img_meta})",
                            key=f"load_img_{caseid}",
                            help=f"~{max(1, n_img_meta // 20)}s",
                        ):
                            load_filter = "images"
                        if btn_col2.button(
                            f"📄 Documents only ({n_doc_meta})",
                            key=f"load_doc_{caseid}",
                            help=f"~{max(1, n_doc_meta // 20)}s",
                        ):
                            load_filter = "docs"
                        if btn_col3.button(
                            f"📥 Load all ({len(docs_meta)})",
                            key=f"load_all_{caseid}",
                            help=f"~{max(1, len(docs_meta) // 20)}s",
                        ):
                            load_filter = "all"

                        if load_filter:
                            subset = (
                                img_meta  if load_filter == "images" else
                                doc_meta  if load_filter == "docs"   else
                                docs_meta
                            )
                            label = (
                                f"{len(subset)} photo(s)"      if load_filter == "images" else
                                f"{len(subset)} document(s)"   if load_filter == "docs"   else
                                f"all {len(subset)} file(s)"
                            )
                            with st.spinner(f"Downloading {label} with 4 parallel workers…"):
                                try:
                                    import tempfile as _tf, pathlib as _pl
                                    userid2, password2 = _credentials(env)
                                    sess2 = PortalSession()
                                    sess2.login(userid2, password2)
                                    tmp_dir = _pl.Path(_tf.mkdtemp(prefix="portal_docs_"))
                                    manifest = _scrape_documents_subset(sess2, caseid, subset, tmp_dir)
                                    for entry in manifest:
                                        fpath = tmp_dir / entry["filename"]
                                        entry["bytes"] = fpath.read_bytes() if fpath.exists() and not entry["error"] else b""
                                    st.session_state[loaded_key] = manifest
                                    st.rerun()
                                except Exception as exc:
                                    st.error(f"Failed to load documents: {exc}")

        # ── Download buttons (always visible once results loaded) ───────────
        st.divider()
        st.markdown("**Download results**")
        dl1, dl2, dl3, dl4 = st.columns(4)
        if res["list_csv"]:
            dl1.download_button("⬇ claims_list.csv",   res["list_csv"],   "claims_list.csv",   "text/csv",             key="dl_csv")
        if res["list_json"]:
            dl2.download_button("⬇ claims_list.json",  res["list_json"],  "claims_list.json",  "application/json",     key="dl_list")
        if res["detail_json"]:
            dl3.download_button("⬇ claims_detail.json",res["detail_json"],"claims_detail.json","application/json",     key="dl_detail")
        if res["offer_json"]:
            dl4.download_button("⬇ claims_offer.json", res["offer_json"], "claims_offer.json", "application/json",     key="dl_offer")


# ══════════════════════════════════════════════════════════════════════════════
# TAB 3 — Open Claims by Status
# ══════════════════════════════════════════════════════════════════════════════

# Persist results across reruns (download-button clicks trigger reruns)
if "open_claims_results" not in st.session_state:
    st.session_state.open_claims_results = None  # dict: df, csv_bytes, xlsx_bytes

# Statuses available for the new tab (all known stat codes from STAT_LABELS)
_OPEN_STAT_OPTIONS = sorted(STAT_LABELS.keys())

with tab_open:
    st.header("Open Claims by Status")
    st.caption(
        "Fetches the live Open Claims list for selected statuses from the claims portal."
    )

    selected_stats = st.multiselect(
        "Statuses to fetch",
        options=_OPEN_STAT_OPTIONS,
        default=[0, 1, 27],
        format_func=lambda s: f"{s} — {STAT_LABELS.get(s, str(s))}",
    )

    fetch_open_btn = st.button(
        "📥 Fetch open claims",
        type="primary",
        disabled=not ok or not selected_stats,
    )

    if fetch_open_btn and selected_stats:
        st.session_state.open_claims_results = None  # clear previous
        log_ph3 = st.empty()
        open_log_lines: list[str] = []

        def _open_log(msg: str):
            open_log_lines.append(msg)
            log_ph3.code("\n".join(open_log_lines[-80:]), language="")

        with st.spinner("Logging in and fetching claim lists…"):
            try:
                userid, password = _credentials(env)
                sess3 = PortalSession()
                _open_log(f"Logging in to {env.upper()}…")
                sess3.login(userid, password)
                _open_log(f"Logged in — USID={sess3.params.get('USID')}")

                all_rows: list[dict] = []

                for stat in selected_stats:
                    label = STAT_LABELS.get(stat, str(stat))
                    _open_log(f"Fetching stat {stat} ({label})…")
                    rows, _ = _scrape_list(sess3, stat)
                    for row in rows:
                        row["Status"]    = label
                        row["MRMCaseID"] = "ID" + str(row.get("caseid", ""))
                    all_rows.extend(rows)
                    _open_log(f"  → {len(rows)} claim(s) for {label}.")

                # Build DataFrame: pin synthetic columns first, then all page
                # columns (whatever names c.Col() returned), then caseid last.
                df_open = pd.DataFrame(all_rows)
                pin_first = ["Status", "MRMCaseID"]
                pin_last  = ["caseid"]
                page_cols = [c for c in df_open.columns
                             if c not in pin_first and c not in pin_last]
                ordered_cols = [c for c in pin_first if c in df_open.columns] \
                             + page_cols \
                             + [c for c in pin_last if c in df_open.columns]
                df_open = df_open[ordered_cols]

                # CSV bytes
                csv_bytes = df_open.to_csv(index=False).encode()

                # XLSX bytes (in-memory)
                xlsx_buf = io.BytesIO()
                with pd.ExcelWriter(xlsx_buf, engine="openpyxl") as writer:
                    df_open.to_excel(writer, index=False, sheet_name="Open Claims")
                xlsx_bytes = xlsx_buf.getvalue()

                st.session_state.open_claims_results = {
                    "df":         df_open,
                    "csv_bytes":  csv_bytes,
                    "xlsx_bytes": xlsx_bytes,
                    "stats":      selected_stats,
                }
                _open_log(f"Done — {len(all_rows)} claim(s) total.")
                st.success(f"Fetched {len(all_rows)} claim(s) across {len(selected_stats)} status(es).", icon="✅")

            except Exception as exc:
                st.error(f"Error: {exc}", icon="🔴")
                import traceback
                st.code(traceback.format_exc(), language="")

    # ── Display results (persists across reruns) ────────────────────────────
    oc = st.session_state.open_claims_results
    if oc is not None and oc.get("df") is not None:
        df_oc = oc["df"]
        st.divider()

        # Per-status metric row
        status_counts = df_oc["Status"].value_counts() if "Status" in df_oc.columns else {}
        metric_cols = st.columns(max(len(status_counts), 1))
        for col_widget, (status_name, cnt) in zip(metric_cols, status_counts.items()):
            col_widget.metric(status_name, cnt)

        st.dataframe(df_oc, use_container_width=True, hide_index=True)

        # Download buttons
        st.divider()
        st.markdown("**Download results**")
        dl_c1, dl_c2 = st.columns(2)
        dl_c1.download_button(
            "⬇ open_claims.csv",
            data=oc["csv_bytes"],
            file_name="open_claims.csv",
            mime="text/csv",
            key="open_dl_csv",
        )
        dl_c2.download_button(
            "⬇ open_claims.xlsx",
            data=oc["xlsx_bytes"],
            file_name="open_claims.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="open_dl_xlsx",
        )
