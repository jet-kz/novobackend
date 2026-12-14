"""Monnify collections, refunds and payouts. No network or database: the Monnify client is patched."""
import hashlib
import hmac
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import config
from app.main import app
from app.modules.orders.models import Order
from app.modules.payments import monnify_service as monnify
from app.modules.payments.models import PaymentTransaction
from app.modules.payments.refunds import RefundService, online_refundable
from app.modules.payments.service import PaymentService
from app.modules.payouts.models import PayoutAccount
from app.modules.payouts.service import PayoutService


class _Result:
    def __init__(self, value=None):
        self.value = value

    def scalars(self):
        return self

    def first(self):
        return self.value

    def all(self):
        return [] if self.value is None else (self.value if isinstance(self.value, list) else [self.value])


class FakeDB:
    def __init__(self, rows=None, objects=None):
        self.rows = rows
        self.objects = objects or {}
        self.added = []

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


def _txn(amount=5000.0, method="CARD"):
    return PaymentTransaction(
        payment_id=uuid.uuid4(), txn_type="charge", provider="monnify", provider_reference="monnify:MNFY|1",
        amount=amount, currency="NGN", status="success",
        provider_metadata={"transaction_reference": "MNFY|1", "payment_method": method,
                           "source_account": "0123456789" if method == "ACCOUNT_TRANSFER" else None,
                           "source_bank_code": "058" if method == "ACCOUNT_TRANSFER" else None},
    )


class HelperTests(unittest.TestCase):
    def test_signature(self):
        body = b'{"eventType":"SUCCESSFUL_TRANSACTION"}'
        with patch.object(config, "MONNIFY_SECRET_KEY", "secret"):
            good = hmac.new(b"secret", body, hashlib.sha512).hexdigest()
            self.assertTrue(monnify.verify_signature(body, good))
            self.assertFalse(monnify.verify_signature(body, "0" * 128))
            self.assertFalse(monnify.verify_signature(body, ""))

    def test_status_maps(self):
        self.assertEqual(monnify.refund_status("COMPLETED"), "succeeded")
        self.assertEqual(monnify.refund_status("IN_PROGRESS"), "processing")
        self.assertEqual(monnify.refund_status("FAILED"), "failed")
        self.assertEqual(monnify.transfer_status("SUCCESS"), "paid")
        self.assertEqual(monnify.transfer_status("PENDING_AUTHORIZATION"), "awaiting_otp")
        self.assertEqual(monnify.transfer_status("PENDING"), "processing")
        self.assertEqual(monnify.transfer_status("REVERSED"), "failed")

    def test_provider_choice(self):
        with patch.object(config, "PAYMENT_PROVIDER", "bachs"):
            self.assertEqual(monnify.active_provider(), "bachs")
        with patch.object(config, "PAYMENT_PROVIDER", ""), patch.object(config, "MONNIFY_API_KEY", "MK_TEST_x"), \
             patch.object(config, "MONNIFY_SECRET_KEY", "s"), patch.object(config, "MONNIFY_CONTRACT_CODE", "c"), \
             patch.object(config, "WITTYPAY_SECRET_KEY", ""):
            self.assertEqual(monnify.active_provider(), "monnify")

    def test_partial_refunds_allowed_on_monnify(self):
        txn = _txn()

        class R:
            amount = 2000.0

        self.assertTrue(online_refundable(txn, [R()]))  # ₦3,000 still refundable
        R.amount = 5000.0
        self.assertFalse(online_refundable(txn, [R()]))


class CollectionTests(unittest.IsolatedAsyncioTestCase):
    def _order(self):
        return Order(id="ORD-ABC-1", status="PENDING", payment_status="unpaid", total=5000.0, currency="NGN")

    async def test_paid_transaction_recorded(self):
        order = self._order()
        db = FakeDB(objects={"ORD-ABC-1": order})
        with patch.object(PaymentService, "record_charge", AsyncMock(return_value={"order_id": order.id})) as rec:
            await PaymentService.apply_monnify_transaction(db, {
                "transactionReference": "MNFY|9", "paymentReference": "ORD-ABC-1-a1b2c3", "paymentStatus": "PAID",
                "amountPaid": 5000, "currency": "NGN", "paymentMethod": "ACCOUNT_TRANSFER",
                "paymentSourceInformation": [{"accountNumber": "0123456789", "bankCode": "058"}],
            })
        kwargs = rec.call_args.kwargs
        self.assertEqual(kwargs["reference"], "monnify:MNFY|9")
        self.assertEqual(kwargs["provider"], "monnify")
        self.assertEqual(kwargs["provider_metadata"]["source_account"], "0123456789")
        self.assertEqual(kwargs["provider_metadata"]["checkout_id"], "MNFY|9")

    async def test_short_payment_not_marked_paid(self):
        order = self._order()
        db = FakeDB(objects={"ORD-ABC-1": order})
        with patch.object(PaymentService, "record_charge", AsyncMock()) as rec, \
             patch.object(PaymentService, "record_short_payment", AsyncMock()) as short:
            await PaymentService.apply_monnify_transaction(db, {
                "transactionReference": "MNFY|9", "paymentReference": "ORD-ABC-1-a1b2c3", "paymentStatus": "PARTIALLY_PAID",
                "amountPaid": 3000, "currency": "NGN", "metaData": {"order_id": "ORD-ABC-1"},
            })
        rec.assert_not_called()
        short.assert_called_once()

    async def test_unpaid_rejected(self):
        db = FakeDB(objects={"ORD-ABC-1": self._order()})
        with self.assertRaises(HTTPException):
            await PaymentService.apply_monnify_transaction(db, {
                "transactionReference": "MNFY|9", "paymentReference": "ORD-ABC-1-a1b2c3", "paymentStatus": "PENDING",
                "amountPaid": 5000, "currency": "NGN",
            })


class RefundTests(unittest.IsolatedAsyncioTestCase):
    async def _refund(self, txn, monnify_mock, **kwargs):
        order = Order(id="ORD-1", status="CANCELLED", payment_status="paid", total=5000.0, currency="NGN")
        with patch("app.modules.payments.refunds.monnify.initiate_refund", monnify_mock), \
             patch.object(RefundService, "sync_order_status", AsyncMock()), patch.object(RefundService, "_notify"):
            return await RefundService.refund_charge(FakeDB(), order, txn, reason_code="store_cancelled", **kwargs)

    async def test_card_refund(self):
        m = AsyncMock(return_value={"refundStatus": "IN_PROGRESS"})
        refund = await self._refund(_txn(), m)
        kw = m.call_args.kwargs
        self.assertEqual(kw["transaction_reference"], "MNFY|1")
        self.assertEqual(kw["amount"], 5000.0)
        self.assertIsNone(kw["destination_account"])
        self.assertEqual(refund.status, "processing")
        self.assertEqual(refund.method, "monnify")

    async def test_transfer_refund_goes_back_to_sender(self):
        m = AsyncMock(return_value={"refundStatus": "COMPLETED"})
        refund = await self._refund(_txn(method="ACCOUNT_TRANSFER"), m, amount=1500)
        kw = m.call_args.kwargs
        self.assertEqual((kw["destination_account"], kw["destination_bank_code"]), ("0123456789", "058"))
        self.assertEqual(kw["amount"], 1500)
        self.assertEqual(refund.status, "succeeded")

    async def test_refused_refund_saved_as_failed(self):
        m = AsyncMock(side_effect=monnify.MonnifyError(400, "Refund service not enabled for merchant"))
        refund = await self._refund(_txn(), m)
        self.assertEqual(refund.status, "failed")
        self.assertIn("Monnify support", refund.failure_reason)


class PayoutTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for target, value in (("app.modules.payouts.service.active_provider", "monnify"),):
            p = patch(target, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def _account(self):
        return PayoutAccount(owner_type="merchant", owner_id="m-1", user_id="u-1", bank_code="058",
                             account_number="0123456789", account_name="ADA OBI", status="active")

    async def _settle(self, account, owed, amount, transfer=None):
        transfer = transfer or AsyncMock(return_value={"status": "SUCCESS"})
        with patch.object(PayoutService, "account_for", AsyncMock(return_value=account)), \
             patch.object(PayoutService, "earnings", AsyncMock(return_value={"owed": owed})), \
             patch("app.modules.payouts.service.monnify.payouts_enabled", return_value=True), \
             patch("app.modules.payouts.service.monnify.send_transfer", transfer), \
             patch("app.modules.notifications.service.settlement_sent"):
            return await PayoutService.settle(FakeDB(), "merchant", "m-1", amount, None, "admin-1"), transfer

    async def test_pays_straight_to_bank(self):
        settlement, transfer = await self._settle(self._account(), owed=8000, amount=5000)
        kw = transfer.call_args.kwargs
        self.assertEqual((kw["account_number"], kw["bank_code"], kw["account_name"]), ("0123456789", "058", "ADA OBI"))
        self.assertEqual(kw["reference"], settlement.provider_reference)
        self.assertEqual(settlement.status, "paid")
        self.assertEqual(settlement.provider, "monnify")

    async def test_otp_needed(self):
        settlement, _ = await self._settle(self._account(), 8000, 5000, AsyncMock(return_value={"status": "PENDING_AUTHORIZATION"}))
        self.assertEqual(settlement.status, "awaiting_otp")

    async def test_cannot_overpay(self):
        with self.assertRaises(HTTPException):
            await self._settle(self._account(), owed=1000, amount=5000)

    async def test_needs_full_account_number(self):
        account = self._account()
        account.account_number = None  # added under Bachs: only the last 4 digits were kept
        with self.assertRaises(HTTPException) as ctx:
            await self._settle(account, owed=8000, amount=5000)
        self.assertEqual(ctx.exception.status_code, 409)


class WebhookTests(unittest.TestCase):
    def test_live_webhook_needs_signature(self):
        with patch.object(config, "MONNIFY_API_KEY", "MK_PROD_x"), patch.object(config, "MONNIFY_SECRET_KEY", "secret"):
            res = TestClient(app).post("/api/v1/payments/webhook/monnify", content=b'{"eventType":"SUCCESSFUL_TRANSACTION"}',
                                       headers={"monnify-signature": "bad"})
        self.assertEqual(res.status_code, 401)


if __name__ == "__main__":
    unittest.main()
