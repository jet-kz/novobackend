"""
Merchant WhatsApp order alerts: connect a number (proved with a code sent on WhatsApp), switch the
alerts on or off, disconnect. Codes reuse the hashed one-time-code table used for email codes.
"""
from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.core import whatsapp
from app.modules.merchants.models import Merchant
from app.modules.notifications.models import MerchantWhatsApp

CODE_PURPOSE = "whatsapp"


def _code_key(merchant_id, phone: str) -> str:
    # The code is tied to both the merchant and the number it was sent to.
    return f"wa:{merchant_id}:{phone}"


def masked(phone: str | None) -> str | None:
    """+234 801 ••• 5678"""
    if not phone:
        return None
    if phone.startswith("234") and len(phone) == 13:
        return f"+234 {phone[3:6]} ••• {phone[-4:]}"
    return f"+{phone[:-7]} ••• {phone[-4:]}"


async def _my_merchant(db: AsyncSession, user_id: str) -> Merchant:
    merchant = (await db.execute(
        select(Merchant).where(Merchant.owner_id == user_id, Merchant.is_deleted == False)
    )).scalar_one_or_none()
    if not merchant:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="You don't have a merchant account yet")
    return merchant


def _number(raw) -> str:
    phone = whatsapp.normalize_number(raw)
    if not phone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Enter a valid WhatsApp number, e.g. 0801 234 5678 or +234 801 234 5678",
        )
    return phone


def _require_enabled() -> None:
    if not whatsapp.whatsapp_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="WhatsApp alerts aren't available yet. We'll let you know when they are.",
        )


def _view(row: MerchantWhatsApp | None) -> dict:
    return {
        "available": whatsapp.whatsapp_enabled(),
        "connected": bool(row),
        "number": masked(row.phone) if row else None,
        "alerts_on": bool(row and row.alerts_on),
    }


async def get_settings(db: AsyncSession, user_id: str) -> dict:
    merchant = await _my_merchant(db, user_id)
    if not whatsapp.whatsapp_enabled():
        # Switched off: say so without touching the table (it may not be migrated yet).
        return _view(None)
    return _view(await db.get(MerchantWhatsApp, merchant.id))


async def send_code(db: AsyncSession, user_id: str, raw_number) -> dict:
    from app.modules.auth.service import AuthService

    _require_enabled()
    merchant = await _my_merchant(db, user_id)
    phone = _number(raw_number)
    code = await AuthService._issue_code(db, _code_key(merchant.id, phone), CODE_PURPOSE)
    if code is None:  # a code went out moments ago; don't spam the number
        return {"sent": True, "number": masked(phone)}
    if not await whatsapp.send_code(phone, code):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="We couldn't send a WhatsApp message to that number. Check it's on WhatsApp and try again.",
        )
    return {"sent": True, "number": masked(phone)}


async def verify(db: AsyncSession, user_id: str, raw_number, code) -> dict:
    from app.modules.auth.service import AuthService

    _require_enabled()
    merchant = await _my_merchant(db, user_id)
    phone = _number(raw_number)
    token = str(code or "").strip()
    if not token.isdigit():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Enter the 6-digit code we sent on WhatsApp")
    if not await AuthService._consume_code(db, _code_key(merchant.id, phone), CODE_PURPOSE, token):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="That code has expired. Request a new one.")
    row = await db.get(MerchantWhatsApp, merchant.id)
    now = datetime.now(timezone.utc)
    if row:
        row.phone, row.alerts_on, row.verified_at = phone, True, now
    else:
        row = MerchantWhatsApp(merchant_id=merchant.id, phone=phone, alerts_on=True, verified_at=now)
        db.add(row)
    await db.commit()
    return _view(row)


async def set_alerts(db: AsyncSession, user_id: str, on) -> dict:
    merchant = await _my_merchant(db, user_id)
    row = await db.get(MerchantWhatsApp, merchant.id)
    if not row:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Connect a WhatsApp number first")
    row.alerts_on = bool(on)
    await db.commit()
    return _view(row)


async def disconnect(db: AsyncSession, user_id: str) -> dict:
    merchant = await _my_merchant(db, user_id)
    row = await db.get(MerchantWhatsApp, merchant.id)
    if row:
        await db.delete(row)
        await db.commit()
    return _view(None)
