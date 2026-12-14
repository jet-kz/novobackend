"""WittyPay collections, webhooks, refunds (none online) and payouts. No network or database."""
import hashlib
import hmac
import json
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import config
from app.core.database import get_db
from app.main import app
from app.modules.orders.models import Order
from app.modules.payments import wittypay_service as wittypay
from app.modules.payments.models import PaymentTransaction
from app.modules.payments.monnify_service import active_provider
from app.modules.payments.refunds import RefundService, online_refundable
from app.modules.payments.service import PaymentService
from app.modules.payouts.models import PayoutAccount, Settlement
from app.modules.payouts.service import PayoutService

KEY = "sk_test_abc"


class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalars(self):
        return self

    def first(self):
        return self.value

    def all(self):
        return [] if self.value is None else [self.value]


class FakeDB:
    def __init__(self, rows=None, objects=None):
        self.rows, self.objects, self.added = rows, objects or {}, []

    async def execute(self, *_a, **_k):
        return _Result(self.rows)

    async def get(self, _model, key):
        return self.objects.get(key)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def refresh(self, _obj):
        pass


def _sign(body: bytes, key: str = KEY) -> str:
    return "sha512=" + hmac.new(key.encode(), body, hashlib.sha512).hexdigest()


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def test_signature(self):
        body = b'{"event":"payment.success"}'
        with patch.object(config, "WITTYPAY_SECRET_KEY", KEY):
            self.assertTrue(wittypay.verify_signature(body, _sign(body)))
            self.assertTrue(wittypay.verify_signature(body, _sign(body)[len("sha512="):]))  # bare hex too
            self.assertFalse(wittypay.verify_signature(body, _sign(body, "sk_test_other")))
            self.assertFalse(wittypay.verify_signature(body + b" ", _sign(body)))
            self.assertFalse(wittypay.verify_signature(body, ""))

    def test_payout_status(self):
        self.assertEqual(wittypay.transfer_status("success"), "paid")
        self.assertEqual(wittypay.transfer_status("failed"), "failed")
        self.assertEqual(wittypay.transfer_status("processing"), "processing")
        self.assertEqual(wittypay.transfer_status(None), "processing")

    def test_provider_choice(self):
        with patch.multiple(config, PAYMENT_PROVIDER="", WITTYPAY_SECRET_KEY=KEY):
            self.assertEqual(active_provider(), "wittypay")
        with patch.multiple(config, PAYMENT_PROVIDER="bachs", WITTYPAY_SECRET_KEY=KEY):
            self.assertEqual(active_provider(), "bachs")

    async def test_create_payment_request(self):
        res = httpx.Response(201, json={"status": "success", "data": {
            "reference": "ORD-1-a1b2c3", "order_no": "WP1", "checkout_url": "https://wittypay.co/pay/x", "status": "processing"}})
        request = AsyncMock(return_value=res)
        with patch.object(config, "WITTYPAY_SECRET_KEY", KEY), patch("httpx.AsyncClient.request", request):
            data = await wittypay.create_payment(
                amount=5000, reference="ORD-1-a1b2c3", order_id="ORD-1", customer_name="Ada", customer_email="a@x.com",
                customer_phone=None, description="Novo order ORD-1", callback_url="https://www.novong.com/orders",
                notify_url="https://api/webhook/wittypay",
            )
        self.assertEqual(data["checkout_url"], "https://wittypay.co/pay/x")
        method, url = request.call_args.args
        kw = request.call_args.kwargs
        self.assertEqual((method, url), ("POST", "https://wittypay.co/api/merchant/v1/payments"))
        self.assertEqual(kw["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(kw["json"]["amount"], 5000)  # naira, not kobo
        self.assertEqual(kw["json"]["metadata"], {"order_id": "ORD-1"})
        self.assertNotIn("customer_phone", kw["json"])

    async def test_error_message_surfaces(self):
        res = httpx.Response(409, json={"status": "error", "message": "Duplicate reference"})
        with patch.object(config, "WITTYPAY_SECRET_KEY", KEY), patch("httpx.AsyncClient.request", AsyncMock(return_value=res)):
            with self.assertRaises(wittypay.WittyPayError) as ctx:
                await wittypay.get_payment("x")
        self.assertEqual((ctx.exception.status_code, ctx.exception.message), (409, "Duplicate reference"))


class CollectionTests(unittest.IsolatedAsyncioTestCase):
    def _order(self):
        return Order(id="ORD-ABC-1", status="PENDING", payment_status="unpaid", total=5000.0, currency="NGN")

    def _paid(self, **over):
        return {"reference": "ORD-ABC-1-a1b2c3", "order_no": "WP9", "status": "success", "amount": 5000, "fee": 75,
                "net_amount": 4925, "currency": "NGN", "pay_method": "BANK_TRANSFER", **over}

    async def test_paid_recorded(self):
        db = FakeDB(objects={"ORD-ABC-1": self._order()})
        with patch.object(PaymentService, "record_charge", AsyncMock(return_value={"order_id": "ORD-ABC-1"})) as rec:
            await PaymentService.apply_wittypay_payment(db, self._paid())
        kw = rec.call_args.kwargs
        self.assertEqual(kw["reference"], "wittypay:ORD-ABC-1-a1b2c3")
        self.assertEqual(kw["provider"], "wittypay")
        self.assertEqual(kw["amount"], 5000.0)
        self.assertEqual(kw["provider_metadata"]["checkout_id"], "ORD-ABC-1-a1b2c3")
        self.assertEqual(kw["provider_metadata"]["fee"], 75)

    async def test_short_payment(self):
        db = FakeDB(objects={"ORD-ABC-1": self._order()})
        with patch.object(PaymentService, "record_charge", AsyncMock()) as rec, \
             patch.object(PaymentService, "record_short_payment", AsyncMock()) as short:
            await PaymentService.apply_wittypay_payment(db, self._paid(amount=3000))
        rec.assert_not_called()
        short.assert_called_once()

    async def test_not_success_rejected(self):
        db = FakeDB(objects={"ORD-ABC-1": self._order()})
        for state in ("processing", "failed", "expired"):
            with self.assertRaises(HTTPException):
                await PaymentService.apply_wittypay_payment(db, self._paid(status=state))

    async def test_wrong_currency_rejected(self):
        db = FakeDB(objects={"ORD-ABC-1": self._order()})
        with self.assertRaises(HTTPException):
            await PaymentService.apply_wittypay_payment(db, self._paid(currency="USD"))


class RefundTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_online_refund(self):
        txn = PaymentTransaction(txn_type="charge", provider="wittypay", provider_reference="wittypay:ORD-1-a1",
                                 amount=5000.0, currency="NGN", status="success", provider_metadata={})
        self.assertFalse(online_refundable(txn, []))
        order = Order(id="ORD-1", status="CANCELLED", payment_status="paid", total=5000.0, currency="NGN")
        with self.assertRaises(HTTPException) as ctx:
            await RefundService.refund_charge(FakeDB(), order, txn, reason_code="store_cancelled")
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertIn("bank transfer", ctx.exception.detail)


class PayoutTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        p = patch("app.modules.payouts.service.active_provider", return_value="wittypay")
        p.start()
        self.addCleanup(p.stop)

    def _account(self):
        return PayoutAccount(owner_type="merchant", owner_id="m-1", user_id="u-1", bank_code="058",
                             account_number="0123456789", account_name="ADA OBI", status="active")

    async def _settle(self, amount, owed=8000, transfer=None):
        transfer = transfer or AsyncMock(return_value={"reference": "x", "status": "processing", "fee": 53.75})
        with patch.object(PayoutService, "account_for", AsyncMock(return_value=self._account())), \
             patch.object(PayoutService, "earnings", AsyncMock(return_value={"owed": owed})), \
             patch.object(config, "WITTYPAY_SECRET_KEY", KEY), \
             patch("app.modules.payouts.service.wittypay.send_transfer", transfer), \
             patch("app.modules.notifications.service.settlement_sent"):
            return await PayoutService.settle(FakeDB(), "merchant", "m-1", amount, None, "admin-1"), transfer

    async def test_pays_straight_to_bank(self):
        settlement, transfer = await self._settle(5000)
        kw = transfer.call_args.kwargs
        self.assertEqual((kw["account_number"], kw["bank_code"], kw["amount"]), ("0123456789", "058", 5000))
        self.assertEqual(kw["reference"], settlement.provider_reference)
        self.assertEqual(settlement.provider, "wittypay")
        self.assertEqual(settlement.status, "processing")

    async def test_minimum(self):
        with self.assertRaises(HTTPException) as ctx:
            await self._settle(50)
        self.assertIn("₦100", ctx.exception.detail)

    async def test_low_balance(self):
        boom = AsyncMock(side_effect=wittypay.WittyPayError(400, "Insufficient balance"))
        with self.assertRaises(HTTPException) as ctx:
            await self._settle(5000, transfer=boom)
        self.assertIn("WittyPay balance", ctx.exception.detail)

    async def test_sync_marks_paid(self):
        settlement = Settlement(payee_type="merchant", payee_id="m-1", amount=5000, provider="wittypay",
                                status="processing", provider_reference="NOVO-ST-1")
        with patch("app.modules.payouts.service.wittypay.get_transfer", AsyncMock(return_value={"status": "success"})):
            await PayoutService.sync_direct_transfer(FakeDB(rows=settlement), "NOVO-ST-1")
        self.assertEqual(settlement.status, "paid")
        self.assertIsNotNone(settlement.settled_at)


class WebhookTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[get_db] = lambda: FakeDB()
        self.addCleanup(app.dependency_overrides.clear)

    def _post(self, event: dict, signature=None):
        body = json.dumps(event).encode()
        with patch.object(config, "WITTYPAY_SECRET_KEY", KEY):
            return TestClient(app).post("/api/v1/payments/webhook/wittypay", content=body, headers={
                "X-Wittypay-Signature": signature if signature is not None else _sign(body),
                "X-Wittypay-Event": event.get("event", ""), "Content-Type": "application/json",
            })

    def test_bad_signature_rejected(self):
        self.assertEqual(self._post({"event": "payment.success"}, signature="sha512=bad").status_code, 401)

    def test_payment_looked_up_again_before_recording(self):
        found = {"reference": "ORD-1-a1", "status": "success", "amount": 5000, "currency": "NGN"}
        with patch("app.modules.payments.router.wittypay.get_payment", AsyncMock(return_value=found)) as lookup, \
             patch.object(PaymentService, "apply_wittypay_payment", AsyncMock(return_value={"order_id": "ORD-1"})) as apply:
            # The webhook claims ₦1; only what the API returns is used.
            res = self._post({"event": "payment.success", "data": {"reference": "ORD-1-a1", "amount": 1}})
        self.assertEqual(res.status_code, 200)
        lookup.assert_awaited_once_with("ORD-1-a1")
        self.assertEqual(apply.call_args.args[1], found)

    def test_payout_event_syncs_settlement(self):
        with patch.object(PayoutService, "sync_direct_transfer", AsyncMock()) as sync:
            res = self._post({"event": "payout.failed", "data": {"reference": "NOVO-ST-1"}})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(sync.call_args.args[1], "NOVO-ST-1")

    def test_api_down_asks_for_retry(self):
        down = AsyncMock(side_effect=wittypay.WittyPayError(502, "down"))
        with patch("app.modules.payments.router.wittypay.get_payment", down):
            res = self._post({"event": "payment.success", "data": {"reference": "ORD-1-a1"}})
        self.assertEqual(res.status_code, 503)


if __name__ == "__main__":
    unittest.main()
