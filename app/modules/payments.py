import hashlib
import json
from typing import Any

from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import require
from app.db import models as m
from app.modules import files, ocr, orders
from app.modules import schemas as s
from app.modules.common import audit, get, version


async def access(db: AsyncSession, actor: m.User, payment: m.Payment) -> m.Order:
    require(actor.role in {"ADMIN", "OPERATOR", "CUSTOMER"}, "FORBIDDEN", "Ruxsat yo‘q", 403)
    order = await get(db, m.Order, payment.order_id)
    await orders.access(db, actor, order)
    return order


async def upload(db: AsyncSession, actor: m.User, identity: str, file: UploadFile) -> m.Receipt:
    data, mime, ext = await files.validate(file)
    preliminary = await get(db, m.Payment, identity)
    await access(db, actor, preliminary)
    hints = await ocr.extract(data, mime, preliminary.amount)
    await orders.finance_lock(db)
    payment = await get(db, m.Payment, identity, True)
    order = await access(db, actor, payment)
    require(payment.method != "CASH" and payment.status in {"UNPAID", "REJECTED"} and order.status not in {"CANCELLED", "COMPLETED"}, "INVALID_PAYMENT_STATE", "Chekni yuklab bo‘lmaydi", 409)
    hashed = hashlib.sha256(data).hexdigest()
    duplicate = await db.scalar(select(m.Receipt).where(m.Receipt.sha256 == hashed))
    require(duplicate is None, "DUPLICATE_RECEIPT", "Bu chek avval yuklangan", 409)
    path, _ = files.store(data, ext)
    reference = hints.get("reference")
    if reference and await db.scalar(select(m.Receipt.id).where(m.Receipt.ocr["reference"].as_string() == reference).limit(1)):
        hints.setdefault("warnings", []).append("DUPLICATE_REFERENCE")
    receipt = m.Receipt(payment_id=payment.id, uploader_id=actor.id, path=path, sha256=hashed, content_type=mime, size=len(data), ocr=hints)
    db.add(receipt)
    payment.status = "PENDING_VERIFICATION"
    payment.version += 1
    payment.reason = ""
    audit(db, actor, "RECEIPT_UPLOADED", payment)
    await db.flush()
    await orders.notify(db, order, "Chek tekshiruvga yuborildi", receipt_id=receipt.id)
    return receipt


async def reverse_rewards(db: AsyncSession, order: m.Order) -> None:
    rewards = (await db.scalars(select(m.BonusTransaction).where(m.BonusTransaction.order_id == order.id, m.BonusTransaction.reason.in_(["EARN", "REFERRAL"])))).all()
    for reward in rewards:
        user = await get(db, m.User, reward.user_id, True)
        require(user.bonus_balance >= reward.amount, "BONUS_RECONCILIATION_REQUIRED", "Sarflangan mukofot bonusini avval muvofiqlashtiring", 409)
        user.bonus_balance -= reward.amount
        user.version += 1
        db.add(m.BonusTransaction(user_id=user.id, order_id=order.id, amount=-reward.amount, reason="REVERSE_" + reward.reason))
    await orders.restore_spend(db, order)


async def act(db: AsyncSession, actor: m.User, identity: str, action: str, data: s.PaymentAction, key: str) -> dict[str, Any]:
    if action in {"approve", "reject"}:
        require(actor.role == "ADMIN", "FORBIDDEN", "Faqat admin to‘lovni tasdiqlashi yoki rad etishi mumkin", 403)
    await orders.finance_lock(db)
    payment = await get(db, m.Payment, identity, True)
    order = await access(db, actor, payment)
    scope = identity + ":" + action
    hashed = hashlib.sha256(json.dumps(data.model_dump(mode="json"), sort_keys=True).encode()).hexdigest()
    previous = await db.scalar(select(m.Operation).where(m.Operation.actor_id == actor.id, m.Operation.scope == scope, m.Operation.key == key))
    if previous:
        require(previous.request_hash == hashed, "IDEMPOTENCY_CONFLICT", "Kalit boshqa amal uchun ishlatilgan", 409)
        return previous.response
    require(data.amount == payment.amount, "AMOUNT_MISMATCH", "Summa buyurtmaga mos emas", 409)
    require(action == "refund" or order.status not in {"CANCELLED", "COMPLETED"}, "ORDER_CLOSED", "Buyurtma yopilgan", 409)
    receipt = None
    if action in {"approve", "reject"}:
        require(payment.method != "CASH" and payment.status == "PENDING_VERIFICATION", "INVALID_PAYMENT_STATE", "Tekshiriladigan chek mavjud emas", 409)
        receipt = await db.scalar(select(m.Receipt).where(m.Receipt.payment_id == identity, m.Receipt.status == "PENDING_VERIFICATION").order_by(m.Receipt.created_at.desc()).with_for_update())
        require(receipt is not None, "RECEIPT_REQUIRED", "Chek mavjud emas", 409)
    elif action == "confirm-cash":
        require(payment.method == "CASH" and payment.status == "UNPAID", "INVALID_PAYMENT_STATE", "Naqd to‘lovni tasdiqlab bo‘lmaydi", 409)
    else:
        require(payment.status == "PAID", "INVALID_PAYMENT_STATE", "Faqat to‘langan mablag‘ qaytariladi", 409)
    if action in {"reject", "refund"}:
        require(bool(data.reason.strip()), "REASON_REQUIRED", "Sabab kiriting")
    if action == "refund":
        await reverse_rewards(db, order)
    version(payment, data.version)
    payment.status = "REJECTED" if action == "reject" else "REFUNDED" if action == "refund" else "PAID"
    payment.verifier_id = actor.id
    payment.reason = data.reason
    if payment.status == "PAID":
        payment.paid_at = m.now()
    if payment.status == "REFUNDED":
        payment.refunded_at = m.now()
    if receipt:
        receipt.status = payment.status
        receipt.reason = data.reason
        receipt.verifier_id = actor.id
        receipt.verified_at = m.now()
        receipt.version += 1
    audit(db, actor, "PAYMENT_" + payment.status, payment, amount=data.amount, reason=data.reason, idempotency_key=key)
    await orders.notify(db, order, "To‘lov: " + payment.status)
    await db.flush()
    result = s.PaymentOut.model_validate(payment).model_dump(mode="json")
    # Filesystem identifiers are not API URLs; QR is served through an authorized route.
    result["destination_snapshot"].pop("qr_path", None)
    db.add(m.Operation(actor_id=actor.id, scope=scope, key=key, request_hash=hashed, response=result))
    return result


def serialize(payment: m.Payment) -> dict[str, Any]:
    result = s.PaymentOut.model_validate(payment).model_dump()
    destination = dict(result["destination_snapshot"])
    if destination.pop("qr_path", None):
        destination["qr_url"] = f"/api/v1/payments/{payment.id}/qr"
    result["destination_snapshot"] = destination
    return result
