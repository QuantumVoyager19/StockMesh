CREATE UNIQUE INDEX IF NOT EXISTS ux_invoice_shop_number
    ON invoice_imports(shop_id, invoice_number)
    WHERE invoice_number IS NOT NULL AND invoice_number <> '';
