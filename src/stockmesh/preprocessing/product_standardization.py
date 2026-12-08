import unicodedata
from collections.abc import Mapping


def normalize_product_name(name: str) -> str:
    """Lowercase a name and replace punctuation/separators with single spaces."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Product name must be a non-empty string")
    normalized = unicodedata.normalize("NFKC", name.casefold())
    characters = [
        character
        if character.isalnum() or unicodedata.category(character).startswith("M")
        else " "
        for character in normalized
    ]
    return " ".join("".join(characters).split())


def standardize_product_name(name: str, aliases: Mapping[str, str]) -> str:
    """Apply an exact normalized alias, or return the normalized input name."""
    normalized_name = normalize_product_name(name)
    normalized_aliases = {
        normalize_product_name(alias): standard_name.strip()
        for alias, standard_name in aliases.items()
    }
    return normalized_aliases.get(normalized_name, normalized_name)
