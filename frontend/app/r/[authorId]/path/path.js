"use client";

import { Fragment, useEffect, useRef, useState } from "react";
import { useSession } from "../../../use-session";
import { supabase } from "../../../supabase";
import { useRun } from "../../../runs";
import { Figure, figureFor } from "../../../figure";
import { addProspect, isProspect } from "../../../prospects/data";
import { describePath, findPaths, getPerson } from "./data";
import PathMap from "./path-map";
import "./path.css";

// The crawler GUESSES supervision from authorship order — the UI never shows it as a bare fact (spec anti-goal).
const SUPERVISED_RULE = "Inferred by the crawler: two or more joint papers with one as first and the other as last author, sharing an institution, and the supervisor publishing at least five years earlier.";

const TAB_NAMES = ["Most likely", "Alternative 1", "Alternative 2"];

const probability = hops => hops.reduce((p, h) => p * h.probability, 1);

/** True at 640px and up, where the route is drawn as a 3D map; narrower screens get the stacked timeline. */
function useWide() {
  const [wide, setWide] = useState(false);
  useEffect(() => {
    const mq = matchMedia("(min-width: 640px)");
    const on = () => setWide(mq.matches); on();
    mq.addEventListener("change", on); return () => mq.removeEventListener("change", on);
  }, []);
  return wide;
}

/** Whole-number percent of the product of hop probabilities; anything under 1% says so. */
function chance(hops) {
  const pct = probability(hops) * 100;
  return pct < 1 ? "under 1%" : `${Math.round(pct)}%`;
}

function hopLabel(hop) {
  if (hop.type === "same_department") return hop.department ? `same department: ${hop.department}` : "same department";
  if (hop.type === "coauthor") {
    const n = hop.jointPapers || 0;
    const year = hop.lastYear ? (n === 1 ? `, in ${hop.lastYear}` : `, last in ${hop.lastYear}`) : "";
    return `co-authored ${n} paper${n === 1 ? "" : "s"}${year}`;
  }
  // connect.py writes a `similar` hop when a candidate has no joint paper with anyone on the map yet.
  if (hop.type === "similar") return "works on the same problem, no joint paper yet";
  // faces/web.py writes a `photo` hop when a face in the user's photo matched this researcher.
  if (hop.type === "photo") return "in a photo with you";
  // A judge added by hand: likely took this required course from this professor (inferred from timetables).
  if (hop.type === "instructor") return hop.course ? `likely in their class: ${hop.course}` : "likely in their class";
  // The map's own first hop for a user outside the atlas (path-map.js): the person they named, or the stand-in.
  if (hop.type === "known") return "you named them in \"who do you know\"";
  if (hop.type === "anchor") return "the researcher nearest to your work; your paths start from them";
  return hop.type; // find_path never returns another type; show it raw rather than hide it.
}

export default function PathView({ target }) {
  const { session, profile, loading, error: profileError } = useSession("profile");
  const source = profile ? profile.author_id || profile.anchor_author_id : null;
  const anchored = !!profile && !profile.author_id;
  // "you know" when the anchor is someone the user typed in "who do you know" (a user_links row), else "via".
  const [known, setKnown] = useState(false);
  useEffect(() => {
    const anchor = profile?.anchor_author_id;
    if (!session || profile?.author_id || !anchor) return setKnown(false);
    supabase.from("user_links").select("author_id").eq("user_id", session.user.id).eq("author_id", anchor).eq("source", "known").then(({ data }) => setKnown((data || []).length > 0));
  }, [session, profile?.author_id, profile?.anchor_author_id]);
  const userId = session?.user.id;

  const [person, setPerson] = useState(null);
  const [paths, setPaths] = useState([]); // [{ rows, view }]
  const [state, setState] = useState("idle"); // idle | searching | done | error
  const [error, setError] = useState(null); // "timeout" | "failed" — the raw database message goes to console.error ONLY
  const [attempt, setAttempt] = useState(0); // bumping it reruns the first search
  const [tab, setTab] = useState(0); // original search index of the selected path, so reordering never moves the selection
  const [altNote, setAltNote] = useState(null);
  const [saved, setSaved] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState(null);
  const tabRefs = useRef([]);
  const wide = useWide();

  useEffect(() => {
    let live = true;
    getPerson(target).then(p => live && setPerson(p)).catch(() => {});
    return () => { live = false; };
  }, [target]);

  useEffect(() => {
    if (!source || source === target) return;
    let live = true;
    const put = (i, entry) => live && setPaths(prev => { const next = prev.slice(); next[i] = entry; return next; });
    setPaths([]); setTab(0); setError(null); setAltNote(null); setState("searching");
    findPaths(source, target, (rows, i) => {
      put(i, { rows, view: null });
      // An evidence failure stays inside its own tab — it NEVER takes down the paths already shown.
      describePath(rows).then(view => put(i, { rows, view })).catch(() => put(i, { rows, view: null, failed: true }));
    }, () => live).then(({ altFailed }) => {
      if (!live) return;
      if (altFailed) setAltNote("More alternatives took too long to find.");
      setState("done");
    }).catch(e => {
      if (!live) return;
      console.error(e); // only the FIRST search can reject
      setError(/timeout/i.test(String(e?.message)) ? "timeout" : "failed");
      setState("error");
    });
    return () => { live = false; };
  }, [source, target, attempt]);

  useEffect(() => {
    if (!userId) return;
    let live = true;
    // A failed read leaves the button usable as "Save this path" rather than disabled for good.
    isProspect(userId, target).then(s => live && setSaved(s)).catch(() => live && setSaved(false));
    return () => { live = false; };
  }, [userId, target]);

  const targetName = paths[0]?.rows.at(-1)?.name || person?.name || target;
  const { run, checkpoint } = useRun(session);
  useEffect(() => {
    if (!run || targetName === target) return; // wait for a real name
    const pathsSeen = [{ id: target, name: targetName }, ...(run.state?.paths || []).filter(p => p.id !== target)].slice(0, 20);
    checkpoint("path", `/r/${encodeURIComponent(target)}/path`, { paths: pathsSeen, last_name: targetName });
  }, [run?.id, target, targetName]); // eslint-disable-line react-hooks/exhaustive-deps
  const self = !!source && source === target;
  // A failed alternative is dropped from the tabs; the most likely path always keeps its tab.
  const kept = paths.map((p, i) => ({ p, i })).filter(({ p, i }) => i === 0 || !p.failed);
  // Search order is fewest hops first, which is not most likely first. Reorder only once the search is done and every
  // evidence view has loaded — earlier, a tab the user is reading would jump. Sort is stable, so ties keep search order.
  const shown = state === "done" && kept.every(({ p }) => p.view)
    ? kept.slice().sort((a, b) => probability(b.p.view.hops) - probability(a.p.view.hops))
    : kept;
  const sel = Math.max(0, shown.findIndex(({ i }) => i === tab));

  async function save() {
    if (saving) return;
    setSaving(true); setSaveError(null);
    try {
      // A path worth keeping is a prospect: the row plus its graph signals, so /prospects has reasons at once.
      await addProspect(userId, { author_id: target, label: paths[0]?.rows.at(-1)?.name || person?.name || target, institution: paths[0]?.rows.at(-1)?.institution || person?.institution });
      setSaved(true);
    } catch {
      setSaveError("Could not add them to your prospects. Try again.");
    } finally {
      setSaving(false);
    }
  }

  function onTabKey(event) {
    const last = shown.length - 1;
    const to = { ArrowRight: sel + 1, ArrowDown: sel + 1, ArrowLeft: sel - 1, ArrowUp: sel - 1, Home: 0, End: last }[event.key];
    if (to === undefined) return;
    event.preventDefault();
    const next = (to + shown.length) % shown.length;
    setTab(shown[next].i);
    tabRefs.current[next]?.focus();
  }

  if (!loading && !profile && profileError) return <section className="path-page"><p role="alert">Your profile could not be loaded. <a href={`/r/${target}/path`}>Try again</a>.</p></section>;
  if (loading || !profile) return <section className="path-page" aria-busy="true" />;

  const current = shown[sel]?.p;   // undefined until the first path lands; every branch below that reads it is behind a paths.length check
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
        <div className="path-note path-error" role="alert">
          <p>{error === "timeout" ? "The search took too long. The atlas is busy; try again in a moment." : "The path search failed. Try again."}</p>
          <button type="button" className="path-save" onClick={() => setAttempt(a => a + 1)}>Try again</button>
        </div>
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
            <div className="path-tabs" role="tablist" aria-label="Paths; on the map the selected one is drawn in ink" onKeyDown={onTabKey}>
              {shown.map(({ p, i: id }, i) => (
                <button key={id} ref={el => { tabRefs.current[i] = el; }} role="tab" id={`path-tab-${i}`} aria-controls="path-panel"
                  aria-selected={sel === i} tabIndex={sel === i ? 0 : -1} onClick={() => setTab(id)}>
                  {TAB_NAMES[i]}
                  <small>{p.rows.length - 1} step{p.rows.length === 2 ? "" : "s"}</small>
                </button>
              ))}
            </div>
            {state === "searching" && <p className="path-more" role="status">Looking for alternatives…</p>}
            {state === "done" && altNote && <p className="path-more">{altNote}</p>}
          </div>

          <div id="path-panel" role="tabpanel" aria-labelledby={`path-tab-${sel}`} tabIndex={0} className="path-panel">
            {current.view
              ? wide
                // ONE map for every path found so far: the selected tab is drawn in ink, the rest in grey.
                ? <PathMap views={shown.filter(({ p }) => p.view).map(({ p }) => p.view)} sel={shown.slice(0, sel).filter(({ p }) => p.view).length}
                    profile={profile} anchored={anchored} anchorWord={known ? "you know" : "via"} short={hopShort} Evidence={Evidence}
                    onSelect={k => { const withView = shown.filter(({ p }) => p.view); if (withView[k]) setTab(withView[k].i); }} />
                : <Chain key={shown[sel].i} view={current.view} profile={profile} anchored={anchored} />
              : current.failed
                ? <p className="path-more">Could not load the evidence for this path. Reload to try again.</p>
                : <Searching text="Reading the evidence…" />}
            {current.view && (
              <div className="path-foot">
                {saved
                  ? <a className="path-save path-save-done" href="/prospects">In your prospects</a>
                  : <button type="button" className="path-save" disabled={saved === null || saving} onClick={save}>Add to prospects</button>}
                {saveError && <p className="path-save-error" role="alert">{saveError}</p>}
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

/** The segment's own label, short enough to sit over a 120px line; the full sentence is in the evidence block. */
export function hopShort(hop) {
  if (hop.type === "coauthor") { const n = hop.jointPapers || 0; return `${n} paper${n === 1 ? "" : "s"}${hop.lastYear ? ` · ${hop.lastYear}` : ""}`; }
  if (hop.type === "same_department") return "same department";
  if (hop.type === "similar") return "same problem";
  if (hop.type === "photo") return "in a photo";
  if (hop.type === "instructor") return "likely class";
  if (hop.type === "known") return "you know them";
  if (hop.type === "anchor") return "nearest to you";
  return hop.type;
}

/**
 * The route as a horizontal timeline: people on a rail, one segment per hop. Hovering or focusing a person
 * grows their figure and shrinks the rest (CSS, transform only); hovering a segment reveals its evidence.
 * Under 640px it stacks vertically — the same markup, see path.css. `--i` staggers the entrance left to right.
 */
function Chain({ view, profile, anchored }) {
  const { nodes, hops } = view;
  // A node is tagged "supervisor" when a hop touching it names it as the supervisor of the pair.
  const supervises = id => hops.some(h => h.supervisorId === id);
  const last = nodes.length - 1;
  return (
    <ol className="chain" style={{ "--n": nodes.length }}>
      {nodes.map((node, i) => {
        const hop = hops[i - 1];
        const top = i === 0;
        return (
          <Fragment key={node.id}>
            {hop && <li className="chain-hop" data-type={hop.type} style={{ "--i": i * 2 - 1 }}><Hop hop={hop} /></li>}
            <li className={["chain-node", top && "chain-start", i === last && "chain-end"].filter(Boolean).join(" ")} style={{ "--i": i * 2 }} tabIndex={-1}>
              <span className={node.expanded || top ? "chain-figure" : "chain-figure chain-stub"}>
                <Figure id={top ? profile.figure : figureFor(node.id)} size={64} />
              </span>
              {top ? (
                <>
                  <p className="chain-name">{profile.display_name} <span className="chain-you">you</span></p>
                  <p className="chain-meta">
                    {anchored
                      ? <>via <a href={`/r/${node.id}`}>{node.name}</a>{node.institution && ` · ${node.institution}`}{supervises(node.id) && <> · <span className="chain-inferred" title={SUPERVISED_RULE}>supervisor (inferred)</span></>}</>
                      : <>{node.institution}</>}
                  </p>
                </>
              ) : (
                <>
                  <p className="chain-name"><a href={`/r/${node.id}`}>{node.name}</a></p>
                  <p className="chain-meta">
                    {[node.institution, !node.expanded && "not yet expanded"].filter(Boolean).join(" · ")}{supervises(node.id) && <> · <span className="chain-inferred" title={SUPERVISED_RULE}>supervisor (inferred)</span></>}
                  </p>
                </>
              )}
            </li>
          </Fragment>
        );
      })}
    </ol>
  );
}

function Hop({ hop }) {
  return (
    <>
      <p className="chain-label">{hopShort(hop)} <span className="chain-prob">{hop.probability.toFixed(2)}</span></p>
      <span className="chain-line" aria-hidden="true" />
      <Evidence hop={hop} />
    </>
  );
}

/** The card under a hop: the full sentence and the newest joint paper. Shared by the timeline and the map. */
export function Evidence({ hop }) {
  return (
    <div className="chain-evidence">
      <p className="chain-evidence-lead">{hopLabel(hop)}</p>
      {hop.type === "coauthor" && hop.newest && (
        <p>
          <a href={`/p/${hop.newest.paper_id}`}>&ldquo;{hop.newest.title}&rdquo;</a>
          {hop.newest.year && ` (${hop.newest.year})`}
          {hop.more > 0 && <span className="chain-more"> · {hop.more} more</span>}
        </p>
      )}
      {hop.type === "coauthor" && !hop.newest && (
        <p>
          {hop.unloadedId
            ? <>Joint paper <a href={`https://openalex.org/${hop.unloadedId}`}>{hop.unloadedId}</a> on OpenAlex, not yet loaded into the atlas</>
            : "The crawler counted these papers, but none are loaded into the atlas yet."}
        </p>
      )}
      {/* The label already names the department, which IS the evidence; only say so when it is missing. */}
      {hop.type === "same_department" && !hop.department && <p>Department not recorded on the edge.</p>}
    </div>
  );
}
