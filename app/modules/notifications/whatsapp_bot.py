"""
Two-way WhatsApp for vendors: run an order from the chat.

    New order (template)  [Accept] [Reject] [Open order]
      Accept          -> CONFIRMED   reply: [Start preparing]
      Start preparing -> PREPARING   reply: [Ready for pickup]
      Ready           -> READY_FOR_PICKUP, riders alerted; reply gives the rider pickup code
      Reject          -> "Sure?" [Yes, reject] [No, keep it] -> CANCELLED (customer refunded if paid)
    Any typed message -> the orders still waiting, each with its buttons.

Button ids are "<ACTION>:<order id>". A tap only counts when it comes from the verified WhatsApp
number of the merchant that owns the order's store; the change then goes through
OrderService.update_status as that merchant, so the same rules apply as on the website.
"""
import logging
from collections import OrderedDict

from fastapi import HTTPException
from sqlalchemy.future import select

from app.core import config, whatsapp

logger = logging.getLogger("novo.whatsapp.bot")

ACTIONS = {"ACCEPT": "CONFIRMED", "PREP": "PREPARING", "READY": "READY_FOR_PICKUP", "REJECTYES": "CANCELLED"}
DONE_TEXT = {
    "CONFIRMED": "accepted",
    "PREPARING": "being prepared",
    "READY_FOR_PICKUP": "ready for pickup",
    "CANCELLED": "rejected",
}
# Statuses that come after each target, so a repeated tap answers "already done" instead of an error.
_LATER = {
    "CONFIRMED": {"CONFIRMED", "PREPARING", "READY_FOR_PICKUP", "RIDER_ASSIGNED", "PICKED_UP", "DELIVERED"},
    "PREPARING": {"PREPARING", "READY_FOR_PICKUP", "RIDER_ASSIGNED", "PICKED_UP", "DELIVERED"},
    "READY_FOR_PICKUP": {"READY_FOR_PICKUP", "RIDER_ASSIGNED", "PICKED_UP", "DELIVERED"},
    "CANCELLED": {"CANCELLED"},
}
REJECT_REASON = "The store couldn't take this order"

# Meta can deliver the same webhook more than once; remember recent message ids.
_seen: "OrderedDict[str, None]" = OrderedDict()


def first_time(message_id: str | None) -> bool:
    if not message_id:
        return True
    if message_id in _seen:
        return False
    _seen[message_id] = None
    while len(_seen) > 2000:
        _seen.popitem(last=False)
    return True


def tapped(message: dict) -> str | None:
    """The button id/payload a vendor tapped, or None for typed text and anything else."""
    kind = message.get("type")
    if kind == "button":
        return (message.get("button") or {}).get("payload")
    if kind == "interactive":
        inter = message.get("interactive") or {}
        return (inter.get("button_reply") or {}).get("id") or (inter.get("list_reply") or {}).get("id")
    return None


def next_buttons(order_id: str, status: str) -> list[tuple[str, str]]:
    """The buttons for what the vendor can do next."""
    if status == "PENDING":
        return [(f"ACCEPT:{order_id}", "Accept"), (f"REJECT:{order_id}", "Reject")]
    if status == "CONFIRMED":
        return [(f"PREP:{order_id}", "Start preparing")]
    if status == "PREPARING":
        return [(f"READY:{order_id}", "Ready for pickup")]
    return []


def _orders_link() -> str:
    return f"{config.FRONTEND_URL}/merchant/orders"


async def _merchant_ids_for(db, phone: str) -> list:
    from app.modules.notifications.models import MerchantWhatsApp

    return list((await db.execute(select(MerchantWhatsApp.merchant_id).where(MerchantWhatsApp.phone == phone))).scalars().all())


async def _owner_of(db, order):
    """(merchant, verified phone) for the order's store."""
    from app.modules.merchants.models import Merchant
    from app.modules.notifications.models import MerchantWhatsApp
    from app.modules.stores.models import Store

    store = await db.get(Store, order.store_id) if order.store_id else None
    merchant = await db.get(Merchant, store.merchant_id) if store else None
    row = await db.get(MerchantWhatsApp, merchant.id) if merchant else None
    return merchant, (row.phone if row else None)


async def handle_message(db, message: dict) -> None:
    sender = whatsapp.normalize_number("+" + str(message.get("from") or ""))
    if not sender:
        return
    if not await _merchant_ids_for(db, sender):
        await whatsapp.send_text(
            sender,
            "Hi! This is Novo. This number isn't connected to a store yet. "
            f"Store owners can connect it in Settings → WhatsApp alerts: {config.FRONTEND_URL}/merchant/settings",
        )
        return
    button = tapped(message)
    if not button or ":" not in button:
        await send_waiting_orders(db, sender)
        return
    action, order_id = button.split(":", 1)
    await handle_action(db, sender, action.upper(), order_id.strip())


async def handle_action(db, sender: str, action: str, order_id: str) -> None:
    from app.modules.orders.models import Order
    from app.modules.orders.service import OrderService, pickup_code_for
    from app.modules.orders.status import canonical_stored_status

    order = await db.get(Order, order_id)
    merchant, phone = (await _owner_of(db, order)) if order else (None, None)
    if not order or not merchant or phone != sender:
        await whatsapp.send_text(sender, f"Order {order_id} isn't one of your store's orders.")
        return
    current = canonical_stored_status(order.status)

    if action == "REJECT":
        if current not in ("PENDING", "CONFIRMED", "PREPARING", "READY_FOR_PICKUP"):
            await whatsapp.send_text(sender, f"Order {order_id} can't be rejected now (it's {current.lower().replace('_', ' ')}).")
            return
        await whatsapp.send_buttons(
            sender,
            f"Reject order {order_id}? The customer will be told"
            + (" and refunded." if order.payment_status == "paid" else "."),
            [(f"REJECTYES:{order_id}", "Yes, reject"), (f"KEEP:{order_id}", "No, keep it")],
        )
        return
    if action == "KEEP":
        buttons = next_buttons(order_id, current)
        text = f"OK, order {order_id} is still yours."
        if buttons:
            await whatsapp.send_buttons(sender, text, buttons)
        else:
            await whatsapp.send_text(sender, text)
        return

    target = ACTIONS.get(action)
    if not target:
        await send_waiting_orders(db, sender)
        return
    if current in _LATER[target]:
        await whatsapp.send_text(sender, f"Order {order_id} is already {DONE_TEXT.get(current, current.lower().replace('_', ' '))}.")
        return
    if current in ("CANCELLED", "FAILED"):
        await whatsapp.send_text(sender, f"Order {order_id} was cancelled, so there's nothing to do.")
        return

    actor = {"user_id": merchant.owner_id, "email": None, "roles": ["merchant_owner"], "raw_payload": {}}
    try:
        await OrderService.update_status(db, order_id, target, actor, {"reason": REJECT_REASON} if target == "CANCELLED" else {})
    except HTTPException as exc:
        await whatsapp.send_text(sender, f"Couldn't update order {order_id}: {exc.detail}. Open Novo to check: {_orders_link()}")
        return

    if target == "CONFIRMED":
        await whatsapp.send_buttons(sender, f"✅ Order {order_id} accepted. Tap below when you start preparing it.",
                                    next_buttons(order_id, "CONFIRMED"))
    elif target == "PREPARING":
        await whatsapp.send_buttons(sender, f"👩‍🍳 Order {order_id} is being prepared. Tap below when it's packed and ready.",
                                    next_buttons(order_id, "PREPARING"))
    elif target == "READY_FOR_PICKUP":
        await whatsapp.send_text(
            sender,
            f"📦 Order {order_id} is ready. We're alerting riders now.\n"
            f"Pickup code: *{pickup_code_for(order_id)}* — give the package only to the rider who tells you this code.",
        )
    elif target == "CANCELLED":
        await whatsapp.send_text(
            sender,
            f"Order {order_id} rejected. The customer has been told"
            + (" and will be refunded." if order.payment_status in ("paid", "refund_pending") else "."),
        )


async def send_waiting_orders(db, sender: str) -> None:
    """Typed message: list the vendor's open orders, with buttons for the oldest few."""
    from app.modules.orders.models import Order
    from app.modules.orders.status import canonical_stored_status
    from app.modules.stores.models import Store

    merchant_ids = await _merchant_ids_for(db, sender)
    store_ids = list((await db.execute(select(Store.id).where(Store.merchant_id.in_(merchant_ids)))).scalars().all())
    orders = []
    if store_ids:
        rows = (await db.execute(
            select(Order).where(Order.store_id.in_(store_ids)).order_by(Order.created_at.asc()).limit(200)
        )).scalars().all()
        for o in rows:
            state = canonical_stored_status(o.status)
            awaiting_payment = o.payment_method == "card" and o.payment_status != "paid"
            if state in ("PENDING", "CONFIRMED", "PREPARING") and not awaiting_payment:
                orders.append((o, state))
    if not orders:
        await whatsapp.send_text(sender, f"No orders waiting right now. New orders will appear here. {_orders_link()}")
        return
    await whatsapp.send_text(
        sender,
        f"You have {len(orders)} open order{'s' if len(orders) != 1 else ''}."
        + (f" Here are the oldest 3; see all on Novo: {_orders_link()}" if len(orders) > 3 else ""),
    )
    label = {"PENDING": "waiting for you to accept", "CONFIRMED": "accepted", "PREPARING": "being prepared"}
    for o, state in orders[:3]:
        await whatsapp.send_buttons(
            sender, f"Order {o.id} · ₦{float(o.total or 0):,.0f} · {label[state]}", next_buttons(o.id, state),
        )


def incoming_messages(body: dict) -> list[dict]:
    """The messages in a Meta webhook body (delivery receipts and other events are skipped)."""
    out = []
    for entry in body.get("entry") or []:
        for change in (entry or {}).get("changes") or []:
            value = (change or {}).get("value") or {}
            for message in value.get("messages") or []:
                if isinstance(message, dict):
                    out.append(message)
    return out
