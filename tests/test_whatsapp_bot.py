"""Vendors running orders from WhatsApp: button parsing, who may act, status moves, replies, webhook. No network or database."""
import hashlib
import hmac
import json
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.core import config, whatsapp
from app.main import app
from app.modules.merchants.models import Merchant
from app.modules.notifications import whatsapp_bot as bot
from app.modules.orders.models import Order
from app.modules.orders.service import OrderService

ON = {"WHATSAPP_ENABLED": True, "WHATSAPP_TOKEN": "tok", "WHATSAPP_PHONE_NUMBER_ID": "123", "WHATSAPP_APP_SECRET": "appsecret",
      "WHATSAPP_VERIFY_TOKEN": "verify-me"}
VENDOR = "2348012345678"


class _DB:
    def __init__(self, order=None):
        self.order = order

    async def get(self, model, key):
        return self.order if model is Order and self.order and key == self.order.id else None


class ParsingTests(unittest.TestCase):
    def test_tapped(self):
        self.assertEqual(bot.tapped({"type": "button", "button": {"payload": "ACCEPT:ORD-1", "text": "Accept"}}), "ACCEPT:ORD-1")
        self.assertEqual(bot.tapped({"type": "interactive", "interactive": {"type": "button_reply", "button_reply": {"id": "PREP:ORD-1"}}}), "PREP:ORD-1")
        self.assertIsNone(bot.tapped({"type": "text", "text": {"body": "hi"}}))

    def test_incoming_messages_skip_receipts(self):
        body = {"entry": [{"changes": [{"value": {"statuses": [{"id": "x"}]}}, {"value": {"messages": [{"id": "m1", "from": VENDOR}]}}]}]}
        self.assertEqual([m["id"] for m in bot.incoming_messages(body)], ["m1"])

    def test_dedupe(self):
        mid = f"wamid.{uuid.uuid4()}"
        self.assertTrue(bot.first_time(mid))
        self.assertFalse(bot.first_time(mid))

    def test_next_buttons(self):
        self.assertEqual([b for b, _ in bot.next_buttons("O", "PENDING")], ["ACCEPT:O", "REJECT:O"])
        self.assertEqual(bot.next_buttons("O", "PREPARING"), [("READY:O", "Ready for pickup")])
        self.assertEqual(bot.next_buttons("O", "DELIVERED"), [])

    def test_meta_signature(self):
        body = b'{"entry":[]}'
        good = "sha256=" + hmac.new(b"appsecret", body, hashlib.sha256).hexdigest()
        with patch.object(config, "WHATSAPP_APP_SECRET", "appsecret"):
            self.assertTrue(whatsapp.verify_meta_signature(body, good))
            self.assertFalse(whatsapp.verify_meta_signature(body + b" ", good))
        with patch.object(config, "WHATSAPP_APP_SECRET", ""):
            self.assertFalse(whatsapp.verify_meta_signature(body, good))  # never accept unsigned setups


class TemplateButtonTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_order_carries_accept_and_reject(self):
        with patch.multiple(config, **ON), patch("app.core.whatsapp._post", AsyncMock(return_value=True)) as post:
            await whatsapp.send_new_order(VENDOR, order_id="ORD-7", store="S", total="₦1", payment="Paid online", items="x", note="-")
        comps = post.call_args.args[1]["template"]["components"]
        replies = [(c["index"], c["parameters"][0]["payload"]) for c in comps if c.get("sub_type") == "quick_reply"]
        self.assertEqual(replies, [("0", "ACCEPT:ORD-7"), ("1", "REJECT:ORD-7")])


class ActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.merchant = Merchant(id=uuid.uuid4(), name="M", owner_id="owner-1")
        self.sent_text, self.sent_buttons = AsyncMock(return_value=True), AsyncMock(return_value=True)
        for target, mock in (("app.core.whatsapp.send_text", self.sent_text), ("app.core.whatsapp.send_buttons", self.sent_buttons)):
            p = patch(target, mock)
            p.start()
            self.addCleanup(p.stop)

    def _order(self, status="PENDING", payment_status="paid"):
        return Order(id="ORD-1", status=status, payment_status=payment_status, payment_method="card", total=5000.0, store_id=uuid.uuid4())

    async def _act(self, action, order, sender=VENDOR, update=None):
        update = update or AsyncMock(return_value={"status": "x"})
        with patch.object(bot, "_owner_of", AsyncMock(return_value=(self.merchant, VENDOR))), \
             patch.object(OrderService, "update_status", update):
            await bot.handle_action(_DB(order), sender, action, order.id)
        return update

    async def test_accept_as_store_owner(self):
        update = await self._act("ACCEPT", self._order())
        db, order_id, target, actor, payload = update.call_args.args
        self.assertEqual((order_id, target, actor["user_id"]), ("ORD-1", "CONFIRMED", "owner-1"))
        self.assertEqual(self.sent_buttons.call_args.args[2], [("PREP:ORD-1", "Start preparing")])

    async def test_other_number_cannot_act(self):
        update = await self._act("ACCEPT", self._order(), sender="2348099999999")
        update.assert_not_called()
        self.assertIn("isn't one of your store's orders", self.sent_text.call_args.args[1])

    async def test_repeat_tap_says_already_done(self):
        update = await self._act("ACCEPT", self._order(status="PREPARING"))
        update.assert_not_called()
        self.assertIn("already being prepared", self.sent_text.call_args.args[1])

    async def test_reject_asks_first(self):
        update = await self._act("REJECT", self._order())
        update.assert_not_called()
        ids = [b for b, _ in self.sent_buttons.call_args.args[2]]
        self.assertEqual(ids, ["REJECTYES:ORD-1", "KEEP:ORD-1"])
        self.assertIn("refunded", self.sent_buttons.call_args.args[1])

    async def test_confirmed_reject_cancels_with_reason(self):
        update = await self._act("REJECTYES", self._order())
        self.assertEqual(update.call_args.args[2], "CANCELLED")
        self.assertEqual(update.call_args.args[4], {"reason": bot.REJECT_REASON})

    async def test_ready_gives_pickup_code(self):
        from app.modules.orders.service import pickup_code_for

        await self._act("READY", self._order(status="PREPARING"))
        self.assertIn(pickup_code_for("ORD-1"), self.sent_text.call_args.args[1])

    async def test_refused_change_explained(self):
        boom = AsyncMock(side_effect=HTTPException(status_code=409, detail="This card order has not been paid yet"))
        await self._act("ACCEPT", self._order(payment_status="unpaid"), update=boom)
        self.assertIn("has not been paid yet", self.sent_text.call_args.args[1])

    async def test_unknown_number_gets_help(self):
        with patch.object(bot, "_merchant_ids_for", AsyncMock(return_value=[])):
            await bot.handle_message(_DB(), {"from": "2348011111111", "type": "text", "text": {"body": "hello"}})
        self.assertIn("isn't connected to a store", self.sent_text.call_args.args[1])

    async def test_typed_message_lists_orders(self):
        with patch.object(bot, "_merchant_ids_for", AsyncMock(return_value=[self.merchant.id])), \
             patch.object(bot, "send_waiting_orders", AsyncMock()) as waiting:
            await bot.handle_message(_DB(), {"from": VENDOR, "type": "text", "text": {"body": "orders"}})
        waiting.assert_awaited_once()


class WebhookTests(unittest.TestCase):
    def test_meta_verification(self):
        with patch.multiple(config, **ON):
            client = TestClient(app)
            ok = client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "verify-me", "hub.challenge": "42"})
            bad = client.get("/api/v1/whatsapp/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "42"})
        self.assertEqual((ok.status_code, ok.text), (200, "42"))
        self.assertEqual(bad.status_code, 403)

    def _post(self, body: dict, sign=True):
        raw = json.dumps(body).encode()
        sig = "sha256=" + hmac.new(b"appsecret", raw, hashlib.sha256).hexdigest() if sign else "sha256=bad"
        with patch.multiple(config, **ON), patch("app.modules.notifications.whatsapp_router.run_in_background") as bg:
            res = TestClient(app).post("/api/v1/whatsapp/webhook", content=raw,
                                       headers={"X-Hub-Signature-256": sig, "Content-Type": "application/json"})
        for call in bg.call_args_list:
            call.args[0].close()  # don't leave un-awaited coroutines behind
        return res, bg

    def test_unsigned_rejected(self):
        res, bg = self._post({"entry": []}, sign=False)
        self.assertEqual(res.status_code, 401)
        bg.assert_not_called()

    def test_tap_processed_once(self):
        msg = {"id": f"wamid.{uuid.uuid4()}", "from": VENDOR, "type": "button", "button": {"payload": "ACCEPT:ORD-1"}}
        body = {"entry": [{"changes": [{"value": {"messages": [msg]}}]}]}
        res, bg = self._post(body)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(bg.call_count, 1)
        _, bg_again = self._post(body)  # Meta redelivers the same message
        bg_again.assert_not_called()


if __name__ == "__main__":
    unittest.main()
