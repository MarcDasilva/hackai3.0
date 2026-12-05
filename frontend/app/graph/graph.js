"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { Player } from "@remotion/player";
import GlobeScene from "../globe-scene";
import ResearcherSearch from "../researcher-search";
import { Figure, figureFor } from "../figure";
import { getResearcher } from "../atlas-data";
import { supabase } from "../supabase";

const fail = ({ data, error }) => { if (error) throw new Error(error.message); return data; };
/** Top researchers by distinct co-authors. Rows without an institution are publisher names mis-parsed as authors. */
const leaderboard = (limit = 40) => supabase.from("researchers").select("author_id,name,institution,institution_id,coauthors,papers").not("institution", "is", null).order("coauthors", { ascending: false, nullsFirst: false }).limit(limit).then(fail);
const institutionsFor = ids => supabase.from("institutions").select("id,name,city,country,lat,lng").in("id", ids).then(fail);

export default function Graph() {
  const router = useRouter();
  const query = useSearchParams();
  const selectedId = query.get("r");
  const [board, setBoard] = useState(null);
  const [places, setPlaces] = useState({});
  const [person, setPerson] = useState(null);
  const [error, setError] = useState(null);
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

  return (
    <section className="graph" aria-labelledby="graph-title">
      <div className="graph-side">
        <h1 id="graph-title" className="visually-hidden">Graph</h1>
        <ResearcherSearch label="Find a researcher" placeholder="Search a name" onPick={r => pick(r.author_id)} onClear={() => {}} />
        {error && <p className="graph-error" role="alert">{error}</p>}
        {selectedId ? <ProfilePanel person={person} place={focusPlace} onBack={() => pick(null)} /> : <Leaderboard rows={board} onPick={pick} />}
      </div>
      <div className="graph-globe" aria-hidden={!!selectedId && !focusPlace}>
        <Player ref={setPlayer} component={GlobeScene} inputProps={inputProps} durationInFrames={30 * 120} fps={30} compositionWidth={1200} compositionHeight={1200}
          loop autoPlay={false} controls={false} clickToPlay={false} doubleClickToFullscreen={false} spaceKeyToPlayOrPause={false} style={{ width: "100%", height: "100%" }} />
      </div>
    </section>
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
            <span className="count" title="distinct co-authors">{r.coauthors?.toLocaleString("en-US")}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

function ProfilePanel({ person, place, onBack }) {
  if (!person) return <p className="graph-wait" role="status">Loading…</p>;
  const id = person.author_id;
  return (
    <article className="graph-profile">
      <button type="button" className="graph-back" onClick={onBack}>← Leaderboard</button>
      <header>
        <Figure id={figureFor(id)} size={88} />
        <div>
          <h2>{person.name}</h2>
          <p>{[person.institution, place?.city, place?.country].filter(Boolean).join(" · ")}</p>
          <p className="graph-line">
            {person.first_paper_year && `First paper ${person.first_paper_year} · `}{person.papers} papers · {person.coauthors?.toLocaleString("en-US") ?? "–"} co-authors
          </p>
        </div>
      </header>
      {person.topics?.length > 0 && <p className="graph-topics">{person.topics.join(", ")}</p>}
      {person.recent_papers?.length > 0 && (
        <ol className="graph-papers" aria-label="Recent papers">
          {person.recent_papers.map(p => <li key={p.paper_id}><a href={`/p/${p.paper_id}`}>{p.title}</a><small>{[p.year, p.venue].filter(Boolean).join(" · ")}</small></li>)}
        </ol>
      )}
      <p className="graph-actions"><a className="graph-cta" href={`/r/${id}`}>Full profile</a><a className="graph-cta graph-cta--primary" href={`/r/${id}/path`}>Find my path →</a></p>
      {!place && person.institution && <p className="graph-note">No coordinates for {person.institution} yet, so no pin.</p>}
    </article>
  );
}
