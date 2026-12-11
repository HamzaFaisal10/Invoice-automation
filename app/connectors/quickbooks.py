"""QuickBooks Online connector: each approved invoice becomes a vendor Bill.

OAuth 2.0 tokens are stored in the local database and refreshed automatically.
Works against a sandbox company (development keys) or a live one (production keys).
"""
import secrets
import time
from urllib.parse import urlencode

import httpx

from .. import config, store
from ..schemas import Invoice
from .base import Connector, ConnectorError, PostResult

AUTH_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer"
SCOPE = "com.intuit.quickbooks.accounting"
MINOR_VERSION = "75"
TOKEN_KEY = "qbo_tokens"
STATE_KEY = "qbo_oauth_state"


def _quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


class QuickBooksConnector(Connector):
    name = "quickbooks"

    # --- OAuth -------------------------------------------------------------

    def configured(self) -> bool:
        return bool(config.QBO_CLIENT_ID and config.QBO_CLIENT_SECRET)

    def status(self) -> dict:
        label = f"QuickBooks Online ({config.QBO_ENVIRONMENT})"
        if not self.configured():
            return {"name": label, "connected": False, "detail": "Add QBO_CLIENT_ID and QBO_CLIENT_SECRET to .env"}
        tokens = store.kv_get(TOKEN_KEY)
        if not tokens:
            return {"name": label, "connected": False, "detail": "Not connected yet", "connect_url": "/quickbooks/connect"}
        return {"name": label, "connected": True, "detail": f"Company ID {tokens['realm_id']}"}

    def authorize_url(self) -> str:
        state = secrets.token_urlsafe(24)
        store.kv_set(STATE_KEY, {"state": state})
        return AUTH_URL + "?" + urlencode(
            {
                "client_id": config.QBO_CLIENT_ID,
                "response_type": "code",
                "scope": SCOPE,
                "redirect_uri": config.QBO_REDIRECT_URI,
                "state": state,
            }
        )

    def handle_callback(self, code: str, realm_id: str, state: str) -> None:
        expected = store.kv_get(STATE_KEY)
        if not expected or not secrets.compare_digest(expected["state"], state):
            raise ConnectorError("OAuth state did not match. Start the connection again.")
        store.kv_delete(STATE_KEY)
        self._save_tokens(
            self._token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": config.QBO_REDIRECT_URI}),
            realm_id,
        )

    def disconnect(self) -> None:
        store.kv_delete(TOKEN_KEY)

    def _token_request(self, form: dict) -> dict:
        response = httpx.post(
            TOKEN_URL,
            data=form,
            auth=(config.QBO_CLIENT_ID, config.QBO_CLIENT_SECRET),
            headers={"Accept": "application/json"},
            timeout=30,
        )
        if response.status_code != 200:
            raise ConnectorError(f"QuickBooks token request failed ({response.status_code}): {response.text[:300]}")
        return response.json()

    def _save_tokens(self, payload: dict, realm_id: str) -> dict:
        tokens = {
            "access_token": payload["access_token"],
            "refresh_token": payload["refresh_token"],
            "expires_at": time.time() + int(payload.get("expires_in", 3600)) - 60,
            "realm_id": realm_id,
        }
        store.kv_set(TOKEN_KEY, tokens)
        return tokens

    def _tokens(self) -> dict:
        tokens = store.kv_get(TOKEN_KEY)
        if not tokens:
            raise ConnectorError("QuickBooks is not connected. Click 'Connect QuickBooks' first.")
        if time.time() >= tokens["expires_at"]:
            tokens = self._save_tokens(
                self._token_request({"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}),
                tokens["realm_id"],
            )
        return tokens

    # --- API ---------------------------------------------------------------

    def _request(self, method: str, path: str, **kwargs) -> dict:
        tokens = self._tokens()
        params = {"minorversion": MINOR_VERSION, **kwargs.pop("params", {})}
        response = httpx.request(
            method,
            f"{config.QBO_API_BASE}/v3/company/{tokens['realm_id']}/{path}",
            params=params,
            headers={"Authorization": f"Bearer {tokens['access_token']}", "Accept": "application/json"},
            timeout=30,
            **kwargs,
        )
        if response.status_code >= 400:
            raise ConnectorError(f"QuickBooks API error ({response.status_code}): {response.text[:400]}")
        return response.json()

    def _query(self, sql: str) -> dict:
        return self._request("GET", "query", params={"query": sql}).get("QueryResponse", {})

    def _vendor_id(self, name: str) -> str:
        found = self._query(f"select Id from Vendor where DisplayName = '{_quote(name)}'").get("Vendor")
        if found:
            return found[0]["Id"]
        return self._request("POST", "vendor", json={"DisplayName": name})["Vendor"]["Id"]

    def _expense_account_id(self) -> str:
        found = self._query("select Id from Account where AccountType = 'Expense' and Active = true maxresults 1").get(
            "Account"
        )
        if not found:
            raise ConnectorError("No expense account found in the QuickBooks company.")
        return found[0]["Id"]

    def post(self, invoice: Invoice) -> PostResult:
        vendor_id = self._vendor_id(invoice.vendor_name)
        existing = self._query(
            f"select Id from Bill where DocNumber = '{_quote(invoice.invoice_number)}' and VendorRef = '{vendor_id}'"
        ).get("Bill")
        if existing:
            raise ConnectorError(
                f"QuickBooks already has bill {invoice.invoice_number} for this vendor (Bill ID {existing[0]['Id']})."
            )

        account = {"AccountRef": {"value": self._expense_account_id()}}
        lines = [
            {
                "DetailType": "AccountBasedExpenseLineDetail",
                "Amount": round(item.amount, 2),
                "Description": f"{item.description} ({item.quantity:g} x {item.unit_price:.2f})",
                "AccountBasedExpenseLineDetail": account,
            }
            for item in invoice.line_items
        ]
        if invoice.tax:
            lines.append(
                {
                    "DetailType": "AccountBasedExpenseLineDetail",
                    "Amount": round(invoice.tax, 2),
                    "Description": "Tax",
                    "AccountBasedExpenseLineDetail": account,
                }
            )

        bill = {"VendorRef": {"value": vendor_id}, "DocNumber": invoice.invoice_number[:21], "Line": lines}
        if invoice.invoice_date:
            bill["TxnDate"] = invoice.invoice_date
        if invoice.due_date:
            bill["DueDate"] = invoice.due_date
        if invoice.po_number:
            bill["PrivateNote"] = f"PO {invoice.po_number}"

        created = self._request("POST", "bill", json=bill)["Bill"]
        host = "sandbox.qbo.intuit.com" if config.QBO_ENVIRONMENT == "sandbox" else "qbo.intuit.com"
        return PostResult(external_id=created["Id"], url=f"https://{host}/app/bill?txnId={created['Id']}")
