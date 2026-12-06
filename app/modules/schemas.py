from datetime import datetime
from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.business import DEFAULT_CONTACT_PHONE, normalize_contact_phone
from app.core.enums import OrderStatus, PaymentMethod, PaymentStatus, Role

Money = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]
Name = Annotated[str, Field(min_length=1, max_length=120)]
T = TypeVar("T")


class Schema(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


class Error(Schema):
    code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class Page[T](Schema):
    items: list[T]
    total: int
    page: int
    page_size: int


class Record(Schema):
    id: str
    version: int
    created_at: datetime


class Version(Schema):
    version: int = Field(ge=1)


class Action(Version):
    reason: str = Field(default="", max_length=1000)


class OK(Schema):
    ok: bool = True


class Health(Schema):
    status: str


class CSRF(Schema):
    csrf_token: str


class Login(Schema):
    login: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=128)


class PasswordChange(Schema):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=12, max_length=128)


class UserOut(Record):
    name: str
    phone: str | None
    login: str | None
    role: Role
    active: bool
    marketing_consent: bool
    bonus_balance: int
    telegram_linked: bool = False
    telegram_username: str | None = None


class CustomerPatch(Version):
    name: Name
    phone: str | None = Field(default=None, pattern=r"^\+998\d{9}$")
    marketing_consent: bool = False


class EmployeeCreate(Schema):
    name: Name
    login: str = Field(pattern=r"^[a-zA-Z0-9_.-]{3,80}$")
    password: str = Field(min_length=12, max_length=128)
    role: Literal["ADMIN", "OPERATOR", "BARISTA", "WAITER"]
    branch_ids: list[str] = Field(default_factory=list, max_length=100)


class EmployeePatch(Version):
    name: Name
    role: Literal["ADMIN", "OPERATOR", "BARISTA", "WAITER"]
    branch_ids: list[str] = Field(default_factory=list, max_length=100)


class CategoryIn(Schema):
    name: Name
    sort_order: int = 0
    active: bool = True


class CategoryPatch(CategoryIn, Version):
    pass


class CategoryOut(CategoryIn, Record):
    pass


class VariantIn(Schema):
    size: Literal["S", "M", "L"]
    price: Annotated[int, Field(strict=True, gt=0, le=1_000_000_000)]


class ProductIn(Schema):
    category_id: str
    name: Name
    description: str = Field(default="", max_length=4000)
    sort_order: int = 0
    active: bool = True
    menu_visible: bool = True
    price_min: Annotated[int, Field(strict=True, gt=0, le=1_000_000_000)] | None = None
    price_max: Annotated[int, Field(strict=True, gt=0, le=1_000_000_000)] | None = None
    temperatures: list[Literal["HOT", "COLD"]] = Field(default=["HOT", "COLD"], min_length=1, max_length=2)
    sugar_levels: list[Annotated[int, Field(ge=0, le=5)]] = Field(default=[0, 1, 2, 3], min_length=1, max_length=6)
    flavors: list[Annotated[str, Field(min_length=1, max_length=80)]] = Field(default=["Klassik"], min_length=1, max_length=20)
    variants: list[VariantIn] = Field(min_length=0, max_length=4)

    @model_validator(mode="after")
    def unique_sizes(self) -> "ProductIn":
        if self.active and not self.variants:
            raise ValueError("Active products require a confirmed price")
        if (self.price_min is None) != (self.price_max is None):
            raise ValueError("Both price_min and price_max are required")
        if self.price_min is not None and self.price_max is not None and self.price_min > self.price_max:
            raise ValueError("price_min cannot exceed price_max")
        if len({v.size for v in self.variants}) != len(self.variants):
            raise ValueError("Sizes must be unique")
        return self


class ProductPatch(ProductIn, Version):
    pass


class ProductOut(ProductIn, Record):
    image_url: str | None = None


class OptionIn(Schema):
    name: Name
    kind: Literal["SYRUP", "TOPPING", "INGREDIENT"]
    price: Money
    product_ids: list[str] = Field(default_factory=list, max_length=1000)
    active: bool = True


class OptionPatch(OptionIn, Version):
    pass


class OptionOut(OptionIn, Record):
    pass


class BranchIn(Schema):
    name: Name
    address: str = Field(min_length=1, max_length=500)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    phone: str = Field(default="", max_length=24)
    opens_at: str = Field(default="08:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    closes_at: str = Field(default="23:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    delivery_radius_km: float = Field(default=8, gt=0, le=100, allow_inf_nan=False)
    delivery_fee: Money = 0
    minimum_order: Money = 0
    active: bool = True


class BranchPatch(BranchIn, Version):
    pass


class BranchOut(BranchIn, Record):
    @field_validator("delivery_fee", mode="before")
    @classmethod
    def free_delivery(cls, _value: Any) -> int:
        return 0


class AvailabilityIn(Schema):
    available: bool


class AddressIn(Schema):
    label: str = Field(default="Manzil", min_length=1, max_length=80)
    address: str = Field(default="", max_length=500)
    latitude: float | None = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    longitude: float | None = Field(default=None, ge=-180, le=180, allow_inf_nan=False)
    landmark: str = Field(default="", max_length=200)
    entrance: str = Field(default="", max_length=30)
    apartment: str = Field(default="", max_length=30)
    instructions: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def valid_location(self) -> "AddressIn":
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("Both latitude and longitude are required")
        if not self.address.strip() and self.latitude is None:
            raise ValueError("Address or GPS is required")
        return self


class AddressOut(AddressIn, Record):
    pass


class CartItemIn(Schema):
    flavor: str = Field(default="Klassik", min_length=1, max_length=80)
    product_id: str
    size: Literal["S", "M", "L"]
    temperature: Literal["HOT", "COLD"] = "HOT"
    sugar: int = Field(default=0, ge=0, le=5)
    option_ids: list[str] = Field(default_factory=list, max_length=20)
    quantity: int = Field(default=1, ge=1, le=99)

    @model_validator(mode="after")
    def unique_options(self) -> "CartItemIn":
        if len(set(self.option_ids)) != len(self.option_ids):
            raise ValueError("Options must be unique")
        return self


class CartItemPatch(CartItemIn, Version):
    pass


class CartItemOut(CartItemIn, Record):
    pass


class CartOut(Record):
    items: list[CartItemOut]


class Checkout(Schema):
    customer_id: str | None = None
    branch_id: str
    fulfillment: Literal["DELIVERY", "PICKUP"]
    payment_method: PaymentMethod
    items: list[CartItemIn] = Field(min_length=1, max_length=50)
    address: AddressIn | None = None
    promo_code: str | None = Field(default=None, max_length=40)
    bonus_spend: Money = 0
    expected_total: Money | None = None
    notes: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def delivery_address(self) -> "Checkout":
        if self.fulfillment == "DELIVERY" and self.address is None:
            raise ValueError("Delivery requires address or GPS")
        return self


class PricedItem(Schema):
    flavor: str = "Klassik"
    product_id: str
    name: str
    size: str
    temperature: str
    sugar: int
    options: list[dict[str, Any]]
    quantity: int
    unit_price: int


class Quote(Schema):
    order_surcharge: int = 10000
    items: list[PricedItem]
    subtotal: int
    delivery_fee: int
    discount: int
    bonus_spent: int
    total: int
    straight_line_km: float | None = None


class OrderPatch(Version):
    notes: str = Field(max_length=1000)
    estimated_minutes: int = Field(default=15, ge=1, le=240)


class OrderItemOut(Schema):
    id: str
    product_id: str
    snapshot: dict[str, Any]
    quantity: int
    unit_price: int | None


class OrderOut(Record):
    order_surcharge: int | None = 0
    number: str
    customer_id: str | None
    branch_id: str
    status: OrderStatus
    fulfillment: Literal["DELIVERY", "PICKUP"]
    address_snapshot: dict[str, Any] | None
    subtotal: int | None
    delivery_fee: int | None
    discount: int | None
    bonus_spent: int | None
    total: int | None
    notes: str
    estimated_minutes: int
    payment_id: str | None
    payment_status: PaymentStatus | None
    items: list[OrderItemOut]


class HistoryOut(Record):
    actor_id: str
    status: OrderStatus
    reason: str


class PaymentOut(Record):
    order_id: str
    method: PaymentMethod
    status: PaymentStatus
    amount: int
    destination_snapshot: dict[str, Any]
    verifier_id: str | None
    paid_at: datetime | None
    refunded_at: datetime | None
    reason: str


class PaymentAction(Action):
    amount: Annotated[int, Field(strict=True, gt=0)]


class ReceiptOut(Record):
    payment_id: str
    content_type: str
    size: int
    status: PaymentStatus
    reason: str
    verifier_id: str | None
    verified_at: datetime | None
    ocr: dict[str, Any]


class PaymentSettingPatch(Version):
    recipient: str = Field(min_length=1, max_length=120)
    card_number: str = Field(default="", pattern=r"^(\d{16}|)$")
    active: bool


class PaymentSettingOut(Record):
    method: PaymentMethod
    recipient: str
    card_number: str
    qr_url: str | None = None
    active: bool


class PromoIn(Schema):
    code: str = Field(pattern=r"^[A-Z0-9_-]{3,40}$")
    kind: Literal["FIXED", "PERCENT"]
    value: Annotated[int, Field(strict=True, gt=0, le=1_000_000_000)]
    minimum_order: Money = 0
    usage_limit: int = Field(default=100, gt=0)
    per_customer_limit: int = Field(default=1, gt=0)
    expires_at: datetime
    active: bool = True

    @model_validator(mode="after")
    def valid_promo(self) -> "PromoIn":
        if self.kind == "PERCENT" and self.value > 100:
            raise ValueError("Percent must be <=100")
        if self.expires_at.tzinfo is None:
            raise ValueError("Timezone is required")
        return self


class PromoPatch(PromoIn, Version):
    pass


class PromoOut(PromoIn, Record):
    uses: int


class BonusOut(Record):
    user_id: str
    order_id: str | None
    amount: int
    reason: str


class ReferralOut(Record):
    referrer_id: str
    customer_id: str
    rewarded: bool


class ReviewIn(Schema):
    order_id: str
    rating: int = Field(ge=1, le=5)
    text: str = Field(default="", max_length=2000)


class ReviewOut(ReviewIn, Record):
    user_id: str


class CampaignIn(Schema):
    name: Name
    text: str = Field(min_length=1, max_length=4000)


class CampaignOut(CampaignIn, Record):
    sent_at: datetime | None


class SupportIn(Schema):
    text: str = Field(min_length=1, max_length=4000)


class Reply(SupportIn, Version):
    pass


class SupportOut(SupportIn, Record):
    user_id: str
    replies: list[dict[str, Any]]
    closed: bool


class SettingsPatch(Version):
    bonus_percent: int = Field(ge=0, le=20)
    referral_reward: Money
    contact_phone: str = Field(default=DEFAULT_CONTACT_PHONE, max_length=16, pattern=r"^\+[1-9][0-9]{7,14}$")

    @field_validator("contact_phone", mode="before")
    @classmethod
    def international_contact_phone(cls, value: str) -> str:
        return normalize_contact_phone(value)


class SettingsOut(SettingsPatch):
    id: str
    contact_phone: str


class AuditOut(Record):
    actor_id: str
    action: str
    resource_id: str
    details: dict[str, Any]


class Summary(Schema):
    orders: int
    collected_revenue: int
    refunded: int
    unpaid: int
    paid_orders: int = 0
    average_order_value: int = 0
    active_customers: int = 0
    discount_total: int = 0
    bonus_spent_total: int = 0
    order_surcharge_total: int = 0
    order_status_counts: dict[str, int] = Field(default_factory=dict)
    payment_method_revenue: dict[str, int] = Field(default_factory=dict)


class Metric(Schema):
    key: str
    orders: int
    revenue: int
    quantity: int | None = None


class NearbyBranch(Schema):
    branch: BranchOut
    straight_line_km: float
    google_maps_url: str
    yandex_maps_url: str
