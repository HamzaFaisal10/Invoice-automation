from dataclasses import dataclass

from ..schemas import Invoice


class ConnectorError(Exception):
    """The destination refused or could not be reached."""


@dataclass
class PostResult:
    external_id: str
    url: str | None = None


class Connector:
    name = "base"

    def status(self) -> dict:
        """{'name', 'connected', 'detail'} for the UI."""
        raise NotImplementedError

    def post(self, invoice: Invoice) -> PostResult:
        raise NotImplementedError
