"""
WittyPay (wittypay.co) API client: hosted checkout, payment lookup, payouts to bank accounts, bank
list, account-name lookup, balance and webhook signatures.

From https://wittypay.co/docs.php (base https://wittypay.co/api/merchant/v1, Bearer secret key):
  POST /payments               {amount (naira), reference, callback_url, notify_url, customer_*, metadata}
                               -> 201 data {reference, order_no, checkout_url, status: "processing"}
  GET  /payments?ref=          -> data {reference, order_no, status, amount, fee, net_amount, currency, pay_method}
                                  status: processing | success | failed | refunded | expired
  GET  /banks                  bank list; with account_number + bank_code -> {account_name, bank_name}
  POST /payouts                {amount, reference, bank_code, account_number, account_name, narration}
                               (₦53.75 fee on top; money returns automatically if the bank rejects it)
  GET  /payouts?ref=           -> data {reference, status, ...}
  GET  /balance                -> data {available, ledger, pending, ...}
Responses: {"status": "success", "data": ...} or {"status": "error", "message": "..."}.
Webhooks: header X-Wittypay-Signature = "sha512=" + hex HMAC-SHA512 of the raw body keyed with the
secret key; X-Wittypay-Event = payment.success | payment.failed | payout.success | payout.failed |
virtual_account.credit. Retried 5 times, 5 minutes apart, until we answer 2xx.
There is no refund API: WittyPay payments are refunded by bank transfer and recorded by an admin.
"""
import hashlib
import hmac
import logging
from typing import Any, Optional

import httpx

from app.core import config

logger = logging.getLogger("novo.wittypay")

MIN_PAYOUT = 100.0  # naira
PAYOUT_FEE = 53.75  # naira, charged to Novo on top of each payout


class WittyPayError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code, self.message = status_code, message


def wittypay_enabled() -> bool:
    return bool(config.WITTYPAY_SECRET_KEY)


def payouts_enabled() -> bool:
    return wittypay_enabled()


def is_live() -> bool:
    return config.WITTYPAY_SECRET_KEY.startswith("sk_live_")


def _base_url() -> str:
    return (config.WITTYPAY_API_URL or "https://wittypay.co/api/merchant/v1").rstrip("/")


def _json(res: httpx.Response) -> dict:
    try:
        body = res.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def wittypay_request(method: str, path: str, *, json: Optional[dict] = None, params: Optional[dict] = None) -> Any:
    """Call WittyPay and return `data`. Raises WittyPayError carrying WittyPay's message on failure."""
    if not wittypay_enabled():
        raise WittyPayError(503, "WittyPay isn't configured on the server yet.")
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            res = await client.request(
                method, f"{_base_url()}{path}", json=json, params=params,
                headers={"Authorization": f"Bearer {config.WITTYPAY_SECRET_KEY}", "Content-Type": "application/json",
                         "Accept": "application/json"},
            )
    except httpx.RequestError as exc:
        raise WittyPayError(502, f"Couldn't reach WittyPay: {exc}")
    body = _json(res)
    if res.status_code >= 400 or str(body.get("status") or "").lower() == "error":
        message = str(body.get("message") or res.text[:300] or "WittyPay request failed")
        logger.warning("WittyPay %s %s -> %s %s", method, path, res.status_code, message[:300])
        raise WittyPayError(res.status_code if res.status_code >= 400 else 400, message)
    return body.get("data", body)


def verify_signature(raw_body: bytes, header: str) -> bool:
    """X-Wittypay-Signature: 'sha512=<hex>' (HMAC-SHA512 of the raw body with the secret key)."""
    if not config.WITTYPAY_SECRET_KEY or not header:
        return False
    received = header.strip()
    if received.lower().startswith("sha512="):
        received = received[len("sha512="):]
    expected = hmac.new(config.WITTYPAY_SECRET_KEY.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, received.lower())


def _dict(value) -> dict:
    if isinstance(value, list):
        value = value[0] if value else {}
    return value if isinstance(value, dict) else {}


# ── Collections ──────────────────────────────────────────────────────────────

async def create_payment(*, amount: float, reference: str, order_id: str, customer_name: str, customer_email: str,
                         customer_phone: Optional[str], description: str, callback_url: str, notify_url: str) -> dict:
    payload = {
        "amount": round(float(amount), 2),
        "reference": reference,
        "callback_url": callback_url,
        "notify_url": notify_url,
        "customer_name": (customer_name or "Novo customer")[:100],
        "customer_email": customer_email,
        "title": "Novo order",
        "description": description[:500],
        "metadata": {"order_id": order_id},
    }
    if customer_phone:
        payload["customer_phone"] = customer_phone
    data = _dict(await wittypay_request("POST", "/payments", json=payload))
    if not data.get("checkout_url"):
        raise WittyPayError(502, "WittyPay returned no checkout link")
    return data


async def get_payment(reference: str) -> dict:
    return _dict(await wittypay_request("GET", "/payments", params={"ref": reference}))


# ── Payouts ──────────────────────────────────────────────────────────────────

async def banks() -> list[dict]:
    data = await wittypay_request("GET", "/banks")
    items = data if isinstance(data, list) else (data.get("banks") or data.get("items") or []) if isinstance(data, dict) else []
    out = []
    for b in items:
        if isinstance(b, dict):
            code = b.get("code") or b.get("bank_code")
            name = b.get("name") or b.get("bank_name")
            if code and name:
                out.append({"code": str(code), "name": str(name)})
    return out


async def resolve_account(account_number: str, bank_code: str) -> dict:
    """{'accountName', 'bankName'} — same keys as the Monnify client so the payout code can share them."""
    data = _dict(await wittypay_request("GET", "/banks", params={"account_number": account_number, "bank_code": bank_code}))
    return {"accountName": data.get("account_name"), "bankName": data.get("bank_name")}


async def send_transfer(*, amount: float, reference: str, narration: str, bank_code: str, account_number: str,
                        account_name: str) -> dict:
    payload = {
        "amount": round(float(amount), 2),
        "reference": reference,
        "bank_code": bank_code,
        "account_number": account_number,
        "narration": narration[:100],
    }
    if account_name:
        payload["account_name"] = account_name
    return _dict(await wittypay_request("POST", "/payouts", json=payload))


async def get_transfer(reference: str) -> dict:
    return _dict(await wittypay_request("GET", "/payouts", params={"ref": reference}))


def transfer_status(value) -> str:
    """WittyPay payout status -> settlement status."""
    s = str(value or "").lower()
    if s in ("success", "successful", "completed", "paid"):
        return "paid"
    if s in ("failed", "reversed", "rejected", "cancelled", "canceled", "declined"):
        return "failed"
    return "processing"


async def wallet_balance() -> Optional[float]:
    if not wittypay_enabled():
        return None
    try:
        data = _dict(await wittypay_request("GET", "/balance"))
    except WittyPayError:
        return None
    try:
        return float(data.get("available"))
    except (TypeError, ValueError):
        return None
