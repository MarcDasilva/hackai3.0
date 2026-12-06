"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "../use-session";
import { useRun } from "../runs";
import { figureFor } from "../figure";
import { getResearcher, randomPair } from "../atlas-data";
import { Card } from "../welcome/welcome";
import { PathModal } from "../matches/matches";
import { describePath, findPaths } from "../r/[authorId]/path/data";
import PathMap from "../r/[authorId]/path/path-map";
import { Evidence, hopShort } from "../r/[authorId]/path/path";
import ResearcherSearch from "../researcher-search";
import AvatarStage from "../avatar-stage";
import Dice from "./dice";
import "../r/[authorId]/path/path.css";

const probability = hops => hops.reduce((p, h) => p * h.probability, 1);

/**
 * /atlas: pick any two researchers and see the path between them. Two grey figures flank a die until both
 * are chosen; the search then rolls the die, and the figures take the two people's looks while the SAME 3D
 * map as the profile's connection view draws the route between them. Open to visitors (Marc, 2026-12-06): the
 * anonymous role's statement timeout was raised to 30 s in the database so find_path completes without a session;
 * a session only adds the run history checkpoint.
 */
export default function Pair() {
  const { session } = useSession();
  const { run, checkpoint } = useRun(session);
  useEffect(() => { if (run && run.checkpoint !== "atlas") checkpoint("atlas", "/atlas"); }, [run?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const [a, setA] = useState(null), [b, setB] = useState(null);   // {author_id, name, institution}
  const [paths, setPaths] = useState([]);
  const [state, setState] = useState("idle"); // idle | searching | done | error
  const [note, setNote] = useState(null);
  const [tab, setTab] = useState(0);

  useEffect(() => {
    if (!a || !b) return;
    if (a.author_id === b.author_id) { setPaths([]); setState("error"); setNote("Pick two different people."); return; }
    let live = true;
    const put = (i, entry) => live && setPaths(prev => { const next = prev.slice(); next[i] = entry; return next; });
    setPaths([]); setTab(0); setNote(null); setState("searching");
    findPaths(a.author_id, b.author_id, (rows, i) => {
      put(i, { rows, view: null });
      describePath(rows).then(view => put(i, { rows, view })).catch(() => put(i, { rows, view: null, failed: true }));
    }, () => live).then(({ altFailed }) => {
      if (!live) return;
      if (altFailed) setNote("More alternatives took too long to find.");
      setState("done");
    }).catch(e => {
      if (!live) return;
      console.error(e);
      setNote(/timeout/i.test(String(e?.message)) ? "The search timed out. The database is busy; try again in a moment." : "The search failed. Try again in a moment.");
      setState("error");
    });
    return () => { live = false; };
  }, [a, b]);

  const kept = paths.map((p, i) => ({ p, i })).filter(({ p, i }) => i === 0 || !p.failed);
  const shown = state === "done" && kept.every(({ p }) => p.view) ? kept.slice().sort((x, y) => probability(y.p.view.hops) - probability(x.p.view.hops)) : kept;
  const sel = Math.max(0, shown.findIndex(({ i }) => i === tab));
  const views = shown.filter(({ p }) => p.view).map(({ p }) => p.view);
  const noRoute = state === "done" && paths.length === 0;
  // The hand-over is staged so nothing jumps: die fades out, the figures slide to the edges, THEN the map fades
  // in. "Try another pair" plays it backwards. `scene` is what the middle shows; `spread` is the column layout.
  //   dice -> (route ready) fade die ... slide ... map
  //   map  -> (reset) fade map ... slide back ... dice
  const [scene, setScene] = useState("dice");   // dice | blank | map
  const [spread, setSpread] = useState(false);
  const [mapMounted, setMapMounted] = useState(false);
  const [expanded, setExpanded] = useState(false); // the map alone, large, in the matches page's modal
  const ready = state === "done" && views.length > 0;
  // Timers live in a ref: the effect must NOT clean them up when `scene` flips to "blank" mid-sequence (that
  // cleared them and left the page stuck on an empty middle), only when the route goes away or the page unmounts.
  const timers = useRef([]);
  const sceneRef = useRef(scene); sceneRef.current = scene;
  useEffect(() => {
    if (!ready || sceneRef.current !== "dice") return;
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (still) { setScene("map"); setSpread(true); return; }
    // The die stops and throws confetti first (Dice `settled`), then fades; the map mounts HIDDEN in the still gap
    // that follows (its first render costs ~300 ms of scene build and shader compile, and nothing moves then);
    // then the figures slide; then the map fades in.
    timers.current = [setTimeout(() => setScene("blank"), 1400),
                      setTimeout(() => setMapMounted(true), 1800),
                      setTimeout(() => setSpread(true), 2250),
                      setTimeout(() => setScene("map"), 3000)];
    return () => { timers.current.forEach(clearTimeout); timers.current = []; };
  }, [ready]);
  const [resetting, setResetting] = useState(false);
  const reset = () => {
    if (resetting) return;
    const clear = () => { setA(null); setB(null); setPaths([]); setState("idle"); setNote(null); setScene("dice"); setMapMounted(false); setExpanded(false); setResetting(false); };
    if (scene !== "map" || matchMedia("(prefers-reduced-motion: reduce)").matches) { setSpread(false); return clear(); }
    setResetting(true);
    setScene("blank");                                   // map fades out
    setTimeout(() => setSpread(false), 300);             // columns ease back
    setTimeout(clear, 950);                              // die fades in
  };
  // A side was changed by hand after a result: back to the die at once, no choreography.
  const changeSide = set => { set(null); setPaths([]); setState("idle"); setNote(null); setScene("dice"); setMapMounted(false); setSpread(false); };
  // PathMap labels the source with the signed-in profile's name and figure; here the source is person A.
  const asProfile = a ? { display_name: a.name, figure: figureFor(a.author_id) } : null;
  const [rolling, setRolling] = useState(false);
  async function random() {
    if (rolling) return;
    setRolling(true); setNote(null);
    try { const [x, y] = await randomPair(); setPaths([]); setState("idle"); setA(x); setB(y); }
    catch (e) { setNote(e.message); }
    finally { setRolling(false); }
  }

  return (
    <section className="pair" aria-labelledby="pair-title" data-state={state} data-scene={scene} data-spread={spread}>
      <h1 id="pair-title" className="pair-title">{state === "idle" ? "Who do you want to connect?" : state === "searching" ? "Finding the path…" : noRoute ? "No route within four steps" : "The path between them"}</h1>
      <div className="pair-stage">
        <Person who={a} side="left" busy={state === "searching" || resetting} onPick={r => setA(pick(r))} onClear={() => changeSide(setA)} />
        <div className="pair-middle">
          {/* Both live in the same grid cell. The die is NEVER unmounted (a fresh one costs ~200 ms of environment and
              shader work and froze the reset); it is hidden by opacity while the map shows. */}
          {mapMounted && views.length > 0 && (
            <div className="pair-map" data-in={scene === "map"}>
              <PathMap views={views} sel={Math.min(sel, views.length - 1)} profile={asProfile} anchored={false} short={hopShort} Evidence={Evidence} spacious selfTag={false}
                onSelect={k => { const withView = shown.filter(({ p }) => p.view); if (withView[k]) setTab(withView[k].i); }} />
            </div>
          )}
          <div className="pair-dice-wrap" data-in={scene === "dice"}>
            <div className="pair-dice"><Dice rolling={state === "searching" || rolling} settled={state === "done" && views.length > 0} /></div>
            {/* The same slab as the figure cards and Continue, in capsule proportions. */}
            {state === "idle" && (
              <div className="pair-random"><Card phase={9} width="fit-content" height={48} borderRadius={24}>
                <button type="button" className="welcome-continue" onClick={random} disabled={rolling} aria-busy={rolling}>{rolling ? "Rolling…" : "Random pair"}</button>
              </Card></div>
            )}
          </div>
        </div>
        <Person who={b} side="right" busy={state === "searching" || resetting} onPick={r => setB(pick(r))} onClear={() => changeSide(setB)} />
      </div>
      {note && state !== "done" && <p className="pair-note" role="alert">{note}</p>}
      {state === "done" && scene === "map" && (
        <p className="pair-after">
          {views.length > 1 && <span>{views.length} routes found. Click a grey figure on the map to switch.</span>}
          <button type="button" className="mt-expand" onClick={() => setExpanded(true)} aria-label="Expand the map"><svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M9.5 2H14v4.5M14 2 9 7M6.5 14H2V9.5M2 14l5-5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>Expand</button>
          {note && <span>{note}</span>}
          <button type="button" className="pair-again" onClick={reset}>Try another pair</button>
        </p>
      )}
      {!session && <p className="pair-note"><a href="/login">Log in</a> to keep your runs, matches and prospects.</p>}
      {expanded && views.length > 0 && (
        <PathModal title={`${a.name} to ${b.name}`} onClose={() => setExpanded(false)}>
          <PathMap views={views} sel={Math.min(sel, views.length - 1)} profile={asProfile} anchored={false} short={hopShort} Evidence={Evidence} spacious selfTag={false}
            onSelect={k => { const withView = shown.filter(({ p }) => p.view); if (withView[k]) setTab(withView[k].i); }} />
        </PathModal>
      )}
    </section>
  );
}

const pick = r => ({ author_id: r.author_id, name: r.name, institution: r.institution });

/** One side: a bald grey ghost with a search under it until a person is picked, then their figure, name and institution. */
function Person({ who, side, busy, onPick, onClear }) {
  const [full, setFull] = useState(null);
  useEffect(() => { setFull(null); if (who) getResearcher(who.author_id).then(setFull).catch(() => {}); }, [who?.author_id]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className={`pair-person pair-person--${side}`} data-picked={!!who}>
      {/* ONE stage per side for the whole visit: the ghost and the chosen figure cross-fade inside it (avatar-stage.js). */}
      <div className="pair-figure"><AvatarStage figure={who ? figureFor(who.author_id) : "newcomer"} ghost={!who} fade turn={who ? (side === "left" ? -1 : 1) : 0} /></div>
      {who ? (<>
        <p className="pair-name"><a href={`/r/${who.author_id}`}>{who.name}</a></p>
        <p className="pair-inst">{full?.institution || who.institution || ""}</p>
        {!busy && <button type="button" className="pair-clear" onClick={onClear}>Change</button>}
      </>) : (
        <div className="pair-glass"><Card phase={side === "left" ? 1 : 2} width={300} height="auto" borderRadius={22}>
          <ResearcherSearch label={side === "left" ? "First researcher" : "Second researcher"} placeholder="Search a name" onPick={onPick} onClear={() => {}} />
        </Card></div>
      )}
    </div>
  );
}
