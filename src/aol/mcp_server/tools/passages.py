"""The parts of a long page that matter for a question, so extract_facts reads less (measured Dec 9:
reading a ~4,000-token page was about 60% of each extraction's time).

    1. the page is split into passages at blank lines (long paragraphs are cut at sentence ends)
    2. the passages and the question are embedded (the local embedding model, as memory uses)
    3. the closest passages are kept, up to the budget, in their order on the page

Passages are exact pieces of the page text, so a quote found in them is found in the saved snapshot too
(quote_in_text checks the full text). A page within the budget is returned whole; if embedding fails the
caller falls back to the plain cut.
"""

import math
import re

from aol.harness.models import Models

PASSAGE_CHARS = 900
GAP = "\n\n[…]\n\n"  # between kept passages that were not next to each other on the page


def passages(text: str, max_chars: int = PASSAGE_CHARS) -> list[str]:
    """Paragraphs, with paragraphs longer than `max_chars` cut at sentence ends."""
    out: list[str] = []
    for paragraph in (p.strip() for p in re.split(r"\n\s*\n", text)):
        if not paragraph:
            continue
        piece = ""
        for sentence in re.split(r"(?<=[.!?])\s+", paragraph):
            if piece and len(piece) + len(sentence) + 1 > max_chars:
                out.append(piece)
                piece = ""
            piece = f"{piece} {sentence}".strip()
        if piece:
            out.append(piece)
    return out


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


async def relevant_text(models: Models, text: str, question: str, budget_chars: int) -> str:
    """The page text, or the passages closest to `question` within `budget_chars`. Raises ModelError."""
    if len(text) <= budget_chars:
        return text
    pieces = passages(text)
    [query] = await models.embed([question], kind="query")
    vectors = await models.embed(pieces, kind="document")
    ranked = sorted(range(len(pieces)), key=lambda i: -_cosine(query, vectors[i]))
    keep: list[int] = []
    used = 0
    for i in ranked:
        if used + len(pieces[i]) > budget_chars:
            continue
        keep.append(i)
        used += len(pieces[i])
    keep.sort()
    out = ""
    for n, i in enumerate(keep):
        joiner = "" if n == 0 else ("\n\n" if i == keep[n - 1] + 1 else GAP)
        out += joiner + pieces[i]
    return out
