"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import AvatarStage from "../avatar-stage";
import { Figure, figureFor } from "../figure";
import { supabase } from "../supabase";
import { useSession } from "../use-session";
import { useRun } from "../runs";
import { Action, Forecast } from "../prospects/prospects";
import { addProspect, armRule, clearRule, enrollSelf, hasSelfFace, listProspects, listRules, listSignals, setStatus, uploadGroupPhoto } from "../prospects/data";
import { goalType, seasonSignals, verdict } from "../prospects/verdict";
import PathMap from "../r/[authorId]/path/path-map";
import { Evidence, hopShort } from "../r/[authorId]/path/path";
import { describePath, findPaths } from "../r/[authorId]/path/data";
import "../r/[authorId]/path/path.css";
import "./matches.css";

const TOP = 10;   // the pipeline's TARGET (graph.py): the ten best fits, two rows of five
const STATUSES = ["watching", "approached", "replied", "meeting", "closed"];
const LEVEL_WORD = { now: "Approach now", soon: "Approach soon", wait: "Not yet", hold: "Hold off" };
const PANES = [["reach", "How you reach them"], ["when", "When to approach"]];
const TRIGGERS = [["approach_now", "the verdict turns to approach now"], ["opening", "an opening is posted"], ["talk", "a talk is coming up"], ["new_paper", "a new paper comes out"], ["date", "a date I pick"]];
const TRIGGER_PAST = { approach_now: "the verdict turned to approach now", opening: "an opening was posted", talk: "a talk is coming up", new_paper: "a new paper came out", date: "the date you chose arrived" };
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
    setPaths([]); setPane("reach");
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
          {/* Left third: the user's figure over the other nine. */}
          <aside className="mt-left">
            {agent}
            <ol className="mt-others" aria-label="Your other matches">{people.map((p, i) => (p.author_id === picked ? null : slot(p, i)))}</ol>
          </aside>

          {/* Right: the picked figure beside who they are, then the path and the verdict side by side. */}
          <div className="mt-right">
            <ol className="mt-top" aria-label="Picked match">
              {slot(chosen, 0)}
              <li>
                <header className="mt-head">
                  <h1 id="mt-title">{chosen.name}</h1>
                  <p className="mt-sub">{[chosen.profile?.role, chosen.profile?.institution].filter(Boolean).join(" · ")}</p>
                  <ul className="mt-facts">
                    {(best || chosen.path) && <li>Degrees of separation<strong>{best ? best.nodes.length - 1 : chosen.path.length - 1}</strong></li>}
                    {(best || chosen.path_p != null) && <li>Chance<strong>{best ? chance(best.hops) : pct(Number(chosen.path_p))}</strong></li>}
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
                      <PathMap views={views} sel={0} profile={profile} anchored={anchored} anchorWord={anchorWord} short={hopShort} Evidence={Evidence} />
                      <p className="mt-chance">
                        Overall chance <strong>{chance(best.hops)}</strong>
                        {views.length > 1 && <> · {views.length - 1} alternative{views.length === 2 ? "" : "s"} in grey</>}
                        {searching && <> · looking for more…</>}
                        {" · "}<a href={`/r/${encodeURIComponent(chosen.author_id)}/path`}>Open the full path</a>
                      </p>
                    </>
                  ) : !chosen.routed ? (
                    <p className="mt-quiet" role="status">Connecting them to your network and finding a route…</p>
                  ) : searching || paths.length ? (
                    <p className="mt-quiet" role="status">Searching four steps out…</p>
                  ) : (
                    <p className="mt-quiet">No route within four steps yet. <a href={`/r/${encodeURIComponent(chosen.author_id)}/path`}>Search further</a></p>
                  )}
                  {/* A photo can CREATE the route, so the picker is there with or without one. */}
                  <PhotoLink userId={userId} chosen={chosen} onLinked={() => { setSearchTick(t => t + 1); listSignals(userId).then(setSignals).catch(() => {}); }} />
                </section>
              ) : (
                <section className="mt-band mt-prospecting" data-level={view?.level}>
                  <p className="mt-verdict">{LEVEL_WORD[view.level]}</p>
                  {prospect?.forecast && <Forecast f={prospect.forecast} className="mt-forecast" />}
                  {prospect?.action && <Action a={prospect.action} className="mt-action" />}
                  {view.reasons.length ? (
                    <ul className="mt-reasons">
                      {view.reasons.map(s => (
                        <li key={s.kind + s.key} data-neg={s.value < 0 ? "" : undefined}>
                          {s.source_url ? <a href={s.source_url} target="_blank" rel="noreferrer">{s.title}</a> : s.title}
                          {s.inferred && <em> · inferred</em>}
                        </li>
                      ))}
                    </ul>
                  ) : <p className="mt-quiet">Nothing has moved for them yet. Watching them is how you hear first.</p>}
                  <div className="mt-actions">
                    {prospect ? (
                      <>
                        <label className="mt-status">Watching since {new Date(prospect.added_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })} ·
                          <select value={prospect.status} onChange={e => changeStatus(e.target.value)}>{STATUSES.map(s => <option key={s} value={s}>{s}</option>)}</select>
                        </label>
                        <a className="mt-link" href="/prospects">All prospects</a>
                      </>
                    ) : (
                      <button type="button" className="mt-watch" onClick={watch}>Watch {first(chosen.name)} for the right moment</button>
                    )}
                  </div>
                  <Automation rule={rule} chosen={chosen} onArm={arm} onClear={disarm} />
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
 * The automation under the verdict: what to wait for, and whether to draft the first message when it comes.
 * Armed rules are checked by prospect.py after every signal refresh; a fired one shows why and the draft.
 */
function Automation({ rule, chosen, onArm, onClear }) {
  const [trigger, setTrigger] = useState("approach_now");
  const [onDate, setOnDate] = useState("");
  const [draft, setDraft] = useState(true);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const hop = chosen.path && chosen.path.length > 2 ? chosen.path[1] : null;
  const recipient = hop ? hop.name : chosen.name;

  async function submit(e) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    try { await onArm({ trigger, on_date: trigger === "date" ? onDate : null, draft }); } finally { setBusy(false); }
  }
  async function copy() {
    await navigator.clipboard.writeText(`${rule.draft_subject}\n\n${rule.draft_body}`).catch(() => {});
    setCopied(true); setTimeout(() => setCopied(false), 1500);
  }

  if (rule?.fired_at) {
    return (
      <div className="mt-auto mt-auto--fired">
        <h3>It is time</h3>
        <p className="mt-auto-why">{rule.fired_reason} <small>· {new Date(rule.fired_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</small></p>
        {rule.draft_body ? (
          <div className="mt-draft">
            <p className="mt-draft-to">To {recipient}</p>
            <p className="mt-draft-subject">{rule.draft_subject}</p>
            <p className="mt-draft-body">{rule.draft_body}</p>
            <div className="mt-actions">
              <button type="button" className="mt-watch" onClick={copy}>{copied ? "Copied" : "Copy the message"}</button>
              <button type="button" className="mt-text-btn" onClick={onClear}>Clear</button>
            </div>
          </div>
        ) : <button type="button" className="mt-text-btn" onClick={onClear}>Clear</button>}
      </div>
    );
  }
  if (rule) {
    return (
      <div className="mt-auto">
        <h3>Automation armed</h3>
        <p>Prospect checks after every signal run. When {TRIGGER_PAST[rule.trigger]}{rule.trigger === "date" && rule.on_date ? ` (${rule.on_date})` : ""}, it will tell you here{rule.draft ? ` and draft your note to ${recipient}` : ""}.</p>
        <button type="button" className="mt-text-btn" onClick={onClear}>Remove</button>
      </div>
    );
  }
  return (
    <form className="mt-auto" onSubmit={submit}>
      <h3>Automate it</h3>
      <div className="mt-auto-row">
        <label>Tell me when
          <select value={trigger} onChange={e => setTrigger(e.target.value)}>{TRIGGERS.map(([id, label]) => <option key={id} value={id}>{label}</option>)}</select>
        </label>
        {trigger === "date" && <label>Date<input type="date" required value={onDate} onChange={e => setOnDate(e.target.value)} /></label>}
      </div>
      <label className="mt-auto-check"><input type="checkbox" checked={draft} onChange={e => setDraft(e.target.checked)} /> Draft my first message to {recipient}{hop ? ", asking for the introduction" : ""}</label>
      <button type="submit" className="mt-watch" disabled={busy}>{busy ? "Setting up…" : "Set it up"}</button>
    </form>
  );
}

/**
 * A photo the user was in with someone on this route becomes a real hop: the face service matches the faces
 * against the gallery, writes the user -> researcher link and a `photo` edge, and the route search is run again.
 * The user's own face is needed once first, so they are never matched as a stranger in their own photo.
 */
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
