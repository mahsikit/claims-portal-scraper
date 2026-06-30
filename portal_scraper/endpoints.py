"""
URL builders for every known the claims portal fuseaction.

All URLs are GET requests; the session holds the auth cookies (CFID/CFTOKEN).
USID and RID are appended by the session layer (session.py).
"""

import urllib.parse
from datetime import date as _date

import config


def url_home(session_params: dict) -> str:
    """Claims Home (dsp_home)."""
    p = {
        "fusebox": "MTRroot",
        "fuseaction": "dsp_home",
        **session_params,
    }
    return _build(p)


def url_claim_list(stat: int, setpage: int, session_params: dict) -> str:
    """
    Claim list page 1 (dsp_maindtl). Use url_claim_list_cursor() for subsequent pages.

    stat=8  → Pending for Payment
    See config.STAT_LABELS for the full map.
    """
    p = {
        "fusebox":    "MTRinsurer",
        "fuseaction": "dsp_maindtl",
        "stat":       stat,
        "totalcase":  0,
        "setpage":    setpage,
        "personal":   0,
        **session_params,
    }
    return _build(p)


def url_claim_list_cursor(
    stat: int,
    page_num: int,
    cursor: dict,
    session_params: dict,
) -> str:
    """
    Build the 'next page' URL using the cursor dict returned by parse_pagination_cursor().

    The browser's setPage(p, ps=100, step=1, lastpage=0, lastpagesize=0) call builds:
        dsp_maindtl&stat=N&totalcase=0&setpage=1&personal=0&
        PS=100&m=1&P={page_num}&
        {cursor params: NEXTCASEID, NEXTRCASEID, NEXTDT, PREVDT, PREVCASEID, PREVRCASEID}&
        FILTER=&S=1&{mtoken}
    """
    p = {
        "fusebox":    "MTRinsurer",
        "fuseaction": "dsp_maindtl",
        "stat":       stat,
        "totalcase":  0,
        "setpage":    1,
        "personal":   0,
        "PS":         100,
        "m":          1,
        "P":          page_num,
        **cursor,          # NEXTCASEID, NEXTRCASEID, NEXTDT, PREVDT, PREVCASEID, PREVRCASEID
        "FILTER":     "",
        "S":          1,
        **session_params,
    }
    return _build(p)


def url_claim_detail(caseid: int | str, session_params: dict) -> str:
    """Claim subfolder detail page (dsp_clmheader)."""
    p = {
        "fusebox": "MTRinsurer",
        "fuseaction": "dsp_clmheader",
        "caseid": caseid,
        **session_params,
    }
    return _build(p)


def url_offer_print(caseid: int | str, session_params: dict) -> str:
    """
    Insurer Report / offer print page — confirmed from Insurer Report.mhtml:
    fusebox=MTRclaim, fuseaction=gen_docview, doctype=INSRPT, corole=2
    """
    p = {
        "fusebox":    "MTRclaim",
        "fuseaction": "gen_docview",
        "caseid":     caseid,
        "doctype":    "INSRPT",
        "corole":     2,
        **session_params,
    }
    return _build(p)


def url_documents(caseid: int | str, session_params: dict) -> str:
    """
    Document list for a claim — confirmed from page JS (AddToMenubar "Documents").
    fusebox=MTRdoc, fuseaction=dsp_docview, domainid=1, corole=2
    """
    p = {
        "fusebox": "MTRdoc",
        "fuseaction": "dsp_docview",
        "domainid": 1,
        "objid": caseid,
        "corole": 2,
        **session_params,
    }
    return _build(p)


def url_doc_getfile(
    docid: int | str,
    session_params: dict,
    *,
    corole: int = 2,
    prefix: str = "",
    ftype: int = 3,
) -> str:
    """
    Direct file download URL (SVCDOCAttView → dsp_getfile, ftype=3).

    Confirmed from SVCdoc10039-mvs.js SVCDOCAttView():
        index.cfm?fusebox=SVCdoc&fuseaction=dsp_getfile
            &docid=<id>&prefix=<prefix>&corole=2&<mtoken>&ftype=3

    The server 302-redirects to the CloudFront signed URL; requests follows
    automatically.  ftype=3 = download (ftype=2 = viewer).
    RID does NOT rotate on binary responses, so the caller must NOT call
    get() for these — use session.get_binary() instead.
    """
    p = {
        "fusebox":    "SVCdoc",
        "fuseaction": "dsp_getfile",
        "docid":      docid,
        "prefix":     prefix,
        "corole":     corole,
        **session_params,
        "ftype":      ftype,
    }
    return _build(p)


def url_search(srch: str, srchtype: int, session_params: dict) -> str:
    """
    Multi-Search / claim directory search (dsp_clmdirsearch).

    srchtype options:
        0  Multi-Search        4  Ins Claim No (default)
        1  Vehicle Reg. No.    5  Certificate No
        2  Ins/Clmt Name       6  Ins Policy No
        3  Ins/Clmt NRIC      33  Case ID
    """
    p = {
        "fusebox":    "MTRclaim",
        "fuseaction": "dsp_clmdirsearch",
        "srchtype":   srchtype,
        "srch":       srch,
        **session_params,
    }
    return _build(p)


def url_activity_log(caseid: int | str, session_params: dict) -> str:
    """Activity log for a claim — confirmed from page JS."""
    p = {
        "fusebox": "MTRclaim",
        "fuseaction": "dsp_actlog",
        "caseid": caseid,
        **session_params,
    }
    return _build(p)


def url_kpi_clmreg_detail(
    label_value: int,
    label_name: str,
    dr_from: _date,
    dr_to: _date,
    session_params: dict,
    *,
    targetval: int = 30,
    clmtypemask: int = 4099,
    ctype: int = 1,
    dateby: int = 1,
) -> str:
    """
    KPI Claims Registration detail download URL.

    fusebox=MTRreportsI & fuseaction=dsp_kpi_clmreg_dtl
    Confirmed from portal.example.com.har + user-supplied example URL.
    DRText is URL-encoded (contains spaces and <br> tags).
    """
    from_str   = dr_from.strftime("%d/%m/%Y")   # DRFROM / DRTO  e.g. 01/05/2026
    to_str     = dr_to.strftime("%d/%m/%Y")
    from_long  = dr_from.strftime("%Y/%m/%d") + " 01:00"  # DRFromStr
    to_long    = dr_to.strftime("%Y/%m/%d") + " 01:00"    # DRToStr
    dr_text    = (
        f"{{HQ*}} from {from_str} to {to_str}"
        f"<br>(<u>Motor</u>: OD,TP,TP BI) (Date Selection: Registered Date)"
        f"<br><br>(Label (Motor): {label_name})"
    )
    p = {
        "fusebox":       "MTRreportsI",
        "fuseaction":    "dsp_kpi_clmreg_dtl",
        "NoLayout":      1,
        "ProcessRpt":    1,
        "BranchCode":    "",
        "CaseOwner":     "",
        "DRText":        urllib.parse.quote(dr_text),
        "DRFromStr":     urllib.parse.quote(from_long),
        "DRToStr":       urllib.parse.quote(to_long),
        "CLMTYPEMASK":   clmtypemask,
        "LBL":           label_value,
        "ctype":         ctype,
        **session_params,
        # FormURLVAR fields appended after session tokens (matches captured order)
        "DRFROM":        urllib.parse.quote(from_str),
        "DRTO":          urllib.parse.quote(to_str),
        "DATEBY":        dateby,
        "DDLBBRANCH":    "",
        "DDLBCASEOWNER": "",
        "DDLBSTAFF":     "",
        "DDLBREGSTAFF":  "",
        "TARGETVAL":     targetval,
        "NEWCL":         1,
        "SUPPL":         1,
        "REPBY":         1,
        "CLMBY":         0,
        "TL":            0,
        "MTRNMLBL":      label_value,
    }
    return _build(p)


def url_kpi_clmreg_process(
    label_value: int,
    dr_from: _date,
    dr_to: _date,
    session_params: dict,
    *,
    targetval: int = 30,
    clmtypemask: int = 4099,
    ctype: int = 1,
    dateby: int = 1,
) -> str:
    """
    KPI Claims Registration 'Process' URL — only needed if the detail URL
    requires server-side state to be primed first (tested in run_kpi_clmreg).
    """
    from_str = dr_from.strftime("%d/%m/%Y")
    to_str   = dr_to.strftime("%d/%m/%Y")
    p = {
        "fusebox":       "MTRreportsI",
        "fuseaction":    "dsp_kpi_clmreg",
        "ProcessRpt":    1,
        **session_params,
        "DRFROM":        urllib.parse.quote(from_str),
        "DRTO":          urllib.parse.quote(to_str),
        "DATEBY":        dateby,
        "DDLBBRANCH":    "",
        "DDLBCASEOWNER": "",
        "DDLBSTAFF":     "",
        "DDLBREGSTAFF":  "",
        "TARGETVAL":     targetval,
        "NEWCL":         1,
        "SUPPL":         1,
        "REPBY":         1,
        "CLMBY":         0,
        "TL":            0,
        "MTRNMLBL":      label_value,
    }
    return _build(p)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build(params: dict) -> str:
    """
    Assemble base_url?key=value&... preserving insertion order.

    The prod base URL already contains '?skip_browsertest=1', so we must join
    with '&' instead of '?' in that case to avoid a malformed double-'?'.
    """
    base = config.get_base_url()
    sep = "&" if "?" in base else "?"
    qs = "&".join(f"{k}={v}" for k, v in params.items())
    return f"{base}{sep}{qs}"
