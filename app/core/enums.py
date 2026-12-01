from enum import StrEnum


class Role(StrEnum):
    CUSTOMER = "CUSTOMER"
    ADMIN = "ADMIN"
    OPERATOR = "OPERATOR"
    BARISTA = "BARISTA"
    WAITER = "WAITER"


class OrderStatus(StrEnum):
    NEW = "NEW"
    ACCEPTED = "ACCEPTED"
    PREPARING = "PREPARING"
    READY = "READY"
    DELIVERING = "DELIVERING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class PaymentMethod(StrEnum):
    CASH = "CASH"
    CARD_TRANSFER = "CARD_TRANSFER"
    QR_TRANSFER = "QR_TRANSFER"


class PaymentStatus(StrEnum):
    UNPAID = "UNPAID"
    PENDING_VERIFICATION = "PENDING_VERIFICATION"
    PAID = "PAID"
    REJECTED = "REJECTED"
    REFUNDED = "REFUNDED"


class Fulfillment(StrEnum):
    DELIVERY = "DELIVERY"
    PICKUP = "PICKUP"
