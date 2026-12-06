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

from pydantic import BaseModel, Field

from graph import BudgetExceeded, _call, _sb, llm_enrich, oa, sb_get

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


# --- the verdict, as the page computes it (frontend/app/prospects/verdict.js) ------------------------

GOALS, NO_DECAY, HALF_LIFE, TH, SEASON = RULES["goals"], RULES["no_decay"], RULES["half_life_months"], RULES["thresholds"], RULES["season"]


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
    score = sum(x["value"] for x in scored)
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


def fires(rule: dict, signals: list[dict], level: str, day: dt.date) -> str | None:
    """The reason a rule fires today, or None. Signal rows are the prospect's current ones."""
    since = rule["created_at"][:10]
    newer = lambda kind: [x for x in signals if x["kind"] == kind and ((x.get("happened_on") or "") >= since or (x.get("created_at") or "") >= rule["created_at"])]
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
        reason = fires(rule, sigs, level, day)
        if not reason:
            continue
        upd = {"fired_at": dt.datetime.now(dt.timezone.utc).isoformat(), "fired_reason": reason}
        if rule.get("draft"):
            d = draft_message(profile, p, candidates.get(rule["author_id"]), reason)
            upd |= {"draft_subject": d.subject, "draft_body": d.body}
        db_patch("approach_rules", upd, user_id=user_id, author_id=rule["author_id"])
        fired += 1
    return fired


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
    # A full refresh (web + OpenAlex ran) replaces every recomputed kind. A graph-only pass must NOT: it would wipe the
    # OpenAlex new_paper and cites_you rows it cannot rebuild, so it only upserts over what is there.
    if fresh or stale:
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
        run(sys.argv[1], force="--force" in sys.argv)
