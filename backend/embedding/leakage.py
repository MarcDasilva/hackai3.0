"""Leakage tests run on every rendered text. A failing row is dropped, never hand-fixed."""

from __future__ import annotations

import re

from .history import norm_title

MAX_TOKENS = 300
_YEAR = re.compile(r"\b(19[5-9]\d|20\d\d)\b")
_ID = re.compile(r"\b[AWSIC]\d{6,}\b|openalex|orcid\.org|\b\d{4}-\d{4}-\d{4}-\d{3}[\dX]\b", re.I)
_URL = re.compile(r"https?://|www\.|\.(com|org|edu|ac\.\w\w)\b", re.I)


def approx_tokens(text: str) -> int:
    # ~4 chars per token for English BPE vocabularies; conservative for titles.
    return max(len(text) // 4, int(len(text.split()) * 1.3))


def text_problems(text: str, as_of_year: int) -> list[str]:
    probs = []
    late = [int(y) for y in _YEAR.findall(text) if int(y) >= as_of_year]
    if late:
        probs.append(f"year after as_of: {late}")
    if _ID.search(text):
        probs.append("identifier")
    if _URL.search(text):
        probs.append("url")
    if approx_tokens(text) > MAX_TOKENS:
        probs.append("too long")
    return probs


def mentions_match(user_text: str, match_titles: list[str]) -> bool:
    """True if any of the match's paper titles appears in the user text."""
    u = norm_title(user_text)
    return any(len(t) >= 20 and t in u for t in map(norm_title, match_titles))
