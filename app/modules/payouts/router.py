from fastapi import APIRouter, Body, Depends, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user, require_role
from app.core.serializers import model_to_dict
from app.modules.payments.bachs_service import BachsError, available_amount, bachs_enabled, bachs_request
from app.modules.payouts.models import PayoutAccount, Settlement, Withdrawal
from app.modules.payouts.service import DIRECT_ERRORS, DIRECT_PROVIDERS, NIGERIAN_BANKS, PayoutService, direct_api
from app.modules.payments import monnify_service as monnify
from app.modules.payments import wittypay_service as wittypay
from app.modules.payments.monnify_service import active_provider

router = APIRouter()


def _account_view(account: PayoutAccount | None) -> dict | None:
    if not account:
        return None
    return {
        "status": account.status,
        "transfers_enabled": account.transfers_enabled,
        "payouts_enabled": account.payouts_enabled,
        "requirements_due": account.requirements_due or [],
        "bank_name": account.bank_name,
        "account_last4": account.account_last4,
        "account_name": account.account_name,
        # WittyPay/Monnify pay to the full account number; accounts added under Bachs only kept the last 4 digits.
        "direct_ready": bool(account.account_number),
    }


@router.get("/banks", status_code=status.HTTP_200_OK)
async def list_banks():
    """Nigerian banks for the payout form (from the payment provider when available)."""
    provider = active_provider()
    if (provider == "monnify" and monnify.monnify_enabled()) or (provider == "wittypay" and wittypay.wittypay_enabled()):
        try:
            banks = await direct_api(provider).banks()
            if banks:
                return {"success": True, "data": sorted(banks, key=lambda b: b["name"] or "")}
        except DIRECT_ERRORS:
            pass
    elif bachs_enabled():
        try:
            res = await bachs_request("GET", "/v1/reference/banks", params={"country": "NG"})
            items = res if isinstance(res, list) else (res.get("items") or res.get("banks") or [])
            banks = [{"code": str(b.get("code") or b.get("bank_code")), "name": b.get("name")} for b in items if isinstance(b, dict)]
            if banks:
                return {"success": True, "data": sorted(banks, key=lambda b: b["name"] or "")}
        except BachsError:
            pass
    return {"success": True, "data": [{"code": c, "name": n} for c, n in sorted(NIGERIAN_BANKS, key=lambda x: x[1])]}


# ── Merchant / rider ─────────────────────────────────────────────────────────

@router.get("/me", status_code=status.HTTP_200_OK)
async def my_payouts(db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Earnings, payout account status, money ready to withdraw, and history."""
    payee_type, payee_id, _ = await PayoutService.payee_for_user(db, current_user)
    account = await PayoutService.account_for(db, payee_type, payee_id)
    if account:
        account = await PayoutService.refresh_account(db, account)
    settlements = (await db.execute(
        select(Settlement).where(Settlement.payee_type == payee_type, Settlement.payee_id == payee_id)
        .order_by(Settlement.created_at.desc()).limit(30)
    )).scalars().all()
    withdrawals = []
    if account:
        withdrawals = (await db.execute(
            select(Withdrawal).where(Withdrawal.payout_account_id == account.id).order_by(Withdrawal.created_at.desc()).limit(30)
        )).scalars().all()
    return {"success": True, "data": {
        "payee_type": payee_type,
        # 'wittypay'/'monnify': admins pay straight to the bank account (no verification link, no withdrawals).
        "provider": active_provider(),
        "earnings": await PayoutService.earnings(db, payee_type, payee_id),
        "account": _account_view(account),
        "withdrawable": await PayoutService.connected_balance(account) if account else None,
        "settlements": [model_to_dict(s) for s in settlements],
        "withdrawals": [model_to_dict(w) for w in withdrawals],
    }}


@router.post("/me/account", status_code=status.HTTP_200_OK)
async def set_up_payout_account(payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Add/replace bank details. Body: bank_code, bank_name, account_number, account_name, first_name, last_name, entity_type."""
    account = await PayoutService.setup_account(db, current_user, payload)
    return {"success": True, "message": "Payout account saved", "data": _account_view(account)}


@router.post("/me/verification-link", status_code=status.HTTP_200_OK)
async def verification_link(db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Bachs-hosted page where the payee completes identity checks."""
    return {"success": True, "data": {"url": await PayoutService.onboarding_link(db, current_user)}}


@router.post("/me/withdraw", status_code=status.HTTP_201_CREATED)
async def withdraw(payload: dict = Body(default={}), db: AsyncSession = Depends(get_db), current_user: dict = Depends(get_current_user)):
    """Send settled money to the payee's bank. Omit amount to withdraw everything available."""
    withdrawal = await PayoutService.withdraw(db, current_user, (payload or {}).get("amount"))
    return {"success": True, "message": "Withdrawal started", "data": model_to_dict(withdrawal)}


# ── Admin ────────────────────────────────────────────────────────────────────

@router.get("/admin/overview", status_code=status.HTTP_200_OK)
async def admin_overview(db: AsyncSession = Depends(get_db), _: dict = Depends(require_role("admin"))):
    """Everyone Novo owes (or who owes Novo cash), their payout setup, and Novo's Bachs balance."""
    from app.modules.merchants.models import Merchant
    from app.modules.riders.models import RiderProfile
    from app.modules.users.models import UserProfile

    accounts = {(a.owner_type, a.owner_id): a for a in (await db.execute(select(PayoutAccount))).scalars().all()}
    payees = []
    for m in (await db.execute(select(Merchant).where(Merchant.is_deleted == False))).scalars().all():
        payees.append(("merchant", str(m.id), m.name))
    riders = (await db.execute(select(RiderProfile).where(RiderProfile.is_deleted == False, RiderProfile.approval_status == "approved"))).scalars().all()
    names = {}
    if riders:
        res = await db.execute(select(UserProfile).where(UserProfile.user_id.in_([r.id for r in riders])))
        names = {p.user_id: p.full_name for p in res.scalars().all()}
    payees += [("rider", r.id, names.get(r.id) or "Rider") for r in riders]

    rows = []
    for payee_type, payee_id, name in payees:
        rows.append({
            "payee_type": payee_type,
            "payee_id": payee_id,
            "name": name,
            "earnings": await PayoutService.earnings(db, payee_type, payee_id),
            "account": _account_view(accounts.get((payee_type, payee_id))),
        })

    provider = active_provider()
    balance = None
    if provider in DIRECT_PROVIDERS:
        balance = await direct_api(provider).wallet_balance()
        # Catch up on payouts whose webhook hasn't arrived.
        stuck = (await db.execute(select(Settlement).where(
            Settlement.provider.in_(DIRECT_PROVIDERS), Settlement.status == "processing").limit(10))).scalars().all()
        for item in stuck:
            try:
                await PayoutService.sync_direct_transfer(db, item.provider_reference)
            except DIRECT_ERRORS:
                continue
    elif bachs_enabled():
        try:
            balance = available_amount(await bachs_request("GET", "/v1/balances"))
        except BachsError:
            balance = None
    recent = (await db.execute(select(Settlement).order_by(Settlement.created_at.desc()).limit(50))).scalars().all()
    configured = direct_api(provider).payouts_enabled() if provider in DIRECT_PROVIDERS else bachs_enabled()
    return {"success": True, "data": {
        "provider": provider,
        "configured": configured,
        "bachs_configured": configured,  # older frontends
        "available_balance": balance,
        "payees": rows,
        "settlements": [model_to_dict(s) for s in recent],
    }}


@router.post("/admin/settle", status_code=status.HTTP_201_CREATED)
async def settle(payload: dict = Body(...), db: AsyncSession = Depends(get_db), current_user: dict = Depends(require_role("admin"))):
    """Transfer money from Novo's Bachs balance to a payee's account. Body: payee_type, payee_id, amount, note?"""
    settlement = await PayoutService.settle(
        db, str(payload.get("payee_type") or ""), str(payload.get("payee_id") or ""),
        payload.get("amount"), payload.get("note"), current_user["user_id"],
    )
    from app.core.audit import record

    record(db, current_user, "settlement.send", settlement.payee_type, settlement.payee_id,
           {"amount": settlement.amount, "status": settlement.status, "transfer": settlement.bachs_transfer_id or settlement.provider_reference})
    await db.commit()
    message = "Enter the code Monnify emailed you to release this payout" if settlement.status == "awaiting_otp" else "Settlement sent"
    return {"success": True, "message": message, "data": model_to_dict(settlement)}


@router.post("/admin/settlements/{settlement_id}/authorize", status_code=status.HTTP_200_OK)
async def authorize_settlement(settlement_id: str, payload: dict = Body(...), db: AsyncSession = Depends(get_db),
                               current_user: dict = Depends(require_role("admin"))):
    """Monnify payouts with 2FA on: send the OTP Monnify emailed. Body: {otp}."""
    otp = str((payload or {}).get("otp") or "").strip()
    if not otp:
        from fastapi import HTTPException

        raise HTTPException(status_code=400, detail="Enter the code Monnify emailed you")
    settlement = await PayoutService.authorize_settlement(db, settlement_id, otp)
    return {"success": True, "message": "Payout authorized", "data": model_to_dict(settlement)}
