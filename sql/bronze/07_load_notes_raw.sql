-- =====================================================================
-- 07_load_notes_raw.sql
-- Ingest 26 note text files into card_bronze.notes_raw
-- =====================================================================

-- Option A: Direct BigQuery Load using an unused delimiter to preserve newlines
LOAD DATA OVERWRITE card_bronze.notes_raw_temp (
  raw_text STRING
)
FROM FILES (
  format = 'CSV',
  uris = ['gs://prj-imp-act-fraud-fraud-data/raw_data/notes/*.txt'],
  field_delimiter = '\xFF',
  quote = ''
);

CREATE OR REPLACE TABLE card_bronze.notes_raw AS
SELECT 
  REGEXP_EXTRACT(_FILE_NAME, r'[^/\\]+$') AS file_name,
  raw_text,
  'notes/*.txt' AS source_file,
  CURRENT_TIMESTAMP() AS load_timestamp
FROM card_bronze.notes_raw_temp;

DROP TABLE IF EXISTS card_bronze.notes_raw_temp;