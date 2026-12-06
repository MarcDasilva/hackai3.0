"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Player } from "@remotion/player";
import GlobeScene from "../globe-scene";
import ResearcherSearch from "../researcher-search";
import { Figure, figureFor } from "../figure";
import { findPath, getResearcher } from "../atlas-data";
import { supabase } from "../supabase";
import { useSession } from "../use-session";
import AvatarStage from "../avatar-stage";

const fail = ({ data, error }) => { if (error) throw new Error(error.message); return data; };
/** Top researchers by distinct co-authors. Rows without an institution are publisher names mis-parsed as authors. */
const leaderboard = (limit = 40) => supabase.from("researchers").select("author_id,name,institution,institution_id,coauthors,papers").not("institution", "is", null).order("coauthors", { ascending: false, nullsFirst: false }).limit(limit).then(fail);
/** All the counts for the stats strip in one round trip (atlas_stats in database/supabase_users.sql). */
const atlasStats = () => supabase.rpc("atlas_stats").then(fail);
const institutionsFor = ids => supabase.from("institutions").select("id,name,city,country,lat,lng").in("id", ids).then(fail);
/** One page of the full table behind each stat cell. Orders put the best-known rows first so page one is worth reading —
 *  EXCEPT papers and connections, which run to millions of rows: ONLY an indexed order (papers pkey, researcher_edges_a_prob_idx)
 *  finishes inside the anon role's 3 s statement timeout — anything else 500s. */
const PAGE = 50;
// Every page query aborts after 10 s: when the pool is saturated (abandoned atlas queries still running server-side)
// the request can hang well past the statement timeout, and the panel MUST fall through to the Retry button.
const BROWSE = {
  researchers: { title: "All researchers", page: from => supabase.from("researchers").select("author_id,name,institution").order("papers", { ascending: false, nullsFirst: false }).range(from, from + PAGE - 1).abortSignal(AbortSignal.timeout(10_000)).then(fail),
    row: r => ({ key: r.author_id, main: r.name, sub: r.institution, pick: r.author_id }) },
  papers: { title: "All papers", page: from => supabase.from("papers").select("paper_id,title,year,venue").order("paper_id").range(from, from + PAGE - 1).abortSignal(AbortSignal.timeout(10_000)).then(fail),
    row: p => ({ key: p.paper_id, main: p.title, sub: [p.year, p.venue].filter(Boolean).join(" · "), href: `/p/${p.paper_id}` }) },
  connections: { title: "All connections", page: from => supabase.from("researcher_edges").select("a,b,a_name,b_name,b_institution,joint_papers").order("a").order("probability", { ascending: false }).range(from, from + PAGE - 1).abortSignal(AbortSignal.timeout(10_000)).then(fail),
    row: e => ({ key: `${e.a}-${e.b}`, main: `${e.a_name || e.a} — ${e.b_name || e.b}`, sub: [e.b_institution, e.joint_papers && `${e.joint_papers} joint papers`].filter(Boolean).join(" · "), pick: e.a }) },
  // institution_counts, NOT the institutions table: that holds only the ~580 with coordinates, this is every institution the cell counts.
  institutions: { title: "All institutions", page: from => supabase.from("institution_counts").select("id,name,city,country,researchers").order("researchers", { ascending: false }).order("name").range(from, from + PAGE - 1).abortSignal(AbortSignal.timeout(10_000)).then(fail),
    row: i => ({ key: i.id, main: i.name, sub: [[i.city, i.country].filter(Boolean).join(", "), `${i.researchers.toLocaleString("en-US")} researcher${i.researchers === 1 ? "" : "s"}`].filter(Boolean).join(" · ") }) },
};

export default function Graph() {
  const router = useRouter();
  const query = useSearchParams();
  const selectedId = query.get("r");
  const listKind = BROWSE[query.get("list")] ? query.get("list") : null;
  const [board, setBoard] = useState(null);
  const [places, setPlaces] = useState({});
  const [person, setPerson] = useState(null);
  const [error, setError] = useState(null);
  const [stats, setStats] = useState(null);
  useEffect(() => { atlasStats().then(setStats).catch(() => setStats(false)); }, []);
  const camera = useRef({ degrees: 0, tilt: 0, redraw: null, playing: false });
  const [player, setPlayer] = useState(null);

  useEffect(() => {
    leaderboard().then(rows => { setBoard(rows); return institutionsFor([...new Set(rows.map(r => r.institution_id).filter(Boolean))]); })
      .then(list => setPlaces(Object.fromEntries(list.map(i => [i.id, i]))))
      .catch(e => setError(e.message));
  }, []);

  useEffect(() => {
    if (!selectedId) return setPerson(null);
    let live = true;
    getResearcher(selectedId).then(async p => {
      if (!live) return;
      setPerson(p);
      if (p?.institution_id && !places[p.institution_id]) {
        const [inst] = await institutionsFor([p.institution_id]);
        if (live && inst) setPlaces(s => ({ ...s, [inst.id]: inst }));
      }
    }).catch(e => live && setError(e.message));
    return () => { live = false; };
  }, [selectedId]); // eslint-disable-line react-hooks/exhaustive-deps

  // The globe spins slowly until someone is picked, then holds on their institution.
  useEffect(() => {
    if (!player) return;
    camera.current.playing = !selectedId && !matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (camera.current.playing) player.play(); else { player.pause(); camera.current.redraw?.(); }
  }, [player, selectedId]);

  const focusPlace = person?.institution_id ? places[person.institution_id] : null;
  const pins = useMemo(() => {
    const seen = new Map();
    for (const r of board || []) { const p = places[r.institution_id]; if (p && !seen.has(p.id)) seen.set(p.id, { id: p.id, lon: p.lng, lat: p.lat, active: false }); }
    if (focusPlace) seen.set(focusPlace.id, { id: focusPlace.id, lon: focusPlace.lng, lat: focusPlace.lat, active: true });
    return [...seen.values()];
  }, [board, places, focusPlace]);
  const focus = focusPlace ? { lon: focusPlace.lng, lat: focusPlace.lat } : null;
  const inputProps = useMemo(() => ({ tour: camera, onReady: () => {}, pins, focus }), [pins, focus]);

  const pick = id => router.replace(id ? `/graph?r=${encodeURIComponent(id)}` : "/graph", { scroll: false });
  const browse = kind => router.replace(kind ? `/graph?list=${kind}` : "/graph", { scroll: false });

  return (
    <section className="graph" aria-labelledby="graph-title">
      <div className="graph-side">
        <h1 id="graph-title" className="visually-hidden">Graph</h1>
        <Stats stats={stats} onBrowse={browse} />
        {!selectedId && !listKind && <ResearcherSearch label="Find a researcher" placeholder="Search a name" onPick={r => pick(r.author_id)} onClear={() => {}} />}
        {error && <p className="graph-error" role="alert">{error}</p>}
        {selectedId ? <ProfilePanel person={person} place={focusPlace} onBack={() => pick(null)} onPick={pick} />
          : listKind ? <Browse kind={listKind} onBack={() => browse(null)} onPick={pick} />
          : <><Me onPick={pick} /><Leaderboard rows={board} onPick={pick} /></>}
      </div>
      <div className="graph-globe" aria-hidden={!!selectedId && !focusPlace}>
        <Player ref={setPlayer} component={GlobeScene} inputProps={inputProps} durationInFrames={30 * 120} fps={30} compositionWidth={1200} compositionHeight={1200}
          loop autoPlay={false} controls={false} clickToPlay={false} doubleClickToFullscreen={false} spaceKeyToPlayOrPause={false} style={{ width: "100%", height: "100%" }} />
      </div>
    </section>
  );
}

const fmt = n => (n == null ? "–" : n.toLocaleString("en-US"));
/** Exact totals from the atlas; papers and connections are the ten-minute pg_cron count (atlas_counts), the rest live.
 *  Each cell opens the full list behind it (BROWSE). */
function Stats({ stats, onBrowse }) {
  if (stats === false) return null;
  const cells = [["Researchers", "researchers"], ["Papers", "papers"], ["Connections", "connections"], ["Institutions", "institutions"]];
  return (
    <dl className="graph-stats" aria-label="Atlas totals" aria-busy={!stats}>
      {cells.map(([label, key]) => { const n = stats?.[key]; return (
        <div key={key}><button type="button" onClick={() => onBrowse(key)} title={`See all ${label.toLowerCase()}`}><dt>{label}</dt><dd>{fmt(n)}</dd></button></div>
      ); })}
    </dl>
  );
}

/** The full table behind a stat cell, PAGE rows at a time. Supabase caps a range at 1000 rows per call, so paging is the only way through millions. */
function Browse({ kind, onBack, onPick }) {
  const spec = BROWSE[kind];
  const [rows, setRows] = useState([]);
  const [state, setState] = useState("loading"); // loading | more | done | error
  const load = (from) => { setState("loading"); spec.page(from).then(page => {
    // researcher_edges holds one row per evidence type for the SAME pair — keep the first so keys stay unique.
    setRows(r => { const seen = new Set(); return (from ? [...r, ...page] : page).filter(x => { const k = spec.row(x).key; return seen.has(k) ? false : seen.add(k); }); });
    setState(page.length < PAGE ? "done" : "more"); }).catch(() => setState("error")); };
  useEffect(() => { setRows([]); load(0); }, [kind]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="graph-browse">
      <button type="button" className="graph-back" onClick={onBack}>← Leaderboard</button>
      <h2>{spec.title}</h2>
      <ol className="leaderboard" aria-label={spec.title}>
        {rows.map((raw, i) => { const r = spec.row(raw); const body = <><span className="rank">{i + 1}</span><span className="who"><strong>{r.main}</strong>{r.sub && <small>{r.sub}</small>}</span></>;
          return <li key={r.key}>{r.href ? <a className="graph-row" href={r.href}>{body}</a> : r.pick ? <button type="button" onClick={() => onPick(r.pick)}>{body}</button> : <span className="graph-row">{body}</span>}</li>; })}
      </ol>
      {state === "loading" && <p className="graph-wait" role="status">Loading…</p>}
      {state === "error" && <p className="graph-error" role="alert">Could not load. <button type="button" className="graph-retry" onClick={() => load(rows.length)}>Retry</button></p>}
      {state === "more" && <button type="button" className="graph-cta graph-more" onClick={() => load(rows.length)}>Load more</button>}
    </div>
  );
}

function Leaderboard({ rows, onPick }) {
  if (!rows) return <p className="graph-wait" role="status">Loading the leaderboard…</p>;
  return (
    <ol className="leaderboard" aria-label="Most connected researchers">
      {rows.map((r, i) => (
        <li key={r.author_id}>
          <button type="button" onClick={() => onPick(r.author_id)}>
            <span className="rank">{i + 1}</span>
            <Figure id={figureFor(r.author_id)} size={32} />
            <span className="who"><strong>{r.name}</strong><small>{r.institution}</small></span>
            <span className="count" title="researchers in the atlas they have published with">{r.coauthors?.toLocaleString("en-US")}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

/**
 * Degrees of separation between the signed-in user and `target`: find_path from the user's own author id
 * (or their anchor) with the same 6-hop search as the path page. Only for a session: the anonymous role's 3 s
 * statement timeout is too short for the search.
 */
function Degrees({ target, targetName, onPick }) {
  const { session, profile, loading } = useSession();
  const source = profile?.author_id || profile?.anchor_author_id || null;
  const anchored = !!profile && !profile.author_id;
  const known = useKnown(session, anchored ? source : null);
  const [state, setState] = useState({ status: "idle" });
  useEffect(() => {
    if (!source || !target) return;
    if (source === target) return setState({ status: "self" });
    let live = true;
    setState({ status: "working" });
    findPath(source, target).then(rows => live && setState({ status: "done", hops: rows.toSorted((x, y) => x.step - y.step) }))
      .catch(e => live && setState({ status: "error", error: e.message }));
    return () => { live = false; };
  }, [source, target]);
  if (loading) return null;
  if (!session) return <p className="graph-degrees graph-note">Log in to see your degrees of separation.</p>;
  if (!source) return <p className="graph-degrees graph-note"><a href="/welcome">Finish your profile</a> to see your degrees of separation.</p>;
  if (state.status === "self" && !anchored) return <p className="graph-degrees"><strong>That's you.</strong></p>;
  if (state.status === "working") return <p className="graph-degrees graph-note" role="status">Counting degrees of separation…</p>;
  if (state.status === "error") return <p className="graph-degrees graph-note">Degrees of separation unavailable: {state.error}</p>;
  if (state.status !== "done" && state.status !== "self") return null;
  // find_path returns one row per node, step 0 being the source. The anchor's own page is a one-row "path".
  const hops = state.status === "self" ? [{ author_id: source, name: targetName }] : state.hops;
  if (hops.length === 0) return <p className="graph-degrees"><strong>More than 4 degrees</strong> from you, as far as the atlas knows.</p>;
  // A user who is not in the atlas is still the start of the chain: their link to the anchor is the first degree,
  // a person they named ("you know", a user_links row) or the embedding's stand-in ("via").
  const chain = anchored ? [{ author_id: "me", name: "You" }, ...hops] : hops;
  const n = chain.length - 1;
  return (
    <div className="graph-degrees">
      <p><strong>{n} degree{n > 1 ? "s" : ""} of separation</strong> from you</p>
      <ol className="graph-chain">
        {chain.map((h, i) => (
          <li key={h.author_id}>
            {i === 0 ? <span className="graph-chain-you">You</span>
              : i < n ? <button type="button" onClick={() => onPick(h.author_id)}>{h.name || h.author_id}</button>
              : <span>{h.name || h.author_id}</span>}
            {anchored && i === 1 && <small className="graph-chain-how">{known ? "you know" : "via"}</small>}
          </li>
        ))}
      </ol>
      <a className="graph-path-link" href={`/r/${target}/path`}>See the evidence →</a>
    </div>
  );
}

/** Whether `authorId` is someone the user typed in "who do you know" (a user_links row with source 'known'). */
function useKnown(session, authorId) {
  const [known, setKnown] = useState(false);
  useEffect(() => {
    if (!session || !authorId) return setKnown(false);
    supabase.from("user_links").select("author_id").eq("user_id", session.user.id).eq("author_id", authorId).eq("source", "known")
      .then(({ data }) => setKnown((data || []).length > 0));
  }, [session, authorId]);
  return known;
}

/**
 * The signed-in user's own place in the graph, above the leaderboard: not an atlas node, so shown as "You"
 * joined to the anchor every one of their paths starts from. Picking the anchor opens them like any researcher.
 */
function Me({ onPick }) {
  const { session, profile } = useSession();
  const source = profile?.author_id || profile?.anchor_author_id || null;
  const anchored = !!profile && !profile.author_id;
  const known = useKnown(session, anchored ? source : null);
  const [who, setWho] = useState(null);
  useEffect(() => { setWho(null); if (source) getResearcher(source).then(setWho).catch(() => {}); }, [source]);
  if (!session || !source || !who) return null;
  return (
    <p className="graph-me">
      <span className="graph-chain-you">You</span>
      {anchored && <small className="graph-chain-how">{known ? "you know" : "via"}</small>}
      <span aria-hidden="true">{anchored ? "→" : "·"}</span>
      <button type="button" onClick={() => onPick(source)}>{who.name}</button>
      <span className="graph-me-rest">→ {fmt(who.coauthors)} connected researchers</span>
    </p>
  );
}

function ProfilePanel({ person, place, onBack, onPick }) {
  if (!person) return <p className="graph-wait" role="status">Loading…</p>;
  const id = person.author_id;
  return (
    <article className="graph-profile">
      <button type="button" className="graph-back" onClick={onBack}>← Leaderboard</button>
      <div className="graph-profile-grid">
        {/* Left: the full 3D figure (the /welcome stage) with the name and a few facts under it. Right: the papers. */}
        <div className="graph-person">
          <div className="graph-avatar"><AvatarStage figure={figureFor(id)} /></div>
          <h2>{person.name}</h2>
          <p>{[person.institution, place?.city, place?.country].filter(Boolean).join(" · ")}</p>
          <p className="graph-line">{person.first_paper_year && `First paper ${person.first_paper_year} · `}{person.papers} papers · {person.coauthors?.toLocaleString("en-US") ?? "–"} connected researchers</p>
          {person.topics?.length > 0 && <p className="graph-topics">{person.topics.join(", ")}</p>}
        </div>
        <div className="graph-work">
          {person.recent_papers?.length > 0 && (<>
            <h3>Recent papers</h3>
            <ol className="graph-papers" aria-label="Recent papers">
              {person.recent_papers.map(p => <li key={p.paper_id}><a href={`/p/${p.paper_id}`}>{p.title}</a><small>{[p.year, p.venue].filter(Boolean).join(" · ")}</small></li>)}
            </ol>
          </>)}
        </div>
      </div>
      <Degrees target={id} targetName={person.name} onPick={onPick} />
      <p className="graph-actions"><a className="graph-cta" href={`/r/${id}`}>Full profile</a><a className="graph-cta graph-cta--primary" href={`/r/${id}/path`}>Find my path →</a></p>
      {!place && person.institution && <p className="graph-note">No coordinates for {person.institution} yet, so no pin.</p>}
    </article>
  );
}
