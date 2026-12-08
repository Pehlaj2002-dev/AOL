from aol.mcp_server.quotes import find_quote, normalize

PAGE = "Apex Logistics opened a new warehouse in Karachi in March 2026.  It employs 120 people."


def test_exact_quote_is_found() -> None:
    assert find_quote("opened a new warehouse in Karachi", PAGE) is not None


def test_whitespace_and_unicode_are_normalised() -> None:
    assert find_quote("opened  a new warehouse\nin Karachi", PAGE) is not None
    assert normalize("“quoted” — text") == '"quoted" - text'


def test_paraphrase_is_rejected() -> None:
    assert find_quote("opened a warehouse in Karachi", PAGE) is None


def test_changed_number_is_rejected() -> None:
    assert find_quote("It employs 150 people.", PAGE) is None


def test_too_short_quote_is_rejected() -> None:
    assert find_quote("Apex", PAGE) is None


def test_invisible_characters_are_ignored() -> None:
    # the model never sees zero-width characters (models.fence strips them), so its quote has none
    page = "Apex Robotics\u200b raised $40 million in its Series B round."
    assert find_quote("Apex Robotics raised $40 million", page) is not None
