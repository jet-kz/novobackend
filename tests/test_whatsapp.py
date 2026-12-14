"""WhatsApp merchant order alerts: number handling, template shape, the on/off switch, verification. No network or database."""
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from app.core import config, whatsapp
from app.main import app  # noqa: F401  (loads every model so mappers configure)
from app.modules.merchants import whatsapp as merchant_wa
from app.modules.merchants.models import Merchant
from app.modules.notifications import service as notify
from app.modules.notifications.models import MerchantWhatsApp
from app.modules.orders.models import Order
from app.modules.stores.models import Store

ON = {"WHATSAPP_ENABLED": True, "WHATSAPP_TOKEN": "tok", "WHATSAPP_PHONE_NUMBER_ID": "123"}


def enabled():
    return patch.multiple(config, **ON)


class NumberTests(unittest.TestCase):
    def test_nigerian_formats(self):
        for raw in ("08012345678", "0801 234 5678", "8012345678", "+234 801 234 5678", "2348012345678", "+234 0801 234 5678", "00234-801-234-5678"):
            self.assertEqual(whatsapp.normalize_number(raw), "2348012345678", raw)

    def test_rejects_junk(self):
        for raw in (None, "", "12345", "0801234567", "+234 801 234 56789", "hello"):
            self.assertIsNone(whatsapp.normalize_number(raw), raw)

    def test_other_countries_need_plus(self):
        self.assertEqual(whatsapp.normalize_number("+44 7700 900123"), "447700900123")

    def test_masked(self):
        self.assertEqual(merchant_wa.masked("2348012345678"), "+234 801 ••• 5678")
        self.assertEqual(merchant_wa.masked("447700900123"), "+44770 ••• 0123")


class TemplateTests(unittest.TestCase):
    def test_params_are_single_line_and_never_empty(self):
        self.assertEqual(whatsapp.clean_param("a\nb\t\tc      d"), "a b c d")
        self.assertEqual(whatsapp.clean_param("   "), "-")
        self.assertEqual(len(whatsapp.clean_param("x" * 2000)), whatsapp.PARAM_MAX)

    def test_payload_shape(self):
        body = whatsapp.template_payload("2348012345678", "novo_new_order", ["ORD-1", "Mama Put"])
        self.assertEqual(body["to"], "2348012345678")
        self.assertEqual(body["type"], "template")
        self.assertEqual(body["template"]["name"], "novo_new_order")
        self.assertEqual(body["template"]["components"][0]["parameters"][1], {"type": "text", "text": "Mama Put"})

    def test_items_line(self):
        items = [
            {"name": "Jollof rice", "quantity": 2, "addons": [{"name": "Beef", "group": "Protein"}, {"name": "Plantain", "quantity": 3}], "note": "no pepper"},
            {"name": "Coke", "quantity": 1, "addons": []},
        ]
        self.assertEqual(notify.whatsapp_items(items), "2× Jollof rice (Beef, 3× Plantain, note: no pepper), 1× Coke")


class SendTests(unittest.IsolatedAsyncioTestCase):
    async def test_off_by_default_sends_nothing(self):
        with patch.multiple(config, WHATSAPP_ENABLED=False, WHATSAPP_TOKEN="tok", WHATSAPP_PHONE_NUMBER_ID="123"), \
             patch("httpx.AsyncClient.post", AsyncMock()) as post:
            self.assertFalse(await whatsapp.send_template("2348012345678", "x"))
        post.assert_not_called()

    async def test_flag_alone_is_not_enough(self):
        with patch.multiple(config, WHATSAPP_ENABLED=True, WHATSAPP_TOKEN="", WHATSAPP_PHONE_NUMBER_ID="123"):
            self.assertFalse(whatsapp.whatsapp_enabled())


class _DB:
    def __init__(self, row=None):
        self.row = row
        self.added, self.deleted, self.commits = [], [], 0

    async def get(self, model, _key):
        return self.row if model is MerchantWhatsApp else None

    def add(self, obj):
        self.added.append(obj)

    async def delete(self, obj):
        self.deleted.append(obj)

    async def commit(self):
        self.commits += 1


def _merchant():
    return Merchant(id=uuid.uuid4(), name="Mama Put Ltd", owner_id="owner-1")


class OrderAlertTests(unittest.IsolatedAsyncioTestCase):
    def _order(self):
        return Order(id="ORD-9", total=8500.0, payment_method="card", customer_note="Call at the gate")

    async def test_sends_to_verified_number(self):
        m = _merchant()
        row = MerchantWhatsApp(merchant_id=m.id, phone="2348012345678", alerts_on=True)
        with enabled(), patch("app.core.whatsapp.send_new_order", AsyncMock(return_value=True)) as send:
            await notify._whatsapp_merchant_new_order(
                _DB(row), self._order(), m, Store(name="Mama Put"), [{"name": "Jollof", "quantity": 2}]
            )
        send.assert_awaited_once()
        self.assertEqual(send.call_args.args, ("2348012345678",))
        self.assertEqual(send.call_args.kwargs, {
            "order_id": "ORD-9", "store": "Mama Put", "total": "₦8,500", "payment": "Paid online",
            "items": "2× Jollof", "note": "Call at the gate",
        })

    async def test_skips_when_off_or_not_connected(self):
        m = _merchant()
        off = MerchantWhatsApp(merchant_id=m.id, phone="2348012345678", alerts_on=False)
        with enabled(), patch("app.core.whatsapp.send_new_order", AsyncMock()) as send:
            await notify._whatsapp_merchant_new_order(_DB(off), self._order(), m, None, [])
            await notify._whatsapp_merchant_new_order(_DB(None), self._order(), m, None, [])
        with patch("app.core.whatsapp.send_new_order", AsyncMock()) as send_disabled:
            await notify._whatsapp_merchant_new_order(_DB(off), self._order(), m, None, [])
        send.assert_not_called()
        send_disabled.assert_not_called()


class VerifyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.merchant = _merchant()
        p = patch.object(merchant_wa, "_my_merchant", AsyncMock(return_value=self.merchant))
        p.start()
        self.addCleanup(p.stop)

    async def test_unavailable_while_switched_off(self):
        with patch.object(config, "WHATSAPP_ENABLED", False):
            with self.assertRaises(HTTPException) as ctx:
                await merchant_wa.send_code(_DB(), "owner-1", "08012345678")
            self.assertEqual(ctx.exception.status_code, 503)
            self.assertEqual((await merchant_wa.get_settings(_DB(), "owner-1"))["available"], False)

    async def test_code_is_tied_to_merchant_and_number(self):
        with enabled(), \
             patch("app.modules.auth.service.AuthService._issue_code", AsyncMock(return_value="123456")) as issue, \
             patch("app.core.whatsapp.send_code", AsyncMock(return_value=True)) as send:
            res = await merchant_wa.send_code(_DB(), "owner-1", "0801 234 5678")
        self.assertEqual(issue.call_args.args[1:], (f"wa:{self.merchant.id}:2348012345678", "whatsapp"))
        send.assert_awaited_once_with("2348012345678", "123456")
        self.assertEqual(res["number"], "+234 801 ••• 5678")

    async def test_bad_number(self):
        with enabled(), self.assertRaises(HTTPException) as ctx:
            await merchant_wa.send_code(_DB(), "owner-1", "123")
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_verify_connects_and_turns_on(self):
        db = _DB()
        with enabled(), patch("app.modules.auth.service.AuthService._consume_code", AsyncMock(return_value=True)):
            view = await merchant_wa.verify(db, "owner-1", "08012345678", "123456")
        self.assertEqual(db.added[0].phone, "2348012345678")
        self.assertTrue(db.added[0].alerts_on)
        self.assertEqual(view, {"available": True, "connected": True, "number": "+234 801 ••• 5678", "alerts_on": True})

    async def test_expired_code(self):
        with enabled(), patch("app.modules.auth.service.AuthService._consume_code", AsyncMock(return_value=False)):
            with self.assertRaises(HTTPException) as ctx:
                await merchant_wa.verify(_DB(), "owner-1", "08012345678", "123456")
        self.assertEqual(ctx.exception.status_code, 400)

    async def test_toggle_and_disconnect(self):
        row = MerchantWhatsApp(merchant_id=self.merchant.id, phone="2348012345678", alerts_on=True)
        db = _DB(row)
        with enabled():
            self.assertFalse((await merchant_wa.set_alerts(db, "owner-1", False))["alerts_on"])
            self.assertFalse((await merchant_wa.disconnect(db, "owner-1"))["connected"])
        self.assertEqual(db.deleted, [row])


if __name__ == "__main__":
    unittest.main()
