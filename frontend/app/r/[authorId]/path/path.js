"use client";

import { useEffect, useRef, useState } from "react";
import { useSession } from "../../../use-session";
import { Figure, figureFor } from "../../../figure";
import { isSaved, toggleSaved } from "../../../atlas-data";
import { describePath, findPaths, getPerson } from "./data";
import "./path.css";

const TAB_NAMES = ["Most likely", "Alternative 1", "Alternative 2"];

/** Whole-number percent of the product of hop probabilities; anything under 1% says so. */
function chance(hops) {
  const pct = hops.reduce((p, h) => p * h.probability, 1) * 100;
  return pct < 1 ? "under 1%" : `${Math.round(pct)}%`;
}

function hopLabel(hop) {
  if (hop.type === "same_department") return hop.department ? `same department: ${hop.department}` : "same department";
  if (hop.type === "coauthor") {
    const n = hop.jointPapers || 0;
    const year = hop.lastYear ? (n === 1 ? `, in ${hop.lastYear}` : `, last in ${hop.lastYear}`) : "";
    return `co-authored ${n} paper${n === 1 ? "" : "s"}${year}`;
  }
  return hop.type; // find_path never returns another type; show it raw rather than hide it.
}

export default function PathView({ target }) {
  const { session, profile, loading } = useSession("profile");
  const source = profile ? profile.author_id || profile.anchor_author_id : null;
  const anchored = !!profile && !profile.author_id;
  const userId = session?.user.id;

  const [person, setPerson] = useState(null);
  const [paths, setPaths] = useState([]); // [{ rows, view }]
  const [state, setState] = useState("idle"); // idle | searching | done | error
  const [error, setError] = useState(null);
  const [tab, setTab] = useState(0);
  const [saved, setSaved] = useState(null);
  const tabRefs = useRef([]);

  useEffect(() => {
    let live = true;
    getPerson(target).then(p => live && setPerson(p)).catch(() => {});
    return () => { live = false; };
  }, [target]);

  useEffect(() => {
    if (!source || source === target) return;
    let live = true;
    setPaths([]); setTab(0); setError(null); setState("searching");
    findPaths(source, target, (rows, i) => {
      if (!live) return;
      setPaths(prev => { const next = prev.slice(); next[i] = { rows, view: null }; return next; });
      describePath(rows).then(view => live && setPaths(prev => {
        const next = prev.slice(); next[i] = { rows, view }; return next;
      })).catch(e => live && (setError(e.message), setState("error")));
    }).then(() => live && setState(s => s === "error" ? s : "done")).catch(e => live && (setError(e.message), setState("error")));
    return () => { live = false; };
  }, [source, target]);

  useEffect(() => {
    if (!userId) return;
    let live = true;
    isSaved(userId, "path", target).then(s => live && setSaved(s)).catch(() => {});
    return () => { live = false; };
  }, [userId, target]);

  const targetName = paths[0]?.rows.at(-1)?.name || person?.name || target;
  const self = !!source && (source === target || profile?.author_id === target);

  async function save() {
    const label = paths[0]?.rows.at(-1)?.name || person?.name || target;
    setSaved(await toggleSaved(userId, "path", target, label));
  }

  function onTabKey(event) {
    const last = paths.length - 1;
    const to = { ArrowRight: tab + 1, ArrowDown: tab + 1, ArrowLeft: tab - 1, ArrowUp: tab - 1, Home: 0, End: last }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const next = (to + paths.length) % paths.length;
    setTab(next);
    tabRefs.current[next]?.focus();
  }

  if (loading || !profile) return <section className="path-page" aria-busy="true" />;

  const current = paths[tab];
  return (
    <section className="path-page" aria-labelledby="path-title">
      <a className="path-back" href={`/r/${target}`}><span aria-hidden="true">←</span> {person?.name || "Back to profile"}</a>
      <h1 id="path-title">Path to {targetName}</h1>

      {self ? (
        <div className="path-note">
          <p className="path-lead">That&rsquo;s you.</p>
          {anchored && <p>Your paths start from {targetName}, so there is no route to draw.</p>}
        </div>
      ) : state === "error" ? (
        <p className="path-note path-error" role="alert">The path search failed: {error}</p>
      ) : !paths.length && state !== "done" ? (
        <Searching />
      ) : !paths.length ? (
        <div className="path-note">
          <p className="path-lead">No route found within four steps. Try someone closer to your field.</p>
          <a className="path-link" href={`/r/${target}`}>Back to {targetName}</a>
        </div>
      ) : (
        <>
          <div className="path-tabs-row">
            <div className="path-tabs" role="tablist" aria-label="Paths" onKeyDown={onTabKey}>
              {paths.map((p, i) => (
                <button key={i} ref={el => { tabRefs.current[i] = el; }} role="tab" id={`path-tab-${i}`} aria-controls="path-panel"
                  aria-selected={tab === i} tabIndex={tab === i ? 0 : -1} onClick={() => setTab(i)}>
                  {TAB_NAMES[i]}
                  <small>{p.rows.length - 1} step{p.rows.length === 2 ? "" : "s"}{p.view ? ` · ${chance(p.view.hops)}` : ""}</small>
                </button>
              ))}
            </div>
            {state === "searching" && <p className="path-more" role="status">Looking for alternatives…</p>}
          </div>

          <div id="path-panel" role="tabpanel" aria-labelledby={`path-tab-${tab}`} tabIndex={0} className="path-panel">
            {current.view
              ? <Chain key={tab} view={current.view} profile={profile} anchored={anchored} />
              : <Searching text="Reading the evidence…" />}
            {current.view && (
              <div className="path-foot">
                <p className="path-chance">Overall chance: <strong>{chance(current.view.hops)}</strong></p>
                <button type="button" className="path-save" aria-pressed={!!saved} disabled={saved === null} onClick={save}>
                  {saved ? "Saved" : "Save this path"}
                </button>
              </div>
            )}
          </div>
        </>
      )}
    </section>
  );
}

function Searching({ text = "Searching four steps out…" }) {
  return (
    <div className="path-searching" role="status">
      <span className="path-pulse" aria-hidden="true"><i /><i /><i /></span>
      {text}
    </div>
  );
}

function Chain({ view, profile, anchored }) {
  const { nodes, hops } = view;
  // A node is tagged "supervisor" when a hop touching it names it as the supervisor of the pair.
  const supervises = id => hops.some(h => h.supervisorId === id);
  return (
    <ol className="chain">
      {nodes.map((node, i) => {
        const hop = hops[i - 1];
        const top = i === 0;
        return (
          <li key={node.id} style={{ "--i": i }}>
            {hop && <Hop hop={hop} />}
            <div className="chain-node">
              <span className={node.expanded || top ? "chain-figure" : "chain-figure chain-stub"}>
                <Figure id={top ? profile.figure : figureFor(node.id)} size={top ? 52 : 44} />
              </span>
              <div>
                {top ? (
                  <>
                    <p className="chain-name">{profile.display_name} <span className="chain-you">you</span></p>
                    <p className="chain-meta">
                      {anchored
                        ? <>via <a href={`/r/${node.id}`}>{node.name}</a>{node.institution && ` · ${node.institution}`}{supervises(node.id) && " · supervisor"}</>
                        : <>{node.institution}</>}
                    </p>
                  </>
                ) : (
                  <>
                    <p className="chain-name"><a href={`/r/${node.id}`}>{node.name}</a></p>
                    <p className="chain-meta">
                      {[node.institution, supervises(node.id) && "supervisor", !node.expanded && "not yet expanded"].filter(Boolean).join(" · ")}
                    </p>
                  </>
                )}
              </div>
            </div>
          </li>
        );
      })}
    </ol>
  );
}

function Hop({ hop }) {
  return (
    <div className="chain-hop" data-type={hop.type}>
      <p className="chain-label">{hopLabel(hop)} <span className="chain-prob">· {hop.probability.toFixed(2)}</span></p>
      {hop.type === "coauthor" && hop.newest && (
        <p className="chain-evidence">
          <a href={`/p/${hop.newest.paper_id}`}>&ldquo;{hop.newest.title}&rdquo;</a>
          {hop.newest.year && ` (${hop.newest.year})`}
          {hop.more > 0 && <span className="chain-more"> · {hop.more} more</span>}
        </p>
      )}
      {hop.type === "coauthor" && !hop.newest && (
        <p className="chain-evidence">
          {hop.unloadedId
            ? <>Joint paper <a href={`https://openalex.org/${hop.unloadedId}`}>{hop.unloadedId}</a> on OpenAlex, not yet loaded into the atlas</>
            : "The crawler counted these papers, but none are loaded into the atlas yet."}
        </p>
      )}
      {/* The label already names the department, which IS the evidence; only say so when it is missing. */}
      {hop.type === "same_department" && !hop.department && <p className="chain-evidence">Department not recorded on the edge.</p>}
    </div>
  );
}
