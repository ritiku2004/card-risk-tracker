"""
src/agents/validation/citation_guard.py
Zero-Hallucination Invariant Enforcement (Card_Risk_Requirement_Doc_2.pdf).
Verifies that 100% of cited records in evidence[].record_id physically exist in BigQuery.
"""

import logging
from typing import List, Dict, Any, Tuple
from google.cloud import bigquery
from src.warehouse.bq_client import get_bq_client
from src.agents.schemas import InvestigationDossier, EvidenceItem

logger = logging.getLogger("card_risk.agents.validation.citation_guard")


class CitationVerifier:
    """
    Validates that every cited piece of evidence references an authentic row in BigQuery.
    """

    def __init__(self):
        self.client = get_bq_client()

    def verify_dossier_citations(self, dossier: InvestigationDossier) -> Tuple[bool, List[str]]:
        """
        Validates 100% of evidence[] items against BigQuery tables.

        Returns:
            Tuple of (all_valid: bool, list_of_errors: list[str]).
        """
        errors = []
        if not dossier.evidence:
            return True, []

        for item in dossier.evidence:
            is_valid, err = self._verify_single_citation(item)
            if not is_valid:
                errors.append(err)

        all_valid = len(errors) == 0
        return all_valid, errors

    def _verify_single_citation(self, item: EvidenceItem) -> Tuple[bool, str]:
        source = item.source.strip().lower()
        record_id = item.record_id.strip()

        # Map known source tables to primary key columns
        table_pk_map = {
            "card_silver.card_transactions": "txn_id",
            "card_silver.card_repayments": "repayment_id",
            "card_silver.disputes": "dispute_id",
            "card_silver.customers": "customer_id",
            "card_silver.merchants": "merchant_id",
            "card_silver.account_events": "event_id",
            "card_silver.notes": "note_id",
            "card_gold.alerts": "alert_id",
            "card_gold.monthly_card_summary": "customer_id",
            "card_gold.merchant_fraud_links": "merchant_id",
        }

        pk_col = table_pk_map.get(source)
        if not pk_col:
            # Table outside standard whitelist
            return False, f"Unrecognized source table '{source}' cited in evidence."

        if source == "card_gold.monthly_card_summary":
            # Supports either standalone customer_id or composite customer_id_YYYY-MM
            if "_" in record_id and len(record_id.split("_")[-1]) == 7 and "-" in record_id.split("_")[-1]:
                parts = record_id.rsplit("_", 1)
                query = f"SELECT 1 FROM `{source}` WHERE customer_id = @cid AND month = @m LIMIT 1"
                params = [
                    bigquery.ScalarQueryParameter("cid", "STRING", parts[0]),
                    bigquery.ScalarQueryParameter("m", "STRING", parts[1]),
                ]
            else:
                query = f"SELECT 1 FROM `{source}` WHERE customer_id = @record_id LIMIT 1"
                params = [bigquery.ScalarQueryParameter("record_id", "STRING", record_id)]
        else:
            query = f"SELECT 1 FROM `{source}` WHERE {pk_col} = @record_id LIMIT 1"
            params = [bigquery.ScalarQueryParameter("record_id", "STRING", record_id)]

        try:
            rows = self.client.execute_query(query, parameters=params)
            if not rows:
                return False, f"Cited record '{record_id}' does not exist in table `{source}`."
            return True, ""
        except Exception as e:
            logger.error(f"Error querying BigQuery to verify citation {record_id} in {source}: {e}")
            return False, f"BigQuery lookup failed for citation {record_id}: {str(e)}"
