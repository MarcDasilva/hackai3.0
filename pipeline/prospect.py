"""Prospecting: the pipeline's last stage. After connect.py has routed the candidates, every candidate
with a path becomes a prospect, and the signals that say WHEN to approach them are written.

    cd pipeline && OPENROUTER_API_KEY=... OPENALEX_API_KEYS=k1,k2 SUPABASE_URL=... SUPABASE_SERVICE_KEY=... .venv/bin/python prospect.py <user_id>
    .venv/bin/python prospect.py --stale            # every user with a prospect unchecked for 20 h

Three sources, one row shape (table `signals`, see supabase_users.sql):
  graph   prospect_graph_signals() in SQL over papers and path_edges already loaded — free, also what the
          browser calls when the user adds a prospect by hand;
  web     the homepage read graph.py already did for this run's candidates (candidates.profile carries the
          dated Enrichment fields); a prospect added by hand has no read behind it and relies on the scraper lanes;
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

from pydantic import BaseModel, Field

from graph import BudgetExceeded, _call, _sb, oa, sb_get
import goal_plans
import forecast as fc
import irl

RULES = json.load(open(Path(__file__).resolve().parent.parent / "frontend" / "app" / "prospects" / "signal-rules.json"))
W = RULES["weights"]
STALE_HOURS = 20
MATCHES = int(os.environ.get("MATCHES", "10"))   # the ten /matches shows (matches.js TOP): the ONLY people the pipeline prospects
# Scraped evidence survives a refresh that no longer sees it: a search that misses a page one night does not unsay it.
KEEP_KINDS = ("opening", "talk", "status", "organising", "student_note", "grant", "deadline", "hiring_phrase")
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
    # UTC, like Postgres' current_date and the timestamps in every row; the machine's local date would trail it by an evening.
    return dt.datetime.now(dt.timezone.utc).date()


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
    return rows + photo_signals(author_id, user_id)


def photo_signals(author_id: str, user_id: str) -> list[dict]:
    """A face match from the user's own group photo (faces/web.py -> user_links source 'photo'): they have met."""
    links = sb_get("user_links", user_id=user_id, author_id=author_id, source="photo", select="strength,updated_at,upload_id")
    return [row("photo", l.get("upload_id") or "photo", "In a photo with you", W["photo"], (l.get("updated_at") or "")[:10] or None,
                f"Face match at {float(l['strength']):.2f} similarity in a photo you uploaded.", None) for l in links]


def web_signals(e: dict, author_id: str, user_city: str | None, urls: list[str]) -> list[dict]:
    """Enrichment fields (from candidates.profile, written by graph.py) to signal rows."""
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
        works = oa("/works", filter=f"authorships.author.id:{author_id},from_publication_date:{since},type:article|preprint|review", per_page=25,
                   sort="publication_date:desc", select="id,display_name,publication_date,primary_location,doi")["results"]
        # Deposits are not papers: Zenodo and Code Ocean DOIs, and titles that announce code or a replication package.
        deposit = lambda w: re.search(r"10\.5281/|10\.24433/", w.get("doi") or "") or re.match(r"(code|replication|reproducib|data(set)?\b|supplementary)", (w.get("display_name") or "").lower())
        works = [w for w in works if not deposit(w)][:3]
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


# --- goal-driven signals (goal_plans.py) and the action item ------------------------------------------

SOCIAL = ("linkedin.com", "bsky.app", "x.com", "twitter.com")


def deep_signals(goal: str, p: dict, cand: dict | None, profile: dict) -> list[dict]:
    """The goal's fetch plan for one prospect, read once, as signal rows. Design:
    docs/superpowers/specs/2026-12-05-goal-signals-design.md. A failure here costs this prospect's deep rows only."""
    prof = (cand or {}).get("profile") or {}
    person = {"name": p["label"], "institution": p.get("institution") or prof.get("institution"), "homepage": prof.get("homepage")}
    aid = p["author_id"]
    found = goal_plans.plan(goal, person)
    out = []
    seen_grants = set()
    for g in (found.get("nih") or []) + (found.get("nsf") or []):
        if not g.get("start"):
            continue
        sig = (g.get("funder"), (g.get("title") or "")[:60].lower(), g["start"][:7])   # NIH lists one award once per fiscal year
        if sig in seen_grants:
            continue
        seen_grants.add(sig)
        months = (today() - dt.date.fromisoformat(g["start"])).days / 30.44
        amt = f" · ${int(g['amount']):,}" if g.get("amount") else ""
        out.append(row("grant", g["url"], f"{g['funder']} funding started {g['start'][:7]}: {(g.get('title') or '')[:90]}", W["grant"] + (1 if -3 <= months <= 6 else 0),
                       g["start"], f"{g.get('org') or ''}{amt}. New money is when a group hires.", g["url"]))
    for a in found.get("arxiv") or []:
        out.append(row("new_paper", a["url"].rsplit("/", 1)[-1], "New preprint: " + a["title"][:120], W["new_preprint"], a["date"], a.get("abstract"), a["url"]))
    try:
        r = goal_plans.read(goal, person, found)
    except BudgetExceeded as ex:
        print("deep read skipped:", ex, file=sys.stderr); r = None
    except Exception as ex:
        print(f"deep read failed for {p['label']}:", ex, file=sys.stderr); r = None
    if not r:
        return out
    src = r.source_url or f"https://openalex.org/{aid}"
    snippet_only = any(d in (r.source_url or "") for d in SOCIAL)
    hit_text = " ".join(f"{h.get('title', '')} {h.get('snippet', '')}" for h in (found.get("hits") or []) if h.get("url") == r.source_url)
    hit_date = next((iso(h.get("date")) for h in (found.get("hits") or []) if h.get("url") == r.source_url and h.get("date")), None)   # Brave and Exa date their results
    page_text = " ".join(pg.get("text", "")[:1500] for pg in (found.get("pages") or []) if pg.get("url") == r.source_url)
    stale = lambda d: d and (today() - dt.date.fromisoformat(d)).days > goal_plans.STALE_DAYS
    if goal == "job":
        if r.opening and (r.opening_role or "").lower() == "phd":
            r.opening = None   # a PhD place is not a job for someone looking for a post; the supervisor plan reads those
        if r.opening:
            when = iso(r.opening_date) or hit_date or goal_plans.date_hint(src, r.opening, hit_text, page_text)
            if stale(when):
                print(f"stale opening skipped for {p['label']}: {when} {src}", file=sys.stderr)
                out.append({"_stale_url": src})
            else:
                out.append(row("opening", goal_plans.evidence_key(src), f"Hiring: {r.opening_role or 'position'}" + (f", closes {r.closing_date}" if r.closing_date else ""),
                               W["opening"], when, r.opening + (f" (closes {r.closing_date})" if r.closing_date else "") + ("" if when else " · undated"), src, inferred=snippet_only or not when))
        if r.hiring_phrase and not r.opening:
            when = hit_date or goal_plans.date_hint(src, r.hiring_phrase, hit_text, page_text)
            if stale(when):
                out.append({"_stale_url": src})
            else:
                out.append(row("hiring_phrase", goal_plans.evidence_key(src), "Their page says they are hiring", W["hiring_phrase"], when, r.hiring_phrase, src, inferred=snippet_only or not when))
    elif goal == "supervisor":
        if r.taking == "yes" or (r.note and r.taking != "no"):
            out.append(row("student_note", "current", "Taking students" if r.taking == "yes" else "Guidance for prospective students", W["student_note"], None,
                           (r.note or "") + (f" How to apply: {r.how_to_apply}" if r.how_to_apply else ""), src))
        elif r.taking == "no":
            out.append(row("student_note", "current", "Not taking students", W["student_note_closed"], None, r.note, src))
        if d := iso(r.deadline):
            days = (dt.date.fromisoformat(d) - today()).days
            if days >= -7:
                out.append(row("deadline", d, f"Application deadline {d}", W["deadline"] if days <= 60 else 0.5, d, r.how_to_apply, src))
        was = prof.get("group_size")
        if r.people_listed and was and r.people_listed <= was - 2:
            out.append(row("lab_room", "current", f"Group shrank from {was} to {r.people_listed}", W["lab_room"], None, "Counted on their people page against the last run.", src, inferred=True))
    else:
        talk_date = iso(r.talk_date) or hit_date or goal_plans.date_hint(src, r.talk, hit_text, page_text)
        if r.talk and stale(talk_date):
            r.talk = None   # a seminar from two years ago is not upcoming
        out += web_signals({"upcoming_talk": r.talk or "none", "talk_date": talk_date, "talk_venue": r.talk_venue, "talk_city": r.talk_city}, aid, profile.get("city"), [src])
        if r.organising:
            out.append(row("organising", iso(r.organising_date) or "current", "Organising: " + r.organising[:100], W["organising"], r.organising_date, r.organising, src))
    return out


# --- the forecast: backtest.py's model on this person's live papers --------------------------------------

_prior_cache: dict[str, dict[int, int]] = {}


def live_papers(author_id: str, since_year: int) -> list[dict]:
    """The person's recent papers in forecast.py's shape: the atlas first (the SAME rows the model was fit on), else OpenAlex."""
    rows = sb_get("papers", select="paper_id,year,primary_topic,author_ids,authorships,venue", author_ids=f"cs.{{{author_id}}}", year=f"gte.{since_year}")
    out = []
    for r in rows:
        if not r.get("year"):
            continue
        pos = {((a.get("author") or {}).get("id") or "").rsplit("/", 1)[-1]: a for a in (r.get("authorships") or [])}
        first = next((aid for aid, a in pos.items() if a.get("author_position") == "first"), None)
        last = next((aid for aid, a in pos.items() if a.get("author_position") == "last"), None)
        li = ((pos.get(last) or {}).get("institutions") or [{}])[0].get("id") if last else None
        out.append({"year": r["year"], "topic": r.get("primary_topic") or "", "first": first, "last": last, "authors": r.get("author_ids") or [],
                    "last_inst": (li or "").rsplit("/", 1)[-1] or None, "venue": r.get("venue")})
    if len(out) >= 10:   # a web find has a handful of atlas papers at most; its real record is on OpenAlex
        return out
    # KEEP the atlas rows: OpenAlex runs out of credit most days and a few papers still forecast, while an empty
    # list drops the forecast off the card entirely. The SAME last resort as atlas_counts() below.
    atlas, out = out, []
    try:
        works = oa("/works", filter=f"authorships.author.id:{author_id},from_publication_date:{since_year}-01-01,type:article|preprint|review",
                   per_page=200, select="id,publication_year,primary_topic,authorships,primary_location")["results"]
    except Exception as ex:
        print(f"forecast papers failed for {author_id}, using the atlas:", str(ex)[:80], file=sys.stderr)
        return atlas
    for w in works:
        auths = w.get("authorships") or []
        ids = [((a.get("author") or {}).get("id") or "").rsplit("/", 1)[-1] for a in auths]
        first = next((i for i, a in zip(ids, auths) if a.get("author_position") == "first"), None)
        last = next((i for i, a in zip(ids, auths) if a.get("author_position") == "last"), None)
        la = next((a for a in auths if a.get("author_position") == "last"), {})
        li = ((la.get("institutions") or [{}])[0].get("id") or "").rsplit("/", 1)[-1] or None
        out.append({"year": w.get("publication_year"), "topic": ((w.get("primary_topic") or {}).get("display_name") or ""), "first": first, "last": last,
                    "authors": [i for i in ids if i], "last_inst": li, "venue": ((w.get("primary_location") or {}).get("source") or {}).get("display_name")})
    return out or atlas


def atlas_counts(author_id: str) -> dict[int, int]:
    """Papers per year from the atlas for one author: the fallback when OpenAlex is out of credit (it was, the whole
    demo day). Rows are year only, so even a prolific author is a few KB."""
    try:
        rows = sb_get("papers", select="year", author_ids=f"cs.{{{author_id}}}", year="gte.2010", limit="2000")
    except Exception:
        return {}
    out: dict[int, int] = {}
    for r in rows:
        if r.get("year"):
            out[r["year"]] = out.get(r["year"], 0) + 1
    return out


def prefetch_priors(ids: list[str]) -> None:
    """counts_by_year for many authors in batches of 50: one request instead of one per coauthor (46 for one prolific
    group). When OpenAlex refuses (429: credit spent), the atlas answers per author, ten at a time."""
    todo = [i for i in dict.fromkeys(ids) if i and i not in _prior_cache]
    missing = []
    for i in range(0, len(todo), 50):
        chunk = todo[i:i + 50]
        try:
            rows = oa("/authors", filter="ids.openalex:" + "|".join(chunk), per_page=50, select="id,counts_by_year")["results"]
        except Exception as ex:
            print("prior prefetch via OpenAlex failed, using the atlas:", str(ex)[:80], file=sys.stderr)
            missing += chunk
            continue
        for r in rows:
            _prior_cache[r["id"].rsplit("/", 1)[-1]] = {c["year"]: c["works_count"] for c in r.get("counts_by_year") or []}
        for a in chunk:
            _prior_cache.setdefault(a, {})   # unknown to OpenAlex: no prior papers
    if missing:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=10) as pool:
            for a, c in zip(missing, pool.map(atlas_counts, missing)):
                _prior_cache[a] = c


def prior_papers(author_id: str, before_year: int) -> int:
    """An author's papers before a year, from OpenAlex counts_by_year (one request per author, cached for the run),
    else from the atlas."""
    if author_id not in _prior_cache:
        try:
            cby = oa(f"/authors/{author_id}", select="counts_by_year").get("counts_by_year") or []
            _prior_cache[author_id] = {c["year"]: c["works_count"] for c in cby}
        except Exception:
            _prior_cache[author_id] = atlas_counts(author_id)
    return sum(n for y, n in _prior_cache[author_id].items() if y < before_year)


def forecast_for(goal: str, author_id: str, papers: list[dict] | None = None) -> dict | None:
    y = today().year
    try:
        papers = [p for p in (papers if papers is not None else live_papers(author_id, y - 4)) if p.get("year")]
        prefetch_priors([author_id] + [a for p in papers for a in p["authors"] if a != author_id])
        cby = _prior_cache.get(author_id) or {}
        start = min((yy for yy in cby if yy >= 2010), default=None)
        total = sum(n for yy, n in cby.items() if 2010 <= yy <= y) or None
        out = fc.forecast_for(goal, author_id, papers, prior_papers, year=y, career_start=start, total_papers=total)
        if out:
            out["n_papers"] = len(papers)   # how much record it saw: refresh() keeps the fuller of two forecasts
        return out
    except Exception as ex:   # ponytail: no forecast is a missing line on the card, never a failed refresh
        print(f"forecast failed for {author_id}:", ex, file=sys.stderr)
        return None


def pick_forecast(new: dict | None, stored: dict | None) -> dict | None:
    """The forecast built on more papers wins. When OpenAlex is out of credit live_papers() falls back to the handful of
    atlas rows, and a thin record reads as a quiet group: taking it would halve every number for a day and re-arm the
    monitor's forecast watch at the wrong level, so it would fire the moment credit came back (see arm_watch)."""
    if new and (stored or {}).get("n_papers", 0) > new.get("n_papers", 0):
        return stored
    return new


def forecast_text(f: dict | None) -> str:
    if not f:
        return ""
    drivers = ", ".join(d["text"] for d in f["drivers"][:2])
    return f" {int(round(f['p'] * 100))}% chance they {f['label']} in the next 12 months ({f['lift']}× typical)" + (f": {drivers}." if drivers else ".")


attending_rows: dict[str, list[dict]] = {}   # user_id -> attending rows, loaded once by run()


def action_for(goal: str, signals: list[dict], p: dict, cand: dict | None, day: dt.date, f: dict | None = None, meet: list[dict] | None = None) -> dict:
    """ONE thing to do, with where and when, or what to watch for. The monitor (approach_rules + --stale) watches
    `watch`; the page shows `text`. Reads the stored rows, so it is the same after a graph-only pass."""
    by = lambda k: sorted((s for s in signals if s["kind"] == k), key=lambda s: s.get("happened_on") or "9", reverse=False)
    path = (cand or {}).get("path") or []
    # The source is someone the user knows (user_links 'known'): they are the one to ask. Otherwise the source is the
    # embedding's stand-in and the first real hop is.
    first_known = bool(path) and path[0].get("author_id") in known_links
    hop = path[0] if first_known and len(path) > 1 else (path[1] if len(path) > 2 else None)
    via = f" Ask {hop['name']} for the introduction." if hop and hop.get("name") else ""
    soon = lambda s: s.get("happened_on") and day.isoformat() <= s["happened_on"][:10] <= (day + dt.timedelta(days=90)).isoformat()
    talks = [s for s in by("talk") if soon(s)]
    if talks:
        t = talks[0]
        return {"kind": "talk", "text": f"Go to their talk and introduce yourself afterwards.{via}", "when": t["happened_on"], "where": t["title"].replace("Talk at ", ""), "url": t.get("source_url"), "watch": "talk"}
    # A dated chance to meet within four months beats writing cold: a conference they publish at, or an event you share.
    near = [m for m in (meet or []) if m.get("when") and 0 <= (dt.date.fromisoformat(m["when"]) - day).days <= 120 and m["kind"] in ("conference", "attending")]
    if near:
        m = near[0]
        return {"kind": "irl", "text": f"Meet them at {m['title']}: write two weeks before to ask for twenty minutes there.{via}", "when": m["when"], "where": m.get("where"), "url": m.get("url"), "watch": "forecast" if f else "opening"}
    if goal == "job":
        if op := by("opening"):
            o = op[0]
            close = (o.get("detail") or "")
            m = re.search(r"closes (\d{4}-\d{2}-\d{2})", close)
            return {"kind": "opening", "text": f"Apply: {o['title'].replace('Hiring: ', '')}.{via}", "when": m.group(1) if m else (o.get("happened_on") or None), "where": p.get("institution"), "url": o.get("source_url"), "watch": "opening"}
        if hp := by("hiring_phrase"):
            return {"kind": "hiring", "text": f"Email now: their page says '{(hp[0].get('detail') or '')[:90]}'.{via}", "when": None, "where": p.get("institution"), "url": hp[0].get("source_url"), "watch": "opening"}
        if gr := [s for s in by("grant") if s.get("happened_on") and (day - dt.date.fromisoformat(s["happened_on"][:10])).days < 400]:
            g = gr[-1]
            return {"kind": "grant", "text": f"Write within the month: {g['title'].split(':')[0]}. Groups hire in the first months of a grant.{via}", "when": None, "where": p.get("institution"), "url": g.get("source_url"), "watch": "opening"}
        return {"kind": "watch", "text": (f"No posting yet.{forecast_text(f)}" if f else "Nothing posted yet.") + f" Watching for an opening, new funding and a change in the forecast.{via}", "when": None, "where": None, "url": None, "watch": "forecast" if f else "opening"}
    if goal == "supervisor":
        sn = by("student_note")
        if sn and float(sn[0]["weight"]) < 0:
            return {"kind": "hold", "text": "Not taking students right now. Watching for that to change.", "when": None, "where": None, "url": sn[0].get("source_url"), "watch": "opening"}
        dl = [s for s in by("deadline") if s.get("happened_on") and s["happened_on"][:10] >= day.isoformat()]
        if sn:
            return {"kind": "students", "text": f"Email them the way they ask: {(sn[0].get('detail') or '')[:120]}{via}", "when": dl[0]["happened_on"] if dl else None, "where": p.get("institution"), "url": sn[0].get("source_url"), "watch": "opening"}
        if dl:
            return {"kind": "deadline", "text": f"Apply before the deadline; write to them two weeks ahead.{via}", "when": dl[0]["happened_on"], "where": p.get("institution"), "url": dl[0].get("source_url"), "watch": "opening"}
        if gr := by("grant"):
            return {"kind": "grant", "text": f"Write now: new funding ({gr[-1]['title'].split(':')[0]}) funds students.{via}", "when": None, "where": p.get("institution"), "url": gr[-1].get("source_url"), "watch": "opening"}
        return {"kind": "watch", "text": (f"No intake note yet.{forecast_text(f)}" if f else "No intake note yet.") + f" Watching for openings, funding and a change in the forecast.{via}", "when": None, "where": None, "url": None, "watch": "forecast" if f else "opening"}
    # collaboration
    if cy := by("cites_you"):
        return {"kind": "cites_you", "text": f"They cited you: reply about {cy[-1]['title'].replace('Cited your work: ', '')[:80]}.{via}", "when": cy[-1].get("happened_on"), "where": None, "url": cy[-1].get("source_url"), "watch": "new_paper"}
    if org := by("organising"):
        return {"kind": "organising", "text": f"Submit or offer to help: {org[0]['title'].replace('Organising: ', '')[:90]}.", "when": org[0].get("happened_on"), "where": None, "url": org[0].get("source_url"), "watch": "talk"}
    if np_ := sorted(by("new_paper"), key=lambda s: s.get("happened_on") or "", reverse=True):
        n = np_[0]
        return {"kind": "paper", "text": f"Write with one specific question about '{n['title'].split(': ', 1)[-1][:80]}'.{via}", "when": n.get("happened_on"), "where": None, "url": n.get("source_url"), "watch": "new_paper"}
    return {"kind": "watch", "text": (f"No live thread yet.{forecast_text(f)}" if f else "No live thread yet.") + f" Watching for their next paper, talk, citation and a change in the forecast.{via}", "when": None, "where": None, "url": None, "watch": "forecast" if f else "new_paper"}


def arm_watch(user_id: str, author_id: str, watch: str, p: float | None = None) -> None:
    """The monitor watches what the action named, unless the user already set a rule of their own. A forecast watch
    remembers the probability it was armed at, so 'the outlook changed' has a number behind it."""
    _sb().post("/approach_rules", json=[{"user_id": user_id, "author_id": author_id, "trigger": watch, "draft": True, "armed_p": p}],
               headers={"Prefer": "return=minimal,resolution=ignore-duplicates"}).raise_for_status()


# --- the verdict, as the page computes it (frontend/app/prospects/verdict.js) ------------------------

GOALS, NO_DECAY, HALF_LIFE, TH, SEASON = RULES["goals"], RULES["no_decay"], RULES["half_life_months"], RULES["thresholds"], RULES["season"]
CAPS = RULES.get("caps", {})


def goal_type(g: str | None) -> str:
    return g if g in ("supervisor", "job") else "collaboration"


def decayed(sig: dict, day: dt.date) -> float:
    if sig["kind"] in NO_DECAY or not sig.get("happened_on"):
        return float(sig["weight"])
    months = max(0.0, (day - dt.date.fromisoformat(sig["happened_on"][:10])).days / 30.44)
    return float(sig["weight"]) * 0.5 ** (months / HALF_LIFE)


def season_rows(goal: str, day: dt.date) -> list[dict]:
    s = SEASON.get(goal)
    if not s:
        return []
    if day.month in s["open"]:
        return [{"kind": "season", "key": "open", "weight": W["season"], "title": "Application season is open", "happened_on": None}]
    if day.month in s["closed"]:
        return [{"kind": "season", "key": "closed", "weight": W["season_closed"], "title": "Between application cycles", "happened_on": None}]
    return []


def verdict(signals: list[dict], goal: str, day: dt.date) -> tuple[str, float, list[dict]]:
    """(level, score, reasons): the SAME numbers the page shows, so a rule fires exactly when the user sees 'Approach now'."""
    g = goal_type(goal)
    scored = [{**x, "value": decayed(x, day)} for x in signals if not GOALS.get(x["kind"]) or g in GOALS[x["kind"]]]
    hold = next((x for x in scored if x["kind"] == "status"), None)
    # A kind's total is capped: five new papers say "active", not "five times as approachable".
    by_kind: dict[str, float] = {}
    for x in scored:
        by_kind[x["kind"]] = by_kind.get(x["kind"], 0.0) + x["value"]
    score = sum(min(v, CAPS[k]) if k in CAPS and v > 0 else v for k, v in by_kind.items())
    reasons = ([hold] if hold else []) + sorted((x for x in scored if x is not hold), key=lambda x: -abs(x["value"]))[:3]
    level = "hold" if hold or score < TH["wait"] else "now" if score >= TH["now"] else "soon" if score >= TH["soon"] else "wait"
    return level, score, reasons[:3]


# --- automations: what the user asked Prospect to wait for --------------------------------------------

class Draft(BaseModel):
    """The user's first message to the first hop, asking for the introduction."""
    subject: str = Field(description="Under eight words")
    body: str = Field(description="Under 150 words: the ask, built on the shared thread that makes it natural, then "
                                  "'Things I'd like to talk about:' with two or three '- ' talking points, each naming a shared thread")


TRIGGER_TEXT = {"approach_now": "the verdict turned to approach now", "opening": "an opening was posted", "talk": "a talk is coming up",
                "new_paper": "a new paper came out", "date": "the date you chose arrived"}


def fires_sentence(rule: dict, signals: list[dict], day: dt.date, profile: dict, meet: list[dict]) -> str | None:
    """The watch sentence from /matches (approach_rules.triggers): the odds pass a threshold, they are speaking somewhere
    (anywhere, or in the user's city), or they publish (anything, in the user's corner, or citing the user)."""
    t = rule.get("triggers") or {}
    since = rule["created_at"][:10]
    newer = lambda kind: [x for x in signals if x["kind"] == kind and ((x["happened_on"] >= since) if x.get("happened_on") else (x.get("created_at") or "") >= rule["created_at"])]
    if t.get("odds"):
        f = forecast_now.get(rule["author_id"])
        armed = float(t["odds"].get("armed") or 0)
        # Crossing, not standing: the threshold must be above the odds at arming, and the odds must now be at or past it.
        if f and float(t["odds"].get("p") or 1) > armed and f["p"] >= float(t["odds"].get("p") or 1):
            return f"The odds passed {int(round(float(t['odds']['p']) * 100))}%: now {int(round(f['p'] * 100))}% (" + ", ".join(d["text"] for d in f["drivers"][:2]) + ")"
    if t.get("travel"):
        city = (profile.get("city") or "").lower()
        for o in meet or []:
            if o.get("kind") not in ("talk", "conference", "attending") or not o.get("when"):
                continue
            if (dt.date.fromisoformat(o["when"]) - day).days > 180:
                continue
            if t["travel"].get("where") == "city" and not (city and city in (o.get("where") or "").lower()):
                continue
            if o["kind"] == "conference" and (dt.date.fromisoformat(o["when"]) - day).days > 21:
                continue   # a meeting they publish at: two weeks before, not months
            return f"They will be at {o['title']}" + (f" in {o['where']}" if o.get("where") else "") + f" on {o['when']}"
    if t.get("interest"):
        kind = t["interest"].get("kind") or "corner"
        if kind == "cites":
            hit = newer("cites_you")
            if hit:
                return "They cited your work: " + hit[0]["title"].replace("Cited your work: ", "")
        else:
            hit = newer("new_paper")
            if kind == "corner":
                words = [w.lower() for w in re.findall(r"[A-Za-z]{4,}", (profile.get("interests") or "") + " " + ((profile.get("onboarding") or {}).get("goal") or ""))]
                hit = [x for x in hit if any(w in (x["title"] + " " + (x.get("detail") or "")).lower() for w in words)]
            if hit:
                return hit[0]["title"]
    return None


def fires(rule: dict, signals: list[dict], level: str, day: dt.date) -> str | None:
    """The reason a rule fires today, or None. Signal rows are the prospect's current ones."""
    since = rule["created_at"][:10]
    # A dated row is new when its DATE is after the rule; created_at decides only for undated rows. A refresh that rewrote
    # a row must not make an old paper look new.
    newer = lambda kind: [x for x in signals if x["kind"] == kind and ((x["happened_on"] >= since) if x.get("happened_on") else (x.get("created_at") or "") >= rule["created_at"])]
    t = rule["trigger"]
    if t == "approach_now":
        return "The verdict is approach now." if level == "now" else None
    if t == "opening":
        hit = newer("opening")
        return f"Opening posted: {hit[0].get('detail') or hit[0]['title']}" if hit else None
    if t == "talk":
        hit = [x for x in signals if x["kind"] == "talk" and x.get("happened_on") and day.isoformat() <= x["happened_on"][:10] <= (day + dt.timedelta(days=90)).isoformat()]
        return f"{hit[0]['title']} on {hit[0]['happened_on'][:10]}" if hit else None
    if t == "new_paper":
        hit = newer("new_paper")
        return hit[0]["title"] if hit else None
    if t == "date":
        return "The date you chose arrived." if rule.get("on_date") and day.isoformat() >= rule["on_date"] else None
    if t == "forecast":
        for kind, word in (("opening", "Opening posted"), ("talk", "Talk announced"), ("grant", "New funding"), ("student_note", "Intake note")):
            hit = newer(kind)
            if hit:
                return f"{word}: {hit[0].get('detail') or hit[0]['title']}"
        f = forecast_now.get(rule["author_id"])
        armed = float(rule.get("armed_p") or 0)
        if f and (f["p"] >= max(2 * f["base_rate"], armed + 0.15)):
            return f"The forecast rose to {int(round(f['p'] * 100))}% (from {int(round(armed * 100))}%): " + ", ".join(d["text"] for d in f["drivers"][:2])
    return None


def _norm(x) -> str:
    return " ".join(str(x or "").lower().split())


def _interests(person: dict | None) -> list[str]:
    """Topic names at the grains two people can share: OpenAlex topics, then subfields, then fields."""
    person = person or {}
    rt = person.get("research_topics") if isinstance(person.get("research_topics"), list) else []
    out = [*(person.get("topics") or []), *(t.get("display_name") for t in rt),
           person.get("subfield"), *((t.get("subfield") or {}).get("display_name") for t in rt),
           person.get("field"), *((t.get("field") or {}).get("display_name") for t in rt)]
    seen, keep = set(), []
    for t in out:
        if t and _norm(t) not in seen:
            seen.add(_norm(t)); keep.append(str(t).strip())
    return keep


def _shared(a: dict | None, b: dict | None, n: int = 3) -> list[str]:
    """What both work on, most specific first (the order _interests keeps)."""
    theirs = {_norm(t) for t in _interests(b)}
    return [t for t in _interests(a) if _norm(t) in theirs][:n]


def _edge_thread(near: dict, hop: dict, titles: dict[str, dict], departments: dict[tuple, str]) -> str:
    """The link itself, in words: the strongest common ground there is between two people on the route."""
    t = hop.get("via_type")
    if t == "coauthor":
        n = hop.get("joint_papers") or 1
        paper = next((titles[i] for i in hop.get("evidence_paper_ids") or [] if i in titles), None)
        named = f'"{paper["title"]}" ({paper.get("year")})' if paper else ""
        if n == 1:
            return f"wrote a paper together: {named}" if named else f"wrote a paper together{' in ' + str(hop['last_joint_year']) if hop.get('last_joint_year') else ''}"
        return f"wrote {n} papers together{', last in ' + str(hop['last_joint_year']) if hop.get('last_joint_year') else ''}{', including ' + named if named else ''}"
    if t == "same_department":
        d = departments.get((near.get("author_id"), hop.get("author_id")))
        return f"work in the same department{': ' + d if d else ''}"
    if t == "instructor":
        course = re.sub(r"\s*\(.*\)$", "", re.sub(r"^course:\s*", "", hop.get("source") or ""))
        return f"one likely took a course the other taught{': ' + course if course else ''} (an inference from course listings)"
    if t == "photo":
        return "appear in a photo together (a face match)"
    if t == "similar":
        return "work on the same problem, with no joint paper yet (an inference from their research)"
    return t or "linked"


def route_threads(profile: dict, path: list[dict], target_card: dict | None) -> tuple[list[dict], list[str]]:
    """The route as the user lives it, one entry per introduction: who, and what the two people share.
    Everything here comes from rows already in Supabase (no model, no OpenAlex), so the draft can only cite
    common ground that is real. Returns (steps, what the user shares with the target directly)."""
    path = sorted(path or [], key=lambda r: r.get("step") or 0)
    ids = [r["author_id"] for r in path if r.get("author_id")]
    people, titles, departments = {}, {}, {}
    try:
        if ids:
            people = {r["author_id"]: r for r in sb_get("researchers", author_id=f"in.({','.join(ids)})",
                                                         select="author_id,name,institution,department,topics,research_topics")}
        ev = [i for r in path for i in (r.get("evidence_paper_ids") or [])[:5]]
        if ev:
            titles = {w["paper_id"]: w for w in sb_get("papers", paper_id=f"in.({','.join(ev)})", select="paper_id,title,year") if w.get("title")}
        for near, hop in zip(path, path[1:]):
            if hop.get("via_type") == "same_department":
                e = sb_get("researcher_edges", type="same_department", select="department", limit=1,
                           **{"or": f"(and(a.eq.{near['author_id']},b.eq.{hop['author_id']}),and(a.eq.{hop['author_id']},b.eq.{near['author_id']}))"})
                if e and e[0].get("department"):
                    departments[(near["author_id"], hop["author_id"])] = e[0]["department"]
    except Exception as ex:                          # the draft still ships on the route alone
        print("draft threads:", ex, file=sys.stderr)
    cand = profile.get("candidate") or {}
    anchored = not profile.get("author_id")
    me = {"name": "you", "topics": [*(cand.get("topics") or []), *re.split(r"[,;\n]", profile.get("interests") or "")],
          "subfield": cand.get("subfield"), "field": cand.get("field"),
          "research_topics": None if anchored else (people.get(ids[0]) or {}).get("research_topics") if ids else None}
    who = lambda r: {**(people.get(r.get("author_id")) or {}), "name": r.get("name") or (people.get(r.get("author_id")) or {}).get("name") or r.get("author_id")}
    # Anchored, path[0] is the person the user knows; in the graph, path[0] IS the user.
    chain = [me, *map(who, path if anchored else path[1:])]
    hops = [None, *path[1:]] if anchored else path[1:]
    steps = []
    for i, (near, far) in enumerate(zip(chain, chain[1:])):
        hop = hops[i]
        steps.append({"from": near["name"], "to": far["name"],
                      "link": "someone you already know" if hop is None else _edge_thread(path[i - 1 if anchored else i], hop, titles, departments),
                      "both_work_on": _shared(near, far)})
    return steps, _shared(me, target_card or (chain[-1] if len(chain) > 1 else None))


def draft_message(profile: dict, prospect: dict, cand: dict | None, reason: str) -> Draft:
    """The first message of the route, written around the theme of Prospect: the user's existing connections
    grow outward through common similarities. Every introduction on the route rests on something the two
    people share (a joint paper, a department, a course, a topic both work on); the message names the thread
    that makes the next introduction natural, and closes with talking points that carry the user's own work
    toward the target's, each tied to a thread from route_threads."""
    path = sorted((cand or {}).get("path") or [], key=lambda r: r.get("step") or 0)
    anchored = not profile.get("author_id")
    # The first person to write to: the anchor the user knows, else the first hop; nobody between -> the target.
    on_route = path if anchored else path[1:]         # in the graph, path[0] is the user
    first = on_route[0] if len(on_route) > 1 else None
    nxt = (on_route[1].get("name") or prospect["label"]) if first else prospect["label"]
    steps, carried = route_threads(profile, path, (cand or {}).get("profile"))
    to = f"{first['name']} ({first.get('institution') or 'institution unknown'})" if first else f"{prospect['label']} ({prospect.get('institution') or 'institution unknown'})"
    goal = (profile.get("onboarding") or {}).get("goal") or profile.get("interests") or ""
    target = (cand or {}).get("profile") or {}
    route = "\n".join(f"  {i + 1}. {s['from']} -> {s['to']}: {s['link']}" + (f"; both work on {', '.join(s['both_work_on'])}" if s["both_work_on"] else "")
                      for i, s in enumerate(steps)) or "  (no route on record)"
    prompt = (
        "Prospect helps people reach someone new through the people they already know. Its idea: your existing "
        "connections grow outward through common similarities, and every introduction works because two people "
        "already share something real.\n\n"
        f"You are {profile.get('display_name')}, {profile.get('career_stage') or 'a researcher'} at {profile.get('institution') or 'a university'}, "
        f"working toward: {goal or 'a conversation about shared research'}.\n"
        f"You want to reach {prospect['label']} ({prospect.get('institution') or 'institution unknown'}), who works on "
        f"{', '.join((target.get('topics') or [])[:4]) or 'related questions'}. The moment: {reason}\n"
        f"The route, one introduction per line, with what each pair shares (facts from the data):\n{route}\n"
        f"What you already share with {prospect['label']}: {', '.join(carried) if carried else 'nothing on record; bridge through the route'}.\n\n"
        + (f"Write the email to {to}, asking for an introduction to {nxt}. Say in one sentence why that introduction is a natural one, "
           f"naming the shared thread between {first['name']} and {nxt} from the route. "
           if first else f"Write the email to {to}, introducing yourself directly. Open with the thread you share. ")
        + f"Then one sentence on how your work connects to {prospect['label']}'s, and offer to send a short note they can forward. "
        f"End with a line \"Things I'd like to talk about:\" and two or three short bullet points (\"- \"), each one a concrete "
        f"talking point that names a shared thread from the route and moves your interests one step closer to {prospect['label']}'s work.\n"
        "Rules: cite only the threads above; never invent papers, meetings or relationships. A course link or a same-problem link is an "
        "inference, so word it as likely. No flattery, no exclamation marks, no meta-commentary, no gendered pronouns. Under 150 words "
        "including the bullets. Sign with your first name.")
    try:
        return _call(prompt, Draft, main=True)   # the words the user sends: Sonnet when a key is set, like graph.py's MAIN
    except Exception as ex:                          # budget or model trouble: a plain template still ships
        print("draft fell back to the template:", ex, file=sys.stderr)
        name = first["name"] if first else prospect["label"]
        thread = next((s["link"] for s in steps if s["link"] != "someone you already know"), None)
        points = [f"- {t}" for t in carried[:2]] or [f"- {s['link']}" for s in steps[1:3]]
        return Draft(subject=f"Introduction to {prospect['label']}" if first else "Reaching out",
                     body=f"Hi {name.split()[0]},\n\n{reason} Would you be open to {'introducing me to ' + nxt if first else 'a short conversation'}?"
                          f"{' You and ' + nxt + ' ' + thread + '.' if first and thread else ''} "
                          f"I work on {profile.get('interests') or 'related questions'} at {profile.get('institution') or 'my institution'}."
                          + (f"\n\nThings I'd like to talk about:\n" + "\n".join(points) if points else "")
                          + f"\n\nThanks,\n{(profile.get('display_name') or '').split()[0] if profile.get('display_name') else ''}")


forecast_now: dict[str, dict] = {}   # author_id -> this run's forecast, read by fires() for the forecast trigger
known_links: set[str] = set()         # author ids the user says they know (user_links source 'known'), loaded by run()


def automations(user_id: str, profile: dict, prospects: dict[str, dict], candidates: dict[str, dict]) -> int:
    """Fire every unfired rule whose moment has come. Returns how many fired."""
    r = _sb().get("/approach_rules", params={"user_id": f"eq.{user_id}", "fired_at": "is.null"})
    r.raise_for_status()
    fired = 0
    day = today()
    goal = profile.get("goal_type") or ("supervisor" if re.search(r"undergrad|master|phd|student", profile.get("career_stage") or "", re.I) else None)
    for rule in r.json():
        p = prospects.get(rule["author_id"])
        if not p:
            continue
        sigs = sb_get("signals", user_id=user_id, author_id=rule["author_id"]) + season_rows(goal_type(goal), day)
        level, _, _ = verdict(sigs, goal, day)
        reason = fires_sentence(rule, sigs, day, profile, p.get("irl") or []) if rule.get("triggers") else fires(rule, sigs, level, day)
        if not reason:
            continue
        upd = {"fired_at": dt.datetime.now(dt.timezone.utc).isoformat(), "fired_reason": reason}
        draft = (rule.get("triggers") or {}).get("draft", rule.get("draft")) if rule.get("triggers") else rule.get("draft")
        if draft:
            d = draft_message(profile, p, candidates.get(rule["author_id"]), reason)
            upd |= {"draft_subject": d.subject, "draft_body": d.body}
        db_patch("approach_rules", upd, user_id=user_id, author_id=rule["author_id"])
        fired += 1
    return fired


# --- the stage ---------------------------------------------------------------------------------

def selected(candidates: list[dict]) -> list[dict]:
    """The ten the user sees on /matches: the best MATCHES by rank, each with an author id (connect.py's when it routed,
    else the OpenAlex id from the profile, which is how the page itself falls back)."""
    out = []
    for c in sorted(candidates, key=lambda c: c.get("rank") or 0)[:MATCHES]:
        aid = c.get("author_id") or (c.get("profile") or {}).get("openalex_id")
        if aid:
            out.append({**c, "author_id": aid})
    return out


def seed(user_id: str, candidates: list[dict], existing: dict[str, dict]) -> dict[str, dict]:
    """The selected ten are prospects, routed or not (an on-map match has no connect.py path; the page searches live).
    New ones are inserted; known ones get label, institution and path_p refreshed and NOTHING else — status, note and
    added_at are the user's. Prospects from earlier runs stay as they are and are not refreshed."""
    keep = {c["author_id"] for c in selected(candidates)}
    # A new run picks a new ten: pipeline prospects the user never touched leave with their signals and watch, so the
    # page shows the ten, not every ten there ever was. Anything the user added or changed status on stays.
    for aid, p in list(existing.items()):
        if p.get("origin") == "pipeline" and p.get("status") == "watching" and aid not in keep:
            db_delete("signals", user_id=f"eq.{user_id}", author_id=f"eq.{aid}")
            db_delete("approach_rules", user_id=f"eq.{user_id}", author_id=f"eq.{aid}")
            db_delete("prospects", user_id=f"eq.{user_id}", author_id=f"eq.{aid}")
            del existing[aid]
    for c in selected(candidates):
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
    # graph.py's profiles always carry `status` (build_profiles sets it, enrich refines it). A row seeded any other
    # way has no read behind it: its openings and talks come from the goal scraper's lanes alone (graph.py dropped
    # the web search on 2026-12-06 when DuckDuckGo stopped answering).
    fresh = bool(cand and cand.get("run_at") and "status" in (cand.get("profile") or {}) and (not checked or ts(cand["run_at"]) > checked))
    stale = force or not checked or checked < dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=STALE_HOURS)
    history = None
    if fresh:
        prof = cand.get("profile") or {}
        rows += web_signals(prof, aid, profile.get("city"), cand.get("source_urls") or [])
        history = prof.get("past_institutions")
    if fresh or stale:
        more, hist = openalex_signals(aid, profile.get("author_id"))
        rows += more
        history = history or hist
        if m := moved_signal(history, aid):
            rows.append(m)
        goal = goal_type(profile.get("goal") or profile.get("goal_type"))
        try:
            deep = deep_signals(goal, p, cand, profile)
            # Evidence re-read and found stale (a 2021 "we are hiring" post): its earlier keep-kind row goes too.
            for u in {d["_stale_url"] for d in deep if "_stale_url" in d}:
                db_delete("signals", user_id=f"eq.{user_id}", author_id=f"eq.{aid}", source_url=f"eq.{u}")
            rows += [d for d in deep if "_stale_url" not in d]
        except Exception as ex:   # ponytail: the deep search is best effort; the graph and OpenAlex rows still land
            print(f"deep signals failed for {p['label']}:", ex, file=sys.stderr)
    if any(r["kind"] == "new_paper" for r in rows):
        rows = [r for r in rows if r["kind"] != "inactive"]   # the atlas lacks their papers; OpenAlex has this quarter's
    # Dedupe on the primary key, newest first wins; keep-kinds from earlier runs stay in the table.
    seen, out = set(), []
    for r in rows:
        if (r["kind"], r["key"]) not in seen:
            seen.add((r["kind"], r["key"]))
            out.append({"user_id": user_id, "author_id": aid, **r})
    # A full refresh (web + OpenAlex ran) replaces every recomputed kind: rows it no longer produces go, rows it still
    # produces are UPSERTED so created_at survives (a re-inserted paper is not a new paper to the rules). A graph-only pass
    # must not delete: it would wipe the OpenAlex new_paper and cites_you rows it cannot rebuild.
    if fresh or stale:
        have = sb_get("signals", user_id=user_id, author_id=aid, select="kind,key")
        keep = {(r["kind"], r["key"]) for r in out}
        for r in have:
            if r["kind"] not in KEEP_KINDS and (r["kind"], r["key"]) not in keep:
                db_delete("signals", user_id=f"eq.{user_id}", author_id=f"eq.{aid}", kind=f"eq.{r['kind']}", key=f"eq.{r['key']}")
    db_post("signals", out, merge=True)
    # The action item reads the stored rows (keep-kinds from earlier runs included), so a graph-only pass refreshes it too.
    goal = goal_type(profile.get("goal") or profile.get("goal_type"))
    stored = sb_get("signals", user_id=user_id, author_id=aid)
    papers = live_papers(aid, today().year - 4) if (fresh or stale) else None
    f = forecast_for(goal, aid, papers) if (fresh or stale) else (p.get("forecast") or None)
    f = pick_forecast(f, p.get("forecast"))
    if f:
        forecast_now[aid] = f
    # In person: talks, the meetings they publish at, the user's own events, the same city. Recomputed on a full refresh;
    # a graph-only pass keeps what is stored (the conference lookups are cached per venue anyway).
    if fresh or stale:
        try:
            meet = irl.irl_for(p, stored, papers or [], profile, attending_rows.get(user_id) or [], today(), ((cand or {}).get("profile") or {}).get("topics") or [])
        except Exception as ex:
            print(f"irl failed for {p['label']}:", ex, file=sys.stderr)
            meet = p.get("irl") or []
    else:
        meet = p.get("irl") or []
    act = action_for(goal, stored, p, cand, today(), f, meet)
    patch = {"action": act, "forecast": f, "irl": meet}
    if fresh or stale:
        patch["checked_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    db_patch("prospects", patch, user_id=user_id, author_id=aid)
    try:
        arm_watch(user_id, aid, act["watch"], f["p"] if f else None)
    except Exception as ex:
        print("arm_watch failed:", ex, file=sys.stderr)
    return len(out)


def run(user_id: str, force: bool = False, goal: str | None = None, only: str | None = None) -> dict:
    profiles = sb_get("profiles", user_id=user_id)
    if not profiles:
        raise SystemExit(f"no profiles row for {user_id}")
    profile = profiles[0]
    # The goal the user typed in the UI beats the model's reading of their message, which beats the CLI default.
    profile["goal"] = goal or (profile.get("onboarding") or {}).get("goal_type") or profile.get("goal_type")
    try:
        known_links.update(l["author_id"] for l in sb_get("user_links", user_id=user_id, source="known", select="author_id"))
    except Exception:
        pass
    try:
        attending_rows[user_id] = sb_get("attending", user_id=user_id)
    except Exception:
        attending_rows[user_id] = []
    rows = sb_get("candidates", user_id=user_id)
    candidates = {c["author_id"]: c for c in selected(rows)}
    existing = {p["author_id"]: p for p in sb_get("prospects", user_id=user_id)}
    prospects = seed(user_id, rows, existing)
    # Only the selected ten and the people the user added by hand are refreshed: the deep search and the forecast cost
    # network time per person, and the page shows exactly these.
    todo = {aid: p for aid, p in prospects.items() if p.get("status") != "closed" and (aid in candidates or p.get("origin") == "user") and (not only or aid == only)}
    # Every prospect at once: the deep search is network-bound and the reads go through the model pools.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=min(10, max(1, len(todo)))) as ex:
        written = dict(zip(todo, ex.map(lambda item: refresh(user_id, item[1], candidates.get(item[0]), profile, force), todo.items())))
    fired = automations(user_id, profile, prospects, candidates)
    summary = {"user_id": user_id, "prospects": len(prospects), "signals": sum(written.values()), "fired": fired}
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
        arg = lambda k: sys.argv[sys.argv.index(k) + 1] if k in sys.argv else None
        run(sys.argv[1], force="--force" in sys.argv, goal=arg("--goal"), only=arg("--only"))
