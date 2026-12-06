"""In person: where and when a prospect can actually be met. Built per prospect by prospect.py from four sources, each a
dated opportunity the page can show with a place:

  talk        a scraped talk/keynote/seminar signal with a date (goal_plans, web_signals)
  conference  the next edition of a meeting they publish at: their most frequent conference venues in the last two years,
              each venue's next edition looked up ONCE (Exa through OpenRouter) and cached in venue_events for everyone
  attending   an event the user recorded (attending table) that overlaps a talk or a shared venue
  city        they are in the user's city: departments run open seminars, and a coffee is a short email away

Journals are not meetings: a venue counts only when its name reads like one (conference, symposium, workshop,
meeting, proceedings, congress, annual, a well-known acronym). Nothing is invented: a venue whose next edition the
lookup cannot date is listed as "publishes at X" with no date.
"""
import datetime as dt
import re
import sys
from collections import Counter

from pydantic import BaseModel, Field

from graph import _call, _sb, sb_get
from goal_plans import Hits

MEETING = re.compile(r"\b(conference|symposium|workshop|meeting|proceedings|congress|annual|summit|forum|neurips|icml|iclr|cvpr|iccv|eccv|"
                     r"aaai|ijcai|acl|emnlp|naacl|kdd|www|sigir|chi|uist|miccai|isbi|ismrm|embc|rsna|aro|sfn|cosyne|icra|iros|rss|"
                     r"interspeech|icassp|aes|asa|ieee|acm|siam|ismb|recomb|ashg|asco|aha|acc|esc|ats|ers)\b"
                     # meetings whose full names carry no meeting word
                     r"|computer assisted intervention|information processing systems|learning representations|computer vision and pattern recognition|"
                     r"machine learning research|robotics and automation|intelligent robots|human factors in computing|empirical methods in natural language|"
                     r"computational linguistics|knowledge discovery and data mining|biomedical imaging|engineering in medicine and biology", re.I)
JOURNALISH = re.compile(r"\b(journal|letters|review|reviews|transactions|archives|bulletin|annals|reports|advances|nature|science|cell|lancet|jama|bmj|plos|frontiers|elife|arxiv|biorxiv|medrxiv|ssrn|zenodo|preprint)\b", re.I)
LOOKUP_DAYS = 14      # how long a cached edition is trusted before it is looked up again
ALIASES = {"neural information processing systems": "neurips", "international conference on machine learning": "icml", "learning representations": "iclr",
           "computer vision and pattern recognition": "cvpr", "computer assisted intervention": "miccai", "biomedical imaging": "isbi",
           "robotics and automation": "icra", "intelligent robots and systems": "iros", "human factors in computing": "chi"}


def clean_title(t: str | None) -> str:
    """Model output sometimes carries markdown links and 'next edition after …' asides; the card wants the name."""
    t = re.sub(r"\(\s*\[[^\]]*\]\([^)]*\)\s*\)", "", t or "")      # ([site](url))
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)                     # [text](url) -> text
    t = re.sub(r",?\s*(the )?next edition after [^,)]*\)?", "", t, flags=re.I)
    t = re.sub(r"\s*\((?:[^()]*\b(?:next|after|tbc|tbd)\b[^()]*)\)", "", t, flags=re.I)
    t = re.sub(r"\(\s*$", "", t)                                       # a dangling "(" left by a removed aside
    return re.sub(r"\s+", " ", t).strip(" ,;:-–(")


def same_meeting(a: str, b: str) -> bool:
    """'neural information processing systems' and 'NeurIPS 2027' are one meeting."""
    la, lb = a.lower(), b.lower()
    for long, short in ALIASES.items():
        if (long in la or short in la.split() or short in la) and (long in lb or short in lb):
            return True
    core = lambda x: re.sub(r"\b(20\d\d|the|of|on|and|for|in|annual|international|conference|meeting|symposium|ieee|acm)\b|\W", "", x.lower())
    ca, cb = core(a), core(b)
    return bool(ca) and bool(cb) and (ca in cb or cb in ca)


def is_meeting(venue: str | None) -> bool:
    if not venue:
        return False
    return bool(MEETING.search(venue)) and not JOURNALISH.search(venue)


def top_meetings(papers: list[dict], since_year: int, k: int = 2) -> list[str]:
    """The conference venues they publish at most, from recent papers (rows carry `venue` when the source had one)."""
    c = Counter(p["venue"].strip() for p in papers if p.get("venue") and (p.get("year") or 0) >= since_year and is_meeting(p["venue"]))
    return [v for v, _ in c.most_common(k)]


class Edition(BaseModel):
    """The next edition of a recurring meeting, from its own pages. Dates ISO and only if stated."""
    name: str | None = Field(None, description="The edition's name, e.g. 'NeurIPS 2027' or 'ARO MidWinter Meeting 2027'")
    starts_on: str | None = Field(None, description="ISO start date if the event page states it")
    ends_on: str | None = None
    city: str | None = None
    country: str | None = None
    url: str | None = Field(None, description="The event's own page")
    confirmed: bool = Field(False, description="true only if the dates come from the event's own announcement, not a guess from past years")


def next_edition(venue: str, today: dt.date) -> dict | None:
    """venue_events row for the venue's next edition, fetched once and shared by every user; None when unknown."""
    rows = sb_get("venue_events", venue=f"eq.{venue}")
    if rows and (today - dt.datetime.fromisoformat(rows[0]["fetched_at"].replace("Z", "+00:00")).date()).days < LOOKUP_DAYS \
            and (not rows[0].get("starts_on") or rows[0]["starts_on"] >= today.isoformat()):
        return rows[0]
    try:
        e = _call(f"When and where is the NEXT edition of the research meeting \"{venue}\" after {today.isoformat()}? Use the event's own site. "
                  f"Give the edition name, start and end dates (ISO, only if the page states them), city, country and URL. If the next edition is not "
                  f"announced yet, return what the site says and confirmed=false; do not infer dates from past years.", Edition, web=True, main=True)
    except Exception as ex:
        print(f"edition lookup failed for {venue}: {ex}", file=sys.stderr)
        return rows[0] if rows else None
    row = {"venue": venue, "name": e.name, "starts_on": e.starts_on if re.match(r"^\d{4}-\d{2}-\d{2}$", e.starts_on or "") else None,
           "ends_on": e.ends_on if re.match(r"^\d{4}-\d{2}-\d{2}$", e.ends_on or "") else None, "city": e.city, "country": e.country,
           "url": e.url, "confirmed": bool(e.confirmed and e.starts_on), "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    if row["starts_on"] and row["starts_on"] < today.isoformat():
        row.update(starts_on=None, ends_on=None, confirmed=False)   # the lookup returned a past edition: keep the venue, drop the date
    try:
        _sb().post("/venue_events", json=[row], params={"on_conflict": "venue"}, headers={"Prefer": "return=minimal,resolution=merge-duplicates"}).raise_for_status()
    except Exception as ex:
        print("venue_events write failed:", ex, file=sys.stderr)
    return row


class Editions(BaseModel):
    results: list[Edition]


def upcoming_talks(name: str, inst: str | None, today: dt.date) -> list[dict]:
    """Talks, keynotes, panels and seminars announced for this person after today, through the web plugin (one call)."""
    who = f"{name} ({inst})" if inst else name
    try:
        r = _call(f"Find announced upcoming talks, keynotes, invited lectures, panels or seminars by {who} dated after {today.isoformat()}. "
                  f"For each give the page URL, the event or series name as title, the exact announcement sentence as snippet, and the ISO date. "
                  f"Only pages that name this person as a speaker; otherwise return an empty list.", Hits, web=True, main=True)
    except Exception as ex:
        print(f"talk search failed for {name}: {ex}", file=sys.stderr)
        return []
    out = []
    for h in r.results:
        d = (h.date or "")[:10]
        if not (re.match(r"^\d{4}-\d{2}-\d{2}$", d) and d >= today.isoformat()):
            continue
        title = clean_title(h.title)
        if not title or re.match(r"^(https?://|www\.)|\.[a-z]{2,4}(/|$)", title):   # the model put the link where the name goes
            host = re.sub(r"^www\.", "", re.sub(r"^https?://", "", h.url or "").split("/")[0])
            title = f"talk listed at {host}" if host else "announced talk"
        out.append({"kind": "talk", "title": f"Speaking: {title}", "when": d, "until": None, "where": None, "url": h.url, "note": clean_title(h.snippet)[:160]})
    return out


def field_meetings(topics: list[str], today: dt.date, k: int = 2) -> list[dict]:
    """The field's main annual meetings for the person's top topics: looked up once per topic, cached in topic_meetings.
    These are where the field gathers, not a confirmed appearance, and the note says so."""
    out = []
    for topic in [t for t in topics if t][:k]:
        rows = sb_get("topic_meetings", topic=f"eq.{topic}")
        meetings = None
        if rows and (today - dt.datetime.fromisoformat(rows[0]["fetched_at"].replace("Z", "+00:00")).date()).days < 30:
            meetings = rows[0]["meetings"]
        if meetings is None:
            try:
                r = _call(f"Name the two main annual research conferences or meetings where researchers working on \"{topic}\" present their work. For each, "
                          f"give the NEXT edition after {today.isoformat()} from the event's own site: name, ISO start and end dates only if stated, city, country, URL, "
                          f"and confirmed=true only if the dates are announced by the organisers.", Editions, web=True, main=True)
                meetings = [e.model_dump() for e in r.results][:2]
            except Exception as ex:
                print(f"field meetings failed for {topic}: {ex}", file=sys.stderr)
                meetings = []
            try:
                _sb().post("/topic_meetings", json=[{"topic": topic, "meetings": meetings, "fetched_at": dt.datetime.now(dt.timezone.utc).isoformat()}],
                           params={"on_conflict": "topic"}, headers={"Prefer": "return=minimal,resolution=merge-duplicates"}).raise_for_status()
            except Exception as ex:
                print("topic_meetings write failed:", ex, file=sys.stderr)
        for m in meetings:
            start = m.get("starts_on") if re.match(r"^\d{4}-\d{2}-\d{2}$", m.get("starts_on") or "") else None
            if start and start < today.isoformat():
                start = None
            out.append({"kind": "field", "title": clean_title(m.get("name")) or topic, "when": start, "until": m.get("ends_on") if start else None,
                        "where": ", ".join(x for x in (m.get("city"), m.get("country")) if x) or None, "url": m.get("url"),
                        "note": f"Where people in {topic} gather" + ("" if m.get("confirmed") and start else "; dates not yet announced" if not start else "; dates not yet confirmed") + ". Not a confirmed appearance."})
    return out


def _within(day: str | None, start: str | None, end: str | None, slack: int = 1) -> bool:
    if not day or not start:
        return False
    d, s, e = dt.date.fromisoformat(day[:10]), dt.date.fromisoformat(start[:10]), dt.date.fromisoformat((end or start)[:10])
    return s - dt.timedelta(days=slack) <= d <= e + dt.timedelta(days=slack)


def irl_for(prospect: dict, signals: list[dict], papers: list[dict], profile: dict, attending: list[dict], today: dt.date, topics: list[str] | None = None) -> list[dict]:
    """Opportunities to meet, soonest first. Each: kind, title, when (ISO or None), until, where, url, note."""
    out = []
    # 0. Announced appearances, searched directly (every goal, every prospect).
    out += upcoming_talks(prospect["label"], prospect.get("institution"), today)
    # 1. Dated talks they announced.
    for s in signals:
        if s["kind"] == "talk" and s.get("happened_on") and s["happened_on"][:10] >= today.isoformat():
            where = s["title"].replace("Talk at ", "").replace(" near you", "")
            out.append({"kind": "talk", "title": f"Their talk at {where}" if where and where != "Talk announced" else "Their announced talk",
                        "when": s["happened_on"][:10], "until": None, "where": where, "url": s.get("source_url"), "note": (s.get("detail") or "")[:160]})
    # 2. The meetings they publish at, with the next edition when it is announced.
    for venue in top_meetings(papers, today.year - 2):
        ed = next_edition(venue, today)
        if ed and ed.get("starts_on"):
            out.append({"kind": "conference", "title": clean_title(ed.get("name")) or venue, "when": ed["starts_on"], "until": ed.get("ends_on"),
                        "where": ", ".join(x for x in (ed.get("city"), ed.get("country")) if x) or None, "url": ed.get("url"),
                        "note": f"They publish at {venue}." + ("" if ed.get("confirmed") else " Dates not yet confirmed by the organisers.")})
        else:
            out.append({"kind": "conference", "title": venue, "when": None, "until": None, "where": None, "url": (ed or {}).get("url"),
                        "note": "They publish here; the next edition is not announced yet."})
    # 3. Where the user will be.
    for ev in attending or []:
        hit = next((o for o in out if o["kind"] in ("talk", "conference") and o.get("when") and
                    (_within(o["when"], ev.get("starts_on"), ev.get("ends_on")) or (ev.get("venue_hint") and ev["venue_hint"].lower() in o["title"].lower()))), None)
        if hit:
            out.append({"kind": "attending", "title": f"You are both at {ev['title']}", "when": ev.get("starts_on"), "until": ev.get("ends_on"),
                        "where": ev.get("city"), "url": hit.get("url"), "note": f"{hit['title']} falls inside {ev['title']}."})
    # 3b. The field's meetings, when their own venues gave fewer than two dated chances.
    if sum(1 for o in out if o.get("when")) < 2:
        have = {o["title"].lower() for o in out}
        out += [m for m in field_meetings(topics or [], today) if m["title"].lower() not in have]
    # 4. Same city.
    city = (profile.get("city") or "").strip().lower()
    inst = (prospect.get("institution") or "")
    if city and (city in inst.lower() or any(s["kind"] == "same_city" for s in signals)):
        out.append({"kind": "city", "title": f"In your city: {inst}", "when": None, "until": None, "where": inst, "url": None,
                    "note": "Departments run open seminars; a short email asking for twenty minutes is the usual way in."})
    # One line per meeting (a venue and the field's listing of the same conference merge, the dated one wins); soonest
    # dated first; among undated, their own venues before the field's, the city last.
    rank = {"talk": 0, "attending": 0, "conference": 1, "field": 2, "city": 3}
    out.sort(key=lambda o: (o["when"] is None, o["when"] or "9", rank.get(o["kind"], 9)))
    kept = []
    for o in out:
        if o["kind"] in ("conference", "field") and any(k["kind"] in ("conference", "field") and same_meeting(k["title"], o["title"]) for k in kept):
            continue
        kept.append(o)
    return kept[:6]


def irl_headline(irl: list[dict], today: dt.date) -> str | None:
    """One line for the card: the soonest dated chance within a year, else the first undated one."""
    for o in irl:
        if o.get("when") and (dt.date.fromisoformat(o["when"]) - today).days <= 365:
            d = dt.date.fromisoformat(o["when"])
            when = d.strftime("%b %-d") + (f" to {dt.date.fromisoformat(o['until']).strftime('%b %-d')}" if o.get("until") and o["until"] != o["when"] else "")
            return f"{o['title']} · {when}" + (f" · {o['where']}" if o.get("where") else "")
    return irl[0]["title"] if irl else None
