from dataclasses import dataclass

from ..schemas import Invoice


class ConnectorError(Exception):
    """The destination refused or could not be reached."""


@dataclass
class PostResult:
    external_id: str
    url: str | None = None


DEFAULT_CATEGORIES = [
    "Supplies",
    "Shipping & Freight",
    "Inventory / Cost of Goods",
    "Office Expenses",
    "Software & Subscriptions",
    "Professional Services",
    "Advertising & Marketing",
    "Utilities",
    "Other Expenses",
]


class Connector:
    name = "base"

    def categories(self) -> list[str]:
        """Category names a line item can be booked to."""
        return DEFAULT_CATEGORIES

    def status(self) -> dict:
        """{'name', 'connected', 'detail'} for the UI."""
        raise NotImplementedError

    def post(self, invoice: Invoice) -> PostResult:
        raise NotImplementedError
