"""Long pages: only the passages closest to the question go to extract_facts. Offline."""

from aol.mcp_server.tools.passages import GAP, passages, relevant_text
from tests.fake_model import FakeModels

PAGE = "\n\n".join(
    [
        "The museum opened in 1990 and has three floors.",
        "Tickets cost 12 euros for adults and 6 euros for children.",
        "The cafe serves soup and bread at lunch.",
        "Children under five enter free; ticket prices rose in 2024.",
        "The garden has a pond and a sculpture trail.",
    ]
)


def test_long_paragraphs_are_cut_at_sentence_ends() -> None:
    text = " ".join(f"Sentence number {n} is here." for n in range(60))
    pieces = passages(text, max_chars=200)
    assert all(len(p) <= 200 for p in pieces)
    assert " ".join(pieces) == text  # nothing lost or changed


async def test_a_short_page_is_read_whole_without_embedding() -> None:
    models = FakeModels()
    assert await relevant_text(models, PAGE, "ticket prices", len(PAGE)) == PAGE
    assert models.embedded == []


async def test_the_closest_passages_are_kept_in_page_order() -> None:
    models = FakeModels()  # bag-of-words vectors: shared words mean close
    text = await relevant_text(models, PAGE, "ticket prices for children", budget_chars=130)
    assert text == (
        "Tickets cost 12 euros for adults and 6 euros for children." + GAP
        + "Children under five enter free; ticket prices rose in 2024."
    )  # fmt: skip
    assert all(piece in PAGE for piece in text.split(GAP))  # exact pieces: quotes still match the page
    assert models.embedded[0] == ("query", ["ticket prices for children"])
