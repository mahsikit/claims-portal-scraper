import os
import sys
import psycopg2
from psycopg2 import sql
from pathlib import Path
from dotenv import load_dotenv

# Load env variables BEFORE importing config so PORTAL_ENV is picked up
load_dotenv()

sys.path.insert(0, str(Path(__file__).parent))

import config
from scrape import _scrape_list, _credentials
from session import PortalSession

# We only fetch these three statuses as requested
TARGET_STATUSES = [0, 1, 27]

def get_db_connection():
    # Allow override via env vars, but default to the provided credentials
    host = os.environ.get("DB_HOST", "db.example.local")
    port = os.environ.get("DB_PORT", "5432")
    dbname = os.environ.get("DB_NAME", "portaldb")
    user = os.environ.get("DB_USER", "portal")
    password = os.environ.get("DB_PASS")
    
    if not password:
        raise ValueError("DB_PASS environment variable is not set. Please configure it in your Gitea Secrets or .env file.")

    print(f"[DB] Connecting to PostgreSQL at {host}:{port}/{dbname} as {user}...")
    conn = psycopg2.connect(
        host=host,
        port=port,
        dbname=dbname,
        user=user,
        password=password
    )
    return conn

def init_db(conn):
    print("[DB] Initialising table data_initial if it does not exist...")
    with conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS data_initial (
                id SERIAL PRIMARY KEY,
                mrm_case_id VARCHAR(50),
                status_id INTEGER,
                status_label VARCHAR(100),
                claimant VARCHAR(255),
                claim_type VARCHAR(100),
                branch VARCHAR(100),
                vehicle_reg_no VARCHAR(100),
                date_of_loss VARCHAR(100),
                claim_no VARCHAR(100),
                policy_no VARCHAR(100),
                person_in_charge VARCHAR(255),
                repairer VARCHAR(255),
                submitted_date VARCHAR(100),
                adjuster VARCHAR(255),
                adj_asg_date VARCHAR(100),
                last_modified_offer_amt VARCHAR(100),
                final_bill_date VARCHAR(100),
                orig_final_bill_date VARCHAR(100),
                row_no INTEGER,
                scraped_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        conn.commit()

def upsert_claim(conn, row):
    with conn.cursor() as cur:
        query = """
            INSERT INTO data_initial (
                mrm_case_id, status_id, status_label, claimant, claim_type, branch,
                vehicle_reg_no, date_of_loss, claim_no, policy_no, person_in_charge,
                repairer, submitted_date, adjuster, adj_asg_date, last_modified_offer_amt,
                final_bill_date, orig_final_bill_date, row_no, scraped_at
            ) VALUES (
                %(mrm_case_id)s, %(status_id)s, %(status_label)s, %(claimant)s, %(claim_type)s, %(branch)s,
                %(vehicle_reg_no)s, %(date_of_loss)s, %(claim_no)s, %(policy_no)s, %(person_in_charge)s,
                %(repairer)s, %(submitted_date)s, %(adjuster)s, %(adj_asg_date)s, %(last_modified_offer_amt)s,
                %(final_bill_date)s, %(orig_final_bill_date)s, %(row_no)s, CURRENT_TIMESTAMP
            );
        """
        cur.execute(query, row)
        conn.commit()

def sync_open_claims():
    env = config.get_active_env()
    userid, password = _credentials(env)

    print(f"[Sync] Logging into the claims portal ({env.upper()}) as {userid}...")
    sess = PortalSession()
    sess.login(userid, password)

    all_rows = []
    
    for stat in TARGET_STATUSES:
        label = config.STAT_LABELS.get(stat, f"stat_{stat}")
        print(f"\n[Sync] Fetching list for status {stat}: {label}...")
        
        list_rows, _ = _scrape_list(sess, stat)
        
        for r in list_rows:
            if not r.get("caseid"):
                continue
            
            row_no_str = str(r.get("Row No", "0")).replace(",", "")
            try:
                row_no = int(row_no_str)
            except ValueError:
                row_no = 0
                
            mrm_case_id = "ID" + str(r["caseid"])
            
            db_row = {
                "mrm_case_id": mrm_case_id,
                "status_id": stat,
                "status_label": label,
                "claimant": r.get("Claimant", ""),
                "claim_type": r.get("Claim Type", ""),
                "branch": r.get("Branch", ""),
                "vehicle_reg_no": r.get("Vehicle Reg No", ""),
                "date_of_loss": r.get("Date of Loss", ""),
                "claim_no": r.get("Claim No", ""),
                "policy_no": r.get("Policy No", ""),
                "person_in_charge": r.get("Person in Charge", ""),
                "repairer": r.get("Repairer", ""),
                "submitted_date": r.get("Submitted Date", ""),
                "adjuster": r.get("Adjuster", ""),
                "adj_asg_date": r.get("Adj Asg Date", ""),
                "last_modified_offer_amt": r.get("Last Modified / Offer Amt", ""),
                "final_bill_date": r.get("Final Bill Date", ""),
                "orig_final_bill_date": r.get("Orig Final Bill Date", ""),
                "row_no": row_no,
            }
            
            # Check for duplicates in memory before appending
            if any(existing_row["mrm_case_id"] == mrm_case_id for existing_row in all_rows):
                print(f"[Warning] Duplicate claim fetched due to pagination shift: {mrm_case_id} ({db_row['claim_no']})")
                
            all_rows.append(db_row)
            
    print(f"\n[Sync] Fetched a total of {len(all_rows)} open claims.")
    
    if not all_rows:
        print("[Sync] No claims to sync. Exiting.")
        return

    try:
        conn = get_db_connection()
        init_db(conn)
        
        print("[Sync] Inserting records into Postgres...")
        for i, row in enumerate(all_rows, 1):
            upsert_claim(conn, row)
            if i % 100 == 0:
                print(f"       Inserted {i}/{len(all_rows)}...")
                
        print(f"[Sync] Successfully inserted {len(all_rows)} records.")
        conn.close()
    except Exception as e:
        print(f"[ERROR] Database operation failed: {e}")
        sys.exit(1)

if __name__ == "__main__":
    sync_open_claims()
