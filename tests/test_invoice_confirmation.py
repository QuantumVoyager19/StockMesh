import pytest

from stockmesh.api.schemas import ConfirmInvoiceLine
from stockmesh.services.invoice_import import confirm_invoice, save_invoice_scan
from stockmesh.services.inventory import IdempotencyConflict

from test_inventory_service import make_database


def test_invoice_confirmation_receives_stock_once_after_manual_mapping(tmp_path):
    database = make_database(tmp_path)
    scan = save_invoice_scan(
        database,
        1,
        "a" * 64,
        {
            "invoice_number": "INV-001",
            "lines": [{"description": "Uncertain OCR result"}],
            "requires_manual_review": True,
        },
    )
    line = ConfirmInvoiceLine(
        shop_product_id=11,
        quantity="2",
        unit="pack",
        unit_cost="5",
    )

    result = confirm_invoice(database, 1, scan["invoice_import_id"], [line])

    assert result["status"] == "confirmed"
    assert result["received_lines"][0]["quantity_received"] == 2
    with database.connection() as connection:
        inventory = database.execute(
            connection,
            "SELECT current_stock FROM inventory WHERE shop_product_id = 11",
        ).fetchone()
        purchase = database.execute(
            connection,
            "SELECT status, unit_cost, quantity_received FROM incoming_purchases "
            "WHERE purchase_id = ?",
            (result["received_lines"][0]["purchase_id"],),
        ).fetchone()
    assert inventory["current_stock"] == 12
    assert purchase["status"] == "received"
    assert purchase["unit_cost"] == 5
    assert purchase["quantity_received"] == 2
    with pytest.raises(IdempotencyConflict):
        confirm_invoice(database, 1, scan["invoice_import_id"], [line])


def test_invoice_scans_reject_duplicate_file_and_invoice_number(tmp_path):
    database = make_database(tmp_path)
    extracted = {"invoice_number": "INV-DUP-1", "lines": []}
    save_invoice_scan(database, 1, "a" * 64, extracted)

    with pytest.raises(IdempotencyConflict, match="already been scanned"):
        save_invoice_scan(database, 1, "a" * 64, extracted)
    with pytest.raises(IdempotencyConflict, match="already been imported"):
        save_invoice_scan(database, 1, "b" * 64, extracted)
