"""Optional OCR hints only. These results can never approve a payment."""
import asyncio
import io
import re
import shutil
from typing import Any

from app.core.config import settings


def parse_text(text: str, confidence: float, expected_amount: int) -> dict[str, Any]:
    result: dict[str, Any] = {"status": "EXTRACTED", "automatic_approval": False, "confidence": round(confidence, 2), "amount": None, "date": None, "reference": None, "warnings": [], "errors": []}
    amount = re.search(r"(?:summa|amount|jami|итого|сумма)\s*[:\-]?\s*(\d[\d ,.]{0,20})", text, re.IGNORECASE)
    if amount:
        value = amount[1].strip().replace(" ", "")
        if re.search(r"[.,]\d{2}$", value):
            units, fraction = value[:-3], value[-2:]
            if fraction != "00":
                result["warnings"].append("FRACTIONAL_AMOUNT")
            value = units
        digits = re.sub(r"[^0-9]", "", value)
        if digits:
            result["amount"] = int(digits)
            if result["amount"] != expected_amount:
                result["warnings"].append("AMOUNT_MISMATCH")
    if result["amount"] is None:
        result["warnings"].append("AMOUNT_NOT_FOUND")
    stamp = re.search(r"\b(\d{2}[./-]\d{2}[./-]\d{4}|\d{4}-\d{2}-\d{2})\b", text)
    if stamp:
        result["date"] = stamp[1]
    reference = re.search(r"(?:reference|transaction(?:\s*id)?|tranzaksiya|операция|чек)\s*[:#\-]?\s*([A-Za-z0-9_-]{6,64})", text, re.IGNORECASE)
    if reference:
        result["reference"] = reference[1].upper()
    if confidence < 70:
        result["warnings"].append("LOW_CONFIDENCE")
    return result


def _extract(data: bytes, content_type: str, expected: int) -> dict[str, Any]:
    unavailable = {"status": "UNAVAILABLE", "automatic_approval": False, "errors": ["TESSERACT_NOT_AVAILABLE"]}
    command = settings().tesseract_cmd or shutil.which("tesseract")
    if not command or content_type == "application/pdf":
        return {**unavailable, "errors": ["PDF_OCR_NOT_ENABLED"]} if content_type == "application/pdf" else unavailable
    try:
        import pytesseract
        from PIL import Image
        pytesseract.pytesseract.tesseract_cmd = command
        with Image.open(io.BytesIO(data)) as image:
            output = pytesseract.image_to_data(image, output_type=pytesseract.Output.DICT, timeout=5)
        words = [word for word in output["text"] if word.strip()]
        confidences = [float(value) for value in output["conf"] if float(value) >= 0]
        return parse_text(" ".join(words), sum(confidences)/len(confidences) if confidences else 0, expected)
    except ImportError:
        return {**unavailable, "errors": ["PYTESSERACT_NOT_INSTALLED"]}
    except Exception as exc:
        return {"status": "ERROR", "automatic_approval": False, "errors": [type(exc).__name__]}


async def extract(data: bytes, content_type: str, expected_amount: int) -> dict[str, Any]:
    return await asyncio.to_thread(_extract, data, content_type, expected_amount)
