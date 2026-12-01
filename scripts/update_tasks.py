"""Render the original scope and final acceptance checklist into the single task tracker.

Statuses are deliberately conservative: implemented does not imply live verification.
"""
import json
from pathlib import Path

SOURCES = {
    "BE-ENV-001": ".env, .venv, .python313, .postgres, scripts/start-db.ps1",
    "BE-CONTRACT-001": "app/api.py, app/modules/schemas.py, openapi.json; tests/test_contract.py; live /openapi.json",
    "BE-DB-001": "app/db/models.py, migrations/; tests/test_migrations.py, test_finance_files_bot.py",
    "BE-AUTH-001": "app/core/security.py, modules/auth.py, cli.py; tests/test_auth_catalog.py; live acceptance",
    "BE-CAT-001": "app/modules/catalog.py; tests/test_auth_catalog.py; live acceptance",
    "BE-CART-001": "app/modules/customers.py, orders.py; tests/test_orders.py, test_finance_files_bot.py, test_bot_transport.py",
    "BE-GEO-001": "app/modules/catalog.py, orders.py, schemas.py; tests/test_orders.py, test_bot_transport.py; live acceptance",
    "BE-ORD-001": "app/modules/orders.py; tests/test_orders.py, test_finance_files_bot.py; live acceptance",
    "BE-PAY-001": "app/modules/payments.py; tests/test_orders.py, test_finance_files_bot.py; synthetic live HTTP acceptance",
    "BE-RECEIPT-001": "app/modules/files.py, payments.py; tests/test_finance_files_bot.py, test_bot_transport.py; live acceptance",
    "BE-OCR-001": "app/modules/ocr.py; tests/test_ocr.py; local Tesseract missing, PDF renderer absent",
    "BE-BOT-001": "app/bot/; tests/test_bot_transport.py (mock Telegram transport, real PostgreSQL); live token missing",
    "BE-STAFF-001": "app/api.py, modules/admin.py, orders.py; tests/test_auth_catalog.py, test_orders.py; live role acceptance",
    "BE-NTF-001": "app/bot/worker.py, modules/orders.py; test_notifications_retry_without_order_corruption (mock network, real DB)",
    "BE-MKT-001": "app/modules/admin.py, customers.py, orders.py, payments.py; tests/test_finance_files_bot.py",
    "BE-RPT-001": "app/modules/reports.py; tests/test_finance_files_bot.py; live acceptance",
    "BE-SEC-001": "core/, role/object checks, private files, append-only triggers, runtime DB role; tests and dependency audit",
    "BE-QA-001": "tests/; final command evidence below",
    "BE-DEP-001": "Dockerfile, compose.yaml, scripts/, README.md; Docker executable missing",
}

PENDING_REPORTS = {"Order counts by status", "Average order value", "Bestselling products", "Active customers", "Payment method statistics", "Discount and bonus statistics"}


def status(task: str, requirement: str) -> str:
    if task == "BE-OCR-001":
        return "BLOCKED" if "Install Tesseract" in requirement else "PARTIAL"
    if task == "BE-RPT-001" and requirement in PENDING_REPORTS:
        return "PARTIAL" if requirement == "Bestselling products" else "PENDING"
    if task == "BE-DEP-001" and "Docker" in requirement:
        return "PARTIAL"
    if task == "BE-BOT-001":
        return "PARTIAL"  # Local transport tests do not replace a real Telegram smoke test.
    if task == "BE-NTF-001":
        return "PARTIAL"  # Real DB queue tested, Telegram network simulated.
    return "IMPLEMENTED"


def render_requirements(lines, task: str, value, path=""):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"task_id", "priority", "framework", "mode"}:
                continue
            render_requirements(lines, task, child, path+"."+key if path else key)
    elif isinstance(value, list):
        for child in value:
            if isinstance(child, (dict, list)):
                render_requirements(lines, task, child, path)
            else:
                lines.append(f"- **{status(task, str(child))}** `{path}` — {child}")
    elif isinstance(value, str) and path not in {"output.contract_file", "output.version", "output.api_base_url", "output.live_openapi_url", "output.swagger_url"}:
        lines.append(f"- **{status(task, value)}** `{path}` — {value}")


def main():
    scope = json.loads(Path("requirements.scope.json").read_text(encoding="utf-8"))
    lines = ["# COFFEEUP backend task tracker", "", "Only backend files were created/modified. All financial live-HTTP fixtures are explicitly synthetic; no bank transfer or external Telegram message was performed.", "", "## Current acceptance", "", "- API_READY: 127.0.0.1:8000; /health, /ready and /openapi.json returned HTTP 200.", "- PostgreSQL 18.7 on loopback 55432; separate development/test databases. API uses restricted coffeeup_app role.", "- OpenAPI 1.0.0: 75 paths, 100 operations. No exposed endpoint intentionally returns placeholder data.", "- Development staff/customer passwords: .local/credentials.json, Git ignored, Windows ACL restricted. Do not copy into this tracker.", "- Real HTTP acceptance: 8 groups passed; .local/live-acceptance.json (private evidence, no credentials).", "- Live Telegram: BLOCKED, BOT_TOKEN missing. Local Tesseract: BLOCKED. Docker build/run: BLOCKED, Docker missing.", "- Full original scope is PARTIAL. Individual requirements below are not marked VERIFIED merely because source exists.", "", "## Verification evidence", "", "FINAL_CHECKS_PENDING", "", "## Explicit unfinished items", "", "- Real Telegram polling, file download/upload to Telegram and notification delivery need BOT_TOKEN; no live Telegram claim is made.", "- OCR parser and fallback exist; local Tesseract execution is unavailable. PDF OCR rendering is not implemented.", "- Docker/Compose source exists; no Docker build/run, production deploy, HTTPS or VPS verification occurred.", "- Reports currently provide paid/unpaid/refunded amounts, daily revenue, product allocated revenue, branches, ranges and CSV. Status counts, AOV, active-customer metrics, payment-method breakdown, discount/bonus totals and quantity-ranked bestsellers are not exposed.", "- Product constraints support per-product size, temperature, sugar and allowed addons. Cross-addon exclusion matrices are not implemented.", "- Branch hours use a daily interval; holiday schedules and road-distance routing are not implemented.", "- Bot checkout selection is in memory; cart/order state is persistent. GPS nearest-branch API exists; bot has branch selection rather than automatic nearest-branch reassignment.", "- Paid item composition edits are not accepted. Notes/ETA edits work. Refunds with already-spent rewards require manual reconciliation; no automatic negative bonus debt is created.", "- PDF validation is not full content disarm/antivirus. Notification delivery is at-least-once, with 8-attempt cap; no job-management UI/API was requested or supplied.", "- Backup/restore commands are documented but no production backup/restore drill occurred.", ""]
    groups = [("BE-ENV-001", scope["phase_00_environment"]), ("BE-CONTRACT-001", scope["phase_01_contract_first"]), ("BE-DB-001", scope["database"]), *scope["tasks"].items(), ("BE-SEC-001", scope["security"]), ("BE-QA-001", scope["testing"]), ("BE-DEP-001", scope["deployment"])]
    for task, content in groups:
        overall = "VERIFIED" if task == "BE-CONTRACT-001" else "PARTIAL"
        lines.extend([f"## {task} — {overall}", "", "Implementation/evidence: "+SOURCES.get(task, "Source and tests listed above"), ""])
        render_requirements(lines, task, content)
        lines.append("")
    final = scope.get("emergency_final_acceptance")
    if final:
        for group in final["execution_order"]:
            task = group["id"]
            lines.extend([f"## {task} — "+("PARTIAL" if task in {"FINAL-04", "FINAL-05"} else "VERIFIED" if task in {"FINAL-01", "FINAL-02", "FINAL-03"} else "IMPLEMENTED"), ""])
            for requirement in group["tasks"]:
                blocked = "BLOCKED" if "Start Telegram bot if" in requirement else "IMPLEMENTED"
                lines.append(f"- **{blocked}** {requirement}")
            lines.append("")
    checks = Path(".cache/final_checks.json")
    if checks.exists():
        evidence = json.loads(checks.read_text(encoding="utf-8"))
        lines = ["\n".join(f"- `{name}` — {result}" for name, result in evidence.items()) if line == "FINAL_CHECKS_PENDING" else line for line in lines]
    Path("TASKS.md").write_text("\n".join(lines).rstrip()+"\n", encoding="utf-8")


if __name__ == "__main__":
    main()
