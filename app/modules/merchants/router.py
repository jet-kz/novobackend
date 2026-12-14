from fastapi import APIRouter, Depends, status, Path, Body, Query
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Optional
from app.core.database import get_db
from app.core.security import get_current_user, require_role
from app.modules.merchants.service import MerchantService

router = APIRouter()


@router.get("/me", status_code=status.HTTP_200_OK)
async def get_my_merchant(db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Get the current authenticated user's merchant profile and stores."""
    merchant_data = await MerchantService.get_by_owner_id(db, current_user["user_id"])
    return {"success": True, "message": "My merchant profile retrieved", "data": merchant_data}


@router.get("/me/whatsapp", status_code=status.HTTP_200_OK)
async def get_my_whatsapp(db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """WhatsApp order alerts: whether they're available, the connected number (masked), on/off."""
    from app.modules.merchants import whatsapp

    return {"success": True, "data": await whatsapp.get_settings(db, current_user["user_id"])}


@router.post("/me/whatsapp/code", status_code=status.HTTP_200_OK)
async def send_my_whatsapp_code(payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Send a 6-digit code to {number} on WhatsApp to prove the merchant owns it."""
    from app.modules.merchants import whatsapp

    data = await whatsapp.send_code(db, current_user["user_id"], (payload or {}).get("number"))
    return {"success": True, "message": "Code sent on WhatsApp", "data": data}


@router.post("/me/whatsapp/verify", status_code=status.HTTP_200_OK)
async def verify_my_whatsapp(payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """{number, code}: connect the number and turn WhatsApp order alerts on."""
    from app.modules.merchants import whatsapp

    payload = payload or {}
    data = await whatsapp.verify(db, current_user["user_id"], payload.get("number"), payload.get("code"))
    return {"success": True, "message": "WhatsApp connected", "data": data}


@router.patch("/me/whatsapp", status_code=status.HTTP_200_OK)
async def update_my_whatsapp(payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """{alerts_on: bool}"""
    from app.modules.merchants import whatsapp

    data = await whatsapp.set_alerts(db, current_user["user_id"], (payload or {}).get("alerts_on"))
    return {"success": True, "data": data}


@router.delete("/me/whatsapp", status_code=status.HTTP_200_OK)
async def disconnect_my_whatsapp(db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    from app.modules.merchants import whatsapp

    return {"success": True, "message": "WhatsApp disconnected", "data": await whatsapp.disconnect(db, current_user["user_id"])}


@router.get("", status_code=status.HTTP_200_OK)
async def list_merchants(db: AsyncSession = Depends(get_db), current_user: dict = Depends(require_role("admin"))):
    """Admin: list all active merchants on the platform."""
    merchants = await MerchantService.get_all(db)
    return {"success": True, "message": "Merchants retrieved", "data": merchants}


@router.get("/{merchant_id}", status_code=status.HTTP_200_OK)
async def get_merchant(merchant_id: str = Path(...), db: AsyncSession = Depends(get_db)):
    """Get a single merchant by ID."""
    merchant = await MerchantService.get_by_id(db, merchant_id)
    return {"success": True, "message": "Merchant retrieved", "data": merchant}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_merchant(payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Register a new merchant account. Owner is set to authenticated user."""
    merchant = await MerchantService.create(db, current_user["user_id"], payload)
    return {"success": True, "message": "Merchant created", "data": merchant}


@router.put("/{merchant_id}", status_code=status.HTTP_200_OK)
async def update_merchant(merchant_id: str = Path(...), payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Update merchant profile. Only the owner or admin can update."""
    merchant = await MerchantService.update(db, merchant_id, current_user["user_id"], payload)
    return {"success": True, "message": "Merchant updated", "data": merchant}


@router.patch("/{merchant_id}/status", status_code=status.HTTP_200_OK)
async def toggle_merchant_status(merchant_id: str = Path(...), payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(require_role("admin"))):
    """Admin only: Activate or suspend a merchant account."""
    new_status = payload.get("status")
    if new_status is None and "is_active" in payload:
        new_status = "active" if payload.get("is_active") else "suspended"
    merchant = await MerchantService.set_status(db, merchant_id, new_status)
    from app.core.audit import record

    record(db, current_user, f"merchant.{new_status}", "merchant", merchant_id, {"name": merchant.name})
    await db.commit()
    return {"success": True, "message": f"Merchant status set to {new_status}", "data": merchant}


@router.get("/{merchant_id}/stores", status_code=status.HTTP_200_OK)
async def get_merchant_stores(merchant_id: str = Path(...), db: AsyncSession = Depends(get_db)):
    """Get all stores belonging to a merchant."""
    stores = await MerchantService.get_stores(db, merchant_id)
    return {"success": True, "message": "Merchant stores retrieved", "data": stores}
