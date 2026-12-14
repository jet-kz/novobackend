"""
Monnify (Moniepoint) API client: hosted checkout, transaction lookup, refunds, payouts (single
transfers), bank list, account-name lookup, wallet balance and webhook signatures.

Endpoints follow Monnify's official SDKs (github.com/Monnify/monnify-laravel, Monnify-Go-Wrapper):
  POST /api/v1/auth/login                              Basic base64(apiKey:secretKey) -> accessToken, expiresIn
  POST /api/v1/merchant/transactions/init-transaction  -> checkoutUrl, transactionReference
  GET  /api/v2/transactions/{transactionReference}     -> paymentStatus, amountPaid, metaData...
  POST /api/v1/refunds/initiate-refund                 GET /api/v1/refunds/{refundReference}
  POST /api/v2/disbursements/single                    GET /api/v2/disbursements/single/summary?reference=
  POST /api/v2/disbursements/single/validate-otp       (only when OTP is on for the wallet)
  GET  /api/v2/disbursements/account/validate?accountNumber=&bankCode=
  GET  /api/v1/banks                                   GET /api/v2/disbursements/wallet-balance?accountNumber=
Every response is {requestSuccessful, responseMessage, responseCode, responseBody}.
Webhooks: header `monnify-signature` = hex HMAC-SHA512 of the raw body keyed with the secret key.
"""
import asyncio
import base64
import hashlib
import hmac
import logging
import time
from typing import Any, Optional
from urllib.parse import quote

import httpx

from app.core import config

logger = logging.getLogger("novo.monnify")

PAID = {"PAID", "OVERPAID"}
_token: dict = {"value": None, "expires": 0.0}
_token_lock = asyncio.Lock()


def monnify_enabled() -> bool:
    return bool(config.MONNIFY_API_KEY and config.MONNIFY_SECRET_KEY and config.MONNIFY_CONTRACT_CODE)


def payouts_enabled() -> bool:
    return monnify_enabled() and bool(config.MONNIFY_WALLET_ACCOUNT)


def active_provider() -> str:
    """'wittypay', 'monnify' or 'bachs': who takes new payments and sends payouts."""
    from app.modules.payments.bachs_service import bachs_enabled

    choice = config.PAYMENT_PROVIDER
    if choice in ("wittypay", "monnify", "bachs"):
        return choice
    if config.WITTYPAY_SECRET_KEY:
        return "wittypay"
    if monnify_enabled():
        return "monnify"
    return "bachs" if bachs_enabled() else "monnify"


def _base_url() -> str:
    if config.MONNIFY_API_URL:
        return config.MONNIFY_API_URL.rstrip("/")
    return "https://api.monnify.com" if config.MONNIFY_API_KEY.startswith("MK_PROD") else "https://sandbox.monnify.com"


class MonnifyError(Exception):
    def __init__(self, status_code: int, message: str, code: Optional[str] = None):
        super().__init__(message)
        self.status_code, self.message, self.code = status_code, message, code


async def _access_token(force: bool = False) -> str:
    async with _token_lock:
        if not force and _token["value"] and time.time() < _token["expires"]:
            return _token["value"]
        basic = base64.b64encode(f"{config.MONNIFY_API_KEY}:{config.MONNIFY_SECRET_KEY}".encode()).decode()
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                res = await client.post(f"{_base_url()}/api/v1/auth/login", headers={"Authorization": f"Basic {basic}"})
        except httpx.RequestError as exc:
            raise MonnifyError(502, f"Couldn't reach Monnify: {exc}")
        body = _json(res)
        token = (body.get("responseBody") or {}).get("accessToken") if isinstance(body.get("responseBody"), dict) else None
        if res.status_code >= 400 or not token:
            raise MonnifyError(503, f"Monnify rejected our API keys ({body.get('responseMessage') or res.status_code})")
        expires_in = (body.get("responseBody") or {}).get("expiresIn") or 3000
        try:
            expires_in = float(expires_in)
        except (TypeError, ValueError):
            expires_in = 3000.0
        _token["value"], _token["expires"] = token, time.time() + max(60.0, expires_in - 120)
        return token


def _json(res: httpx.Response) -> dict:
    try:
        body = res.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def monnify_request(method: str, path: str, *, json: Optional[dict] = None, params: Optional[dict] = None) -> Any:
    """Call Monnify and return responseBody. Raises MonnifyError with Monnify's message on failure."""
    if not monnify_enabled():
        raise MonnifyError(503, "Monnify isn't configured on the server yet.")
    for attempt in range(2):
        token = await _access_token(force=attempt > 0)
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                res = await client.request(method, f"{_base_url()}{path}", json=json, params=params,
                                           headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        except httpx.RequestError as exc:
            raise MonnifyError(502, f"Couldn't reach Monnify: {exc}")
        if res.status_code == 401 and attempt == 0:
            continue  # token expired early: log in again once
        body = _json(res)
        if res.status_code >= 400 or body.get("requestSuccessful") is False:
            message = str(body.get("responseMessage") or res.text[:300] or "Monnify request failed")
            logger.warning("Monnify %s %s -> %s %s", method, path, res.status_code, message[:300])
            raise MonnifyError(res.status_code if res.status_code >= 400 else 400, message, str(body.get("responseCode") or "") or None)
        return body.get("responseBody", body)
    raise MonnifyError(401, "Monnify rejected our access token")


def verify_signature(raw_body: bytes, signature: str) -> bool:
    if not config.MONNIFY_SECRET_KEY or not signature:
        return False
    expected = hmac.new(config.MONNIFY_SECRET_KEY.encode(), raw_body, hashlib.sha512).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())


# ── Collections ──────────────────────────────────────────────────────────────

async def init_transaction(*, amount: float, reference: str, order_id: str, customer_name: str, customer_email: str,
                           description: str, redirect_url: str) -> dict:
    body = await monnify_request("POST", "/api/v1/merchant/transactions/init-transaction", json={
        "amount": round(float(amount), 2),
        "customerName": (customer_name or "Novo customer")[:100],
        "customerEmail": customer_email,
        "paymentReference": reference,
        "paymentDescription": description[:100],
        "currencyCode": "NGN",
        "contractCode": config.MONNIFY_CONTRACT_CODE,
        "redirectUrl": redirect_url,
        "paymentMethods": ["CARD", "ACCOUNT_TRANSFER", "USSD"],
        "metaData": {"order_id": order_id},
    })
    body = body if isinstance(body, dict) else {}
    if not body.get("checkoutUrl"):
        raise MonnifyError(502, "Monnify returned no checkout link")
    return body


async def get_transaction(transaction_reference: str) -> dict:
    body = await monnify_request("GET", f"/api/v2/transactions/{quote(transaction_reference, safe='')}")
    return body if isinstance(body, dict) else {}


# ── Refunds ──────────────────────────────────────────────────────────────────

async def initiate_refund(*, transaction_reference: str, refund_reference: str, amount: float, reason: str,
                          destination_account: Optional[str] = None, destination_bank_code: Optional[str] = None) -> dict:
    payload = {
        "transactionReference": transaction_reference,
        "refundReference": refund_reference,
        "refundAmount": round(float(amount), 2),
        "refundReason": (reason or "Refund")[:64],
        "customerNote": "Novo refund",  # max 16 characters
        "currencyCode": "NGN",
    }
    if destination_account and destination_bank_code:
        payload["destinationAccountNumber"] = destination_account
        payload["destinationAccountBankCode"] = destination_bank_code
    body = await monnify_request("POST", "/api/v1/refunds/initiate-refund", json=payload)
    return body if isinstance(body, dict) else {}


async def get_refund(refund_reference: str) -> dict:
    body = await monnify_request("GET", f"/api/v1/refunds/{quote(refund_reference, safe='')}")
    return body if isinstance(body, dict) else {}


def refund_status(value) -> str:
    """Monnify refundStatus -> our status."""
    s = str(value or "").upper()
    if s in ("COMPLETED", "SUCCESSFUL", "SUCCESS"):
        return "succeeded"
    if s in ("FAILED", "REJECTED", "CANCELLED"):
        return "failed"
    return "processing"


# ── Payouts ──────────────────────────────────────────────────────────────────

async def banks() -> list[dict]:
    body = await monnify_request("GET", "/api/v1/banks")
    items = body if isinstance(body, list) else []
    return [{"code": str(b.get("code")), "name": b.get("name")} for b in items if isinstance(b, dict) and b.get("code")]


async def resolve_account(account_number: str, bank_code: str) -> dict:
    body = await monnify_request("GET", "/api/v2/disbursements/account/validate",
                                 params={"accountNumber": account_number, "bankCode": bank_code})
    return body if isinstance(body, dict) else {}


async def send_transfer(*, amount: float, reference: str, narration: str, bank_code: str, account_number: str,
                        account_name: str) -> dict:
    body = await monnify_request("POST", "/api/v2/disbursements/single", json={
        "amount": round(float(amount), 2),
        "reference": reference,
        "narration": narration[:100],
        "destinationBankCode": bank_code,
        "destinationAccountNumber": account_number,
        "destinationAccountName": account_name,
        "currency": "NGN",
        "sourceAccountNumber": config.MONNIFY_WALLET_ACCOUNT,
    })
    return body if isinstance(body, dict) else {}


async def authorize_transfer(reference: str, otp: str) -> dict:
    body = await monnify_request("POST", "/api/v2/disbursements/single/validate-otp",
                                 json={"reference": reference, "authorizationCode": otp})
    return body if isinstance(body, dict) else {}


async def get_transfer(reference: str) -> dict:
    body = await monnify_request("GET", "/api/v2/disbursements/single/summary", params={"reference": reference})
    return body if isinstance(body, dict) else {}


def transfer_status(value) -> str:
    """Monnify transfer status -> settlement status."""
    s = str(value or "").upper()
    if s in ("SUCCESS", "SUCCESSFUL", "COMPLETED"):
        return "paid"
    if s == "PENDING_AUTHORIZATION":
        return "awaiting_otp"
    if s in ("FAILED", "REVERSED", "EXPIRED", "CANCELLED", "OTP_EMAIL_DISPATCH_FAILED"):
        return "failed"
    return "processing"


async def wallet_balance() -> Optional[float]:
    if not payouts_enabled():
        return None
    try:
        body = await monnify_request("GET", "/api/v2/disbursements/wallet-balance",
                                     params={"accountNumber": config.MONNIFY_WALLET_ACCOUNT})
    except MonnifyError:
        return None
    try:
        return float((body or {}).get("availableBalance"))
    except (TypeError, ValueError, AttributeError):
        return None
