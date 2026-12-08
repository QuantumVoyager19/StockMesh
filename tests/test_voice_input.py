from stockmesh.ingestion.voice import parse_inventory_transcript


def test_voice_parser_returns_hinglish_stock_count_for_confirmation():
    command = parse_inventory_transcript(
        "Mere paas Amul milk ke bees packet bache hain."
    )

    assert command["status"] == "ready_for_confirmation"
    assert command["product_name"] == "Amul milk"
    assert command["quantity"] == 20
    assert command["unit"] == "pack"
    assert command["operation"] == "set_current_stock"
    assert command["requires_confirmation"] is True


def test_voice_parser_leaves_ambiguous_operation_for_manual_clarification():
    command = parse_inventory_transcript("20 packs of rice")

    assert command["status"] == "needs_clarification"
    assert command["operation"] is None
    assert "operation" in command["missing_fields"]


def test_voice_parser_excludes_stock_context_from_product_name():
    command = parse_inventory_transcript(
        "I have 20 packs of mammal milk in stock today."
    )

    assert command["status"] == "ready_for_confirmation"
    assert command["product_name"] == "mammal milk"
    assert command["quantity"] == 20
    assert command["unit"] == "pack"
    assert command["operation"] == "set_current_stock"
    assert command["requires_confirmation"] is True


def test_voice_parser_supports_devanagari_and_purchase_actions():
    command = parse_inventory_transcript(
        "\u092e\u0948\u0902 \u0928\u0947 5 \u092a\u0948\u0915\u0947\u091f "
        "\u091a\u093e\u0935\u0932 \u0916\u0930\u0940\u0926\u093e"
    )

    assert command["operation"] == "purchase"
    assert command["quantity"] == 5
    assert command["product_name"] == "\u091a\u093e\u0935\u0932"

