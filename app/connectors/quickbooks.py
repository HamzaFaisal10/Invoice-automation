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
ACCOUNTS_KEY = "qbo_accounts"
ACCOUNTS_TTL = 15 * 60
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
        store.kv_delete(ACCOUNTS_KEY)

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

    def _accounts(self) -> dict[str, str]:
        """Expense-type accounts in the company as {name: id}, cached for a few minutes."""
        cached = store.kv_get(ACCOUNTS_KEY)
        if cached and cached["realm_id"] == self._tokens()["realm_id"] and time.time() < cached["expires_at"]:
            return cached["accounts"]
        found = self._query(
            "select Id, Name from Account where AccountType in ('Expense', 'Cost of Goods Sold', 'Other Expense') "
            "and Active = true maxresults 200"
        ).get("Account", [])
        accounts = {account["Name"]: account["Id"] for account in found}
        if not accounts:
            raise ConnectorError("No expense accounts found in the QuickBooks company.")
        store.kv_set(
            ACCOUNTS_KEY,
            {"realm_id": self._tokens()["realm_id"], "expires_at": time.time() + ACCOUNTS_TTL, "accounts": accounts},
        )
        return accounts

    def categories(self) -> list[str]:
        if not self.status()["connected"]:
            return super().categories()
        try:
            return sorted(self._accounts())
        except ConnectorError:
            return super().categories()

    def _bill_currency(self, invoice_currency: str) -> str | None:
        """Currency to set on the bill, or None for the company's home currency.

        Amounts are never posted under the wrong currency: a foreign-currency invoice is
        refused unless the company has multicurrency turned on.
        """
        prefs = (self._query("select * from Preferences").get("Preferences") or [{}])[0].get("CurrencyPrefs", {})
        home = (prefs.get("HomeCurrency") or {}).get("value", "USD")
        wanted = (invoice_currency or home).upper()
        if wanted == home:
            return None
        if not prefs.get("MultiCurrencyEnabled"):
            raise ConnectorError(
                f"This invoice is in {wanted} but the QuickBooks company uses {home}. "
                "Turn on Multicurrency in QuickBooks (Settings > Account and settings > Advanced), "
                f"or change the currency to {home} and enter converted amounts."
            )
        return wanted

    def post(self, invoice: Invoice) -> PostResult:
        vendor_id = self._vendor_id(invoice.vendor_name)
        existing = self._query(
            f"select Id from Bill where DocNumber = '{_quote(invoice.invoice_number)}' and VendorRef = '{vendor_id}'"
        ).get("Bill")
        if existing:
            raise ConnectorError(
                f"QuickBooks already has bill {invoice.invoice_number} for this vendor (Bill ID {existing[0]['Id']})."
            )

        accounts = self._accounts()
        missing = sorted({item.category or "(none)" for item in invoice.line_items if item.category not in accounts})
        if missing:
            raise ConnectorError(
                f"Category not found in QuickBooks: {', '.join(missing)}. Pick a category from the list and approve again."
            )
        lines = [
            {
                "DetailType": "AccountBasedExpenseLineDetail",
                "Amount": round(item.amount, 2),
                "Description": f"{item.description} ({item.quantity:g} x {item.unit_price:.2f})",
                "AccountBasedExpenseLineDetail": {"AccountRef": {"value": accounts[item.category]}},
            }
            for item in invoice.line_items
        ]
        # Tax is booked to the same account as the largest line.
        tax_account = accounts[max(invoice.line_items, key=lambda item: item.amount).category] if invoice.line_items else next(iter(accounts.values()))
        if invoice.tax:
            lines.append(
                {
                    "DetailType": "AccountBasedExpenseLineDetail",
                    "Amount": round(invoice.tax, 2),
                    "Description": "Tax",
                    "AccountBasedExpenseLineDetail": {"AccountRef": {"value": tax_account}},
                }
            )

        bill = {"VendorRef": {"value": vendor_id}, "DocNumber": invoice.invoice_number[:21], "Line": lines}
        currency = self._bill_currency(invoice.currency)
        if currency:
            bill["CurrencyRef"] = {"value": currency}
        if invoice.invoice_date:
            bill["TxnDate"] = invoice.invoice_date
        if invoice.due_date:
            bill["DueDate"] = invoice.due_date
        if invoice.po_number:
            bill["PrivateNote"] = f"PO {invoice.po_number}"

        created = self._request("POST", "bill", json=bill)["Bill"]
        host = "sandbox.qbo.intuit.com" if config.QBO_ENVIRONMENT == "sandbox" else "qbo.intuit.com"
        return PostResult(external_id=created["Id"], url=f"https://{host}/app/bill?txnId={created['Id']}")
