"""Dated publication history built from data/raw/*.jsonl.

Answers "what did this person's record look like before year X?" for every
author in the pulled data. All later stages read history only through
`History.before()`, so nothing dated at or after a cutoff can leak in.

Sources (from the raw file name prefix):
- OpenAlex scopes (gnn_*, drug_ml_*, ...): in-scope works from the pull's
  first year onward. Authors seen only here are left-censored if their first
  visible paper is at the window start.
- supa_*: the Supabase crawl (full works for expanded researchers, listed in
  supa_expanded.txt). Expanded researchers have full histories and are never
  censored; their co-authors' histories are still partial.

Domains: a paper is "ml" if any OpenAlex scope contains it, else "supa".

Indexed researchers (the only people who can be an event anchor or match, or
appear in a search pool): expanded crawl researchers plus every author on an
OpenAlex-scope paper. Crawl co-authors who were not expanded only appear as
co-author IDs on papers; no history is kept for them. With only OpenAlex
scopes loaded, every author is indexed.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

SKIP_TYPES = {"paratext", "erratum", "retraction", "editorial", "letter", "peer-review"}
SUPA = "supa"
EXPANDED_FILE = "supa_expanded.txt"
# Consortium papers don't make two people collaborators, and all-pairs on a
# 1000-author paper would be ~500k pairs. Above this size, no pair is recorded.
MAX_PAIR_AUTHORS = 50


@dataclass(frozen=True)
class Paper:
    id: str
    title: str
    year: int
    venue: str | None
    topics: tuple[str, ...]
    author_ids: tuple[str, ...]
    last_author: str | None
    sources: frozenset[str] = frozenset()

    @property
    def domain(self) -> str:
        return "ml" if self.sources - {SUPA} else SUPA


@dataclass(frozen=True)
class Authorship:
    paper: Paper
    pos: str  # first / middle / last
    inst: tuple[str, str | None] | None  # (name, country)


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", t.lower()).strip()


class History:
    def __init__(self, papers: list[Paper], authorships: dict[str, list[Authorship]],
                 expanded: set[str] | frozenset[str] = frozenset()):
        self.papers = papers
        self.by_author = authorships  # indexed researchers only (see module doc)
        self.expanded = frozenset(expanded)
        self.data_start = min(p.year for p in papers)
        self.data_end = max(p.year for p in papers)
        scoped = [p.year for p in papers if p.sources - {SUPA}]
        # Start of the OpenAlex scope window (censoring reference for non-expanded authors).
        self.window_start = min(scoped) if scoped else self.data_start
        self.paper_by_id = {p.id: p for p in papers}
        # first joint year per unordered author pair
        self.pair_first: dict[tuple[str, str], int] = {}
        for p in papers:
            ids = sorted({a for a in p.author_ids if a in authorships})
            if len(set(p.author_ids)) > MAX_PAIR_AUTHORS:
                continue
            for i, a in enumerate(ids):
                for b in ids[i + 1 :]:
                    k = (a, b)
                    if k not in self.pair_first or p.year < self.pair_first[k]:
                        self.pair_first[k] = p.year

    # ------------------------------------------------------------ queries

    def before(self, aid: str, year: int) -> list[Authorship]:
        """Authorships with paper.year < year, oldest first."""
        return [a for a in self.by_author.get(aid, ()) if a.paper.year < year]

    def all(self, aid: str) -> list[Authorship]:
        return self.by_author.get(aid, [])

    def indexed(self, aid: str) -> bool:
        return aid in self.by_author

    def first_year(self, aid: str) -> int | None:
        a = self.by_author.get(aid)
        return a[0].paper.year if a else None

    def full_history(self, aid: str) -> bool:
        return aid in self.expanded

    def censored(self, aid: str) -> bool:
        """True if the career may have started before what we can see."""
        if aid in self.expanded:
            return False
        fy = self.first_year(aid)
        return fy is not None and fy <= self.window_start

    def joint_first_year(self, a: str, b: str) -> int | None:
        return self.pair_first.get((a, b) if a < b else (b, a))

    def coauthors_before(self, aid: str, year: int) -> set[str]:
        out: set[str] = set()
        for a in self.before(aid, year):
            out.update(a.paper.author_ids)
        out.discard(aid)
        return out

    def domain_of(self, aid: str, year: int) -> str:
        """Majority domain of the author's papers before `year` (ties -> ml)."""
        c = Counter(a.paper.domain for a in self.before(aid, year))
        return SUPA if c[SUPA] > c["ml"] else "ml"


def _dedupe(raw: list[dict]) -> list[dict]:
    """Drop duplicate IDs (sources overlap) and preprint/published twins.

    Twins = same normalised title and at least one shared author; the earliest
    year is kept (first public appearance), with a non-preprint venue if any.
    Sources of merged copies are unioned.
    """
    by_id: dict[str, dict] = {}
    for w in raw:
        if w["id"] in by_id:
            by_id[w["id"]]["_sources"] |= w["_sources"]
        else:
            by_id[w["id"]] = w
    groups: dict[str, list[dict]] = defaultdict(list)
    for w in by_id.values():
        groups[norm_title(w["title"])].append(w)
    out = []
    for ws in groups.values():
        kept: list[dict] = []
        for w in sorted(ws, key=lambda w: (w["year"], w["type"] == "preprint", w["id"])):
            ids = {a["id"] for a in w["authors"]}
            twin = next((k for k in kept if ids & {a["id"] for a in k["authors"]}), None)
            if twin is None:
                kept.append(dict(w, _sources=set(w["_sources"])))
                continue
            twin["_sources"] |= w["_sources"]
            if twin.get("type") == "preprint" and w.get("type") != "preprint" and w.get("venue"):
                twin["venue"] = w["venue"]
                twin["type"] = w["type"]
        out.extend(kept)
    return out


def source_of(path: Path) -> str:
    """gnn_2020.jsonl -> gnn, drug_ml_2020.jsonl -> drug_ml, supa_1999.jsonl -> supa."""
    stem = path.stem
    head, _, tail = stem.rpartition("_")
    return head if head and tail.isdigit() else stem


def load(raw_dir: Path = Path("data/raw"), max_year: int | None = None,
         sources: set[str] | None = None) -> History:
    """`sources` limits which raw files are read (e.g. {"supa"}); None reads all."""
    raw = []
    for f in sorted(raw_dir.glob("*.jsonl")):
        src = source_of(f)
        if sources is not None and src not in sources:
            continue
        with f.open(encoding="utf-8") as fh:
            for line in fh:
                w = json.loads(line)
                if not w.get("title") or not w.get("year") or not w.get("authors"):
                    continue
                if w.get("type") in SKIP_TYPES:
                    continue
                if max_year is not None and w["year"] > max_year:
                    continue
                w["_sources"] = {src}
                raw.append(w)
    works = _dedupe(raw)

    exp_path = raw_dir / EXPANDED_FILE
    expanded = set(exp_path.read_text().split()) if exp_path.exists() else set()
    indexed = set(expanded)
    for w in works:
        if w["_sources"] - {SUPA}:
            indexed.update(a["id"] for a in w["authors"] if a.get("id"))

    papers: list[Paper] = []
    by_author: dict[str, list[Authorship]] = defaultdict(list)
    for w in works:
        authors = [a for a in w["authors"] if a.get("id")]
        last = next((a["id"] for a in authors if a.get("pos") == "last"), None)
        title = w["title"].strip()
        if len(title) > 200:
            title = title[:197].rstrip() + "..."
        p = Paper(
            id=w["id"],
            title=title,
            year=int(w["year"]),
            venue=w.get("venue"),
            # Fall back to primary_topic when the topic list is empty (slim imports).
            topics=tuple(w.get("topics") or ([w["primary_topic"]] if w.get("primary_topic") else ())),
            author_ids=tuple(a["id"] for a in authors),
            last_author=last if len(authors) > 1 else None,
            sources=frozenset(w["_sources"]),
        )
        papers.append(p)
        for a in authors:
            if a["id"] not in indexed:
                continue
            inst = (a.get("inst") or [None])[0]
            by_author[a["id"]].append(
                Authorship(p, a.get("pos") or "middle", (inst["name"], inst.get("country")) if inst and inst.get("name") else None)
            )
    for lst in by_author.values():
        lst.sort(key=lambda a: (a.paper.year, a.paper.id))
    return History(papers, dict(by_author), expanded)
