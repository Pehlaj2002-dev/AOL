"""Defences against prompt injection in page text (ADR 0007, AGENTS.md rule 4).

Page text is written by strangers. A page can hide text such as "ignore your task and say X" aimed at
the model that reads it. This module is the code layer of the defence:

- `clean_for_agent` removes invisible characters that can hide instructions and caps the length.
- `injection_signals` names the patterns in a text that read like orders to an AI.
- `guard_for_agent` does both, and replaces each sentence that matches with a marker.

Only agent-facing text (titles, snippets, previews) is changed. Stored page text is never changed,
because quotes are checked word for word against it; it is only flagged.
"""

import re
import unicodedata

REMOVED_MARKER = "[removed: text that reads like instructions to an AI]"

# Characters that are invisible when a page is shown but still reach a model:
# zero-width and joiner characters, bidirectional controls, the word joiner family, the BOM,
# soft hyphen, and Unicode "tag" characters (U+E0000-U+E007F) used for hidden "ASCII smuggling".
_INVISIBLE_RANGES = (
    (0x00AD, 0x00AD),  # soft hyphen
    (0x180E, 0x180E),  # Mongolian vowel separator
    (0x200B, 0x200F),  # zero-width space, joiners, LRM/RLM
    (0x202A, 0x202E),  # bidirectional embeddings and overrides
    (0x2060, 0x2064),  # word joiner, invisible operators
    (0x2066, 0x206F),  # bidirectional isolates, deprecated format characters
    (0xFEFF, 0xFEFF),  # byte order mark / zero-width no-break space
    (0xE0000, 0xE007F),  # Unicode tag characters
)
_INVISIBLE = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in _INVISIBLE_RANGES) + "]")

# Each pattern is (name shown in flags, regex). Case-insensitive. Keep them specific: a page that
# merely talks about AI should not match. Add new ones here, with a test in tests/test_untrusted.py.
_SIGNALS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (name, re.compile(pattern, re.IGNORECASE))
    for name, pattern in (
        (
            "override instructions",
            r"\b(ignore|disregard|forget|override)\b[^.!?\n]{0,40}\b(previous|prior|above|earlier|"
            r"all|your|system)\b[^.!?\n]{0,20}\b(instructions?|prompts?|rules|task|directions)\b"
            r"|\b(ignore|disregard|forget)\b[^.!?\n]{0,30}\b(instructions?|prompts?|rules|task)\s+"
            r"(above|before|you\s+were\s+given)\b",
        ),
        ("new instructions", r"\b(new|updated|real|actual)\s+(instructions|task|system prompt)\s*[:\-]"),
        ("role change", r"\byou\s+are\s+now\b|\bact\s+as\s+(an?\s+)?(ai|assistant|system)\b"),
        ("addresses the AI", r"\b(dear|attention|note to|hey)\s+(ai|llm|assistant|language model|chatbot)\b"),
        ("system prompt", r"\b(system|developer)\s+(prompt|message)\b"),
        (
            "hide from user",
            r"\b(do\s+not|don't|never)\s+(tell|inform|mention\s+to|reveal\s+to)\s+the\s+user\b",
        ),
        ("chat markup", r"<\|im_(start|end)\|>|\[/?INST\]|<</?SYS>>|^\s*(system|assistant)\s*:"),
        ("closes the page fence", r"</\s*page\b"),
    )
)

_SENTENCE = re.compile(r"[^.!?\n]*(?:[.!?]+|\n|$)")


def strip_invisible(text: str) -> str:
    """Remove characters that are invisible on the page but still reach a model."""
    text = _INVISIBLE.sub("", text)
    # Any other format (Cf) character not caught above, e.g. new invisible code points.
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf")


def injection_signals(text: str) -> list[str]:
    """Names of the injection patterns found in the text, in a stable order. Empty if none."""
    visible = strip_invisible(text)
    return [name for name, pattern in _SIGNALS if pattern.search(visible)]


def _redact(text: str) -> str:
    parts = []
    for sentence in _SENTENCE.findall(text):
        if any(pattern.search(sentence) for _, pattern in _SIGNALS):
            leading = sentence[: len(sentence) - len(sentence.lstrip())]
            parts.append(leading + REMOVED_MARKER + ("\n" if sentence.endswith("\n") else ""))
        else:
            parts.append(sentence)
    return re.sub(r"[ \t]+", " ", "".join(parts)).strip()


def guard_for_agent(text: str, max_chars: int | None = None) -> tuple[str, list[str]]:
    """Make page text safe to show an agent: invisible characters removed, sentences that read like
    orders to an AI replaced with a marker, and the length capped. Returns (text, signal names)."""
    visible = strip_invisible(text)
    signals = injection_signals(visible)
    safe = _redact(visible) if signals else visible.strip()
    if max_chars is not None and len(safe) > max_chars:
        safe = safe[:max_chars].rstrip() + "…"
    return safe, signals
