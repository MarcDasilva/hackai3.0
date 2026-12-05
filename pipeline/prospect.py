"""Prospecting: the pipeline's last stage. After connect.py has routed the candidates, every candidate
with a path becomes a prospect, and the signals that say WHEN to approach them are written.

    cd pipeline && OPENROUTER_API_KEY=... OPENALEX_API_KEYS=k1,k2 SUPABASE_URL=... SUPABASE_SERVICE_KEY=... .venv/bin/python prospect.py <user_id>
    .venv/bin/python prospect.py --stale            # every user with a prospect unchecked for 20 h

Three sources, one row shape (table `signals`, see supabase_users.sql):
  graph   prospect_graph_signals() in SQL over papers and path_edges already loaded — free, also what the
          browser calls when the user adds a prospect by hand;
  web     the homepage read graph.py already did for this run's candidates (candidates.profile carries the
          dated Enrichment fields); a prospect added by hand or unchecked for 20 h gets one llm_enrich call;
  openalex works from the last 90 days not yet in `papers`, citations of the user's own work, and the
          author's affiliation history for `moved`.
Weights come from frontend/app/prospects/signal-rules.json, the SAME file the verdict reads. A refresh
never touches status, note or added_at, and keeps `opening`, `talk` and `status` rows the page no longer
shows — a vanished opening note does not mean it was filled; the verdict ages them out instead.
Design: docs/superpowers/specs/2026-12-05-prospecting-design.md.
"""
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import httpx

from graph import BudgetExceeded, _sb, llm_enrich, oa, sb_get

RULES = json.load(open(Path(__file__).resolve().parent.parent / "frontend" / "app" / "prospects" / "signal-rules.json"))
W = RULES["weights"]
STALE_HOURS = 20
KEEP_KINDS = ("opening", "talk", "status")   # survive a refresh that no longer sees them
HOLD = ("left_academia", "retired", "deceased")


# --- IO, kept thin so test_prospect.py can swap it --------------------------------------------

def rpc(fn: str, **args):
    r = _sb().post(f"/rpc/{fn}", json=args, timeout=60)
    r.raise_for_status()
    return r.json()


def db_post(table: str, rows: list[dict], merge: bool = False) -> None:
    if not rows:
        return
    prefer = "return=minimal" + (",resolution=merge-duplicates" if merge else "")
    _sb().post(f"/{table}", json=rows, headers={"Prefer": prefer}).raise_for_status()


def db_patch(table: str, row: dict, **eq) -> None:
    _sb().patch(f"/{table}", params={k: f"eq.{v}" for k, v in eq.items()}, json=row,
                headers={"Prefer": "return=minimal"}).raise_for_status()


def db_delete(table: str, **params) -> None:
    _sb().delete(f"/{table}", params=params).raise_for_status()


def today() -> dt.date:
    return dt.date.today()


def ts(s: str | None) -> dt.datetime | None:
    """PostgREST timestamps as aware datetimes; precision varies, so never compare the strings."""
    if not s:
        return None
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


# --- helpers -----------------------------------------------------------------------------------

def iso(s) -> str | None:
    """A page's date as ISO, or None. Accepts YYYY, YYYY-MM, YYYY-MM-DD; anything else is NOT a date."""
    if not s:
        return None
    m = re.match(r"^\s*(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?\s*$", str(s))
    if not m:
        return None
    y, mo, d = m.group(1), m.group(2) or "01", m.group(3) or "01"
    try:
        return dt.date(int(y), int(mo), int(d)).isoformat()
    except ValueError:
        return None


def row(kind: str, key: str, title: str, weight: float, happened_on=None, detail=None, source_url=None, inferred=False) -> dict:
    return {"kind": kind, "key": str(key)[:200], "happened_on": iso(happened_on), "title": title[:300], "detail": detail,
            "source_url": source_url, "inferred": inferred, "weight": weight}


def stints(history) -> list[tuple[str, int | None, int | None]]:
    """(institution, first year, last year), newest first, from either graph.py's past_institutions or an
    OpenAlex author record's affiliations."""
    out = []
    for h in history or []:
        if "institution" in h and isinstance(h["institution"], dict):           # OpenAlex affiliations
            years = sorted(h.get("years") or [])
            out.append((h["institution"].get("display_name"), years[0] if years else None, years[-1] if years else None))
        else:                                                                     # graph.py past_institutions
            out.append((h.get("institution") or h.get("name"), h.get("start_year") or h.get("from"), h.get("end_year") or h.get("to")))
    out = [s for s in out if s[0]]
    return sorted(out, key=lambda s: (s[1] or 0), reverse=True)


# --- signal sources ----------------------------------------------------------------------------

def graph_signals(author_id: str, user_id: str) -> list[dict]:
    rows = rpc("prospect_graph_signals", target=author_id, me=user_id)
    for r in rows:
        r["weight"] = W["new_preprint"] if r["kind"] == "new_paper" and r["title"].startswith("New preprint") else W[r["kind"]]
    return rows


def web_signals(e: dict, author_id: str, user_city: str | None, urls: list[str]) -> list[dict]:
    """Enrichment fields (from candidates.profile or a fresh llm_enrich) to signal rows."""
    src = (urls or [None])[-1] or f"https://openalex.org/{author_id}"
    out = []
    now = today()
    if e.get("openings") not in (None, "", "unknown"):
        out.append(row("opening", iso(e.get("opening_date")) or "current", "Open position posted", W["opening"],
                       e.get("opening_date"), e["openings"], src))
    if e.get("grant"):
        out.append(row("grant", iso(e.get("grant_date")) or "current", "New grant or award", W["grant"], e.get("grant_date"), e["grant"], src))
    if e.get("upcoming_talk") not in (None, "", "none"):
        when = iso(e.get("talk_date"))
        far = when and dt.date.fromisoformat(when) > now + dt.timedelta(days=90)
        past = when and dt.date.fromisoformat(when) < now
        if not far and not past:
            where = ", ".join(x for x in (e.get("talk_venue"), e.get("talk_city")) if x)
            near = bool(user_city and e.get("talk_city") and user_city.lower() in e["talk_city"].lower())
            out.append(row("talk", when or "current", "Talk" + (f" at {where}" if where else " announced") + (" near you" if near else ""),
                           W["talk"] + (W["talk_near_you"] if near else 0), when, e["upcoming_talk"], src))
    if e.get("status") in HOLD:
        out.append(row("status", "current", {"left_academia": "Left academia", "retired": "Retired", "deceased": "Deceased"}[e["status"]],
                       0, None, "Stated on their page; not someone to approach.", src))
    if e.get("sabbatical"):
        until = iso(e.get("sabbatical_until"))
        if not until or dt.date.fromisoformat(until) >= now:
            out.append(row("sabbatical", "current", "On leave" + (f" until {until}" if until else ""), W["sabbatical"], None, e["sabbatical"], src))
    return out


def moved_signal(history, author_id: str) -> dict | None:
    s = stints(history)
    if len(s) < 2 or not s[0][1] or s[0][1] < today().year - 1 or s[0][0] == s[1][0]:
        return None
    return row("moved", str(s[0][1]), f"Moved from {s[1][0]} to {s[0][0]} in {s[0][1]}", W["moved"], f"{s[0][1]}-01-01",
               "Inferred from affiliations on their papers. A new post usually comes with room to build a group.",
               f"https://openalex.org/{author_id}", inferred=True)


_my_works: dict[str, list[str]] = {}
_oa_spent = False


def openalex_signals(author_id: str, my_author_id: str | None) -> tuple[list[dict], list | None]:
    """New works and citations of the user from OpenAlex, plus the affiliation history for moved_signal.
    One to three keyed requests; a spent key (429) is reported once and skipped for the rest of the run."""
    global _oa_spent
    out, history = [], None
    if _oa_spent:
        return out, history
    since = (today() - dt.timedelta(days=90)).isoformat()
    try:
        works = oa("/works", filter=f"authorships.author.id:{author_id},from_publication_date:{since}", per_page=25,
                   sort="publication_date:desc", select="id,display_name,publication_date,primary_location,doi")["results"]
        ids = [w["id"].rsplit("/", 1)[-1] for w in works]
        known = {p["paper_id"] for p in sb_get("papers", select="paper_id", paper_id=f"in.({','.join(ids)})")} if ids else set()
        for w in works:
            pid = w["id"].rsplit("/", 1)[-1]
            if pid in known:
                continue           # prospect_graph_signals already reported it
            venue = ((w.get("primary_location") or {}).get("source") or {}).get("display_name")
            out.append(row("new_paper", pid, ("New paper: " if venue else "New preprint: ") + (w.get("display_name") or pid),
                           W["new_paper"] if venue else W["new_preprint"], w.get("publication_date"), venue, w.get("doi") or w["id"]))
        if my_author_id:
            if my_author_id not in _my_works:
                mine = oa("/works", filter=f"authorships.author.id:{my_author_id}", per_page=50, sort="cited_by_count:desc", select="id")["results"]
                _my_works[my_author_id] = [m["id"].rsplit("/", 1)[-1] for m in mine]
            if _my_works[my_author_id]:
                year_ago = (today() - dt.timedelta(days=365)).isoformat()
                cites = oa("/works", filter=f"authorships.author.id:{author_id},cites:{'|'.join(_my_works[my_author_id])},from_publication_date:{year_ago}",
                           per_page=10, select="id,display_name,publication_date,doi")["results"]
                for w in cites:
                    out.append(row("cites_you", w["id"].rsplit("/", 1)[-1], "Cited your work: " + (w.get("display_name") or ""), W["cites_you"],
                                   w.get("publication_date"), None, w.get("doi") or w["id"]))
        history = oa(f"/authors/{author_id}", select="affiliations").get("affiliations")
    except httpx.HTTPStatusError as ex:
        print(f"openalex skipped for {author_id}: {ex.response.status_code}", file=sys.stderr)
        _oa_spent = ex.response.status_code == 429
    return out, history


# --- the stage ---------------------------------------------------------------------------------

def seed(user_id: str, candidates: list[dict], existing: dict[str, dict]) -> dict[str, dict]:
    """Every routed candidate is a prospect. New ones are inserted; known ones get label, institution and
    path_p refreshed and NOTHING else — status, note and added_at are the user's."""
    for c in candidates:
        if not c.get("path") or not c.get("author_id"):
            continue             # unreachable today: no card, the list would fill with dead ends
        core = {"label": c["name"], "institution": (c.get("profile") or {}).get("institution"), "path_p": c.get("path_p")}
        if c["author_id"] in existing:
            db_patch("prospects", core, user_id=user_id, author_id=c["author_id"])
            existing[c["author_id"]].update(core)
        else:
            new = {"user_id": user_id, "author_id": c["author_id"], "origin": "pipeline", **core}
            db_post("prospects", [new])
            existing[c["author_id"]] = {**new, "status": "watching", "checked_at": None}
    return existing


def refresh(user_id: str, p: dict, cand: dict | None, profile: dict, force: bool = False) -> int:
    """All signals for one prospect; returns how many rows were written."""
    aid = p["author_id"]
    rows = graph_signals(aid, user_id)
    checked = ts(p.get("checked_at"))
    # graph.py's profiles always carry `status` (build_profiles sets it, enrich refines it); a row seeded any other
    # way has no homepage read behind it and takes the llm_enrich branch below instead.
    fresh = bool(cand and cand.get("run_at") and "status" in (cand.get("profile") or {}) and (not checked or ts(cand["run_at"]) > checked))
    stale = force or not checked or checked < dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=STALE_HOURS)
    history = None
    if fresh:
        prof = cand.get("profile") or {}
        rows += web_signals(prof, aid, profile.get("city"), cand.get("source_urls") or [])
        history = prof.get("past_institutions")
    elif stale:
        try:
            e = llm_enrich(f"Find the current homepage or lab page of {p['label']}, {p.get('institution') or ''}. Report any "
                           f"open-position note quoted verbatim with its date, any announced upcoming talk with its date, venue and "
                           f"city, any grant or award named in the last year with its date, any leave or sabbatical note with dates, "
                           f"the city they are in, and whether they are active, retired or deceased. Only what the pages state; no "
                           f"date unless written.")
            rows += web_signals(e.model_dump(), aid, profile.get("city"), e.source_urls)
        except BudgetExceeded as ex:
            print("web read skipped:", ex, file=sys.stderr)
        except Exception as ex:
            print(f"web read failed for {p['label']}:", ex, file=sys.stderr)
    if fresh or stale:
        more, hist = openalex_signals(aid, profile.get("author_id"))
        rows += more
        history = history or hist
        if m := moved_signal(history, aid):
            rows.append(m)
    # Dedupe on the primary key, newest first wins; keep-kinds from earlier runs stay in the table.
    seen, out = set(), []
    for r in rows:
        if (r["kind"], r["key"]) not in seen:
            seen.add((r["kind"], r["key"]))
            out.append({"user_id": user_id, "author_id": aid, **r})
    db_delete("signals", user_id=f"eq.{user_id}", author_id=f"eq.{aid}", kind=f"not.in.({','.join(KEEP_KINDS)})")
    db_post("signals", out, merge=True)
    if fresh or stale:
        db_patch("prospects", {"checked_at": dt.datetime.now(dt.timezone.utc).isoformat()}, user_id=user_id, author_id=aid)
    return len(out)


def run(user_id: str, force: bool = False) -> dict:
    profiles = sb_get("profiles", user_id=user_id)
    if not profiles:
        raise SystemExit(f"no profiles row for {user_id}")
    profile = profiles[0]
    candidates = {c["author_id"]: c for c in sb_get("candidates", user_id=user_id) if c.get("author_id")}
    existing = {p["author_id"]: p for p in sb_get("prospects", user_id=user_id)}
    prospects = seed(user_id, list(candidates.values()), existing)
    written = {aid: refresh(user_id, p, candidates.get(aid), profile, force) for aid, p in prospects.items() if p.get("status") != "closed"}
    summary = {"user_id": user_id, "prospects": len(prospects), "signals": sum(written.values())}
    print(json.dumps(summary))
    return summary


def stale() -> None:
    cut = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=STALE_HOURS)).isoformat()
    r = _sb().get("/prospects", params={"select": "user_id", "or": f"(checked_at.is.null,checked_at.lt.{cut})"})
    r.raise_for_status()
    rows = r.json()
    for uid in sorted({r["user_id"] for r in rows}):
        run(uid)


if __name__ == "__main__":
    if "--stale" in sys.argv:
        stale()
    else:
        run(sys.argv[1], force="--force" in sys.argv)
