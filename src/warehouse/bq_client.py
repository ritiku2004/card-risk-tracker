"""src/core/warehouse.py backwards compatibility alias for src/warehouse/bq_client.py."""

from src.core.warehouse import get_bq_client, BigQueryWarehouseClient, IST

__all__ = ["get_bq_client", "BigQueryWarehouseClient", "IST"]
