from app.modules.ocr import extract, parse_text


def test_ocr_hints_never_confirm_and_warn_amount_mismatch():
    hints = parse_text("Amount: 25 000.00 UZS Date 01.12.2026 Transaction ID: ABC123456", 89.3, 30000)
    assert hints["amount"] == 25000
    assert hints["reference"] == "ABC123456"
    assert hints["date"] == "01.12.2026"
    assert "AMOUNT_MISMATCH" in hints["warnings"]
    assert hints["automatic_approval"] is False


def test_missing_ocr_amount_and_low_confidence_are_explicit():
    hints = parse_text("Unreadable receipt", 20, 25000)
    assert hints["amount"] is None
    assert "AMOUNT_NOT_FOUND" in hints["warnings"] and "LOW_CONFIDENCE" in hints["warnings"]


async def test_pdf_ocr_explicitly_unavailable_without_renderer():
    result = await extract(b"%PDF-", "application/pdf", 25000)
    assert result["status"] == "UNAVAILABLE" and result["automatic_approval"] is False
