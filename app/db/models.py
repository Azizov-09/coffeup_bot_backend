"""Relational state; monetary values are integer UZS. JSON contains immutable snapshots only."""
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.business import DEFAULT_CONTACT_PHONE


def now() -> datetime:
    return datetime.now(UTC)


def uid() -> str:
    return str(uuid.uuid4())


class Base(DeclarativeBase):
    pass


class Entity:
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    version: Mapped[int] = mapped_column(Integer, default=1)


class User(Entity, Base):
    __tablename__ = "users"
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str | None] = mapped_column(String(24), unique=True)
    login: Mapped[str | None] = mapped_column(String(80), unique=True)
    password_hash: Mapped[str | None] = mapped_column(Text)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    telegram_username: Mapped[str | None] = mapped_column(String(64))
    role: Mapped[str] = mapped_column(String(16), default="CUSTOMER")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    marketing_consent: Mapped[bool] = mapped_column(Boolean, default=False)
    bonus_balance: Mapped[int] = mapped_column(Integer, default=0)
    __table_args__ = (CheckConstraint("bonus_balance >= 0"), CheckConstraint("role IN ('CUSTOMER','ADMIN','OPERATOR','BARISTA','WAITER')", name="users_role_check"))

    @property
    def telegram_linked(self) -> bool:
        return self.telegram_id is not None


class Session(Entity, Base):
    __tablename__ = "sessions"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Branch(Entity, Base):
    __tablename__ = "branches"
    name: Mapped[str] = mapped_column(String(120))
    address: Mapped[str] = mapped_column(String(500))
    latitude: Mapped[float]
    longitude: Mapped[float]
    phone: Mapped[str] = mapped_column(String(24), default="")
    opens_at: Mapped[str] = mapped_column(String(5), default="08:00")
    closes_at: Mapped[str] = mapped_column(String(5), default="23:00")
    delivery_radius_km: Mapped[float] = mapped_column(default=8.0)
    delivery_fee: Mapped[int] = mapped_column(Integer, default=0)
    minimum_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("latitude BETWEEN -90 AND 90"), CheckConstraint("longitude BETWEEN -180 AND 180"), CheckConstraint("delivery_fee >= 0 AND minimum_order >= 0 AND delivery_radius_km > 0"))


class Assignment(Base):
    __tablename__ = "employee_branch_assignments"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"), primary_key=True)


class Category(Entity, Base):
    __tablename__ = "categories"
    name: Mapped[str] = mapped_column(String(120))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Product(Entity, Base):
    __tablename__ = "products"
    category_id: Mapped[str] = mapped_column(ForeignKey("categories.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    image_path: Mapped[str | None] = mapped_column(String(80))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    menu_visible: Mapped[bool] = mapped_column(Boolean, default=True)
    price_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    temperatures: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["HOT", "COLD"])
    sugar_levels: Mapped[list[int]] = mapped_column(JSON, default=lambda: [0, 1, 2, 3])
    flavors: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["Klassik"])


class Variant(Entity, Base):
    __tablename__ = "product_variants"
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"), index=True)
    size: Mapped[str] = mapped_column(String(1))
    price: Mapped[int] = mapped_column(Integer)
    __table_args__ = (UniqueConstraint("product_id", "size"), CheckConstraint("price > 0"), CheckConstraint("size IN ('S','M','L')"))


class ProductOption(Entity, Base):
    __tablename__ = "product_options"
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(24))
    price: Mapped[int] = mapped_column(Integer)
    product_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("price >= 0"), CheckConstraint("kind IN ('SYRUP','TOPPING','INGREDIENT')"))


class ProductAvailability(Base):
    __tablename__ = "product_availability"
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"), primary_key=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"), primary_key=True)
    available: Mapped[bool] = mapped_column(Boolean, default=True)


class Address(Entity, Base):
    __tablename__ = "addresses"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    label: Mapped[str] = mapped_column(String(80))
    address: Mapped[str] = mapped_column(String(500))
    latitude: Mapped[float | None]
    longitude: Mapped[float | None]
    landmark: Mapped[str] = mapped_column(String(200), default="")
    entrance: Mapped[str] = mapped_column(String(30), default="")
    apartment: Mapped[str] = mapped_column(String(30), default="")
    instructions: Mapped[str] = mapped_column(String(500), default="")
    __table_args__ = (CheckConstraint("latitude BETWEEN -90 AND 90"), CheckConstraint("longitude BETWEEN -180 AND 180"))


class Cart(Entity, Base):
    __tablename__ = "carts"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True)


class CartItem(Entity, Base):
    __tablename__ = "cart_items"
    cart_id: Mapped[str] = mapped_column(ForeignKey("carts.id"), index=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"))
    size: Mapped[str] = mapped_column(String(1))
    temperature: Mapped[str] = mapped_column(String(4))
    sugar: Mapped[int] = mapped_column(Integer)
    option_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    quantity: Mapped[int] = mapped_column(Integer)
    flavor: Mapped[str] = mapped_column(String(80), default="Klassik", server_default="Klassik")
    __table_args__ = (CheckConstraint("quantity BETWEEN 1 AND 99"),)


class Promo(Entity, Base):
    __tablename__ = "promo_codes"
    code: Mapped[str] = mapped_column(String(40), unique=True)
    kind: Mapped[str] = mapped_column(String(10))
    value: Mapped[int] = mapped_column(Integer)
    minimum_order: Mapped[int] = mapped_column(Integer, default=0)
    usage_limit: Mapped[int] = mapped_column(Integer, default=100)
    per_customer_limit: Mapped[int] = mapped_column(Integer, default=1)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (CheckConstraint("value > 0 AND minimum_order >= 0 AND uses >= 0 AND usage_limit > 0 AND per_customer_limit > 0"), CheckConstraint("kind IN ('FIXED','PERCENT') AND (kind != 'PERCENT' OR value <= 100)"))


class Order(Entity, Base):
    __tablename__ = "orders"
    number: Mapped[str] = mapped_column(String(32), unique=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    branch_id: Mapped[str] = mapped_column(ForeignKey("branches.id"), index=True)
    status: Mapped[str] = mapped_column(String(16), default="NEW", index=True)
    fulfillment: Mapped[str] = mapped_column(String(10))
    address_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    subtotal: Mapped[int] = mapped_column(Integer)
    delivery_fee: Mapped[int] = mapped_column(Integer)
    order_surcharge: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    discount: Mapped[int] = mapped_column(Integer, default=0)
    bonus_spent: Mapped[int] = mapped_column(Integer, default=0)
    total: Mapped[int] = mapped_column(Integer)
    notes: Mapped[str] = mapped_column(String(1000), default="")
    estimated_minutes: Mapped[int] = mapped_column(Integer, default=15)
    idempotency_key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (UniqueConstraint("customer_id", "idempotency_key"), CheckConstraint("subtotal >= 0 AND delivery_fee >= 0 AND discount >= 0 AND bonus_spent >= 0 AND total > 0"), CheckConstraint("order_surcharge >= 0 AND total = subtotal + order_surcharge + delivery_fee - discount - bonus_spent"), CheckConstraint("status IN ('NEW','ACCEPTED','PREPARING','READY','DELIVERING','COMPLETED','CANCELLED')"), CheckConstraint("fulfillment IN ('DELIVERY','PICKUP')"))


class OrderItem(Entity, Base):
    __tablename__ = "order_items"
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"))
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON)
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price: Mapped[int] = mapped_column(Integer)
    __table_args__ = (CheckConstraint("quantity BETWEEN 1 AND 99 AND unit_price > 0"),)


class OrderHistory(Entity, Base):
    __tablename__ = "order_status_history"
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    status: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(String(1000), default="")


class PaymentSetting(Entity, Base):
    __tablename__ = "payment_settings"
    method: Mapped[str] = mapped_column(String(20), unique=True)
    recipient: Mapped[str] = mapped_column(String(120), default="")
    card_number: Mapped[str] = mapped_column(String(24), default="")
    qr_path: Mapped[str | None] = mapped_column(String(80))
    active: Mapped[bool] = mapped_column(Boolean, default=False)


class Payment(Entity, Base):
    __tablename__ = "payments"
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), unique=True)
    method: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(24), default="UNPAID", index=True)
    amount: Mapped[int] = mapped_column(Integer)
    destination_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    verifier_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str] = mapped_column(String(1000), default="")
    __table_args__ = (CheckConstraint("amount > 0"), CheckConstraint("method IN ('CASH','CARD_TRANSFER','QR_TRANSFER')"), CheckConstraint("status IN ('UNPAID','PENDING_VERIFICATION','PAID','REJECTED','REFUNDED')"))


class Receipt(Entity, Base):
    __tablename__ = "payment_receipts"
    payment_id: Mapped[str] = mapped_column(ForeignKey("payments.id"), index=True)
    uploader_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    path: Mapped[str] = mapped_column(String(80), unique=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True)
    content_type: Mapped[str] = mapped_column(String(40))
    size: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), default="PENDING_VERIFICATION")
    reason: Mapped[str] = mapped_column(String(1000), default="")
    verifier_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ocr: Mapped[dict[str, Any]] = mapped_column(JSON, default=lambda: {"status": "UNAVAILABLE", "automatic_approval": False})


class Redemption(Entity, Base):
    __tablename__ = "promo_redemptions"
    promo_id: Mapped[str] = mapped_column(ForeignKey("promo_codes.id"), index=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), unique=True)


class BonusTransaction(Entity, Base):
    __tablename__ = "bonus_transactions"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"))
    amount: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(40))
    __table_args__ = (UniqueConstraint("user_id", "order_id", "reason"), CheckConstraint("amount != 0"))


class Referral(Entity, Base):
    __tablename__ = "referrals"
    referrer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("users.id"), unique=True)
    rewarded: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (CheckConstraint("referrer_id != customer_id"),)


class Favorite(Base):
    __tablename__ = "favorites"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"), primary_key=True)


class Review(Entity, Base):
    __tablename__ = "reviews"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), unique=True)
    rating: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(String(2000), default="")
    __table_args__ = (CheckConstraint("rating BETWEEN 1 AND 5"),)


class Support(Entity, Base):
    __tablename__ = "support_messages"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    text: Mapped[str] = mapped_column(String(4000))
    replies: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    closed: Mapped[bool] = mapped_column(Boolean, default=False)


class Campaign(Entity, Base):
    __tablename__ = "campaigns"
    name: Mapped[str] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(String(4000))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Notification(Entity, Base):
    __tablename__ = "notifications"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    text: Mapped[str] = mapped_column(String(4000))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(100))
    campaign_id: Mapped[str | None] = mapped_column(ForeignKey("campaigns.id"))
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"))
    telegram_message_id: Mapped[int | None] = mapped_column(Integer)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_location_message_id: Mapped[int | None] = mapped_column(Integer)
    telegram_receipt_message_id: Mapped[int | None] = mapped_column(Integer)
    receipt_id: Mapped[str | None] = mapped_column(ForeignKey("payment_receipts.id"))
    event: Mapped[str | None] = mapped_column(String(32))
    event_key: Mapped[str | None] = mapped_column(String(200), unique=True)
    required_role: Mapped[str | None] = mapped_column(String(16))
    __table_args__ = (UniqueConstraint("campaign_id", "user_id"), Index("ix_notifications_due", "sent_at", "next_attempt"))


class Audit(Entity, Base):
    __tablename__ = "audit_logs"
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(100))
    resource_id: Mapped[str] = mapped_column(String(36), index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class SystemSetting(Base):
    __tablename__ = "system_settings"
    id: Mapped[str] = mapped_column(String(30), primary_key=True, default="global")
    version: Mapped[int] = mapped_column(Integer, default=1)
    bonus_percent: Mapped[int] = mapped_column(Integer, default=3)
    referral_reward: Mapped[int] = mapped_column(Integer, default=5000)
    contact_phone: Mapped[str] = mapped_column(String(16), default=DEFAULT_CONTACT_PHONE, server_default=DEFAULT_CONTACT_PHONE)
    __table_args__ = (
        CheckConstraint("bonus_percent BETWEEN 0 AND 20 AND referral_reward >= 0"),
        CheckConstraint("contact_phone ~ '^[+][1-9][0-9]{7,14}$'", name="system_settings_contact_phone_check"),
    )


class Operation(Entity, Base):
    __tablename__ = "idempotency_operations"
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    scope: Mapped[str] = mapped_column(String(100))
    key: Mapped[str] = mapped_column(String(100))
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict[str, Any]] = mapped_column(JSON)
    __table_args__ = (UniqueConstraint("actor_id", "scope", "key"),)


class SeedRecord(Base):
    """Stable seed keys survive user edits to names and other display fields."""
    __tablename__ = "seed_records"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    resource_id: Mapped[str] = mapped_column(String(36))


class AdminLink(Entity, Base):
    __tablename__ = "admin_telegram_links"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used: Mapped[bool] = mapped_column(Boolean, default=False)


class AdminPreference(Base):
    __tablename__ = "admin_telegram_preferences"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    new_orders: Mapped[bool] = mapped_column(Boolean, default=True)
    receipts: Mapped[bool] = mapped_column(Boolean, default=True)
    support: Mapped[bool] = mapped_column(Boolean, default=True)
    completed: Mapped[bool] = mapped_column(Boolean, default=True)
