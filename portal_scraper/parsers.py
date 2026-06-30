"""
HTML parsers for the claims portal / Fermion claim pages.

Each parser takes an HTML string and returns a list of dicts (or a single dict).
All parsing is done with BeautifulSoup so it can be developed/tested offline
against saved fixture files.

Column names are taken directly from the UI screenshot headers.
"""

import re
from typing import Any

from bs4 import BeautifulSoup, Tag


# ---------------------------------------------------------------------------
# Document / photo helpers
# ---------------------------------------------------------------------------

IMAGE_EXTS: frozenset[str] = frozenset({"JPG", "JPEG", "PNG", "GIF", "JPE"})


def is_image(fileext: str | None) -> bool:
    """Return True if the file extension is a displayable image type."""
    return (fileext or "").strip().upper() in IMAGE_EXTS


# ---------------------------------------------------------------------------
# 1. Claim list page (dsp_maindtl)
# ---------------------------------------------------------------------------

def parse_pagination_cursor(html: str) -> dict | None:
    """
    Extract the cursor parameters embedded by the server for next-page navigation.

    The page renders two JS arrays:
        nextpage.push({ name: "NEXTCASEID", value: "47202" });
        nextpage.push({ name: "NEXTRCASEID", value: "47202" });
        nextpage.push({ name: "NEXTDT", value: "" });
        prevpage.push({ name: "PREVDT", value: "2026-04-17 11:02:47.4" });
        prevpage.push({ name: "PREVCASEID", value: "48187" });
        prevpage.push({ name: "PREVRCASEID", value: "48187" });

    These are merged into a single flat dict and returned.
    Returns None when there is no next page (no nextpage.push calls found).
    """
    # Extract all name/value pairs from nextpage.push and prevpage.push
    pushes = re.findall(
        r'(?:nextpage|prevpage)\.push\s*\(\s*\{\s*name\s*:\s*"([^"]+)"\s*,\s*value\s*:\s*"([^"]*)"\s*\}\s*\)',
        html,
    )
    if not pushes:
        return None
    return {name: value for name, value in pushes}


def parse_claim_list(html: str) -> tuple[list[dict], int]:
    """
    Parse the claim list page.

    The live server renders data via a custom SVCTblList JavaScript library.
    Each claim row is a JS call:  c.G(caseid, claimant, claim_type, branch,
        vehicle_reg, date_of_loss, claim_no, policy_no, person_in_charge,
        repairer, submitted_date, adjuster, adj_asg_date,
        last_modified_offer, final_bill_date, orig_final_bill_date, row_no)

    Returns:
        (rows, total_count)
    """
    rows = _parse_cg_rows(html)
    total_count = len(rows)

    # Also try extracting the displayed total from the span
    m = re.search(r"Total\s*:\s*No\.\s*\d+\s*-\s*\d+(?:\s*of\s*(\d+))?", html)
    if m and m.group(1):
        total_count = int(m.group(1))

    return rows, total_count


def _parse_cg_rows(html: str) -> list[dict]:
    """
    Extract all c.G(...) rows from the SVCTblList JavaScript in the page.

    c.G(caseid, v0, v1, …) argument order is fixed across all stat codes:
      0:Claimant  1:Claim Type  2:Branch  3:Vehicle Reg No  4:Date of Loss
      5:Claim No  6:Policy No   7:Person in Charge  8:Repairer
      9:Submitted Date  10:Adjuster  11:Adj Asg Date
      12:Last Modified / Offer Amt  13:Final Bill Date
      14:Orig Final Bill Date  15:Row No

    Some arguments are not plain strings — e.g. the Branch column for labelled
    rows (Live Streaming / Normal/Empty) is:
        "HQ<div ...>"+ JSVCLabelList(new Array("Normal/Empty","#002855","#FFFFFF")) +"</div>"
    Naively extracting every quoted substring would pull the colour-code strings
    out as phantom extra columns, shifting all subsequent fields.

    Fix: split the argument list at commas that are *not* inside quotes or
    parentheses, then render each top-level expression individually:
      • JSVCLabelList(new Array("Label", …)) → first string only (the human label)
      • All remaining string literals are concatenated, JS-unescaped, HTML-stripped.
    """
    fixed_headers = [
        "Claimant", "Claim Type", "Branch", "Vehicle Reg No",
        "Date of Loss", "Claim No", "Policy No", "Person in Charge",
        "Repairer", "Submitted Date", "Adjuster", "Adj Asg Date",
        "Last Modified / Offer Amt", "Final Bill Date", "Orig Final Bill Date",
        "Row No",
    ]

    def _unescape_js(s: str) -> str:
        return (s.replace("\\\\", "\x00BS\x00")
                 .replace("\\n", "\n").replace("\\t", "\t").replace("\\r", "\r")
                 .replace('\\"', '"').replace("\\'", "'")
                 .replace("\x00BS\x00", "\\"))

    def _split_args(s: str) -> list[str]:
        """Split on top-level commas (not inside quotes or parens/brackets)."""
        args: list[str] = []
        depth = 0
        in_str = False
        esc = False
        cur: list[str] = []
        for ch in s:
            if esc:
                cur.append(ch); esc = False; continue
            if ch == '\\':
                cur.append(ch); esc = True; continue
            if ch == '"':
                in_str = not in_str; cur.append(ch); continue
            if not in_str:
                if ch in '([':
                    depth += 1
                elif ch in ')]':
                    depth -= 1
                elif ch == ',' and depth == 0:
                    args.append(''.join(cur)); cur = []; continue
            cur.append(ch)
        if cur:
            args.append(''.join(cur))
        return args

    def _render_arg(arg: str) -> str:
        """Convert one c.G argument expression to a clean text value."""
        # JSVCLabelList(new Array("Label", "#RRGGBB", "#FFFFFF")) → "Label"
        arg = re.sub(
            r'JSVCLabelList\s*\(\s*new Array\s*\(\s*"([^"]*)"[^)]*\)\s*\)',
            r'"\1"',
            arg,
        )
        # Collect all remaining string literals
        strings = re.findall(r'"((?:[^"\\]|\\.)*)"', arg)
        val = _unescape_js("".join(strings))
        val = re.sub(r"<[^>]+>", " ", val)   # strip HTML tags
        return " ".join(val.split())           # collapse whitespace

    rows = []
    pattern = re.compile(r'c\.G\s*\(\s*(\d+)\s*,\s*(.*?)\s*\)\s*;', re.DOTALL)
    for m in pattern.finditer(html):
        caseid = m.group(1)
        parts = _split_args(m.group(2))
        row: dict[str, Any] = {"caseid": caseid}
        for i, arg in enumerate(parts):
            key = fixed_headers[i] if i < len(fixed_headers) else f"col_{i}"
            row[key] = _render_arg(arg)
        rows.append(row)

    return rows


def _parse_total_count(soup: BeautifulSoup) -> int:
    """Extract integer from 'Total : No. 1 - 21 of 21'."""
    text = soup.get_text(" ", strip=True)
    m = re.search(r"Total\s*:\s*No\.\s*\d+\s*-\s*\d+\s*of\s*(\d+)", text, re.IGNORECASE)
    return int(m.group(1)) if m else 0


def _extract_caseid_from_row(tr: Tag) -> str | None:
    """Find a caseid=NNN in any href within the row."""
    for a in tr.find_all("a", href=True):
        m = re.search(r"caseid=(\d+)", a["href"], re.IGNORECASE)
        if m:
            return m.group(1)
    return None


# ---------------------------------------------------------------------------
# 2. Claim detail page (dsp_clmheader)
# ---------------------------------------------------------------------------

def parse_claim_detail(html: str) -> dict:
    """
    Parse the CLAIM SUBFOLDER DETAILS section and the CLAIM REGISTERED section.

    Returns a flat dict with all extracted fields.
    """
    soup = BeautifulSoup(html, "lxml")
    detail: dict[str, Any] = {}

    # --- CLAIM SUBFOLDER DETAILS ---
    # The section uses a 2-col label/value layout inside a table or div.
    # We look for known label texts and grab the adjacent text.
    label_map = {
        "Insured:":              "insured",
        "Vehicle Reg. No.:":     "vehicle_reg_no",
        "Claim Type:":           "claim_type",
        "Date of Loss:":         "date_of_loss",
        "Policy/Cover Note No.:": "policy_no",
        "Own Retention:":        "own_retention",
        "Repairer:":             "repairer",
        "Handling Insurer:":     "handling_insurer",
        "Adjuster:":             "adjuster",
        "Pengemudi/Custodian:":  "driver_custodian",
    }
    detail.update(_extract_label_values(soup, label_map))

    # --- CLAIM REGISTERED section ---
    registered_map = {
        "Clm. No":      "claim_reg_no",
        "Policy No.":   "policy_no_reg",
        "Claim Status": "claim_status",
    }
    detail.update(_extract_label_values(soup, registered_map))

    # Extract MRMCaseID embedded in the page text, e.g. "MRMCaseID: ID6506"
    m = re.search(r"MRMCaseID:\s*(\w+)", soup.get_text())
    if m:
        detail["mrm_case_id"] = m.group(1)

    # Subfolder tracking table — first row is a merged title; actual column headers
    # are in the second row.  Use a dedicated extractor to handle this.
    tracking = _parse_tracking_table(soup)
    if tracking:
        detail["subfolder_status"]  = tracking.get("Status", "")
        detail["ins_authed_amount"] = tracking.get("Ins Auth'ed", "")

    # Subfolder list table: No / Subfolder / SubCode / Reg No / Claimant / PIC / Status
    subfolder_table = _find_table_with_header(soup, "Subfolder")
    if subfolder_table:
        detail["subfolders"] = _parse_simple_table(subfolder_table)

    return detail


# ---------------------------------------------------------------------------
# 3. Offer / DV print page (the Kurnia breakdown)
# ---------------------------------------------------------------------------

def parse_offer(html: str) -> dict:
    """
    Parse the offer/DV print page with:
      - Header (No. Klaim, Bengkel, Tanggal)
      - Reference (Tertanggung, No. Polis, Tanggal Kejadian, Jenis Klaim)
      - Vehicle description
      - Total Offer amounts (Approved Gross, VAT, Net after WHT, etc.)
      - Cost of Claims table (Parts, Labour, Cat, etc.)

    Returns a flat dict; nested tables become lists of dicts.
    """
    soup = BeautifulSoup(html, "lxml")
    offer: dict[str, Any] = {}

    # Header fields — labels have trailing colons in the HTML
    header_map = {
        "No. Klaim:":  "claim_no",
        "Bengkel:":    "workshop",
        "Tanggal:":    "date",
    }
    offer.update(_extract_label_values(soup, header_map))

    # Reference section
    ref_map = {
        "Tertanggung/Pengklaim:": "insured",
        "No. Polis:":             "policy_no",
        "Tanggal Kejadian:":      "date_of_loss",
        "Jenis Klaim":            "claim_type",   # no colon in HTML
    }
    offer.update(_extract_label_values(soup, ref_map))

    # Vehicle section
    vehicle_map = {
        "Nomor Polisi:":   "vehicle_reg_no",
        "Make & Model:":   "make_model",
        "Type:":           "vehicle_type",
        "No. Mesin:":      "engine_no",
        "Reg. Date:":      "reg_date",
        "No. Rangka:":     "chassis_no",
        "Warna Kendaraan": "colour",   # no colon in HTML
    }
    offer.update(_extract_label_values(soup, vehicle_map))

    # Total Offer amounts
    amount_map = {
        "Rep. Gross Total:":       "rep_gross_total",
        "Approved Gross Total:":   "approved_gross_total",
        "Approved Gross Amount:":  "approved_gross_amount",
        "Gross Offer with Costs:": "gross_offer_with_costs",
        "Nett Amount (after WHT):": "nett_after_wht",
    }
    offer.update(_extract_label_values(soup, amount_map))
    # VAT and WHT labels contain % which varies — use regex fallback
    for pattern, key in [
        (r"VAT \(PPN\)[^:]*:", "vat_ppn"),
        (r"WHT \(PPH\)[^:]*:", "wht_pph"),
        (r"eSourcing:", "esourcing"),
    ]:
        m = re.search(pattern + r"\s*</td>\s*<td[^>]*>([^<]+)", soup.decode_contents(), re.IGNORECASE)
        if m:
            offer[key] = m.group(1).strip()

    # Cost of Claims table (Parts, Labour, etc.)
    cost_table = _find_table_with_header(soup, "COST OF CLAIMS")
    if cost_table is None:
        cost_table = _find_table_near_text(soup, "COST OF CLAIMS")
    if cost_table:
        offer["cost_of_claims"] = _parse_simple_table(cost_table)

    # REPAIR DETAILS — Recommended sections (line-item breakdown)
    offer["recommended_parts"]     = _parse_recommended_section(soup, "Recommended Parts")
    offer["recommended_lain_lain"] = _parse_recommended_section(soup, "Recommended Item Lain-lain")
    offer["recommended_jasa"]      = _parse_recommended_section(soup, "Recommended Jasa")

    # Labour Cost footer from the Jasa table (inclusive of taxes)
    m = re.search(
        r"Labour Cost \(inclusive of taxes\)\s*\(Rp\)[^<]*</[^>]+>\s*<[^>]+>([^<]+)<[^>]+>\s*<[^>]+>([^<]+)",
        soup.decode_contents(),
        re.IGNORECASE,
    )
    if m:
        offer["labour_cost_repairer"] = m.group(1).strip()
        offer["labour_cost_jumlah"]   = m.group(2).strip()

    return offer


# ---------------------------------------------------------------------------
# Offer helpers
# ---------------------------------------------------------------------------

def _parse_recommended_section(soup: BeautifulSoup, section_title: str) -> list[dict]:
    """
    Parse one of the three REPAIR DETAILS subsections:
      "Recommended Parts", "Recommended Item Lain-lain", "Recommended Jasa"

    Each section is a <div> with the title text, followed by a <table>.
    The table has a <thead> with column names and a <tbody> with data rows.
    Rows with colspan (group headers like "Item Jasa") are skipped.
    Returns [] when the section says "There are no new ... selected."
    """
    needle = section_title.lower()
    for div in soup.find_all("div"):
        if div.get_text(strip=True).lower() == needle:
            tbl = div.find_next("table")
            if not tbl:
                return []
            # Column headers from <thead> first real header row
            thead = tbl.find("thead")
            headers = []
            if thead:
                for tr in thead.find_all("tr"):
                    cells = tr.find_all(["th", "td"])
                    texts = [_cell_text(c) for c in cells]
                    if any(texts):
                        headers = texts
                        break
            rows = []
            tbody = tbl.find("tbody")
            source = tbody if tbody else tbl
            for tr in source.find_all("tr"):
                cells = tr.find_all(["td", "th"])
                # Skip group-header rows (colspan, no numeric first cell)
                if len(cells) == 1 or any(
                    int(c.get("colspan", 1)) > 2 for c in cells
                ):
                    continue
                row = {}
                for i, cell in enumerate(cells):
                    key = headers[i] if i < len(headers) else f"col_{i}"
                    row[key] = _cell_text(cell)
                if any(row.values()):
                    rows.append(row)
            return rows
    return []


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _parse_tracking_table(soup: BeautifulSoup) -> dict:
    """
    Parse the CLAIM SUBFOLDER TRACKING table, which has a merged title row
    as row 0 and actual column headers in row 1.

    Returns a dict of {header: value} for the first data row (the "Main" subfolder).
    """
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 3:
            continue
        # Row 0 should be the merged "CLAIM SUBFOLDER TRACKING" title
        if "CLAIM SUBFOLDER TRACKING" not in rows[0].get_text():
            continue
        # Row 1 has the real headers
        headers = [_cell_text(c) for c in rows[1].find_all(["td", "th"])]
        # Row 2 is the first data row ("Main")
        cells = rows[2].find_all(["td", "th"])
        return {headers[i]: _cell_text(cells[i]) for i in range(min(len(headers), len(cells)))}
    return {}


def _find_table_with_header(soup: BeautifulSoup, header_text: str) -> Tag | None:
    """
    Find a <table> that contains a cell whose text includes header_text.
    Searches case-insensitively.
    """
    needle = header_text.lower()
    for table in soup.find_all("table"):
        for cell in table.find_all(["th", "td"]):
            if needle in cell.get_text(strip=True).lower():
                return table
    return None


def _find_table_near_text(soup: BeautifulSoup, text: str) -> Tag | None:
    """Find the first <table> that appears after a tag containing text."""
    needle = text.lower()
    for tag in soup.find_all(True):
        if needle in tag.get_text(strip=True).lower():
            # Return the next sibling table or the parent's next sibling table
            sib = tag.find_next("table")
            if sib:
                return sib
    return None


def _table_headers(table: Tag) -> list[str]:
    """Extract header text from the first <tr> of a table."""
    first_row = table.find("tr")
    if not first_row:
        return []
    return [_cell_text(th) for th in first_row.find_all(["th", "td"])]


def _parse_simple_table(table: Tag) -> list[dict]:
    """Turn an HTML table into a list of dicts using the first row as keys."""
    headers = _table_headers(table)
    rows = []
    for tr in table.find_all("tr")[1:]:
        cells = tr.find_all(["td", "th"])
        if not cells:
            continue
        row = {}
        for i, cell in enumerate(cells):
            key = headers[i] if i < len(headers) else f"col_{i}"
            row[key] = _cell_text(cell)
        rows.append(row)
    return rows


def _extract_label_values(soup: BeautifulSoup, label_map: dict[str, str]) -> dict:
    """
    For each label in label_map, find a <td>/<th> whose text IS exactly the label
    (case-insensitive, after stripping), then return the text of the next sibling td.

    Uses exact match to avoid false positives from large merged header cells that
    contain the label as a substring.
    """
    result = {}
    full_text = soup.get_text(" ")

    for label, key in label_map.items():
        needle = label.strip().lower()
        found = False

        # Exact match: cell text == label (after stripping)
        for cell in soup.find_all(["td", "th"]):
            if cell.get_text(strip=True).lower() == needle:
                next_td = cell.find_next_sibling("td")
                if next_td:
                    result[key] = _cell_text(next_td)
                    found = True
                    break

        if not found:
            # Fallback: regex in plain text "Label: value" or "Label  value"
            m = re.search(
                rf"\b{re.escape(label)}\b\s*[:\s]+([^\n\r]{{1,120}})",
                full_text,
                re.IGNORECASE,
            )
            if m:
                result[key] = m.group(1).strip()

    return result


def _cell_text(cell: Tag) -> str:
    """Get clean inner text of a BeautifulSoup tag, collapsing whitespace."""
    return " ".join(cell.get_text(" ", strip=True).split())


# ---------------------------------------------------------------------------
# KPI Claims Registration detail parser
# ---------------------------------------------------------------------------

def parse_kpi_clmreg_detail(html: str) -> tuple[list[dict], int]:
    """
    Parse the HTML table from fusebox=MTRreportsI&fuseaction=dsp_kpi_clmreg_dtl.

    The server returns an HTML document whose body is a single <table> of 13
    columns.  Rows are interspersed with:
      - clsColumnHeader   — header row (skip)
      - clsColumnSubHeader — Support-Staff group heading → sets current User_Regist
      - clsRptTotal       — "Sub Average" / "Average (Total cases: N)" (skip / extract)
      - clsRptNote        — footnotes (skip)
      - blank <tr>        — spacers (skip)
      - normal <tr>       — data rows (emit)

    Returns (rows, total_cases) where total_cases is from the footer line
    "Average (Total cases: N)" — use it to sanity-check parse completeness.

    Each row dict has keys matching the target schema columns 1–12 + user_regist:
        Claim_No, claim_type, internal_file_no, policy_no, vehicle_no,
        date_of_loss, PIC_name, registered_by, linked_by,
        reported_date, claim_reg_date, days_diff, user_regist
    """
    import re as _re
    soup = BeautifulSoup(html, "lxml")

    rows: list[dict] = []
    total_cases: int = 0
    current_group: str = ""

    # The report table is the first (and only) <table border="1"> in the page
    table = soup.find("table", attrs={"border": "1"})
    if not table:
        return [], 0

    for tr in table.find_all("tr"):
        cls = " ".join(tr.get("class", []))

        if "clsColumnHeader" in cls:
            continue  # header row

        if "clsColumnSubHeader" in cls:
            current_group = _cell_text(tr).strip()
            continue

        if "clsRptNote" in cls:
            continue

        if "clsRptTotal" in cls:
            # Grab the "Average (Total cases: N)" footer count
            text = _cell_text(tr)
            m = _re.search(r"Total cases:\s*(\d+)", text)
            if m:
                total_cases = int(m.group(1))
            continue

        cells = tr.find_all("td")
        if len(cells) < 13:
            continue  # spacer or structural row

        # col 0 = row number (skip)
        row = {
            "Claim_No":        _cell_text(cells[1]),
            "claim_type":      _cell_text(cells[2]),
            "internal_file_no":_cell_text(cells[3]),
            "policy_no":       _cell_text(cells[4]),
            "vehicle_no":      _cell_text(cells[5]),
            "date_of_loss":    _cell_text(cells[6]),
            "PIC_name":        _cell_text(cells[7]),
            "registered_by":   _cell_text(cells[8]),
            "linked_by":       _cell_text(cells[9]),
            "reported_date":   _cell_text(cells[10]),
            "claim_reg_date":  _cell_text(cells[11]),
            "days_diff":       _cell_text(cells[12]),
            "user_regist":     current_group,
        }
        if not row["Claim_No"]:
            continue  # skip blank rows
        rows.append(row)

    return rows, total_cases


# ---------------------------------------------------------------------------
# 5. Document list page (dsp_docview)
# ---------------------------------------------------------------------------

def parse_document_list(html: str) -> list[dict]:
    """
    Parse the claim Documents page (fusebox=MTRdoc&fuseaction=dsp_docview).

    The page renders documents as JS calls:
        SVCDOCObjCo(ds, coid, "Company Name")   ← sets current company/workshop
        SVCDOCObjRow(ds, idocid, idocdefid, idocclassid, iorder, icrtcosecpos,
                     dtfinalon, vadocdesc, vadoccmmt, dtrevokedon, fileext,
                     thumbexist, docperm, doccanedit, chksel, bcoread,
                     bcocontrol, dtfiling, vaboxcode, boxfinal, boxdel,
                     docstat, docremarks, extparam, newflag, labellist,
                     labelobj, tmplid, revokeStat, revokeNotes, urlback,
                     dateformat_dash, latlng_decimal_degrees, link_google_map,
                     device_photo, redirect, notitle, dtfinalonEpoch,
                     docprefix, islinkedurl)

    Positions we care about (0-based, after ds):
        0  idocid       — numeric doc id
        5  dtfinalon    — finalized date string  "DD/MM/YY HH:MM"
        6  vadocdesc    — document description   "Tampak Depan Kiri"
        9  dtrevokedon  — revoke date (empty = active)
        10 fileext      — "JPG" / "HTM" / "PDF" / …
        11 thumbexist   — 1 if thumbnail available
        37 docprefix    — prefix string for dsp_getfile URL

    Returns a list of dicts, all docs (images and non-images).  Each dict:
        {docid, desc, fileext, finalized_on, revoked_on, thumb, doc_prefix, co_name}
    """
    docs: list[dict] = []
    current_co: str = ""

    # SVCDOCObjCo — company/workshop name
    co_pattern = re.compile(
        r'SVCDOCObjCo\s*\([^,]+,\s*\d+\s*,\s*"([^"]*)"',
        re.IGNORECASE,
    )

    # SVCDOCObjRow — one positional-arg row per document
    row_pattern = re.compile(
        r'SVCDOCObjRow\s*\(\s*ds\s*,\s*(.*?)\s*\)\s*;',
        re.DOTALL | re.IGNORECASE,
    )

    # Walk the JS in document order so co_name tracks correctly
    last_end = 0
    for co_m in co_pattern.finditer(html):
        # Emit any SVCDOCObjRow calls that appeared before this SVCDOCObjCo
        segment = html[last_end:co_m.start()]
        for row_m in row_pattern.finditer(segment):
            doc = _parse_docrow_args(row_m.group(1), current_co)
            if doc:
                docs.append(doc)
        current_co = co_m.group(1)
        last_end = co_m.end()

    # Rows after the last SVCDOCObjCo
    for row_m in row_pattern.finditer(html, last_end):
        doc = _parse_docrow_args(row_m.group(1), current_co)
        if doc:
            docs.append(doc)

    return docs


def _parse_docrow_args(args_str: str, co_name: str) -> dict | None:
    """
    Split the comma-separated args of one SVCDOCObjRow call and extract
    the fields we need.  Handles quoted strings, null, undefined, numbers,
    and nested objects at the top level.
    """
    args = _split_js_args(args_str)
    if len(args) < 11:
        return None

    def _unquote(s: str) -> str:
        s = s.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            return s[1:-1]
        if s.lower() in ("null", "undefined", ""):
            return ""
        return s

    docid       = _unquote(args[0])
    finalized   = _unquote(args[5])
    desc        = _unquote(args[6])
    # args[7] = vadoccmmt,  args[8] = dtrevokedon,
    # args[9] = fileext,    args[10] = thumbexist
    revoked     = _unquote(args[8])
    fileext_raw = _unquote(args[9]).upper()
    thumb       = _unquote(args[10]) if len(args) > 10 else ""
    doc_prefix  = _unquote(args[37]) if len(args) > 37 else ""

    if not docid or not docid.isdigit():
        return None

    return {
        "docid":        docid,
        "desc":         desc,
        "fileext":      fileext_raw,
        "finalized_on": finalized,
        "revoked_on":   revoked,
        "thumb":        thumb,
        "doc_prefix":   doc_prefix,
        "co_name":      co_name,
    }


def _split_js_args(args_str: str) -> list[str]:
    """
    Split a JS argument list string on top-level commas
    (respecting quoted strings, parentheses, brackets, braces).
    """
    args: list[str] = []
    depth = 0
    in_str = False
    esc = False
    current: list[str] = []

    for ch in args_str:
        if esc:
            current.append(ch)
            esc = False
            continue
        if ch == "\\" and in_str:
            current.append(ch)
            esc = True
            continue
        if ch == '"' and not in_str:
            in_str = True
            current.append(ch)
            continue
        if ch == '"' and in_str:
            in_str = False
            current.append(ch)
            continue
        if in_str:
            current.append(ch)
            continue
        if ch in "([{":
            depth += 1
            current.append(ch)
            continue
        if ch in ")]}":
            depth -= 1
            current.append(ch)
            continue
        if ch == "," and depth == 0:
            args.append("".join(current).strip())
            current = []
            continue
        current.append(ch)

    if current or args:
        args.append("".join(current).strip())

    return args
