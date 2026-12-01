"""Explicitly synthetic development acceptance against the running loopback API.

Requires `python -m app.cli seed-acceptance`. Never prints credentials or calls Telegram.
"""
import io
import json
import secrets
from pathlib import Path

import httpx
from PIL import Image, ImageDraw

from app.core.config import settings

BASE = "http://127.0.0.1:8000"
LABEL = "SYNTHETIC DEVELOPMENT ONLY - NO REAL FUNDS"


def image(label: str) -> bytes:
    output = io.BytesIO()
    picture = Image.new("RGB", (900, 180), "white")
    ImageDraw.Draw(picture).multiline_text((20, 20), LABEL+"\n"+label, fill="red", spacing=15)
    picture.save(output, "PNG")
    return output.getvalue()


def check(response: httpx.Response, status: int = 200):
    assert response.status_code == status, f"{response.request.method} {response.request.url.path}: {response.status_code} {response.text[:600]}"
    return response.json() if "application/json" in response.headers.get("content-type", "") else response


def main() -> None:
    assert settings().environment == "development", "Live synthetic acceptance is development-only"
    fixture = json.loads(Path(".local/credentials.json").read_text(encoding="utf-8"))
    assert fixture["environment"] == "development"
    accounts = {entry["role"]: entry for entry in fixture["accounts"]}
    clients = {}
    for role, account in accounts.items():
        client = httpx.Client(base_url=BASE, timeout=30)
        token = check(client.get("/api/v1/auth/csrf"))["csrf_token"]
        check(client.post("/api/v1/auth/login", json={"login": account["login"], "password": account["password"]}, headers={"X-CSRF-Token": token}))
        client.headers["X-CSRF-Token"] = check(client.get("/api/v1/auth/csrf"))["csrf_token"]
        clients[role] = client
    admin, operator, barista, customer = [clients[role] for role in ("ADMIN", "OPERATOR", "BARISTA", "CUSTOMER")]
    branch_id = accounts["OPERATOR"]["branch_id"]
    run = secrets.token_hex(5)
    report = {"environment": "development", "synthetic": True, "run": run, "checks": [], "orders": [], "manual_funds_received": False}

    def passed(name):
        report["checks"].append(name)
        print("PASS", name)

    passed("HTTP authentication and session-bound CSRF for all four roles")
    check(operator.post("/api/v1/categories", json={"name": "Forbidden"}), 403)
    check(admin.post("/api/v1/categories", json={"name": "Missing CSRF"}, headers={"X-CSRF-Token": ""}), 403)
    category = check(admin.post("/api/v1/categories", json={"name": "DEV acceptance "+run}))
    product_input = {"name": "DEV acceptance coffee "+run, "category_id": category["id"], "description": LABEL, "variants": [{"size": "M", "price": 22000}]}
    product = check(admin.post("/api/v1/products", json=product_input))
    product = check(admin.patch(f"/api/v1/products/{product['id']}", json={**product_input, "version": product["version"], "description": LABEL+" catalog CRUD verified"}))
    check(admin.post(f"/api/v1/products/{product['id']}/image?version={product['version']}", files={"file": ("development.png", image("CATALOG IMAGE"), "image/png")}))
    option = check(admin.post("/api/v1/product-options", json={"name": "DEV addon "+run, "kind": "SYRUP", "price": 1000, "product_ids": [product["id"]]}))
    temporary = check(admin.post("/api/v1/categories", json={"name": "DEV archive "+run}))
    check(admin.request("DELETE", f"/api/v1/categories/{temporary['id']}", json={"version": temporary["version"]}))
    passed("administrator catalog create/update/image/archive and role restrictions")
    branch = check(admin.get(f"/api/v1/branches/{branch_id}"))
    nearby = check(customer.get("/api/v1/geo/nearest", params={"latitude": branch["latitude"], "longitude": branch["longitude"]}))
    assert any(row["branch"]["id"] == branch_id for row in nearby)
    other = check(admin.post("/api/v1/branches", json={"name": "DEV unassigned "+run, "address": LABEL, "latitude": 41, "longitude": 69, "opens_at": "00:00", "closes_at": "00:00"}))
    check(operator.get("/api/v1/orders", params={"branch_id": other["id"]}), 403)
    passed("GPS nearest branch and operator branch isolation")
    original_settings = {row["method"]: row for row in check(admin.get("/api/v1/payment-settings"))}
    assert not any(row["active"] and not row["recipient"].startswith("DEVELOPMENT") for method, row in original_settings.items() if method != "CASH"), "Refusing to overwrite existing non-development payment destinations"
    baseline = check(admin.get("/api/v1/reports/summary"))
    expected_revenue = baseline["collected_revenue"]
    try:
        card = original_settings["CARD_TRANSFER"]
        check(admin.patch(f"/api/v1/payment-settings/{card['id']}", json={"version": card["version"], "recipient": "DEVELOPMENT ONLY NO REAL FUNDS", "card_number": "0000000000000000", "active": True}))
        qr = original_settings["QR_TRANSFER"]
        uploaded = check(admin.post(f"/api/v1/payment-settings/{qr['id']}/qr?version={qr['version']}", files={"file": ("dev-qr.png", image("QR UPLOAD TEST - NOT A PAYMENT CODE"), "image/png")}))
        check(admin.patch(f"/api/v1/payment-settings/{qr['id']}", json={"version": uploaded["version"], "recipient": "DEVELOPMENT ONLY NO REAL FUNDS", "card_number": "", "active": True}))
        check(admin.get(f"/api/v1/payment-settings/{qr['id']}/qr-file"))
        passed("card recipient and QR upload/configuration with synthetic destinations")

        def create(method, fulfillment, manual=False, suffix=""):
            data = {"branch_id": branch_id, "fulfillment": fulfillment, "payment_method": method, "notes": LABEL, "items": [{"product_id": product["id"], "size": "M", "temperature": "HOT", "sugar": 1, "quantity": 1, "option_ids": [option["id"]]}]}
            if fulfillment == "DELIVERY":
                data["address"] = {"address": "DEVELOPMENT MANUAL ADDRESS - NOT A DELIVERY", "landmark": "DEV landmark", "entrance": "DEV", "apartment": "DEV", "instructions": LABEL} if manual else {"address": "DEVELOPMENT GPS - NOT A DELIVERY", "latitude": branch["latitude"], "longitude": branch["longitude"]}
            quoted = check(customer.post("/api/v1/orders/quote", json=data))
            data["expected_total"] = quoted["total"]
            order = check(customer.post("/api/v1/orders", json=data, headers={"Idempotency-Key": "live-"+run+method+suffix}))
            report["orders"].append({"id": order["id"], "number": order["number"], "method": method, "fulfillment": fulfillment, "total": order["total"]})
            return order

        for method, fulfillment, manual in [("CASH", "DELIVERY", False), ("CARD_TRANSFER", "PICKUP", False), ("QR_TRANSFER", "DELIVERY", True)]:
            order = create(method, fulfillment, manual)
            oid, pid = order["id"], order["payment_id"]
            order = check(operator.post(f"/api/v1/orders/{oid}/accept", json={"version": order["version"]}))
            if method != "CASH":
                check(barista.post(f"/api/v1/orders/{oid}/start-preparation", json={"version": order["version"]}), 409)
                check(customer.post(f"/api/v1/payments/{pid}/receipts", files={"file": ("dev-receipt.png", image(method+" FIRST SUBMISSION "+run), "image/png")}))
                payment = check(operator.get(f"/api/v1/payments/{pid}"))
                rejected = check(operator.post(f"/api/v1/payments/{pid}/reject", json={"version": payment["version"], "amount": payment["amount"], "reason": LABEL+" rejection test"}, headers={"Idempotency-Key": "reject-"+run+method}))
                assert rejected["status"] == "REJECTED"
                receipt = check(customer.post(f"/api/v1/payments/{pid}/receipts", files={"file": ("dev-receipt.png", image(method+" RESUBMISSION "+run), "image/png")}))
                check(barista.get(f"/api/v1/receipts/{receipt['id']}/file"), 403)
                check(operator.get(f"/api/v1/receipts/{receipt['id']}/file"))
                payment = check(operator.get(f"/api/v1/payments/{pid}"))
                paid = check(operator.post(f"/api/v1/payments/{pid}/approve", json={"version": payment["version"], "amount": payment["amount"]}, headers={"Idempotency-Key": "approve-"+run+method}))
                assert paid["status"] == "PAID"
            for action in ("start-preparation", "mark-ready"):
                prepared = check(barista.post(f"/api/v1/orders/{oid}/{action}", json={"version": order["version"]}))
                assert prepared["address_snapshot"] is None and prepared["total"] is None and prepared["customer_id"] is None
                order = check(operator.get(f"/api/v1/orders/{oid}"))
            if method == "CASH":
                check(operator.post(f"/api/v1/orders/{oid}/complete", json={"version": order["version"]}), 409)
                payment = check(operator.get(f"/api/v1/payments/{pid}"))
                check(operator.post(f"/api/v1/payments/{pid}/confirm-cash", json={"version": payment["version"], "amount": payment["amount"]}, headers={"Idempotency-Key": "cash-"+run}))
            if fulfillment == "DELIVERY":
                order = check(operator.post(f"/api/v1/orders/{oid}/dispatch", json={"version": order["version"]}))
            order = check(operator.post(f"/api/v1/orders/{oid}/complete", json={"version": order["version"]}))
            assert order["status"] == "COMPLETED"
            expected_revenue += order["total"]
            passed(method+" "+fulfillment+" full order/payment/staff lifecycle")

        queued = create("CASH", "PICKUP", suffix="queue")
        pending = create("CARD_TRANSFER", "PICKUP", suffix="pending")
        check(customer.post(f"/api/v1/payments/{pending['payment_id']}/receipts", files={"file": ("dev-pending.png", image("PENDING SYNTHETIC RECEIPT "+run), "image/png")}))
        summary = check(admin.get("/api/v1/reports/summary"))
        assert summary["collected_revenue"] == expected_revenue
        assert summary["unpaid"] >= queued["total"]+pending["total"]
        csv = check(admin.get("/api/v1/reports/export"))
        assert "collected_revenue_uzs" in csv.text
        assert check(admin.get("/api/v1/reports/products"))
        passed("actual database collected revenue excludes unpaid/pending; CSV and product reports")
        report["summary"] = summary
        report["queue_order"] = queued["id"]
        report["pending_receipt_order"] = pending["id"]
    finally:
        current = {row["method"]: row for row in check(admin.get("/api/v1/payment-settings"))}
        for method in ("CARD_TRANSFER", "QR_TRANSFER"):
            original = original_settings[method]
            row = current[method]
            # Synthetic QR image remains referenced by immutable test orders; methods return to inactive.
            check(admin.patch(f"/api/v1/payment-settings/{row['id']}", json={"version": row["version"], "recipient": original["recipient"] or "DEVELOPMENT ONLY NO REAL FUNDS", "card_number": original["card_number"], "active": original["active"]}))
        for client in clients.values():
            client.close()
    report["status"] = "PASS"
    Path(".local/live-acceptance.json").write_text(json.dumps(report, indent=2)+"\n", encoding="utf-8")
    print("LIVE_ACCEPTANCE_PASS", len(report["checks"]), "groups. Private evidence: .local/live-acceptance.json")


if __name__ == "__main__":
    main()
