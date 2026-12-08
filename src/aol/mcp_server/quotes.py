"""Exact-quote checking. A fact is kept only if its quote is found in the stored page text."""

import re
import unicodedata

_QUOTE_MAP = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "“": '"',
        "”": '"',
        "–": "-",
        "—": "-",
        " ": " ",
    }
)
_WS = re.compile(r"\s+")


def normalize(text: str) -> str:
    """NFKC, straight quotes and dashes, invisible format characters removed, collapsed whitespace,
    case kept. Invisible characters go because the model never sees them (models.fence strips them)."""
    text = unicodedata.normalize("NFKC", text).translate(_QUOTE_MAP)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    return _WS.sub(" ", text).strip()


def find_quote(quote: str, page_text: str) -> tuple[int, int] | None:
    """Return the (start, end) span of the quote in the normalised page text, or None.

    Matching is exact after normalisation: no fuzzy matching, so a paraphrase never passes.
    """
    needle = normalize(quote)
    if len(needle) < 8:  # too short to prove anything
        return None
    haystack = normalize(page_text)
    start = haystack.find(needle)
    if start == -1:
        return None
    return start, start + len(needle)
