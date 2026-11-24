"""
src/analytics/catalog.py
Table Metadata Catalog & Schema Context Service.
Maintains business-to-technical metadata mappings, dataset schemas,
and dynamically generates concise schema prompts for the SQL generation LLM.
"""

import logging
from typing import Dict, List, Optional, Any
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client, BigQueryWarehouseClient
from src.analytics.models import TableMetadata, ColumnMetadata

logger = logging.getLogger("card_risk.analytics.catalog")

# Authoritative Medallion Schema Catalog for Card Risk Tracker
BUILTIN_TABLE_CATALOG: Dict[str, TableMetadata] = {
    "card_silver.customers": TableMetadata(
        table_id="customers",
        dataset_id="card_silver",
        full_table_name="card_silver.customers",
        description="Clean, deduplicated customer master dimensions and credit limits.",
        business_name="Customer Master",
        business_synonyms=["customer", "customers", "client", "cardholder", "user", "account holder"],
        columns=[
            ColumnMetadata(name="customer_id", data_type="STRING", description="Unique standardized customer identifier (e.g. CUST_0001, 12345)"),
            ColumnMetadata(name="full_name", data_type="STRING", description="Cleaned customer full name"),
            ColumnMetadata(name="home_city", data_type="STRING", description="Standardized 3-letter city code of customer residence (e.g. DEL, BOM, BLR)"),
            ColumnMetadata(name="occupation", data_type="STRING", description="Customer occupation or employment classification"),
            ColumnMetadata(name="monthly_income", data_type="NUMERIC", description="Customer self-reported monthly income in INR"),
            ColumnMetadata(name="credit_limit", data_type="NUMERIC", description="Assigned credit card spending limit in INR"),
            ColumnMetadata(name="customer_since", data_type="DATE", description="Date the customer account was established"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load identifier"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="Timestamp when record was ingested (IST)"),
        ],
        common_joins=["card_silver.card_transactions.customer_id = card_silver.customers.customer_id"],
    ),
    "card_silver.card_transactions": TableMetadata(
        table_id="card_transactions",
        dataset_id="card_silver",
        full_table_name="card_silver.card_transactions",
        description="Individual card purchases and swipe transactions across in-store and online channels.",
        business_name="Card Transactions / Purchases",
        business_synonyms=["transaction", "transactions", "purchase", "purchases", "spend", "swipes", "sales", "revenue"],
        columns=[
            ColumnMetadata(name="txn_id", data_type="STRING", description="Unique transaction identifier (e.g. TXN-...)"),
            ColumnMetadata(name="customer_id", data_type="STRING", description="Foreign key to customer identifier"),
            ColumnMetadata(name="merchant_id", data_type="STRING", description="Foreign key to merchant identifier"),
            ColumnMetadata(name="amount", data_type="NUMERIC", description="Transaction value in INR"),
            ColumnMetadata(name="channel", data_type="STRING", description="Transaction channel: IN_STORE, ONLINE, or ATM"),
            ColumnMetadata(name="txn_city", data_type="STRING", description="Standardized 3-letter city code where transaction occurred"),
            ColumnMetadata(name="txn_timestamp", data_type="DATETIME", description="Local transaction datetime in Indian Standard Time (IST)", is_partition_key=True),
            ColumnMetadata(name="status", data_type="STRING", description="Authorization outcome: APPROVED or DECLINED"),
        ],
        common_joins=[
            "card_silver.card_transactions.customer_id = card_silver.customers.customer_id",
            "card_silver.card_transactions.merchant_id = card_silver.merchants.merchant_id",
        ],
    ),
    "card_silver.merchants": TableMetadata(
        table_id="merchants",
        dataset_id="card_silver",
        full_table_name="card_silver.merchants",
        description="Merchant dimension master including category and location.",
        business_name="Merchants / Retailers",
        business_synonyms=["merchant", "merchants", "vendor", "store", "retailer", "shop"],
        columns=[
            ColumnMetadata(name="merchant_id", data_type="STRING", description="Unique merchant identifier (e.g. M-...)"),
            ColumnMetadata(name="merchant_name", data_type="STRING", description="Business trade name of merchant"),
            ColumnMetadata(name="category", data_type="STRING", description="Merchant category (e.g. Electronics, Grocery, Jewelry, Travel)"),
            ColumnMetadata(name="merchant_type", data_type="STRING", description="Merchant tier or operating status: HIGH_RISK, STANDARD"),
            ColumnMetadata(name="city", data_type="STRING", description="Merchant base city code (e.g. DEL, BOM)"),
            ColumnMetadata(name="onboarded_date", data_type="DATE", description="Calendar date merchant was accepted into network"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load identifier"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="Timestamp when record was ingested (IST)"),
        ],
        common_joins=["card_silver.card_transactions.merchant_id = card_silver.merchants.merchant_id"],
    ),
    "card_silver.card_repayments": TableMetadata(
        table_id="card_repayments",
        dataset_id="card_silver",
        full_table_name="card_silver.card_repayments",
        description="Repayments and payments made to credit card balances.",
        business_name="Card Repayments / Payments",
        business_synonyms=["repayment", "repayments", "payment", "payments", "paying back", "bill payment"],
        columns=[
            ColumnMetadata(name="repayment_id", data_type="STRING", description="Unique repayment identifier"),
            ColumnMetadata(name="customer_id", data_type="STRING", description="Foreign key to customer identifier"),
            ColumnMetadata(name="paid_at", data_type="DATETIME", description="Repayment processing datetime in Indian Standard Time (IST)", is_partition_key=True),
            ColumnMetadata(name="amount", data_type="NUMERIC", description="Repayment amount in INR"),
            ColumnMetadata(name="method", data_type="STRING", description="Payment channel normalized strictly to CASH or TRANSFER"),
            ColumnMetadata(name="payer_name", data_type="STRING", description="Cleaned name of individual or entity funding the repayment"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load identifier"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="Timestamp when record was ingested (IST)"),
        ],
        common_joins=["card_silver.card_repayments.customer_id = card_silver.customers.customer_id"],
    ),
    "card_silver.disputes": TableMetadata(
        table_id="disputes",
        dataset_id="card_silver",
        full_table_name="card_silver.disputes",
        description="Customer transaction disputes, chargebacks, and fraud complaints.",
        business_name="Disputes / Chargebacks",
        business_synonyms=["dispute", "disputes", "chargeback", "complaint", "fraud claim", "churn"],
        columns=[
            ColumnMetadata(name="dispute_id", data_type="STRING", description="Unique dispute identifier"),
            ColumnMetadata(name="customer_id", data_type="STRING", description="Cardholder customer identifier lodging dispute"),
            ColumnMetadata(name="txn_id", data_type="STRING", description="Target disputed transaction ID (foreign key to card_transactions.txn_id)"),
            ColumnMetadata(name="dispute_date", data_type="DATE", description="Date dispute was officially lodged"),
            ColumnMetadata(name="reason", data_type="STRING", description="Dispute reason category (e.g. NOT_ME, NOT_RECEIVED)"),
            ColumnMetadata(name="status", data_type="STRING", description="Current dispute status: OPEN, CONFIRMED_FRAUD, REJECTED"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load identifier"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="Timestamp when record was ingested (IST)"),
        ],
        common_joins=[
            "card_silver.disputes.customer_id = card_silver.customers.customer_id",
            "card_silver.disputes.txn_id = card_silver.card_transactions.txn_id",
        ],
    ),
    "card_silver.account_events": TableMetadata(
        table_id="account_events",
        dataset_id="card_silver",
        full_table_name="card_silver.account_events",
        description="Security events on customer accounts including phone, email, and password changes.",
        business_name="Account Security Events",
        business_synonyms=["security event", "events", "phone change", "email update", "password reset", "account change"],
        columns=[
            ColumnMetadata(name="event_id", data_type="STRING", description="Unique security event ID"),
            ColumnMetadata(name="customer_id", data_type="STRING", description="Target customer ID"),
            ColumnMetadata(name="event_time", data_type="DATETIME", description="When the security modification occurred in IST"),
            ColumnMetadata(name="event_type", data_type="STRING", description="Event type: PHONE_CHANGE, EMAIL_CHANGE, ADDRESS_CHANGE, PASSWORD_RESET"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load identifier"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="Timestamp when record was ingested (IST)"),
        ],
        common_joins=["card_silver.account_events.customer_id = card_silver.customers.customer_id"],
    ),
    "card_silver.notes": TableMetadata(
        table_id="notes",
        dataset_id="card_silver",
        full_table_name="card_silver.notes",
        description="Structured silver representations of semi-structured customer service and dispute support notes.",
        business_name="Customer & Merchant Notes",
        business_synonyms=["note", "notes", "call log", "support", "agent note", "customer service", "support notes"],
        columns=[
            ColumnMetadata(name="note_id", data_type="STRING", description="Unique note identifier (e.g. note_01)"),
            ColumnMetadata(name="customer_id", data_type="STRING", description="Customer ID referenced in note"),
            ColumnMetadata(name="merchant_id", data_type="STRING", description="Merchant ID referenced in note"),
            ColumnMetadata(name="note_date", data_type="DATE", description="Date of note in IST"),
            ColumnMetadata(name="note_type", data_type="STRING", description="Categorical note type (e.g. Complaint, Dispute Inquiry)"),
            ColumnMetadata(name="note_text", data_type="STRING", description="Free-form customer support narrative"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load identifier"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="Timestamp when record was ingested (IST)"),
        ],
        common_joins=[
            "card_silver.notes.customer_id = card_silver.customers.customer_id",
            "card_silver.notes.merchant_id = card_silver.merchants.merchant_id",
        ],
    ),
    "card_gold.customer_profile": TableMetadata(
        table_id="customer_profile",
        dataset_id="card_gold",
        full_table_name="card_gold.customer_profile",
        description="Baseline customer risk profiles and 62-day baseline behavioral averages.",
        business_name="Customer Baseline Profile",
        business_synonyms=["profile", "customer profile", "baseline", "spending habits", "customer 360"],
        columns=[
            ColumnMetadata(name="customer_id", data_type="STRING", description="Unique customer ID"),
            ColumnMetadata(name="avg_daily_spend", data_type="NUMERIC", description="Historical average daily spend in INR during baseline window"),
            ColumnMetadata(name="cities_used", data_type="ARRAY<STRING>", description="List of city codes where card was physically swiped"),
            ColumnMetadata(name="categories_used", data_type="ARRAY<STRING>", description="List of merchant categories frequented"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load ID"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="IST generation timestamp"),
        ],
        common_joins=["card_gold.customer_profile.customer_id = card_silver.customers.customer_id"],
    ),
    "card_gold.monthly_card_summary": TableMetadata(
        table_id="monthly_card_summary",
        dataset_id="card_gold",
        full_table_name="card_gold.monthly_card_summary",
        description="Monthly aggregated spend vs repayment velocity and third-party AML indicators.",
        business_name="Monthly Card Summary",
        business_synonyms=["monthly summary", "revenue this month", "monthly spend", "total repaid", "cash repaid", "repaid by others"],
        columns=[
            ColumnMetadata(name="customer_id", data_type="STRING", description="Customer ID (clustered key)"),
            ColumnMetadata(name="summary_month", data_type="DATE", description="Calendar month partition key (YYYY-MM-01)", is_partition_key=True),
            ColumnMetadata(name="month", data_type="STRING", description="Formatted calendar month string (e.g. '2026-09')"),
            ColumnMetadata(name="total_spend", data_type="NUMERIC", description="Total approved purchase spend in INR during the calendar month"),
            ColumnMetadata(name="total_repaid", data_type="NUMERIC", description="Total repayments applied to the card balance"),
            ColumnMetadata(name="cash_repaid", data_type="NUMERIC", description="Repayments made in physical CASH deposits"),
            ColumnMetadata(name="repaid_by_others", data_type="NUMERIC", description="Repayments funded by third-party names (AML indicator)"),
        ],
        common_joins=["card_gold.monthly_card_summary.customer_id = card_silver.customers.customer_id"],
    ),
    "card_gold.alerts": TableMetadata(
        table_id="alerts",
        dataset_id="card_gold",
        full_table_name="card_gold.alerts",
        description="Active fraud, AML, and spend spike alerts generated by benchmark risk rules R1-R4.",
        business_name="Risk Alerts / Violations",
        business_synonyms=["alert", "alerts", "fraud alert", "rule violation", "policy", "policies", "aml alert"],
        columns=[
            ColumnMetadata(name="alert_id", data_type="STRING", description="Unique alert ID (e.g. ALT-202609-001)"),
            ColumnMetadata(name="customer_id", data_type="STRING", description="Associated customer ID"),
            ColumnMetadata(name="rule_id", data_type="STRING", description="Triggered rule: R1 (Spend Spike), R2 (Two Cities), R3 (Repeat Disputes), R4 (Overpayment)"),
            ColumnMetadata(name="alert_date", data_type="DATE", description="Calendar date alert fired"),
            ColumnMetadata(name="observed_value", data_type="FLOAT64", description="The metric value observed"),
            ColumnMetadata(name="threshold_value", data_type="FLOAT64", description="The policy threshold that was breached"),
            ColumnMetadata(name="triggering_ids", data_type="STRING", description="Comma-separated transaction or dispute IDs causing the alert"),
            ColumnMetadata(name="status", data_type="STRING", description="Alert status: NEW, INVESTIGATING, REVIEWED_CLEAR, REVIEWED_ESCALATE"),
        ],
        common_joins=["card_gold.alerts.customer_id = card_silver.customers.customer_id"],
    ),
    "card_gold.merchant_fraud_links": TableMetadata(
        table_id="merchant_fraud_links",
        dataset_id="card_gold",
        full_table_name="card_gold.merchant_fraud_links",
        description="Merchant common point of compromise (CPP) mart detecting cards defrauded within 30 days of legitimate physical store visits.",
        business_name="Merchant Fraud Links",
        business_synonyms=["merchant fraud", "compromised merchant", "cpp", "compromise point", "merchant risk"],
        columns=[
            ColumnMetadata(name="merchant_id", data_type="STRING", description="Unique merchant identifier"),
            ColumnMetadata(name="merchant_name", data_type="STRING", description="Cleaned merchant trade name"),
            ColumnMetadata(name="category", data_type="STRING", description="Merchant business category"),
            ColumnMetadata(name="city", data_type="STRING", description="Standardized 3-letter city code where merchant operates"),
            ColumnMetadata(name="cards_used", data_type="INT64", description="Count of distinct non-disputed cardholders making in-store purchases at merchant"),
            ColumnMetadata(name="cards_later_defrauded", data_type="INT64", description="Count of distinct cards defrauded within 1-30 days following an in-store swipe at merchant"),
            ColumnMetadata(name="batch_id", data_type="STRING", description="Batch load identifier"),
            ColumnMetadata(name="load_timestamp", data_type="DATETIME", description="IST generation timestamp"),
        ],
        common_joins=["card_gold.merchant_fraud_links.merchant_id = card_silver.merchants.merchant_id"],
    ),
    "card_gold.agent_runs": TableMetadata(
        table_id="agent_runs",
        dataset_id="card_gold",
        full_table_name="card_gold.agent_runs",
        description="Historical run records and autonomous investigation decisions produced by the AI Agent.",
        business_name="AI Agent Investigation Runs",
        business_synonyms=["agent run", "investigation run", "case dossier", "recommendation", "verdict"],
        columns=[
            ColumnMetadata(name="alert_id", data_type="STRING", description="Target alert ID"),
            ColumnMetadata(name="run_number", data_type="INT64", description="Run iteration number (1, 2, or 3)"),
            ColumnMetadata(name="run_time", data_type="TIMESTAMP", description="Timestamp of execution in IST", is_partition_key=True),
            ColumnMetadata(name="recommendation", data_type="STRING", description="Verdict: ESCALATE, CLEAR, or VERIFY"),
            ColumnMetadata(name="confidence", data_type="STRING", description="Confidence level: HIGH, MEDIUM, LOW"),
            ColumnMetadata(name="output_json", data_type="JSON", description="Full structured case investigation dossier"),
        ],
        common_joins=["card_gold.agent_runs.alert_id = card_gold.alerts.alert_id"],
    ),
    "card_silver.cards": TableMetadata(
        table_id="cards",
        dataset_id="card_silver",
        full_table_name="card_silver.cards",
        description="Clean card records with masked card numbers and card lifecycle status.",
        business_name="Customer Cards",
        business_synonyms=["card", "cards", "card status", "issued card", "card expiry"],
        columns=[
            ColumnMetadata(name="card_id", data_type="STRING", description="Unique card identifier"),
            ColumnMetadata(name="customer_id", data_type="STRING", description="Cardholder customer identifier"),
            ColumnMetadata(name="card_number_masked", data_type="STRING", description="Masked card number showing final four digits"),
            ColumnMetadata(name="expiry", data_type="STRING", description="Card expiry month and year"),
            ColumnMetadata(name="card_status", data_type="STRING", description="Card lifecycle status"),
            ColumnMetadata(name="issued_date", data_type="DATE", description="Card issuance date"),
        ],
        common_joins=["card_silver.cards.customer_id = card_silver.customers.customer_id"],
    ),
    "card_silver.customer_contact": TableMetadata(
        table_id="customer_contact",
        dataset_id="card_silver",
        full_table_name="card_silver.customer_contact",
        description="Customer contact and identity records. Sensitive PAN values require restricted access.",
        business_name="Customer Contact",
        business_synonyms=["contact", "phone", "email", "address", "pincode", "date of birth", "PAN"],
        columns=[
            ColumnMetadata(name="customer_id", data_type="STRING", description="Customer identifier"),
            ColumnMetadata(name="date_of_birth", data_type="DATE", description="Customer date of birth"),
            ColumnMetadata(name="phone", data_type="STRING", description="Customer phone number"),
            ColumnMetadata(name="email", data_type="STRING", description="Customer email address"),
            ColumnMetadata(name="address", data_type="STRING", description="Customer postal address"),
            ColumnMetadata(name="pincode", data_type="STRING", description="Customer postal code"),
            ColumnMetadata(name="pan_number", data_type="STRING", description="Sensitive PAN identifier"),
        ],
        common_joins=["card_silver.customer_contact.customer_id = card_silver.customers.customer_id"],
    ),
}


class MetadataCatalog:
    """
    Schema Catalog service providing table awareness, business term mappings,
    and schema prompt formatting for LLM SQL generation.
    """

    def __init__(self, custom_tables: Optional[Dict[str, TableMetadata]] = None):
        self.tables: Dict[str, TableMetadata] = custom_tables or BUILTIN_TABLE_CATALOG.copy()
        self._synonym_index: Dict[str, List[str]] = {}
        self._build_synonym_index()

    def _build_synonym_index(self):
        """Indexes business synonyms to physical table names."""
        for table_name, meta in self.tables.items():
            for syn in meta.business_synonyms:
                clean_syn = syn.lower().strip()
                self._synonym_index.setdefault(clean_syn, []).append(table_name)

    def find_relevant_tables(self, question: str) -> List[TableMetadata]:
        """
        Identifies relevant tables for a user question based on business terminology
        and keyword matching.
        """
        matched_table_names = set()
        q_lower = question.lower()

        # Check synonyms
        for syn, table_list in self._synonym_index.items():
            if syn in q_lower:
                matched_table_names.update(table_list)

        # Check explicit table names or column names
        for table_name, meta in self.tables.items():
            if meta.table_id in q_lower or meta.business_name.lower() in q_lower:
                matched_table_names.add(table_name)
            for col in meta.columns:
                if col.name in q_lower:
                    matched_table_names.add(table_name)

        # Fallback to key core tables if none specifically matched
        if not matched_table_names:
            matched_table_names = {
                "card_silver.customers",
                "card_silver.card_transactions",
                "card_gold.monthly_card_summary",
                "card_gold.alerts",
            }

        return [self.tables[t] for t in matched_table_names if t in self.tables]

    def get_schema_prompt_context(self, question: Optional[str] = None) -> str:
        """
        Generates structured schema context for inclusion in LLM prompt.
        If a question is provided, prioritizes matching tables and includes brief references for others.
        """
        target_tables = self.find_relevant_tables(question) if question else list(self.tables.values())

        lines = ["AVAILABLE BIGQUERY TABLES & SCHEMAS:"]
        for t in target_tables:
            lines.append(f"\nTable: `{t.full_table_name}` ({t.business_name})")
            lines.append(f"Description: {t.description}")
            lines.append("Columns:")
            for c in t.columns:
                part_tag = " [PARTITION KEY]" if c.is_partition_key else ""
                lines.append(f"  - {c.name} ({c.data_type}): {c.description}{part_tag}")
            if t.common_joins:
                lines.append("Common Joins:")
                for j in t.common_joins:
                    lines.append(f"  * {j}")

        return "\n".join(lines)

    def load_from_bigquery(
        self,
        datasets: Optional[List[str]] = None,
        client: Optional[BigQueryWarehouseClient] = None,
    ) -> int:
        """
        Dynamically introspects BigQuery INFORMATION_SCHEMA across configured datasets
        (e.g. card_silver, card_gold), discovering tables, columns, data types,
        descriptions, and partition columns at runtime without requiring manual catalog entry.
        """
        bq = client or get_bq_client()
        if not bq.client:
            logger.info("BigQuery client not connected; keeping cached catalog snapshot.")
            return len(self.tables)

        target_datasets = datasets or ["card_silver", "card_gold"]
        total_discovered = 0

        for dataset in target_datasets:
            columns_query = f"""
            SELECT 
                table_schema,
                table_name,
                column_name,
                data_type,
                COALESCE(is_partitioning_column, 'NO') AS is_partitioning
            FROM `{dataset}.INFORMATION_SCHEMA.COLUMNS`
            ORDER BY table_name, ordinal_position
            """
            try:
                rows = bq.execute_query(columns_query, timeout=20)
                if not rows:
                    continue

                # Group columns by table
                tables_map: Dict[str, List[ColumnMetadata]] = {}
                for r in rows:
                    t_name = r["table_name"]
                    c_name = r["column_name"]
                    d_type = r["data_type"]
                    is_part = r.get("is_partitioning") == "YES"
                    col = ColumnMetadata(
                        name=c_name,
                        data_type=d_type,
                        description=f"{c_name} field ({d_type})",
                        is_partition_key=is_part,
                    )
                    tables_map.setdefault(t_name, []).append(col)

                # Query table options for descriptions if available
                desc_map: Dict[str, str] = {}
                try:
                    desc_query = f"""
                    SELECT table_name, option_value AS description
                    FROM `{dataset}.INFORMATION_SCHEMA.TABLE_OPTIONS`
                    WHERE option_name = 'description'
                    """
                    desc_rows = bq.execute_query(desc_query, timeout=10)
                    for dr in desc_rows:
                        desc_map[dr["table_name"]] = dr["description"].strip('"\'')
                except Exception:
                    pass

                # Build dynamic TableMetadata for newly discovered or existing tables
                for t_name, cols in tables_map.items():
                    full_name = f"{dataset}.{t_name}"
                    # Auto-derive friendly business title from snake_case
                    friendly_name = " ".join(word.capitalize() for word in t_name.split("_"))
                    # Auto-derive synonyms
                    synonyms = [t_name.lower(), friendly_name.lower()]
                    for word in t_name.split("_"):
                        if len(word) > 2:
                            synonyms.append(word.lower())

                    # Preserve existing rich annotations if already present, else use dynamic discovery
                    existing = self.tables.get(full_name)
                    if existing:
                        # Update columns with live types
                        existing.columns = cols
                    else:
                        self.tables[full_name] = TableMetadata(
                            table_id=t_name,
                            dataset_id=dataset,
                            full_table_name=full_name,
                            description=desc_map.get(t_name, f"BigQuery table {full_name}"),
                            business_name=friendly_name,
                            business_synonyms=list(set(synonyms)),
                            columns=cols,
                        )
                        total_discovered += 1

                self._build_synonym_index()
                logger.info(f"Loaded live schemas for dataset '{dataset}' from BigQuery.")
            except Exception as e:
                logger.warning(f"Could not introspect INFORMATION_SCHEMA for '{dataset}'; using cached schema: {e}")

        return len(self.tables)

    def refresh_from_bigquery(self, client: Optional[BigQueryWarehouseClient] = None):
        """Backwards compatibility alias for load_from_bigquery."""
        return self.load_from_bigquery(client=client)


# Global catalog instance
_metadata_catalog_instance: Optional[MetadataCatalog] = None


def get_metadata_catalog() -> MetadataCatalog:
    """Returns the singleton MetadataCatalog."""
    global _metadata_catalog_instance
    if _metadata_catalog_instance is None:
        _metadata_catalog_instance = MetadataCatalog()
    return _metadata_catalog_instance
