"""Country lookup for the `region` parameter: accept everyday names and codes, store one standard name."""

import pycountry

# Everyday names and short forms that pycountry does not resolve by itself.
_ALIASES: dict[str, str] = {
    "uk": "GB",
    "britain": "GB",
    "great britain": "GB",
    "uae": "AE",
    "emirates": "AE",
    "russia": "RU",
    "turkey": "TR",
}

# Display names where pycountry's name is the formal one rather than the everyday one.
_DISPLAY_NAMES: dict[str, str] = {"RU": "Russia"}


def country_code(value: str) -> str | None:
    """ISO 3166 alpha-2 code for a country name or code ("Pakistan", "pk", "PAK" -> "PK"), else None."""
    key = " ".join(value.split())
    if not key:
        return None
    if key.lower() in _ALIASES:
        return _ALIASES[key.lower()]
    try:
        return str(pycountry.countries.lookup(key).alpha_2)
    except LookupError:
        return None


def country_name(value: str) -> str | None:
    """Standard English name for a country name or code ("pk" -> "Pakistan", "UK" -> "United Kingdom")."""
    code = country_code(value)
    if code is None:
        return None
    if code in _DISPLAY_NAMES:
        return _DISPLAY_NAMES[code]
    country = pycountry.countries.get(alpha_2=code)
    if country is None:
        return None
    return str(getattr(country, "common_name", None) or country.name)
