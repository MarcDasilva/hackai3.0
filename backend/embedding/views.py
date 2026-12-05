"""Embedding views (what gets embedded) and the render functions.

These are the ONLY way to produce text for the embedding model, in training
and in production. No IDs, names or URLs; numbers are bucketed into words;
fields with no data are omitted (never written as "unknown").
"""

from __future__ import annotations

import random
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

# The embedding model supports exactly these three goals.
GoalType = Literal["supervisor", "collaboration", "job"]
UserStage = Literal["student", "early-career", "mid-career", "senior", "industry"]
CareerStage = Literal["early-career", "mid-career", "senior"]
OutputLevel = Literal["low", "moderate", "high"]
TeamStyle = Literal["small-team", "mid-size", "large-consortium"]
GroupSize = Literal["small", "medium", "large"]


class EmbedView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PaperRef(EmbedView):
    title: str = Field(max_length=200)
    year: int
    venue: str | None = None


class Institution(EmbedView):
    name: str
    country: str | None = None


class ResearcherSignals(EmbedView):
    supervises_students: bool | None = None
    group_size: GroupSize | None = None
    recent_opening: bool | None = None


class ResearcherEmbedView(EmbedView):
    stage: CareerStage
    output: OutputLevel
    team_style: TeamStyle
    topics: list[str] = Field(min_length=1, max_length=5)
    recent_papers: list[PaperRef] = Field(min_length=1, max_length=5)
    institution: Institution | None = None
    role: str | None = None
    signals: ResearcherSignals = ResearcherSignals()


class WorkRef(EmbedView):
    title: str = Field(max_length=200)
    summary: str | None = Field(default=None, max_length=200)


class UserEmbedView(EmbedView):
    goal_type: GoalType
    goal_text: str = Field(max_length=300)
    stage: UserStage
    has_papers: bool
    topics: list[str] = Field(default_factory=list, max_length=5)
    work: list[WorkRef] = Field(default_factory=list, max_length=3)
    institution: Institution | None = None


# ---------------------------------------------------------------- render


def _inst(i: Institution) -> str:
    return i.name + (f", {i.country}" if i.country else "")


def _signals(s: ResearcherSignals) -> str:
    parts = []
    if s.supervises_students is True:
        parts.append("supervises students")
    elif s.supervises_students is False:
        parts.append("no students found")
    if s.group_size:
        parts.append(f"{s.group_size} group")
    if s.recent_opening:
        parts.append("recent opening")
    return " · ".join(parts)


def render_researcher(v: ResearcherEmbedView, drop: frozenset[str] = frozenset()) -> str:
    lines = [
        "Researcher profile",
        f"Stage: {v.stage}, {v.output} output, {v.team_style}",
        f"Topics: {', '.join(v.topics)}",
        "Recent papers: "
        + "; ".join(f'"{p.title}" ({p.year}{", " + p.venue if p.venue else ""})' for p in v.recent_papers),
    ]
    if v.institution and "institution" not in drop:
        lines.append(f"Institution: {_inst(v.institution)}")
    if v.role and "role" not in drop:
        lines.append(f"Role: {v.role}")
    sig = _signals(v.signals)
    if sig and "signals" not in drop:
        lines.append(f"Signals: {sig}")
    return "\n".join(lines)


def render_query(v: UserEmbedView) -> str:
    stage = v.stage + ("" if v.has_papers else ", no papers")
    lines = [f'Goal: {v.goal_type} — "{v.goal_text}"', f"Stage: {stage}"]
    if v.topics:
        lines.append(f"Topics: {', '.join(v.topics)}")
    if v.work:
        lines.append(
            "Work: " + "; ".join(f'"{w.title}"' + (f" — {w.summary}" if w.summary else "") for w in v.work)
        )
    if v.institution:
        lines.append(f"Institution: {_inst(v.institution)}")
    return "\n".join(lines)


def random_drop(rng: random.Random, p: float = 0.3, p_inst: float = 0.5) -> frozenset[str]:
    """Training-only field dropout so the model doesn't depend on sparse fields.
    Institution is dropped more often: in the Waterloo-centred crawl, a shared
    institution is a shortcut (matches share it ~3x more often than negatives)."""
    out = {f for f in ("role", "signals") if rng.random() < p}
    if rng.random() < p_inst:
        out.add("institution")
    return frozenset(out)
