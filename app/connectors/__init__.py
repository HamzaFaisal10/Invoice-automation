"""Output connectors: where an approved invoice is written.

Add a new destination (Xero, Odoo, Airtable...) by subclassing Connector and
registering it in get_connector().
"""
from .. import config
from .base import Connector, ConnectorError, PostResult


def get_connector() -> Connector:
    if config.CONNECTOR == "quickbooks":
        from .quickbooks import QuickBooksConnector

        return QuickBooksConnector()
    if config.CONNECTOR == "sheets":
        from .sheets import SheetsConnector

        return SheetsConnector()
    from .csv_file import CsvConnector

    return CsvConnector()


__all__ = ["Connector", "ConnectorError", "PostResult", "get_connector"]
