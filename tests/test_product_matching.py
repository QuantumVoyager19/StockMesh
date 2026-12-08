from decimal import Decimal

from stockmesh.catalog.matching import ProductCandidate, match_product


CATALOGUE = [
    ProductCandidate(
        canonical_product_id=1001,
        standard_name="Amul Taaza Milk 500 ml",
        brand="Amul",
        variant="Taaza Milk",
        package_size=Decimal("500"),
        package_unit="ml",
        barcode="89000001001",
    ),
    ProductCandidate(
        canonical_product_id=1002,
        standard_name="Amul Gold Milk 500 ml",
        brand="Amul",
        variant="Gold Milk",
        package_size=Decimal("500"),
        package_unit="ml",
        barcode="89000001002",
    ),
]


def test_brand_variant_and_package_size_prevent_unsafe_merge():
    result = match_product("Amul Gold Milk 500 ml", CATALOGUE)

    assert result.status == "matched"
    assert result.canonical_product_id == 1002
    assert result.method == "exact_normalized"


def test_ambiguous_name_requires_manual_confirmation():
    result = match_product("Amul Milk 500 ml", CATALOGUE)

    assert result.status == "manual_review"
    assert result.canonical_product_id is None
    assert set(result.candidate_ids) == {1001, 1002}


def test_fuzzy_spelling_variation_returns_confidence():
    result = match_product("Amul Taazaa Milk 500ml", CATALOGUE)

    assert result.status == "matched"
    assert result.canonical_product_id == 1001
    assert result.method == "rapidfuzz"
    assert 0.88 <= result.confidence <= 1


def test_barcode_and_alias_have_priority_over_name_guessing():
    barcode_result = match_product("Unknown name", CATALOGUE, barcode="89000001002")
    alias_result = match_product(
        "Amul Special 500 ml",
        CATALOGUE,
        aliases={"Amul Special 500 ml": 1001},
    )

    assert barcode_result.canonical_product_id == 1002
    assert barcode_result.method == "barcode"
    assert alias_result.canonical_product_id == 1001
    assert alias_result.method == "alias"
