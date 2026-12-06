"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { createPortal } from "react-dom";
import AvatarStage from "../avatar-stage";
import { Figure, figureFor } from "../figure";
import { supabase } from "../supabase";
import { useSession } from "../use-session";
import { useRun } from "../runs";
import { Action, CalcModal, Forecast, Meet, Seen, Sheet } from "../prospects/prospects";
import { addProspect, armRule, clearRule, enrollSelf, hasSelfFace, listProspects, listRules, listSignals, setStatus, uploadGroupPhoto } from "../prospects/data";
import { goalType, seasonSignals, verdict } from "../prospects/verdict";
import PathMap from "../r/[authorId]/path/path-map";
import { Evidence, hopShort } from "../r/[authorId]/path/path";
import { describePath, findPaths } from "../r/[authorId]/path/data";
import { talkingPoints } from "./talking-points";
import "../r/[authorId]/path/path.css";
import "./matches.css";

const TOP = 10;   // the pipeline's TARGET (graph.py): the ten best fits, two rows of five
const STATUSES = ["watching", "approached", "replied", "meeting", "closed"];
const LEVEL_WORD = { now: "Approach now", soon: "Approach soon", wait: "Not yet", hold: "Hold off" };
const PANES = [["reach", "How you reach them"], ["when", "When to approach"]];
const fail = ({ data, error }) => { if (error) throw new Error(error.message); return data ?? []; };
const pathKey = rows => rows.map(r => r.author_id).join(">");
const chance = hops => { const pct = hops.reduce((p, h) => p * h.probability, 1) * 100; return pct < 1 ? "under 1%" : `${Math.round(pct)}%`; };
const first = name => (name || "").split(" ")[0];
const pct = p => (p == null ? null : p * 100 < 1 ? "under 1%" : `${Math.round(p * 100)}%`);

/**
 * The ten best matches from the research run, as figures. Picking one slides it to the top of the right side beside
 * its name and brings it alive (the still becomes the 3D figure); the user's own figure and the other nine settle into
 * the left third. Data is what the pipeline left: `candidates` (profile and path from connect.py), `signals` and
 * `prospects` (prospect.py).
 */
export default function Matches() {
  const router = useRouter();
  const { session, profile, loading, error: profileError } = useSession("profile");
  const userId = session?.user?.id;
  const { run, checkpoint } = useRun(session);
  useEffect(() => { if (run && run.checkpoint !== "matches") checkpoint("matches", "/matches"); }, [run?.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const [people, setPeople] = useState(null);
  const [signals, setSignals] = useState([]);
  const [prospects, setProspects] = useState([]);
  const [rules, setRules] = useState([]);
  const [error, setError] = useState(null);
  const [picked, setPicked] = useState(null);   // author_id
  const [alive, setAlive] = useState(false);    // the picked still has landed; the 3D figure takes over
  const [pane, setPane] = useState("reach");    // reach | when
  const [sel, setSel] = useState(0);            // which found path is drawn in ink; the toggle changes it
  const [expanded, setExpanded] = useState(false);   // the map opened large in a modal
  const [paths, setPaths] = useState([]);       // [{ rows, view }] for the picked person: the stored route first, then alternatives
  const [searching, setSearching] = useState(false);
  const [searchTick, setSearchTick] = useState(0);  // bumped when a photo adds a hop, so the route search runs again

  // connect.py fills author_id when it routes; before that the profile's OpenAlex id stands in, so the page works
  // straight after graph.py (no path yet, but a figure, a name and a watch button). `routed` is that distinction.
  const shape = c => c.map(x => ({ ...x, routed: !!x.author_id, author_id: x.author_id || x.profile?.openalex_id })).filter(x => x.author_id);
  const readPeople = () => supabase.from("candidates").select("rank,name,author_id,profile,path,path_p").eq("user_id", userId).order("rank").limit(TOP).then(fail).then(shape);
  useEffect(() => {
    if (!userId) return;
    let live = true;
    Promise.all([readPeople(), listSignals(userId), listProspects(userId), listRules(userId)])
      .then(([c, s, p, r]) => { if (live) { setPeople(c); setSignals(s); setProspects(p); setRules(r); } })
      .catch(e => live && setError(e.message));
    return () => { live = false; };
  }, [userId]); // eslint-disable-line react-hooks/exhaustive-deps

  // The research route starts connect.py the moment the list is written; its routes arrive a minute or so
  // later. Poll until every shown person is routed (or ten minutes pass), then stop: a page left open costs nothing.
  const routing = !!people?.length && people.some(p => !p.routed);
  useEffect(() => {
    if (!routing) return;
    const t0 = Date.now();
    const t = setInterval(() => {
      if (Date.now() - t0 > 600_000) return clearInterval(t);
      readPeople().then(c => setPeople(prev => (c.some(x => x.routed) || !prev ? c : prev))).catch(() => {});
    }, 5000);
    return () => clearInterval(t);
  }, [routing, userId]); // eslint-disable-line react-hooks/exhaustive-deps

  // FLIP: remember where every figure was, then after the layout change slide each from there to here. Keyed by
  // author id, so a figure may change parent between the row and the two columns and still slide.
  const slots = useRef(new Map()), before = useRef(new Map());
  const snapshot = () => { before.current = new Map([...slots.current].map(([id, el]) => [id, el.getBoundingClientRect()])); };
  useLayoutEffect(() => {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) { setAlive(!!picked); return; }
    let longest = 0;
    for (const [id, el] of slots.current) {
      const was = before.current.get(id);
      if (!was) continue;
      const now = el.getBoundingClientRect();
      const dx = was.left - now.left, dy = was.top - now.top, s = was.width / now.width;
      if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(s - 1) < 0.01) continue;
      const d = id === picked ? 700 : 500;
      longest = Math.max(longest, d);
      el.animate([{ transform: `translate(${dx}px, ${dy}px) scale(${s})`, transformOrigin: "top left" }, { transform: "none", transformOrigin: "top left" }],
        { duration: d, easing: "cubic-bezier(.2,.7,.2,1)" });
    }
    before.current = new Map();
    if (picked) { const t = setTimeout(() => setAlive(true), longest || 0); return () => clearTimeout(t); }
    setAlive(false);
  }, [picked]);

  function pick(id) { snapshot(); setAlive(false); setPicked(p => (p === id ? null : id)); }

  // graph.py stores goal_type after a run; before one, a student stage is the best guess (the capacity kinds matter to them).
  const goal = goalType(profile?.goal_type || (/undergrad|master|phd|student/i.test(profile?.career_stage || "") ? "supervisor" : null));
  const chosen = people?.find(p => p.author_id === picked) || null;
  const prospect = prospects.find(p => p.author_id === picked) || null;
  const rule = rules.find(r => r.author_id === picked) || null;
  async function arm(form) {
    try {
      // An automation implies watching: a person not yet a prospect becomes one first, so the pipeline refreshes them.
      if (!prospect) { await addProspect(userId, { author_id: chosen.author_id, label: chosen.name, institution: chosen.profile?.institution }); setProspects(await listProspects(userId)); }
      const r = await armRule(userId, chosen.author_id, form);
      setRules(rs => rs.filter(x => x.author_id !== picked).concat(r));
    } catch (e) { setError(`Could not set the automation: ${e.message}`); }
  }
  async function disarm() {
    const prev = rules;
    setRules(rs => rs.filter(x => x.author_id !== picked));
    try { await clearRule(userId, picked); } catch (e) { setRules(prev); setError(`Could not remove the automation: ${e.message}`); }
  }
  const source = profile ? profile.author_id || profile.anchor_author_id : null;
  const anchored = !!profile && !profile.author_id;
  // The anchor is a person the user named in "who do you know" when a user_links row says so: then the first hop is
  // a real link ("you know"), not the embedding's stand-in ("via").
  const [knownIds, setKnownIds] = useState(new Set());
  useEffect(() => { if (!userId) return; supabase.from("user_links").select("author_id").eq("user_id", userId).eq("source", "known").then(({ data }) => setKnownIds(new Set((data || []).map(r => r.author_id)))); }, [userId]);
  const anchorWord = source && knownIds.has(source) ? "you know" : "via";
  // The route connect.py stored draws at once; the live search then adds alternatives in grey, as the path page does.
  useEffect(() => {
    setPaths([]); setPane("reach"); setSel(0); setExpanded(false);
    if (!chosen || !chosen.routed || !source || source === chosen.author_id) return;   // off the map until connect.py links them: nothing to search
    let live = true;
    const seen = new Set();
    const add = rows => {
      const k = pathKey(rows);
      if (seen.has(k) || seen.size >= 3) return;   // three lanes at most: more than that overlaps at this width
      seen.add(k);
      const i = seen.size - 1;
      const put = entry => live && setPaths(prev => { const next = prev.slice(); next[i] = entry; return next; });
      put({ rows, view: null });
      describePath(rows).then(view => put({ rows, view })).catch(() => put({ rows, view: null, failed: true }));
    };
    if (chosen.path) add(chosen.path);
    setSearching(true);
    findPaths(source, chosen.author_id, rows => add(rows), () => live).catch(e => console.error(e)).finally(() => live && setSearching(false));
    return () => { live = false; };
  }, [chosen?.author_id, chosen?.routed, source, searchTick]); // eslint-disable-line react-hooks/exhaustive-deps

  // Best route first, as the path page orders them once found: the stored route draws at once, and a stronger live
  // one (a photo hop, for instance) takes the ink when it lands.
  const views = useMemo(() => paths.filter(p => p?.view).map(p => p.view).sort((a, b) => a.hops.reduce((x, h) => x * h.probability, 1) < b.hops.reduce((x, h) => x * h.probability, 1) ? 1 : -1), [paths]);
  const best = views[0] || null;

  // Talking points for the selected route: one per person after the first, shown when their figure is hovered.
  // Fetched once per route (talking-points.js caches it); until they land the card says they are on the way.
  const [talks, setTalks] = useState({});   // route key -> { author_id: point } | "loading" | "failed"
  const shownView = views[Math.min(sel, views.length - 1)] || null;
  const shownKey = shownView ? shownView.nodes.map(n => n.id).join(">") : null;
  useEffect(() => {
    if (!shownView || !profile || !chosen || talks[shownKey]) return;
    setTalks(t => ({ ...t, [shownKey]: "loading" }));
    talkingPoints(shownView, profile, chosen)
      .then(points => setTalks(t => ({ ...t, [shownKey]: points })))
      .catch(e => { console.error(e); setTalks(t => ({ ...t, [shownKey]: "failed" })); });
  }, [shownKey]); // eslint-disable-line react-hooks/exhaustive-deps
  const shownTalks = useMemo(() => {
    const t = talks[shownKey];
    if (!t || t === "failed" || !shownView) return null;
    return t === "loading" ? Object.fromEntries(shownView.nodes.slice(1).map(n => [n.id, false])) : t;
  }, [talks, shownKey]); // eslint-disable-line react-hooks/exhaustive-deps

  const view = useMemo(() => {
    if (!chosen) return null;
    const own = signals.filter(s => s.author_id === chosen.author_id).concat(seasonSignals(goal));
    return { ...verdict(own, goal), count: own.length };
  }, [chosen, signals, goal]);

  async function watch() {
    if (!chosen) return;
    try {
      await addProspect(userId, { author_id: chosen.author_id, label: chosen.name, institution: chosen.profile?.institution });
      const [p, s] = await Promise.all([listProspects(userId), listSignals(userId)]);
      setProspects(p); setSignals(s);
    } catch (e) { setError(`Could not start watching: ${e.message}`); }
  }
  async function changeStatus(status) {
    const prev = prospects;
    setProspects(ps => ps.map(p => (p.author_id === picked ? { ...p, status } : p)));
    try { await setStatus(userId, picked, status); } catch (e) { setProspects(prev); setError(`Could not update the status: ${e.message}`); }
  }

  if (!loading && !profile && profileError) return <section className="mt-page"><p role="alert">Your profile could not be loaded. <a href="/matches">Try again</a>.</p></section>;
  if (loading || !profile || (!people && !error)) return <section className="mt-page" aria-busy="true" />;
  if (error && !people) return <section className="mt-page"><p role="alert">{error}</p></section>;
  if (!people.length) {
    return (
      <section className="mt-page mt-empty">
        <h1>Your matches</h1>
        <p>They appear when your research run finishes. <a href="/welcome?stage=chat">Back to the run</a></p>
      </section>
    );
  }

  // One figure slot, rendered in the row before a pick and in either column after it. Re-parenting is fine for the
  // slide: the FLIP above keys by author id, and the ref callbacks run before the layout effect measures.
  const slot = (p, i) => {
    const isPicked = p.author_id === picked;
    return (
      <li key={p.author_id} ref={el => (el ? slots.current.set(p.author_id, el) : slots.current.delete(p.author_id))}
        className={`mt-slot${isPicked ? " mt-slot--picked" : ""}`} style={{ "--i": i }}>
        <button type="button" className="mt-figure" aria-pressed={isPicked} onClick={() => pick(p.author_id)}>
          <span className="mt-still" data-alive={isPicked && alive ? "" : undefined}>
            <img src={`/miis/${figureFor(p.author_id)}-full.png`} alt="" />
            {isPicked && alive && <span className="mt-live"><AvatarStage figure={figureFor(p.author_id)} state="idle" /></span>}
          </span>
          <span className="mt-name"><b>{p.rank}</b> {p.name}</span>
          <span className="mt-inst">{p.profile?.institution}</span>
        </button>
      </li>
    );
  };
  const agent = (
    <div className="mt-agent" aria-hidden="true" ref={el => (el ? slots.current.set("agent", el) : slots.current.delete("agent"))}>
      <AvatarStage figure={profile.figure} state={picked ? "happy" : "idle"} far say={picked ? `Here is how you reach ${first(chosen.name)}.` : "Your matches."} />
    </div>
  );

  return (
    <section className={`mt-page${picked ? " mt-picked" : ""}`} aria-labelledby="mt-title">
      {error && <p className="mt-error" role="alert">{error}</p>}

      {!picked ? (
        <>
          {agent}
          <header className="mt-head">
            <h1 id="mt-title">Your matches</h1>
            <p className="mt-sub">The {people.length} researchers who fit you best. Pick one to see how you reach them and when.</p>
          </header>
          <ol className="mt-row" aria-label="Your matches">{people.map(slot)}</ol>
        </>
      ) : (
        <div className="mt-stage">
          {expanded && views.length > 0 && (
            <PathModal title={`How you reach ${chosen.name}`} onClose={() => setExpanded(false)}>
              <PathBar views={views} sel={Math.min(sel, views.length - 1)} onSel={setSel} searching={searching} />
              <PathMap talks={shownTalks} views={views} sel={Math.min(sel, views.length - 1)} profile={profile} anchored={anchored} anchorWord={anchorWord} short={hopShort} Evidence={Evidence} spacious onSelect={setSel} />
            </PathModal>
          )}
          {/* Left third: the user's figure over the other nine. */}
          <aside className="mt-left">
            {agent}
            <ol className="mt-others" aria-label="Your other matches">{people.map((p, i) => (p.author_id === picked ? null : slot(p, i)))}</ol>
          </aside>

          {/* Right: the picked figure beside who they are, then the path and the verdict side by side. */}
          {/* Right: the picked figure beside who they are, then the two panes full width beneath, filling the height. */}
          <div className="mt-right">
            <ol className="mt-top" aria-label="Picked match">
              {slot(chosen, 0)}
              <li>
                <header className="mt-head">
                  <h1 id="mt-title">{chosen.name}</h1>
                  <p className="mt-sub">{[chosen.profile?.role, chosen.profile?.institution].filter(Boolean).join(" · ")}</p>
                  <ul className="mt-facts">
                    {(best || chosen.path) && <li>Degrees of separation<strong>{best ? best.nodes.length - 1 : chosen.path.length - 1}</strong></li>}
                    <li data-level={view.level}>When<strong>{LEVEL_WORD[view.level]}</strong></li>
                  </ul>
                  <p className="mt-summary">{chosen.profile?.summary || `${chosen.name}, ${chosen.profile?.institution || "institution unknown"}.`}</p>
                  {chosen.profile?.topics?.length > 0 && <p className="mt-topics">{chosen.profile.topics.slice(0, 4).join(" · ")}</p>}
                  <p className="mt-links"><a href={`/r/${encodeURIComponent(chosen.author_id)}`}>Full profile</a>{chosen.profile?.homepage && <> · <a href={chosen.profile.homepage} target="_blank" rel="noreferrer">Homepage ↗</a></>}</p>
                </header>
              </li>
            </ol>
            <div className="mt-toggle" role="tablist" aria-label="About this match">
              {PANES.map(([id, label]) => (
                <button key={id} type="button" role="tab" id={`mt-tab-${id}`} aria-selected={pane === id} aria-controls="mt-pane" onClick={() => setPane(id)}>{label}</button>
              ))}
            </div>

            <article className="mt-detail" id="mt-pane" role="tabpanel" aria-labelledby={`mt-tab-${pane}`} key={chosen.author_id + pane}>
              {pane === "reach" ? (
                <section className="mt-band mt-reach">
                  {paths.some(p => p?.view) ? (
                    <>
                      <PathBar views={views} sel={Math.min(sel, views.length - 1)} onSel={setSel} searching={searching} onExpand={() => setExpanded(true)} />
                      {/* The inline map yields to the expanded one: two WebGL maps of the same route, and its labels bled past the backdrop. */}
                      {!expanded && <PathMap talks={shownTalks} views={views} sel={Math.min(sel, views.length - 1)} profile={profile} anchored={anchored} anchorWord={anchorWord} short={hopShort} Evidence={Evidence} onSelect={setSel} />}
                    </>
                  ) : !chosen.routed ? (
                    <p className="mt-quiet" role="status">Connecting them to your network and finding a route…</p>
                  ) : searching || paths.length ? (
                    <p className="mt-quiet" role="status">Searching four steps out…</p>
                  ) : (
                    <p className="mt-quiet">No route within four steps yet. <a href={`/r/${encodeURIComponent(chosen.author_id)}/path`}>Search further</a></p>
                  )}
                </section>
              ) : (
                <section className="mt-band mt-prospecting" data-level={view?.level}>
                  <p className="mt-verdict">{LEVEL_WORD[view.level]}</p>
                  {prospect?.forecast && <Forecast f={prospect.forecast} className="mt-forecast" />}
                  {prospect ? (
                    <Watch rule={rule} chosen={chosen} prospect={prospect} profile={profile} signals={signals.filter(s => s.author_id === chosen.author_id)}
                      onArm={arm} onClear={disarm} />
                  ) : (
                    <div className="mt-actions"><button type="button" className="mt-watch" onClick={watch}>Watch {first(chosen.name)} for the right moment</button></div>
                  )}
                </section>
              )}
            </article>
          </div>
        </div>
      )}

      <footer className="mt-foot">
        <a href="/prospects">Prospects</a> · <a href="/atlas">Atlas</a>
      </footer>
    </section>
  );
}

/**
 * Design D: the automation is ONE sentence whose phrases are selects, then three gauges. "Tell me when the odds pass
 * 18%, when they're speaking anywhere, or when they publish in my corner, and draft the note to Maud Gorbet." Setting
 * it writes approach_rules.triggers; prospect.py's fires_sentence checks it after every refresh. A fired watch shows
 * why and the drafted note. The gauges open the detail they summarise: the places to meet, the recent signals.
 */
function Watch({ rule, chosen, prospect, profile, signals, onArm, onClear }) {
  const f = prospect.forecast, base = f ? f.base_rate : 0.1;
  const hop = chosen.path && chosen.path.length > 1 ? chosen.path[0] : null;   // the person to ask: the route's first hop (you know them, or the anchor)
  const t0 = rule?.triggers;
  const now = f?.p || base;
  const ladder = [[2, base * 2, "2× typical"], [3, base * 3, "3× typical"], [5, base * 5, "5× typical"]].filter(([, p]) => p > now + 0.02).slice(0, 2);
  const oddsOpts = [...ladder.map(([k, p, why]) => [k, `the odds pass ${Math.round(p * 100)}% (${why})`]), [0, `the odds rise 15 points (to ${Math.round(Math.min(99, (now + 0.15) * 100))}%)`], [-1, "the odds do whatever"]];
  const [odds, setOdds] = useState(t0 ? (t0.odds ? (t0.odds.k ?? 0) : -1) : (ladder[0]?.[0] ?? 0));
  const [travel, setTravel] = useState(t0 ? (t0.travel ? t0.travel.where : "never") : "anywhere");
  const [interest, setInterest] = useState(t0 ? (t0.interest ? t0.interest.kind : "never") : "corner");
  const [draft, setDraft] = useState(t0 ? (t0.draft ? (t0.hop ? "hop" : "them") : "none") : (hop ? "hop" : "them"));
  const [busy, setBusy] = useState(false);
  const [more, setMore] = useState(null);   // "meet" | "seen" | null
  const [copied, setCopied] = useState(false);
  const today = new Date();
  const days = iso => Math.round((new Date(iso + "T00:00:00") - today) / 864e5);
  const dated = (prospect.irl || []).filter(o => o.when && days(o.when) >= 0).sort((a, b) => a.when.localeCompare(b.when));
  const next = dated[0] || null;
  const seen = signals.filter(s => s.happened_on).sort((a, b) => b.happened_on.localeCompare(a.happened_on));
  const last = seen[0] || null;
  const city = profile?.city ? ` (${profile.city})` : "";

  async function set() {
    if (busy) return;
    setBusy(true);
    const p = odds > 0 ? base * odds : odds === 0 ? Math.min(0.99, now + 0.15) : null;
    const triggers = {
      // armed: today's odds, so "pass X%" means crossing X% from below after today, never firing on where they already stand
      odds: odds >= 0 ? { k: odds, p: Math.round(p * 1000) / 1000, armed: Math.round(now * 1000) / 1000 } : null,
      travel: travel === "never" ? null : { where: travel },
      interest: interest === "never" ? null : { kind: interest },
      draft: draft !== "none", hop: draft === "hop" && hop ? hop.author_id : null,
    };
    try { await onArm({ trigger: "forecast", on_date: null, draft: triggers.draft, triggers }); } finally { setBusy(false); }
  }
  async function copy() {
    await navigator.clipboard.writeText(`${rule.draft_subject}\n\n${rule.draft_body}`).catch(() => {});
    setCopied(true); setTimeout(() => setCopied(false), 1500);
  }
  const Phrase = ({ value, onChange, options, label }) => (
    <span className="mt-phrase"><select aria-label={label} value={value} onChange={e => onChange(isNaN(Number(e.target.value)) || e.target.value === "" ? e.target.value : Number(e.target.value))}>
      {options.map(([v, text]) => <option key={String(v)} value={v}>{text}</option>)}
    </select></span>
  );
  return (
    <div className="mt-watchbox">
      <p className="mt-watch-sentence">
        Tell me when <Phrase label="Odds" value={odds} onChange={setOdds} options={oddsOpts} />, when{" "}
        <Phrase label="Travel" value={travel} onChange={setTravel} options={[["anywhere", "they're speaking anywhere"], ["city", `they're speaking in my city${city}`], ["never", "they travel, I don't mind"]]} />, or when{" "}
        <Phrase label="Interest" value={interest} onChange={setInterest} options={[["corner", "they publish in my corner"], ["any", "they publish anything"], ["cites", "they cite me"], ["never", "they publish, I don't mind"]]} />, and{" "}
        <Phrase label="Draft" value={draft} onChange={setDraft} options={[...(hop ? [["hop", `draft the note to ${hop.name}`]] : []), ["them", `draft the note to ${first(chosen.name)}`], ["none", "just tell me"]]} />.
      </p>
      <div className="mt-watch-actions">
        <button type="button" className="mt-watch-set" disabled={busy} onClick={set}>{busy ? "Setting…" : rule?.triggers ? "Update the watch" : "Set the watch"}</button>
        {rule ? <button type="button" className="mt-watch-off" onClick={onClear}>Cancel the watch</button> : null}
      </div>
      {rule?.fired_at && (
        <div className="mt-fired">
          <p><strong>{rule.fired_reason}</strong> <small>· {new Date(rule.fired_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</small></p>
          {rule.draft_body && (
            <div className="mt-draft">
              <p className="mt-draft-subject">{rule.draft_subject}</p>
              <p className="mt-draft-body">{rule.draft_body}</p>
              <button type="button" className="mt-watch-off" onClick={copy}>{copied ? "Copied" : "Copy the message"}</button>
            </div>
          )}
        </div>
      )}
      <div className="mt-gauges">
        <button type="button" className="mt-gauge" data-hot={f && f.lift >= 1.5 ? "" : undefined} onClick={() => setMore("forecast")} disabled={!f}>
          <h5>Forecast</h5><b>{f ? `${Math.round(f.p * 100)}%` : "–"}</b>
        </button>
        <button type="button" className="mt-gauge" data-hot={next && days(next.when) <= 60 ? "" : undefined} onClick={() => setMore("meet")} disabled={!prospect.irl?.length}>
          <h5>Meet</h5><b>{next ? `${days(next.when)} d` : "–"}</b>
        </button>
        <button type="button" className="mt-gauge" onClick={() => setMore("seen")} disabled={!seen.length}>
          <h5>Seen</h5><b>{last ? `${-days(last.happened_on.slice(0, 10))} d` : "–"}</b>
        </button>
      </div>
      {more === "forecast" && f && <CalcModal f={f} onClose={() => setMore(null)} />}
      {more === "meet" && (
        <Sheet title={`Where to meet ${first(chosen.name)}`} onClose={() => setMore(null)}>
          <Meet irl={prospect.irl} className="mt-meet mt-meet--sheet" />
        </Sheet>
      )}
      {more === "seen" && (
        <Sheet title={`Recent from ${first(chosen.name)}`} onClose={() => setMore(null)}>
          <Seen signals={seen.slice(0, 12)} />
        </Sheet>
      )}
    </div>
  );
}

/**
 * A photo the user was in with someone on this route becomes a real hop: the face service matches the faces
 * against the gallery, writes the user -> researcher link and a `photo` edge, and the route search is run again.
 * The user's own face is needed once first, so they are never matched as a stranger in their own photo.
 */
/**
 * Which route is drawn in ink: one pill per path found, ordered as the map found them, named by their length and
 * their first person after you. The same bar sits over the inline map and over the large one.
 */
function PathBar({ views, sel, onSel, searching, onExpand }) {
  return (
    <div className="mt-pathbar">
      <div role="tablist" aria-label="Routes found">
        {views.map((v, i) => (
          <button key={i} type="button" role="tab" aria-selected={i === sel} onClick={() => onSel(i)}>
            <b>{v.hops.length} step{v.hops.length === 1 ? "" : "s"}</b>{v.nodes[1] && v.nodes.length > 2 && <span> via {first(v.nodes[1].name)}</span>}
          </button>
        ))}
        {searching && <span className="mt-pathbar-more">looking for more…</span>}
      </div>
      {onExpand && <button type="button" className="mt-expand" onClick={onExpand} aria-label="Expand the map"><svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M9.5 2H14v4.5M14 2 9 7M6.5 14H2V9.5M2 14l5-5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>Expand</button>}
    </div>
  );
}

/** The map, large: a dialog over the page. Escape, the backdrop or the close button shut it; the page behind stays put. */
export function PathModal({ title, onClose, children }) {
  useEffect(() => {
    const onKey = e => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  // A portal: inside the page tree the inline map's labels painted over the backdrop (their stacking context sits
  // beside the modal's), and a scroll container above would have clipped it.
  return createPortal(
    <div className="mt-modal-back" onClick={onClose}>
      <section className="mt-modal" role="dialog" aria-modal="true" aria-label={title} onClick={e => e.stopPropagation()}>
        <header className="mt-modal-head">
          <h2>{title}</h2>
          <button type="button" className="mt-modal-close" onClick={onClose} aria-label="Close">×</button>
        </header>
        {children}
      </section>
    </div>, document.body);
}

function PhotoLink({ userId, chosen, onLinked }) {
  const [self, setSelf] = useState(null);     // null unknown | false needs a photo of them | true enrolled
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(null);
  useEffect(() => { let live = true; hasSelfFace(userId).then(v => live && setSelf(v)); return () => { live = false; }; }, [userId]);

  async function onSelf(e) {
    const file = e.target.files?.[0]; if (!file) return;
    setBusy(true); setNote(null);
    try { await enrollSelf(file); setSelf(true); setNote("Got your face. Now the photo with them."); }
    catch (err) { setNote(`Could not use that photo: ${err.message}`); }
    finally { setBusy(false); e.target.value = ""; }
  }
  async function onGroup(e) {
    const file = e.target.files?.[0]; if (!file) return;
    setBusy(true); setNote(null);
    try {
      const res = await uploadGroupPhoto(file);
      const matched = (res.faces || []).filter(f => f.status === "matched");
      setNote(matched.length ? `Matched ${matched.map(f => f.name || f.author_id).join(", ")}. The route now includes that photo.` : `${(res.faces || []).length} face${(res.faces || []).length === 1 ? "" : "s"} found, none matched a known researcher yet.`);
      if (matched.length) onLinked();
    } catch (err) {
      // The service refuses a group photo until it has the user's own face: ask for that one instead.
      if (/own photo|POST \/self/i.test(err.message)) { setSelf(false); setNote("A photo of just you first, so you are never matched as a stranger."); }
      else setNote(`Could not read that photo: ${err.message}`);
    }
    finally { setBusy(false); e.target.value = ""; }
  }

  return (
    <div className="mt-photo">
      {self === false
        ? <label className="mt-photo-pick">A photo of you first<input type="file" accept="image/png,image/jpeg" onChange={onSelf} disabled={busy} /></label>
        : <label className="mt-photo-pick">Were you in a photo with them? Add it<input type="file" accept="image/png,image/jpeg" onChange={onGroup} disabled={busy} /></label>}
      {busy && <span className="mt-photo-note" role="status">Reading faces…</span>}
      {note && !busy && <span className="mt-photo-note" role="status">{note}</span>}
    </div>
  );
}
