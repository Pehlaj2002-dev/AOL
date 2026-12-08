"""Option types shared by the `aol` commands."""

from enum import StrEnum


class DepthChoice(StrEnum):
    quick = "quick"
    standard = "standard"
    deep = "deep"


class FormatChoice(StrEnum):
    markdown = "markdown"
    text = "text"
