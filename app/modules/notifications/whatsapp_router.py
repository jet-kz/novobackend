"""
Meta WhatsApp webhook: GET is Meta's one-time verification, POST carries vendors' messages and
button taps. Set the callback URL to https://<backend>/api/v1/whatsapp/webhook in the Meta app
(WhatsApp > Configuration) and subscribe to the `messages` field.
"""
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import PlainTextResponse

from app.core import config, whatsapp
from app.core.database import AsyncSessionLocal
from app.core.mailer import run_in_background
from app.modules.notifications import whatsapp_bot

router = APIRouter()
logger = logging.getLogger("novo.whatsapp.webhook")


@router.get("/webhook", response_class=PlainTextResponse)
async def verify_webhook(
    mode: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge"),
):
    if mode == "subscribe" and config.WHATSAPP_VERIFY_TOKEN and token == config.WHATSAPP_VERIFY_TOKEN:
        return challenge
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Verification failed")


async def _process(message: dict) -> None:
    try:
        async with AsyncSessionLocal() as db:
            await whatsapp_bot.handle_message(db, message)
    except Exception:
        logger.exception("WhatsApp message %s failed", message.get("id"))


@router.post("/webhook")
async def receive_webhook(request: Request):
    raw = await request.body()
    if not whatsapp.verify_meta_signature(raw, request.headers.get("x-hub-signature-256", "")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON")
    if whatsapp.whatsapp_enabled():
        for message in whatsapp_bot.incoming_messages(body):
            if whatsapp_bot.first_time(message.get("id")):
                # Answer Meta at once; the order update and replies happen in the background.
                run_in_background(_process(message))
    return {"received": True}
