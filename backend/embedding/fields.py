"""Research field of a researcher, for per-field reporting (not part of any text).

topic_fields.json maps each OpenAlex topic display name to its subfield,
field and domain (fetched from api.openalex.org/topics). A researcher's field
is the field that occurs most often among the topics of their papers before
`as_of_year` (primary topic counted first on ties).
"""

from __future__ import annotations

import json
from collections import Counter
from functools import lru_cache
from pathlib import Path

from .history import History

UNKNOWN = "Unknown"


@lru_cache(maxsize=1)
def topic_map() -> dict[str, dict[str, str]]:
    return json.loads((Path(__file__).parent / "topic_fields.json").read_text(encoding="utf-8"))


def field_of(h: History, aid: str, as_of_year: int) -> str:
    tm = topic_map()
    c: Counter[str] = Counter()
    for a in h.before(aid, as_of_year):
        for i, t in enumerate(a.paper.topics):
            if t in tm:
                c[tm[t]["field"]] += 3 - min(i, 2)
    return c.most_common(1)[0][0] if c else UNKNOWN
