"""
Central configuration for the the claims portal / Fermion scraper.

Use set_env() or --env on the CLI to choose 'uat' or 'prod'.
Default: the PORTAL_ENV env var, or 'uat' if unset.
"""

import os

# ---------------------------------------------------------------------------
# Environment / base URL
# ---------------------------------------------------------------------------

ENVIRONMENTS = {
    "uat":  "https://uat.portal.example.com/claims/index.cfm",
    "prod": "https://portal.example.com/claims/index.cfm?skip_browsertest=1",
}

_active_env: str = (os.getenv("PORTAL_ENV") or "uat").lower()


def set_env(env: str) -> None:
    """Set the active environment ('uat' or 'prod'). Call once at startup."""
    global _active_env
    env = env.lower()
    if env not in ENVIRONMENTS:
        raise ValueError(f"Unknown env {env!r}. Choose from: {list(ENVIRONMENTS)}")
    _active_env = env


def get_active_env() -> str:
    return _active_env


def get_base_url() -> str:
    return ENVIRONMENTS[_active_env]


# ---------------------------------------------------------------------------
# Rows per page (observe in the UI; default appears to be 20–25)
# ---------------------------------------------------------------------------

PAGE_SIZE = 25

# Open-Claims stat codes → human label.
# Codes confirmed from the live left-nav menu embedded in fixtures/claim_list.html
# (dsp_maindtl&stat=N links).  stat=8 also confirmed independently from URL capture.
#
# "Dashboard" sections = the 14 rows on the Open Claims home screen.
# "Extra" sections = valid server stats that happen to have 0 open claims today;
#   included so --all-stats stays correct if claims move into these stages.
#
# Two labels to spot-check against live counts (abbreviated in the dashboard):
#   stat=27 "Pending Inhouse Survey/Assessment" (expected: 15)  vs  stat=47 "Pending Inhouse Rpt Approval"
#   stat=26 "Pending Docs (Incoming)"           (expected:  1)  vs  stat=24 "Pending Documents"
STAT_LABELS = {
    # --- Dashboard sections (14 rows, 397 open cases total) ---
    0:   "Notification",
    1:   "Incoming Claim",
    2:   "Pending Adj Survey",
    3:   "Pending for Offer",
    4:   "Pending for Authorization",
    5:   "Pending Repairer Acceptance",
    7:   "Offer Appeal",
    8:   "Pending for Payment",          # confirmed from URL capture
    22:  "Pending DV & Final Bill",
    23:  "Pending Claimant Acceptance",
    26:  "Pending Docs (Incoming)",
    27:  "Pending Inhouse Survey/Assessment",
    30:  "Pending Bill/DV Verification",
    900: "KIV",
    # --- Extra server statuses (0 open claims today; retained for completeness) ---
    6:   "Pending Reinspection",
    11:  "Pending TP-KFK Processing",
    16:  "Pending Reimbursement",
    19:  "Reimbursement",
    20:  "Pending Verification",
    24:  "Pending Documents",
    31:  "Pending Surveyor Rpt (Offline)",
    32:  "Direct Recovery Processing",
    35:  "Pending for Payment Requisition",
    36:  "Pending for Recovery",
    38:  "Pending Solicitor Settlement",
    41:  "Potential Claim",
    47:  "Pending Inhouse Rpt Approval",
}

# Output directory (relative to project root; created automatically)
OUTPUT_DIR = "portal_scraper/output"
FIXTURES_DIR = "portal_scraper/fixtures"

# ---------------------------------------------------------------------------
# KPI Claims Registration report
# ---------------------------------------------------------------------------

# Ordered: the claims portal label value → display name used in output column "label (motor)"
# Normal/Empty is last because it's the slow/chunked one — makes progress output cleaner.
KPI_CLMREG_LABELS: dict[int, str] = {
    1800101: "Live Stream",
    1800100: "Self Claim",
    30:      "KIV",
    206:     "Pending Adj",
    7000:    "STP",
    1800102: "Normal",
}

# These label values get date-chunked (full-month requests time out).
# Normal/Empty tested fine on full month via dsp_kpi_clmreg_dtl (lighter endpoint).
# Chunking kept empty; set chunk_days < 31 on CLI if a future month hangs.
KPI_CLMREG_CHUNK_VALUES: set[int] = set()

# Defaults for the report form fields
KPI_CLMREG_DEFAULTS: dict = dict(
    clmtypemask=4099,   # Motor: OD, TP, TP BI
    ctype=1,            # Motor
    dateby=1,           # Registered Date
    targetval=30,       # Target Value (days) — the form field
    chunk_days=0,       # 0 = full-month single fetch (no chunking); >0 splits into N-day windows
    hang_timeout=60,    # Seconds before treating a request as hung (CloudFront 504s come back faster)
)

# Indonesian month names for Period_generate
ID_MONTHS: list[str] = [
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]
