import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from io import BytesIO

import numpy as np

from stockmesh.preprocessing.units import normalize_unit


MAX_INVOICE_BYTES = 20 * 1024 * 1024
ALLOWED_INVOICE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".pdf"}


class OCRUnavailable(RuntimeError):
    pass


class InvoiceScanError(ValueError):
    pass


@lru_cache(maxsize=1)
def _ocr_engine():
    try:
        from paddleocr import PaddleOCR
    except ImportError as error:
        raise OCRUnavailable(
            "Invoice scanning is optional; install the 'ocr' extra and its "
            "PaddlePaddle runtime to enable it."
        ) from error
    return PaddleOCR(use_angle_cls=True, lang="en", show_log=False)


def parse_invoice_text(lines: list[dict]) -> dict:
    """Extract conservative invoice hints; every result still requires review."""
    texts = [str(line["text"]).strip() for line in lines if line.get("text")]
    joined = "\n".join(texts)
    invoice_match = re.search(
        r"\b(?:invoice|bill)\s*(?:no\.?|number|#)\s*[:#-]?\s*([A-Z0-9][A-Z0-9/-]*)",
        joined,
        re.IGNORECASE,
    )
    date_match = re.search(
        r"\b(?:invoice\s*)?date\s*[:#-]?\s*"
        r"(\d{1,4}[/-]\d{1,2}[/-]\d{1,4})",
        joined,
        re.IGNORECASE,
    )
    supplier_name = next(
        (
            text
            for text in texts
            if not re.search(
                r"\b(invoice|bill|date|total|amount|gst|tax|phone|mobile|"
                r"address|quantity|qty|description|subtotal)\b",
                text,
                re.IGNORECASE,
            )
            and not re.fullmatch(r"[\d\s.,/-]+", text)
            and len(re.findall(r"\d+(?:\.\d+)?", text)) < 2
        ),
        None,
    )
    item_pattern = re.compile(
        r"^(?P<description>.+?)\s+(?P<quantity>\d+(?:\.\d+)?)"
        r"(?:\s+(?P<unit>[A-Za-z]+))?\s+"
        r"(?:₹|Rs\.?\s*)?(?P<unit_cost>\d[\d,]*(?:\.\d{1,2})?)"
        r"\s+(?:₹|Rs\.?\s*)?(?P<line_total>\d[\d,]*(?:\.\d{1,2})?)$",
        re.IGNORECASE,
    )
    items = []
    for line in lines:
        text = str(line.get("text", "")).strip()
        match = item_pattern.match(text)
        if match:
            values = match.groupdict()
            items.append(
                {
                    "description": values["description"].strip(),
                    "quantity": float(values["quantity"]),
                    "unit": values["unit"],
                    "unit_cost": float(values["unit_cost"].replace(",", "")),
                    "line_total": float(values["line_total"].replace(",", "")),
                    "ocr_confidence": float(line.get("confidence", 0)),
                }
            )
    confidences = [float(line.get("confidence", 0)) for line in lines]
    return {
        "invoice_number": invoice_match.group(1) if invoice_match else None,
        "invoice_date_text": date_match.group(1) if date_match else None,
        "supplier_name": supplier_name,
        "lines": items,
        "text_lines": texts,
        "average_ocr_confidence": (
            sum(confidences) / len(confidences) if confidences else 0.0
        ),
        "requires_manual_review": True,
    }


def validate_invoice_line(line: dict) -> dict:
    """Normalize OCR units and flag inconsistent values without auto-accepting them."""
    issues = []
    normalized_unit = None
    unit = line.get("unit")
    if not unit:
        issues.append("unit_not_detected")
    else:
        try:
            normalized_unit = normalize_unit(unit)
        except ValueError:
            issues.append("unsupported_unit")

    try:
        quantity = Decimal(str(line["quantity"]))
        unit_cost = Decimal(str(line["unit_cost"]))
        line_total = Decimal(str(line["line_total"]))
        if not all(value.is_finite() and value > 0 for value in (quantity, unit_cost)):
            issues.append("quantity_or_unit_cost_invalid")
        if not line_total.is_finite() or line_total < 0:
            issues.append("line_total_invalid")
        elif quantity.is_finite() and unit_cost.is_finite():
            tolerance = max(Decimal("0.02"), line_total * Decimal("0.01"))
            if abs(quantity * unit_cost - line_total) > tolerance:
                issues.append("line_total_mismatch")
    except (KeyError, InvalidOperation, TypeError, ValueError):
        issues.append("unreadable_amount")

    return {
        **line,
        "normalized_unit": normalized_unit,
        "validation_status": "valid" if not issues else "needs_review",
        "validation_issues": issues,
    }


def _flatten_ocr_result(result) -> list[dict]:
    extracted = []

    def visit(value):
        if isinstance(value, (list, tuple)):
            if (
                len(value) == 2
                and isinstance(value[1], (list, tuple))
                and len(value[1]) >= 2
                and isinstance(value[1][0], str)
            ):
                extracted.append(
                    {"text": value[1][0], "confidence": float(value[1][1])}
                )
                return
            for item in value:
                visit(item)

    visit(result)
    return extracted


def extract_invoice(content: bytes, filename: str) -> dict:
    extension = ("." + filename.rsplit(".", 1)[-1]).casefold() if "." in filename else ""
    if extension not in ALLOWED_INVOICE_EXTENSIONS:
        raise InvoiceScanError("Upload a PNG, JPEG, TIFF, or PDF invoice")
    if not content:
        raise InvoiceScanError("Invoice file is empty")
    if len(content) > MAX_INVOICE_BYTES:
        raise InvoiceScanError("Invoice file exceeds the 20 MB limit")

    try:
        from PIL import Image
    except ImportError as error:
        raise OCRUnavailable(
            "Invoice image support is optional; install the 'ocr' extra."
        ) from error

    if extension == ".pdf":
        try:
            import fitz
        except ImportError as error:
            raise OCRUnavailable(
                "PDF invoice support is optional; install the 'ocr' extra."
            ) from error
        try:
            document = fitz.open(stream=content, filetype="pdf")
        except (fitz.FileDataError, ValueError) as error:
            raise InvoiceScanError("The uploaded PDF could not be decoded") from error
        if len(document) == 0:
            raise InvoiceScanError("The PDF contains no pages")
        images = []
        for page in document[:5]:
            if page.rect.width * page.rect.height * 4 > 40_000_000:
                document.close()
                raise InvoiceScanError("An invoice page is too large to safely scan")
            pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
            image = Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
            images.append(np.asarray(image))
        document.close()
    else:
        try:
            image = Image.open(BytesIO(content))
            if image.width * image.height > 40_000_000:
                raise InvoiceScanError("The uploaded image is too large to safely scan")
            image = image.convert("RGB")
        except (OSError, ValueError, Image.DecompressionBombError) as error:
            if isinstance(error, InvoiceScanError):
                raise
            raise InvoiceScanError("The uploaded image could not be decoded") from error
        images = [np.asarray(image)]

    engine = _ocr_engine()
    recognized = []
    for image in images:
        recognized.extend(_flatten_ocr_result(engine.ocr(image, cls=True)))
    extracted = parse_invoice_text(recognized)
    extracted["lines"] = [
        validate_invoice_line(line) for line in extracted["lines"]
    ]
    return extracted
