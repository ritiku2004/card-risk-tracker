import argparse
import os
from datetime import datetime, timezone, timedelta
from google.cloud import storage, bigquery

IST = timezone(timedelta(hours=5, minutes=30))


def load_notes_raw(batch_id: str = None):
    """
    Ingests raw note text files from GCS into BigQuery card_bronze.notes_raw.
    Adheres to project metadata standards:
      - file_name: Base name of each note file (e.g. note_01.txt)
      - raw_text: Unparsed text payload
      - source_file: 'notes/*.txt' provenance
      - batch_id: Unified small Load/Batch ID (e.g. B_YYMMDD_HHMM)
      - load_timestamp: Precise Indian Standard Time (Asia/Kolkata, UTC+5:30)
    """
    # 1. Resolve Indian Standard Time (IST)
    now_ist = datetime.now(IST)

    # 2. Resolve Batch ID from CLI argument, environment variable, or fallback
    if not batch_id:
        batch_id = os.environ.get("BATCH_ID", f"B_{now_ist.strftime('%y%m%d_%H%M')}")

    storage_client = storage.Client()
    bq_client = bigquery.Client()

    bucket_name = os.environ.get("GCS_BUCKET", "prj-imp-act-fraud-fraud-data")
    prefix = os.environ.get("GCS_NOTES_PREFIX", "raw_data/notes/")
    if not prefix.endswith("/"):
        prefix += "/"

    bucket = storage_client.bucket(bucket_name)

    records = []
    print(f"Reading notes from gs://{bucket_name}/{prefix} ...")
    for blob in bucket.list_blobs(prefix=prefix):
        if blob.name.endswith(".txt"):
            content = blob.download_as_text()
            records.append({
                "file_name": blob.name.split("/")[-1],
                "raw_text": content,
                "source_file": "notes/*.txt",
                "batch_id": batch_id,
                "load_timestamp": now_ist.strftime("%Y-%m-%d %H:%M:%S")
            })

    if not records:
        print(f"Warning: No .txt files found in gs://{bucket_name}/{prefix}")
        return

    print(f"Extracted {len(records)} note files for Batch: {batch_id}")

    table_id = os.environ.get("NOTES_RAW_TABLE", "card_bronze.notes_raw")

    # Ensure idempotency: delete previous records for this batch_id if re-running
    try:
        delete_query = f"DELETE FROM `{table_id}` WHERE batch_id = @batch_id"
        del_job_config = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("batch_id", "STRING", batch_id)]
        )
        bq_client.query(delete_query, job_config=del_job_config).result()
    except Exception:
        # Table might not exist yet on initial run
        pass

    # 3. Explicit BigQuery table configuration with column descriptions
    job_config = bigquery.LoadJobConfig(
        write_disposition=bigquery.WriteDisposition.WRITE_APPEND,
        schema=[
            bigquery.SchemaField("file_name", "STRING", mode="REQUIRED", description="Base filename of customer service note in GCS (e.g. note_01.txt)"),
            bigquery.SchemaField("raw_text", "STRING", mode="REQUIRED", description="Raw unparsed customer service log text containing customer/merchant details"),
            bigquery.SchemaField("source_file", "STRING", mode="REQUIRED", description="Provenance file pattern in Cloud Storage (notes/*.txt)"),
            bigquery.SchemaField("batch_id", "STRING", mode="REQUIRED", description="Batch load identifier (e.g. B_YYMMDD_HHMM)"),
            bigquery.SchemaField("load_timestamp", "DATETIME", mode="REQUIRED", description="Ingestion timestamp in Indian Standard Time (Asia/Kolkata)"),
        ],
    )

    print(f"Loading records into BigQuery table: {table_id} ...")
    
    # 4. Asynchronous job execution with synchronous wait & error propagation
    job = bq_client.load_table_from_json(records, table_id, job_config=job_config)
    job.result()  # Blocks until load completes; raises errors if failed

    # Set table description
    try:
        table = bq_client.get_table(table_id)
        table.description = "Raw unstructured customer support and dispute notes ingested directly from Cloud Storage"
        bq_client.update_table(table, ["description"])
    except Exception:
        pass

    print(f"Successfully loaded {job.output_rows or len(records)} rows into {table_id} at {now_ist.strftime('%Y-%m-%d %H:%M:%S IST')}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ingest raw text notes into card_bronze.notes_raw")
    parser.add_argument("--batch_id", type=str, default=None, help="Batch/Load ID (e.g., B_YYMMDD_HHMM)")
    args = parser.parse_args()
    load_notes_raw(batch_id=args.batch_id)
