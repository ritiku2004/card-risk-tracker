import argparse
import csv
import os
from datetime import datetime, timezone, timedelta
from google.cloud import bigquery

# Default parameters specified in BR-6
DEFAULT_RULE_CONFIG = [
    {"rule_id": "R1", "parameter": "min_day_spend", "value": 50000, "description": "Minimum single-day approved spend in INR to trigger spend spike evaluation"},
    {"rule_id": "R1", "parameter": "spend_multiple", "value": 3, "description": "Multiple of July-August baseline average daily spend required to trigger R1"},
    {"rule_id": "R2", "parameter": "max_gap_minutes", "value": 180, "description": "Maximum time window in minutes between in-store card transactions in different cities"},
    {"rule_id": "R3", "parameter": "min_disputes", "value": 2, "description": "Minimum number of disputes by the same customer within the rolling dispute window"},
    {"rule_id": "R3", "parameter": "window_days", "value": 30, "description": "Dispute rolling window size in days"},
    {"rule_id": "R4", "parameter": "excess_amount", "value": 100000, "description": "Threshold in INR above August total spend that triggers overpayment AML alert"},
]

IST = timezone(timedelta(hours=5, minutes=30))


def sync_rule_config(csv_path: str = "config/rule_config.csv", batch_id: str = None):
    """
    Syncs external rule_config.csv directly into BigQuery card_gold.rule_config (BR-6).
    Uses standard CSV parsing and BigQuery parameterized DML INSERT to avoid pyarrow NUMERIC serialization bugs.
    """
    now_ist = datetime.now(IST)

    if not batch_id:
        batch_id = os.environ.get("BATCH_ID", f"B_{now_ist.strftime('%y%m%d_%H%M')}")

    # Ensure config file exists and is populated
    needs_init = True
    rows = []
    if os.path.exists(csv_path) and os.path.getsize(csv_path) > 0:
        try:
            with open(csv_path, mode="r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for r in reader:
                    if r.get("rule_id") and r.get("parameter") and r.get("value") is not None:
                        rows.append(r)
            if rows:
                needs_init = False
        except Exception:
            needs_init = True

    if needs_init:
        print(f"Notice: {csv_path} was missing or empty. Writing default BR-6 rule parameters...")
        os.makedirs(os.path.dirname(csv_path) if os.path.dirname(csv_path) else ".", exist_ok=True)
        with open(csv_path, mode="w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=["rule_id", "parameter", "value", "description"])
            writer.writeheader()
            writer.writerows(DEFAULT_RULE_CONFIG)
        rows = DEFAULT_RULE_CONFIG

    bq_client = bigquery.Client()
    table_id = os.environ.get("RULE_CONFIG_TABLE", "card_gold.rule_config")

    # 1. Ensure table exists with exact schema
    create_table_ddl = f"""
    CREATE TABLE IF NOT EXISTS `{table_id}` (
      rule_id STRING NOT NULL OPTIONS(description = 'Rule code identifier (R1, R2, R3, R4)'),
      parameter STRING NOT NULL OPTIONS(description = 'Configurable parameter name governing risk alert logic'),
      value NUMERIC NOT NULL OPTIONS(description = 'Parameter numeric threshold value'),
      batch_id STRING NOT NULL OPTIONS(description = 'Batch load identifier (e.g. B_YYMMDD_HHMM)'),
      load_timestamp DATETIME NOT NULL OPTIONS(description = 'Timestamp in Indian Standard Time (Asia/Kolkata) when threshold was applied'),
      PRIMARY KEY (rule_id, parameter) NOT ENFORCED
    )
    OPTIONS (
      description = 'Externalized risk and AML rule configuration catalog holding operational parameters and thresholds'
    );
    TRUNCATE TABLE `{table_id}`;
    """
    bq_client.query(create_table_ddl).result()

    # 2. Insert rows using a single batched DML query with typed parameters
    value_clauses = []
    query_params = [
        bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id),
        bigquery.ScalarQueryParameter("load_timestamp", "STRING", now_ist.strftime("%Y-%m-%d %H:%M:%S")),
    ]
    for idx, r in enumerate(rows):
        r_param = f"r_{idx}"
        p_param = f"p_{idx}"
        v_param = f"v_{idx}"
        value_clauses.append(f"(@{r_param}, @{p_param}, @{v_param}, @batch_id, DATETIME(@load_timestamp))")
        query_params.extend([
            bigquery.ScalarQueryParameter(r_param, "STRING", str(r["rule_id"]).strip()),
            bigquery.ScalarQueryParameter(p_param, "STRING", str(r["parameter"]).strip()),
            bigquery.ScalarQueryParameter(v_param, "NUMERIC", float(r["value"])),
        ])

    batch_insert_sql = f"""
    INSERT INTO `{table_id}` (rule_id, parameter, value, batch_id, load_timestamp)
    VALUES
      {', '.join(value_clauses)}
    """
    job_config = bigquery.QueryJobConfig(query_parameters=query_params)
    bq_client.query(batch_insert_sql, job_config=job_config).result()

    print(f"Successfully synced {len(rows)} rule configuration records from {csv_path} into {table_id} for Batch: {batch_id}")


# Alias for backward compatibility
load_rule_config = sync_rule_config


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync external rule_config.csv into BigQuery card_gold.rule_config")
    parser.add_argument("--csv_path", type=str, default="config/rule_config.csv", help="Path to rule_config.csv")
    parser.add_argument("--batch_id", type=str, default=None, help="Batch identifier")
    args = parser.parse_args()
    sync_rule_config(csv_path=args.csv_path, batch_id=args.batch_id)
