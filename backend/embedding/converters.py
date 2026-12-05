"""Converters: dated history -> embedding views (views.py).

Rules enforced here (not in render):
- Only facts dated before `as_of_year` (paper.year < as_of_year).
- supervises_students never counts the student of the current example.
- The user side drops any work co-authored with the match.
- Numbers become buckets; missing data stays None (omitted when rendered).
"""

from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from statistics import median

from .history import Authorship, History
from .views import (
    CareerStage,
    Institution,
    PaperRef,
    ResearcherEmbedView,
    ResearcherSignals,
    UserEmbedView,
    WorkRef,
)

MIN_PAPERS = 2  # a researcher needs this many papers before as_of to be in a pool

_STAGES: tuple[CareerStage, ...] = ("early-career", "mid-career", "senior")


class SupervisionIndex:
    """advisor -> [(student, event_year)] from supervisor events."""

    def __init__(self, events: list[dict] = ()):
        self.by_advisor: dict[str, list[tuple[str, int]]] = defaultdict(list)
        for e in events:
            if e["goal_type"] == "supervisor":
                self.by_advisor[e["match_author_id"]].append((e["anchor_id"], e["event_year"]))

    def students(self, advisor: str, as_of_year: int, exclude: str | None) -> list[tuple[str, int]]:
        return [(s, y) for s, y in self.by_advisor.get(advisor, ()) if y < as_of_year and s != exclude]


def career_stage(h: History, aid: str, entries: list[Authorship], as_of_year: int) -> CareerStage:
    years = as_of_year - entries[0].paper.year
    stage = 0 if years < 5 else 1 if years <= 12 else 2
    n = len(entries)
    n_last = sum(a.pos == "last" for a in entries)
    # Left-censored careers: the data window hides earlier papers.
    if h.censored(aid) and n >= 10:
        stage = 2
    elif n_last >= 3 and n_last / n >= 0.4:
        stage = max(stage, 1)
    return _STAGES[stage]


def _topics(entries: list[Authorship], k: int = 4) -> list[str]:
    c: Counter[str] = Counter()
    for a in entries:
        for i, t in enumerate(a.paper.topics):
            c[t] += 3 - i  # primary topic counts most
    return [t for t, _ in c.most_common(k)]


def _latest_inst(entries: list[Authorship]) -> Institution | None:
    for a in reversed(entries):
        if a.inst:
            return Institution(name=a.inst[0], country=a.inst[1])
    return None


def _recent(entries: list[Authorship], k: int) -> list[Authorship]:
    return sorted(entries, key=lambda a: (-a.paper.year, a.paper.id))[:k]


def to_researcher_view(
    h: History,
    aid: str,
    as_of_year: int,
    sup: SupervisionIndex | None = None,
    exclude_student: str | None = None,
) -> ResearcherEmbedView | None:
    entries = h.before(aid, as_of_year)
    if len(entries) < MIN_PAPERS:
        return None
    per_year = sum(a.paper.year >= as_of_year - 5 for a in entries) / 5
    team = median(len(a.paper.author_ids) for a in entries)

    signals = ResearcherSignals()
    if sup is not None:
        studs = sup.students(aid, as_of_year, exclude_student)
        if studs:
            recent = {s for s, y in studs if y >= as_of_year - 5}
            n = len(recent)
            signals = ResearcherSignals(
                supervises_students=True,
                group_size=None if n == 0 else "small" if n <= 2 else "medium" if n <= 5 else "large",
            )

    return ResearcherEmbedView(
        stage=career_stage(h, aid, entries, as_of_year),
        output="low" if per_year < 1 else "moderate" if per_year <= 3 else "high",
        team_style="small-team" if team <= 5 else "mid-size" if team <= 15 else "large-consortium",
        topics=_topics(entries) or ["unspecified"],
        recent_papers=[PaperRef(title=a.paper.title, year=a.paper.year, venue=a.paper.venue) for a in _recent(entries, 3)],
        institution=_latest_inst(entries),
        role=None,  # needs scraped lab pages; not available from OpenAlex
        signals=signals,
    )


_GOAL_TEMPLATES = {
    "supervisor": [
        "Looking for a PhD supervisor in {t}",
        "I want to do a PhD working on {t}",
        "Seeking a PhD position in a group doing {t}",
    ],
    "collaboration": [
        "Looking for a collaborator on {t}",
        "Want to start a joint project on {t}",
        "Seeking a research partner working on {t}",
    ],
    "job": [
        "Looking for a postdoc or research position in {t}",
        "Want to join a new group working on {t}",
        "Seeking my next research role in {t}",
    ],
    "feedback": ["Looking for feedback on my work in {t}"],
}


def _pick(key: str, options: list[str]) -> str:
    return options[int(hashlib.sha1(key.encode()).hexdigest(), 16) % len(options)]


def to_user_view(h: History, event: dict) -> UserEmbedView | None:
    """User query view as of the event's as_of_year. Never names the match."""
    aid, match, y = event["anchor_id"], event["match_author_id"], event["as_of_year"]
    goal = event["goal_type"]
    # Drop any entry co-authored with the match (PI, supervisor or co-author).
    entries = [a for a in h.before(aid, y) if match not in a.paper.author_ids]

    if goal == "supervisor":
        stage = "student"
        topics = _topics(entries, 3)
        if not topics:
            # A student with no papers still knows their broad interest area:
            # use only the primary topic label (never titles) of the event
            # paper. Using all its topic labels copies the advisor's topic
            # list almost exactly and gives the model a shortcut.
            ev = h.paper_by_id[event["evidence"][0]]
            topics = list(ev.topics[:1])
    else:
        if not entries:
            return None
        stage = career_stage(h, aid, entries, y)
        topics = _topics(entries, 3)
    if not topics:
        return None

    return UserEmbedView(
        goal_type=goal,
        goal_text=_pick(event["event_id"], _GOAL_TEMPLATES[goal]).format(t=topics[0].lower()),
        stage=stage,
        has_papers=bool(entries),
        topics=topics,
        work=[WorkRef(title=a.paper.title) for a in _recent(entries, 3)],
        institution=_latest_inst(entries),
    )
