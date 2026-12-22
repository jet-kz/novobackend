"""
WhatsApp messages through Meta's WhatsApp Cloud API (graph.facebook.com).

A business may not start a WhatsApp chat with free text, so new-order alerts are pre-approved
templates. Once a vendor taps a button (or writes), we may answer with free text and reply buttons
for 24 hours. Everything here is a no-op until WHATSAPP_ENABLED is true and the token and phone-number id
are set, so the code can ship before Meta approves the business. Setup: WHATSAPP_SETUP.md.
"""
import hashlib
import hmac
import logging
import re

import httpx

from app.core import config

logger = logging.getLogger("novo.whatsapp")

# Meta rejects template variables that contain newlines, tabs or more than 4 spaces in a row.
_SPACES = re.compile(r"\s+")
PARAM_MAX = 400


def whatsapp_enabled() -> bool:
    return bool(config.WHATSAPP_ENABLED and config.WHATSAPP_TOKEN and config.WHATSAPP_PHONE_NUMBER_ID)


def normalize_number(raw: str | None) -> str | None:
    """
    A phone number as WhatsApp wants it: country code + number, digits only (e.g. 2348012345678).
    Nigerian local numbers (080..., 8012345678) get +234. Returns None if it can't be a number.
    """
    if not raw:
        return None
    text = str(raw).strip()
    digits = re.sub(r"\D", "", text)
    if text.startswith("00"):
        digits = digits[2:]
    elif not text.startswith("+"):
        if len(digits) == 11 and digits.startswith("0"):
            digits = "234" + digits[1:]
        elif len(digits) == 10 and digits[0] in "789":
            digits = "234" + digits
    if digits.startswith("2340"):  # +234 0801... typed with the trunk zero
        digits = "234" + digits[4:]
    if not 10 <= len(digits) <= 15 or digits.startswith("0"):
        return None
    if digits.startswith("234") and len(digits) != 13:
        return None
    return digits


def clean_param(value, fallback: str = "-") -> str:
    """One template variable: single line, trimmed, never empty."""
    text = _SPACES.sub(" ", str(value if value is not None else "")).strip()
    if len(text) > PARAM_MAX:
        text = text[: PARAM_MAX - 1].rstrip() + "…"
    return text or fallback


def template_payload(to: str, name: str, body: list | None = None, buttons: list[dict] | None = None) -> dict:
    components = []
    if body:
        components.append({"type": "body", "parameters": [{"type": "text", "text": clean_param(v)} for v in body]})
    for button in buttons or []:
        components.append(button)
    template = {"name": name, "language": {"code": config.WHATSAPP_TEMPLATE_LANG}}
    if components:
        template["components"] = components
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "template", "template": template}


async def _post(to: str, payload: dict, label: str) -> bool:
    if not whatsapp_enabled() or not to:
        return False
    url = f"https://graph.facebook.com/{config.WHATSAPP_API_VERSION}/{config.WHATSAPP_PHONE_NUMBER_ID}/messages"
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            res = await client.post(url, headers={"Authorization": f"Bearer {config.WHATSAPP_TOKEN}"}, json=payload)
    except httpx.HTTPError as exc:
        logger.warning("WhatsApp %s to …%s failed: %s", label, to[-4:], exc)
        return False
    if res.status_code >= 300:
        logger.warning("WhatsApp %s to …%s rejected (%s): %s", label, to[-4:], res.status_code, res.text[:300])
        return False
    return True


async def send_template(to: str, name: str, body: list | None = None, buttons: list[dict] | None = None) -> bool:
    """Send one template message. Returns True if Meta accepted it; logs and returns False otherwise."""
    return await _post(to, template_payload(to, name, body, buttons), name)


async def send_text(to: str, text: str) -> bool:
    """Free text. Only delivered within 24 h of the vendor's last message or button tap."""
    return await _post(to, {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
        "type": "text", "text": {"body": text[:4000], "preview_url": False},
    }, "text")


async def send_buttons(to: str, text: str, buttons: list[tuple[str, str]]) -> bool:
    """
    Message with up to 3 reply buttons: [(id, title)], title max 20 characters. Like send_text, only
    within 24 h of the vendor's last message (always true here: we answer their button taps).
    """
    return await _post(to, {
        "messaging_product": "whatsapp", "recipient_type": "individual", "to": to,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": text[:1024]},
            "action": {"buttons": [
                {"type": "reply", "reply": {"id": bid[:256], "title": title[:20]}} for bid, title in buttons[:3]
            ]},
        },
    }, "buttons")


def verify_meta_signature(raw_body: bytes, header: str) -> bool:
    """X-Hub-Signature-256: 'sha256=' + hex HMAC-SHA256 of the raw body with the app secret."""
    if not config.WHATSAPP_APP_SECRET or not header:
        return False
    received = header.strip()
    if received.lower().startswith("sha256="):
        received = received[len("sha256="):]
    expected = hmac.new(config.WHATSAPP_APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, received.lower())


async def send_code(to: str, code: str) -> bool:
    """Verification code (an 'Authentication' template with a copy-code button)."""
    return await send_template(
        to,
        config.WHATSAPP_CODE_TEMPLATE,
        body=[code],
        buttons=[{"type": "button", "sub_type": "url", "index": "0", "parameters": [{"type": "text", "text": code}]}],
    )


def _quick_reply(index: int, payload: str) -> dict:
    return {"type": "button", "sub_type": "quick_reply", "index": str(index),
            "parameters": [{"type": "payload", "payload": payload}]}


async def send_new_order(to: str, *, order_id: str, store: str, total: str, payment: str, items: str, note: str) -> bool:
    """
    New-order alert: a 'Utility' template whose buttons are, in this order, quick reply 'Accept',
    quick reply 'Reject' and a static 'Open order' link. Tapping a quick reply sends us its payload
    (ACCEPT:<order id> / REJECT:<order id>) through the webhook.
    """
    return await send_template(
        to,
        config.WHATSAPP_ORDER_TEMPLATE,
        body=[order_id, store, total, payment, items, note],
        buttons=[_quick_reply(0, f"ACCEPT:{order_id}"), _quick_reply(1, f"REJECT:{order_id}")],
    )
