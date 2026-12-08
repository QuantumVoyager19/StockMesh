import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Sequence

from rapidfuzz import fuzz

from stockmesh.preprocessing.product_standardization import normalize_product_name
from stockmesh.preprocessing.units import convert_quantity, normalize_unit


_SIZE_PATTERN = re.compile(
    r"(?<!\w)(\d+(?:\.\d+)?)\s*"
    r"(kilograms?|kgs?|kg|grams?|gms?|g|millilit(?:er|re)s?|ml|"
    r"lit(?:er|re)s?|ltrs?|l|pieces?|pcs?|dozens?|doz|packs?|pkts?)\b",
    re.IGNORECASE,
)
_GENERIC_VARIANT_WORDS = {
    "milk", "rice", "atta", "wheat", "flour", "dal", "oil", "soap",
    "water", "tea", "egg", "eggs", "pack", "bathing", "bar",
}


@dataclass(frozen=True)
class ProductCandidate:
    canonical_product_id: int
    standard_name: str
    brand: str
    variant: str
    package_size: Decimal | float | int
    package_unit: str
    barcode: str | None = None


@dataclass(frozen=True)
class ProductMatch:
    status: str
    canonical_product_id: int | None
    standard_name: str | None
    confidence: float
    method: str
    candidate_ids: tuple[int, ...]
    reason: str


def _tokens(value: str) -> set[str]:
    return set(normalize_product_name(value).split())


def _parsed_size(name: str):
    match = _SIZE_PATTERN.search(name)
    if not match:
        return None
    amount, unit = match.groups()
    return Decimal(amount), normalize_unit(unit)


def _compatible(candidate: ProductCandidate, raw_name: str, all_candidates) -> bool:
    query_tokens = _tokens(raw_name)
    known_brands = {candidate_item.brand for candidate_item in all_candidates}
    detected_brands = [
        brand for brand in known_brands if _tokens(brand).issubset(query_tokens)
    ]
    if detected_brands and candidate.brand not in detected_brands:
        return False

    variant_keywords = set()
    for candidate_item in all_candidates:
        variant_keywords.update(
            _tokens(candidate_item.variant) - _GENERIC_VARIANT_WORDS
        )
    detected_variants = query_tokens & variant_keywords
    candidate_variant = _tokens(candidate.variant) - _GENERIC_VARIANT_WORDS
    if detected_variants and not (detected_variants & candidate_variant):
        return False

    size = _parsed_size(raw_name)
    if size is not None:
        amount, unit = size
        try:
            expected = convert_quantity(
                amount, unit, normalize_unit(candidate.package_unit)
            )
        except ValueError:
            return False
        if expected != Decimal(str(candidate.package_size)):
            return False
    return True


def _result(status, candidate_ids, confidence, method, reason, candidates):
    matched_id = candidate_ids[0] if status == "matched" else None
    by_id = {candidate.canonical_product_id: candidate for candidate in candidates}
    matched = by_id.get(matched_id)
    return ProductMatch(
        status=status,
        canonical_product_id=matched_id,
        standard_name=matched.standard_name if matched else None,
        confidence=confidence,
        method=method,
        candidate_ids=tuple(candidate_ids),
        reason=reason,
    )


def match_product(
    raw_name: str,
    candidates: Sequence[ProductCandidate],
    *,
    barcode: str | None = None,
    product_id: int | None = None,
    aliases: Mapping[str, int] | None = None,
    fuzzy_threshold: float = 88,
    ambiguity_margin: float = 5,
) -> ProductMatch:
    """Match a raw product without silently merging brands or pack sizes."""
    if (not isinstance(raw_name, str) or not raw_name.strip()) and not barcode and product_id is None:
        return _result("unmatched", (), 0.0, "none", "No name or identifier provided", candidates)
    if not isinstance(raw_name, str):
        raw_name = ""
    if not candidates:
        return _result("unmatched", (), 0.0, "none", "Catalogue is empty", candidates)

    if barcode:
        matches = [item for item in candidates if item.barcode == barcode]
        if len(matches) == 1:
            item = matches[0]
            return _result("matched", [item.canonical_product_id], 1.0, "barcode", "Barcode matched", candidates)
        if len(matches) > 1:
            ids = sorted({item.canonical_product_id for item in matches})
            return _result("manual_review", ids, 1.0, "barcode", "Barcode is not unique", candidates)

    if product_id is not None:
        matches = [
            item for item in candidates
            if item.canonical_product_id == product_id
        ]
        if len(matches) == 1:
            item = matches[0]
            return _result("matched", [item.canonical_product_id], 1.0, "product_id", "Known product identifier matched", candidates)

    normalized_name = normalize_product_name(raw_name)
    exact = [
        item for item in candidates
        if normalize_product_name(item.standard_name) == normalized_name
    ]
    if len(exact) == 1:
        item = exact[0]
        return _result("matched", [item.canonical_product_id], 1.0, "exact_normalized", "Exact normalized name matched", candidates)
    if len(exact) > 1:
        ids = sorted({item.canonical_product_id for item in exact})
        return _result("manual_review", ids, 1.0, "exact_normalized", "Name maps to multiple catalogue products", candidates)

    normalized_aliases = {
        normalize_product_name(alias): canonical_id
        for alias, canonical_id in (aliases or {}).items()
    }
    alias_id = normalized_aliases.get(normalized_name)
    if alias_id is not None:
        if any(item.canonical_product_id == alias_id for item in candidates):
            return _result("matched", [alias_id], 1.0, "alias", "Confirmed alias matched", candidates)
        return _result("unmatched", (), 0.0, "alias", "Alias points outside the supplied catalogue", candidates)

    compatible = [
        item for item in candidates
        if _compatible(item, raw_name, candidates)
    ]
    scores = sorted(
        (
            (fuzz.WRatio(normalized_name, normalize_product_name(item.standard_name)), item)
            for item in compatible
        ),
        key=lambda result: result[0],
        reverse=True,
    )
    if not scores or scores[0][0] < 70:
        return _result("unmatched", (), 0.0, "none", "No sufficiently similar safe candidate", candidates)

    top_score, top_candidate = scores[0]
    next_score = scores[1][0] if len(scores) > 1 else 0.0
    if top_score - next_score < ambiguity_margin:
        ids = [
            item.canonical_product_id
            for score, item in scores
            if top_score - score < ambiguity_margin
        ]
        return _result("manual_review", ids, top_score / 100, "rapidfuzz", "Top candidates are too close to choose safely", candidates)
    if top_score < fuzzy_threshold:
        return _result("unmatched", (), top_score / 100, "rapidfuzz", "Best candidate is below the confidence threshold", candidates)

    return _result(
        "matched",
        [top_candidate.canonical_product_id],
        top_score / 100,
        "rapidfuzz",
        "Unique high-confidence fuzzy match",
        candidates,
    )


def match_shop_product(database, shop_id: int, raw_name: str) -> dict:
    """Suggest a product that exists in this shop; the caller still confirms it."""
    with database.connection() as connection:
        rows = database.execute(
            connection,
            "SELECT cp.canonical_product_id, cp.standard_name, cp.brand, cp.variant, "
            "cp.package_size, cp.package_unit, sp.barcode, sp.shop_product_id "
            "FROM shop_products sp "
            "JOIN canonical_products cp USING (canonical_product_id) "
            "WHERE sp.shop_id = ? ORDER BY cp.canonical_product_id",
            (shop_id,),
        ).fetchall()
        alias_rows = database.execute(
            connection,
            "SELECT normalized_alias, canonical_product_id FROM product_aliases "
            "WHERE shop_id = ? AND is_confirmed = TRUE",
            (shop_id,),
        ).fetchall()
    candidates = [
        ProductCandidate(
            canonical_product_id=int(row["canonical_product_id"]),
            standard_name=row["standard_name"],
            brand=row["brand"],
            variant=row["variant"],
            package_size=Decimal(str(row["package_size"])),
            package_unit=row["package_unit"],
            barcode=row["barcode"],
        )
        for row in rows
    ]
    aliases = {
        row["normalized_alias"]: int(row["canonical_product_id"])
        for row in alias_rows
    }
    match = match_product(raw_name, candidates, aliases=aliases)
    shop_product_by_canonical = {
        int(row["canonical_product_id"]): int(row["shop_product_id"])
        for row in rows
    }
    return {
        "status": match.status,
        "canonical_product_id": match.canonical_product_id,
        "shop_product_id": shop_product_by_canonical.get(match.canonical_product_id),
        "standard_name": match.standard_name,
        "confidence": match.confidence,
        "method": match.method,
        "candidate_ids": list(match.candidate_ids),
        "reason": match.reason,
    }
