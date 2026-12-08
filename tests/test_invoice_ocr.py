from stockmesh.ingestion.invoice_ocr import (
    parse_invoice_text,
    validate_invoice_line,
)


def test_invoice_parser_extracts_hints_and_always_requires_review():
    result = parse_invoice_text(
        [
            {"text": "Invoice No: INV-2026-18", "confidence": 0.99},
            {"text": "Date: 2026-05-15", "confidence": 0.96},
            {
                "text": "Amul Milk 500ml 2 pack 30.00 60.00",
                "confidence": 0.91,
            },
        ]
    )

    assert result["invoice_number"] == "INV-2026-18"
    assert result["invoice_date_text"] == "2026-05-15"
    assert result["requires_manual_review"] is True
    assert result["lines"][0]["quantity"] == 2


def test_invoice_line_validation_standardizes_units_and_flags_totals():
    valid = validate_invoice_line(
        {
            "description": "Amul Taaza Milk 500ml",
            "quantity": 2,
            "unit": "packs",
            "unit_cost": 32.0,
            "line_total": 64.0,
            "ocr_confidence": 0.95,
        }
    )
    invalid = validate_invoice_line(
        {
            "description": "Amul Taaza Milk 500ml",
            "quantity": 2,
            "unit": "packs",
            "unit_cost": 32.0,
            "line_total": 60.0,
            "ocr_confidence": 0.8,
        }
    )

    assert valid["normalized_unit"] == "pack"
    assert valid["validation_status"] == "valid"
    assert invalid["validation_status"] == "needs_review"
    assert "line_total_mismatch" in invalid["validation_issues"]
