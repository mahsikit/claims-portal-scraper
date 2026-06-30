# Claims Portal Scraper

A Python scraper + Streamlit UI that logs into a legacy claims management portal and extracts KPI Claims Registration report data and individual claim details — without any official API.

---

## Table of Contents

- [What This Is](#what-this-is)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Environments](#environments)
- [Setup (Local)](#setup-local)
- [CLI Usage](#cli-usage)
- [Streamlit UI](#streamlit-ui)
- [Output Files](#output-files)
- [Reconciliation](#reconciliation)
- [Docker / Portainer Deployment](#docker--portainer-deployment)
- [How It Works (Under the Hood)](#how-it-works-under-the-hood)
- [Known Limitations](#known-limitations)

---

## What This Is

the claims portal is a **ColdFusion + Fusebox** server-rendered web app — there is no JSON API. Every piece of data is scraped from HTML and JavaScript responses.

This tool does two main things:

1. **KPI Claims Registration Report** — pulls the monthly KPI report (`dsp_kpi_clmreg_dtl`) directly per label, bypassing the slow UI process step. Outputs `.xlsx`, `.csv`, and the original `.xls` the claims portal response.
2. **Claim Search** — searches by claim number, policy, vehicle reg, or name and returns full claim detail + insurer report offer.
3. **Database Sync (GitHub Actions)** — An automated hourly cron job that syncs Open Claims (Statuses 0, 1, and 27) directly into a PostgreSQL `data_initial` table.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Language | Python 3.11 |
| HTTP / Scraping | `requests`, `beautifulsoup4`, `lxml` |
| Data processing | `pandas`, `openpyxl` |
| UI | Streamlit ≥ 1.35 |
| Auth | Reverse-engineered MD5 + SHA-512 client-side password hash |
| Containerisation | Docker (`python:3.11-slim`) |
| Orchestration | Docker Compose / Portainer |
| Database Sync | PostgreSQL via `psycopg2-binary` |
| Source control | GitHub (`https://github.com/youruser/claims-portal-scraper`) |

---

## Project Structure

```
claims-portal-scraper/
├── app.py                        # Streamlit UI
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── .gitignore
├── .env.example                  # credential template — copy to .env
├── requirements.txt
├── .github/
│   └── workflows/
│       └── scheduler.yml         # Hourly cron job for DB sync
└── portal_scraper/
    ├── config.py                 # base URLs, KPI label constants, stat codes
    ├── endpoints.py              # URL builders for every fuseaction
    ├── session.py                # login + rotating-RID session management
    ├── parsers.py                # HTML/JS parsers (list, detail, offer, KPI)
    ├── scrape.py                 # CLI entry point + all scraper logic
    ├── sync_open_claims.py       # PostgreSQL database sync script
    ├── reconcile_clmreg.py       # reconciliation script vs master recap Excel
    └── test_parsers.py           # offline parser tests (no login needed)
```

---

## Environments

| Env | URL | Account |
|---|---|---|
| UAT | `https://uat.portal.example.com/claims/index.cfm` | YOUR_UAT_USERID |
| PROD | `https://portal.example.com/claims/index.cfm?skip_browsertest=1` | YOUR_PROD_USERID |

---

## Setup (Local)

**1. Clone the repo**
```bash
git clone https://github.com/youruser/claims-portal-scraper
cd portal-claims-scraper
```

**2. Install dependencies**
```bash
pip install -r requirements.txt
```

**3. Set credentials**
```bash
cp .env.example .env
# Edit .env and fill in your UAT and PROD credentials
```

`.env` format:
```
PORTAL_ENV=prod

PORTAL_UAT_USER=your_uat_userid
PORTAL_UAT_PASS=your_uat_password

PORTAL_PROD_USER=your_prod_userid
PORTAL_PROD_PASS=your_prod_password
```

> Never commit `.env` — it is in `.gitignore`.

---

## CLI Usage

All commands run from the repo root.

### Check login
```bash
python3 portal_scraper/scrape.py --check-login --env prod
python3 portal_scraper/scrape.py --check-login --env uat
```
Always do this first before a full pull.

### KPI Claims Registration report

```bash
# Default: last complete calendar month, Normal label only
python3 portal_scraper/scrape.py --kpi-clmreg --env prod

# Specific month
python3 portal_scraper/scrape.py --kpi-clmreg --env prod --from 01/04/2026 --to 30/04/2026

# Specific labels
python3 portal_scraper/scrape.py --kpi-clmreg --env prod --labels "Normal"
python3 portal_scraper/scrape.py --kpi-clmreg --env prod --labels "Normal,Live Stream"

# All labels
python3 portal_scraper/scrape.py --kpi-clmreg --env prod --labels "Normal,Live Stream,Self Claim,KIV,Pending Adj,STP"

# Current month
python3 portal_scraper/scrape.py --kpi-clmreg --env prod --current-month

# If a label hangs, enable chunking (splits into 3-day windows)
python3 portal_scraper/scrape.py --kpi-clmreg --env prod --labels "Normal" --chunk-days 3
```

**Available labels:**

| Label | Portal value |
|---|---|
| Normal | 1800102 |
| Live Stream | 1800101 |
| Self Claim | 1800100 |
| KIV | 30 |
| Pending Adj | 206 |
| STP | 7000 |

### Claim search

```bash
# Search by claim number (default)
python3 portal_scraper/scrape.py --search CLMXXXXXXXXXXXXXXX --env prod

# Search by vehicle reg
python3 portal_scraper/scrape.py --search BXXXXFXX --srchtype 1 --env prod

# Search without fetching detail/offer (faster)
python3 portal_scraper/scrape.py --search CLMXXXXXXXXXXXXXXX --env prod --no-detail --no-offer
```

**Search types (`--srchtype`):**

| Code | Type |
|---|---|
| 0 | Multi-Search |
| 1 | Vehicle Reg. No. |
| 2 | Ins/Clmt Name |
| 3 | Ins/Clmt NRIC |
| 4 | Ins Claim No *(default)* |
| 5 | Certificate No |
| 6 | Ins Policy No |
| 29 | Claim Notification No. |
| 33 | Case ID |

### Open claims scraping

```bash
# All statuses, 4 parallel workers (~5 min for ~400 claims)
python3 portal_scraper/scrape.py --all-stats --env prod --workers 4

# Single status
python3 portal_scraper/scrape.py --stat 8 --env prod --workers 4

# List only, no per-claim fetches (fast, ~30s)
python3 portal_scraper/scrape.py --all-stats --env prod --no-detail --no-offer

### PostgreSQL Database Sync
Syncs Open Claims (Notification, Incoming Claim, Pending Inhouse Survey) directly into PostgreSQL. It runs as an hourly GitHub Action (`.github/workflows/scheduler.yml`).

**How to switch environments (UAT vs PROD):**
- **Scheduled runs:** By default, it runs on `uat`. To switch to production, add a GitHub Repository Secret named `TARGET_ENV` with the value `prod`. To switch back, change it to `uat`.
- **Manual runs:** When triggering the Action manually via the GitHub Actions UI ("Run Workflow"), you will be presented with a dropdown to explicitly select `uat` or `prod` for that specific run.

```bash
# To run locally (ensure DB_HOST, DB_USER, etc., are set in .env)
python3 portal_scraper/sync_open_claims.py
```
```

### Offline tests (no login needed)
```bash
python3 portal_scraper/test_parsers.py
```

---

## Streamlit UI

Run locally:
```bash
streamlit run app.py
```

App opens at `http://localhost:8501`.

### Tab 1 — KPI Report Pull
- Date range pickers (default: last complete month)
- Per-label checkboxes — **Normal pre-checked**, others opt-in
- Advanced options: chunk days (0 = disabled), hang timeout
- Streams scraper log output live while pulling
- Download buttons for all generated files (`.xlsx`, `.xls`, `.csv`) after pull
- "Existing output files" browser at the bottom

### Tab 2 — Claim Search
- Search type selector (Claim No, Policy, Vehicle, Name, etc.)
- Term input
- Fetch detail / fetch offer checkboxes
- Results displayed as an interactive table
- Download buttons for JSON and CSV outputs

### Sidebar
- Environment selector (PROD / UAT)
- Credential status indicator (shows username if credentials are found)

---

## Output Files

All files are written to `portal_scraper/output/`.

### KPI report files (per pull)

| File | Contents |
|---|---|
| `kpi_clmreg_<Period>.xlsx` | All selected labels merged, processed Excel |
| `kpi_clmreg_<Period>.csv` | Same, CSV |
| `kpi_clmreg_<Period>_<Label>.xlsx` | Per-label processed Excel |
| `kpi_clmreg_<Period>_<Label>.csv` | Per-label CSV |
| `kpi_clmreg_<Period>_<Label>.xls` | Original raw the claims portal HTML response (same as browser download) |
| `kpi_clmreg_combined.xlsx` | Cumulative workbook — all months appended, deduped by `(Period_generate, label)` |
| `kpi_clmreg_raw/<Period>_<Label>_<dates>.xls` | Raw response per window (present for all fetches including chunked) |

### Output schema (16 columns)

`Claim_No`, `claim_type`, `internal_file_no`, `policy_no`, `vehicle_no`, `date_of_loss`, `PIC_name`, `registered_by`, `linked_by`, `reported_date`, `claim_reg_date`, `days_diff`, `label (motor)`, `User_Regist`, `Categories`, `Period_generate`

> **Note (Docker):** output files are written to the container's temporary filesystem and do not persist across restarts. Download what you need before redeploying.

### Claim files

| File | Contents |
|---|---|
| `claims_list.json` / `.csv` | Claim list rows from search/scrape |
| `claims_detail.json` | Full subfolder detail per claim |
| `claims_offer.json` | Insurer report / offer data per claim |

---

## Reconciliation

Compares the auto-pulled KPI report against the manually-maintained master recap Excel.

```bash
python3 portal_scraper/reconcile_clmreg.py \
  --master "Final - Recap the claims portal - Report Claim Register - as of April2026.xlsx" \
  --report "portal_scraper/output/kpi_clmreg_1_April_2026_sd_30_April_2026.xlsx" \
  --period "April 2026" \
  --out "portal_scraper/output/reconcile_april2026.xlsx"
```

The `--period` keyword uses Indonesian month names: `Januari`, `Februari`, `Maret`, `April`, `Mei`, etc.

### Output workbook — 4 sheets

| Sheet | Contents |
|---|---|
| `Summary` | Overall counts, match rate, per-label breakdown |
| `Master_only` | Claims in master but missing from the report |
| `Report_only` | Claims in report not in master (late registrations) |
| `Field_diffs` | Matched claims with value differences — tagged `GENUINE` or `date-format (artefact)` |

### Results (Jan–Apr 2026)

| Month | Master unique | Report unique | Matched | Master-only | Report-only | Genuine diffs |
|---|---|---|---|---|---|---|
| Januari 2026 | 714 | 715 | 712 (99.7%) | 2 | 3 | 16 |
| Februari 2026 | 639 | 638 | 638 (99.8%) | 1 | 0 | 6 |
| April 2026 | 820 | 822 | 820 (100%) | 0 | 2 | 5 |

### Known differences explained

**Master-only claims (missing from report):**
- Cancelled subfolders — `dsp_kpi_clmreg_dtl` silently excludes cancelled subfolders (e.g. `LAXXXXXXXXXXXXXXX` — subfolder `Closed (Cancelled)`)
- Data entry errors in master (e.g. `21,374,000` — a currency value in the Claim_No column)

**Date format artefacts:**
- ~280–300 claims per month show date differences that are NOT real errors
- The master Excel interpreted Indonesian `DD/MM/YY` dates as US `MM/DD/YY` when they were entered
- Detected automatically and tagged as `date-format (artefact)` in the Field_diffs sheet

**Genuine diffs:**
- `PIC_name` and `registered_by` — those fields can be updated in the claims portal after initial registration; master holds an older snapshot

---

## Docker / Portainer Deployment

### Build and run locally

```bash
docker compose up --build
```

App available at `http://localhost:8503`.

### Deploy on Portainer via GitHub

1. **Portainer → Stacks → Add stack → Repository**
2. Repository URL: `https://github.com/youruser/claims-portal-scraper`
3. Compose path: `docker-compose.yml`
4. Add environment variables:

| Variable | Value |
|---|---|
| `PORTAL_ENV` | `prod` |
| `PORTAL_PROD_USER` | your prod user ID |
| `PORTAL_PROD_PASS` | your prod password |
| `PORTAL_UAT_USER` | `your_uat_userid` |
| `PORTAL_UAT_PASS` | your UAT password |

5. **Deploy** — app available at `http://<server-ip>:8503`

> Output files are stored in the container's temporary filesystem. They disappear on restart — download files via the UI before redeploying.

---

## How It Works (Under the Hood)

### Session / Auth

the claims portal uses **no cookies**. The entire session lives in URL parameters on every request:

- `CFID` — ColdFusion session ID (static per login)
- `CFTOKEN` — ColdFusion session token (static per login)
- `USID` — App user session ID (static per login)
- `RID` — **Rotates every request.** Embedded in every page response as `request.mtoken="CFID=...&RID=<next>"` — must be extracted before the next request.

### Login (reverse-engineered from `SVClogin10024-mvs.js`)

the claims portal hashes the password client-side before POSTing:

```python
cslt        = SHA512(UPPER_USERNAME + "<VENDOR_SALT>").upper()
slePassword = SHA512(MD5(UPPER_PASSWORD).upper() + cslt).upper()
hpwd        = SHA512(MD5(original_password).upper() + cslt).upper()
nonce       = globalnonce[:27] + SHA512(slePassword + globalnonce[28:]).upper()
```

> **MD5 uppercase critical:** JavaScript's `calcMD5` returns uppercase hex. Python's `hashlib.md5().hexdigest()` returns lowercase. Always `.upper()` the MD5 result — this was the root cause of the original login failure.

### KPI Report — why we skip the Process step

The normal UI flow hits `dsp_kpi_clmreg&ProcessRpt=1` which computes all 6 labels server-side, causing 504 timeouts. We go directly to `dsp_kpi_clmreg_dtl&NoLayout=1` which is per-label, returns a plain HTML table, and is ~100× faster. One session, all labels pulled sequentially with a 3-second pause between them.

### WAF (AWS WAF on UAT)

Never use a Chrome User-Agent. After heavy request volume with a browser UA, the UAT server returns HTTP 202 WAF challenge pages. The default `python-requests/x.y.z` UA passes through cleanly.

### Pagination (cursor-based)

`setpage=N` alone does NOT work — the server wraps back. Real pagination uses `NEXTCASEID` / `NEXTDT` cursor params embedded as JS arrays in each page response. Stop condition: deduplicate by `caseid` and stop when 0 new IDs are returned.

---

## Known Limitations

- **Cancelled subfolders** are excluded from the KPI report by the claims portal — they will always appear as master-only in reconciliation
- **Document/attachment download** not yet implemented (`fusebox=MTRdoc&fuseaction=dsp_docview`)
- **Non-motor claims** not supported (different fusebox circuits)
- **Closed/finished claims** not on the Open Claims board — no search/enquiry fuseaction reverse-engineered yet
- **Other KPI report types** (Estimate Submission, Adjuster Assignment, etc.) not yet implemented
- Output files are **temporary in Docker** — download before restarting the container
