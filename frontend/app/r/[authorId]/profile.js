"use client";

import "./profile.css";
import Link from "next/link";
import { useEffect, useMemo, useState } from "react";
import { useSession } from "../../use-session";
import { useRun } from "../../runs";
import { Figure, figureFor } from "../../figure";
import { getNeighbours, getResearcher, getResearchersByIds, getStub, isSaved, toggleSaved } from "../../atlas-data";
import { addProspect, isProspect } from "../../prospects/data";
import { getAllPapersFor, getInboundEdges, getPapersPage } from "./data";
import { rewind } from "./rewind";

/** Rule text for each inferred field, from the crawler spec's "Where each field comes from" table. */
const RULES = {
  supervised: "Inferred by the crawler: two or more joint papers with one as first and the other as last author, sharing an institution, and the supervisor publishing at least five years earlier.",
  role: "Role comes from a lab or department page, and none was crawled. This guess comes from author positions over the last five years: principal investigator when the career is 8+ years and they are last author on at least 40% of multi-author papers; student or postdoc when the career is 6 years or less and they are first author on at least 40%.",
  students: "Inferred from co-authorship, not a lab page: yes when they are last author on two or more recent papers whose first author began publishing within the previous five years.",
  group_size: "Inferred from co-authorship, not a lab page: distinct co-authors who share their institution on two or more papers in the last two years.",
};

const n = v => Number(v).toLocaleString("en-US");
const plural = (count, word) => `${n(count)} ${word}${count === 1 ? "" : "s"}`;

function Inferred({ rule }) {
  return <span className="rp-inferred" title={rule}>inferred</span>;
}

export default function Profile({ id }) {
  const [state, setState] = useState({ status: "loading" });
  const { session } = useSession();
  const { run, checkpoint } = useRun(session);
  const personName = state.person?.name;
  useEffect(() => { // checkpoint once the name is known, so the run history can say who was viewed
    if (!run || !personName) return;
    const visited = [{ id, name: personName }, ...(run.state?.visited || []).filter(v => v.id !== id)].slice(0, 20);
    checkpoint("researcher", `/r/${encodeURIComponent(id)}`, { visited, last_name: personName });
  }, [run?.id, id, personName]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    let live = true;
    setState({ status: "loading" });
    (async () => {
      const person = await getResearcher(id);
      if (person) return { status: "full", person };
      const stub = await getStub(id);
      return stub ? { status: "stub", person: stub } : { status: "missing" };
    })().then(next => live && setState(next), error => live && setState({ status: "error", message: error.message }));
    return () => { live = false; };
  }, [id]);

  useEffect(() => {
    if (state.person?.name) document.title = `${state.person.name} — Prospect`;
  }, [state.person]);

  if (state.status === "loading") return <p className="rp-quiet" role="status">Loading…</p>;
  if (state.status === "missing") return <p className="rp-quiet">Nobody by that id in the atlas.</p>;
  if (state.status === "error") return <p className="rp-quiet" role="alert">Could not load this researcher: {state.message}</p>;
  return state.status === "stub" ? <Stub person={state.person} /> : <Full person={state.person} />;
}

function Masthead({ person, children }) {
  return (
    <header className="rp-mast">
      <Figure id={figureFor(person.author_id)} size={112} className="rp-figure" />
      <div className="rp-who">
        <h1 id="rp-name">{person.name || person.author_id}</h1>
        {children}
        <div className="rp-actions">
          <Link className="rp-path" href={`/r/${person.author_id}/path`}>Find my path <span aria-hidden="true">→</span></Link>
          <SaveButton id={person.author_id} label={person.name || person.author_id} />
          <ProspectButton id={person.author_id} label={person.name || person.author_id} institution={person.institution} />
        </div>
      </div>
    </header>
  );
}

/** Save is a bookmark; this is a watch. Same visibility rule as Save: ONLY once a session is known to exist. */
function ProspectButton({ id, label, institution }) {
  const { session } = useSession();
  const userId = session?.user?.id;
  const [added, setAdded] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (!userId) return;
    let live = true;
    isProspect(userId, id).then(v => live && setAdded(v), () => live && setAdded(false));
    return () => { live = false; };
  }, [userId, id]);
  if (!userId) return null;
  if (added) return <a className="rp-save rp-prospect-done" href="/prospects">In your prospects</a>;
  async function add() {
    setBusy(true);
    try { await addProspect(userId, { author_id: id, label, institution }); setAdded(true); } finally { setBusy(false); }
  }
  return <button type="button" className="rp-save" disabled={busy || added === null} onClick={add}>Add to prospects</button>;
}

/** The profile is public: no redirect. Save appears ONLY once a session is known to exist. */
function SaveButton({ id, label }) {
  const { session } = useSession();
  const userId = session?.user.id;
  const [saved, setSaved] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!userId) return;
    let live = true;
    isSaved(userId, "researcher", id).then(v => live && setSaved(v), () => live && setSaved(false));
    return () => { live = false; };
  }, [userId, id]);

  if (!userId) return null;
  async function toggle() {
    setBusy(true);
    try { setSaved(await toggleSaved(userId, "researcher", id, label)); } finally { setBusy(false); }
  }
  return (
    <button type="button" className="rp-save" aria-pressed={!!saved} disabled={busy || saved === null} onClick={toggle}>
      {saved ? "Saved" : "Save"}
    </button>
  );
}

function Stub({ person }) {
  return (
    <article className="rp" aria-labelledby="rp-name">
      <Masthead person={person}>
        {person.institution && <p className="rp-inst">{person.institution}</p>}
        <p className="rp-note">Not yet expanded by the crawler. Paths to them still work.</p>
      </Masthead>
      <Collaborators id={person.author_id} name={person.name} load={() => getInboundEdges(person.author_id, 10)} />
    </article>
  );
}

function Full({ person: p }) {
  const inferredRole = !(p.role && p.role !== "unknown") && p.role_inferred && p.role_inferred !== "unknown";
  const roleText = inferredRole ? `Likely ${p.role_inferred.replace(/^likely\s+/i, "")}` : p.role !== "unknown" ? p.role : null;
  const rw = useRewind(p);
  // Rewound fields come from the recompute once it lands. Until it succeeds, today's card stays up
  // and says "as of today" — a past-date tag over today's values would present them as history.
  const c = rw.snap || p;
  const today = rw.rewound ? <AsOf>as of today</AsOf> : null;
  const then = rw.snap ? <AsOf>as of {rw.label}</AsOf> : today;
  return (
    <article className="rp" aria-labelledby="rp-name">
      <Masthead person={p}>
        {(p.institution || p.department) && (
          <p className="rp-inst">{[p.institution, p.department].filter(Boolean).join(" · ")}{today}</p>
        )}
        {roleText && <p className="rp-role">{roleText}{inferredRole && <Inferred rule={RULES.role} />}{today}</p>}
      </Masthead>

      <section className="rp-band rp-careerband" aria-label="Career">
        <div>
          <p className="rp-career rp-recomputed" aria-busy={rw.loading}>
            {p.first_paper_year && `First paper ${p.first_paper_year}`}
            {p.first_paper_year && c.papers != null && " · "}
            {c.papers != null && <>{plural(c.papers, "paper")} ({n(c.papers_last_2y ?? 0)} in the last 2 years){then}</>}
            {p.coauthors_per_paper != null && <> · about {n(p.coauthors_per_paper)} <span className="rp-nowrap">co-authors</span> per paper{today}</>}
          </p>
          {p.past_institutions?.length > 0 && (
            <ul className="rp-past" aria-label="Past institutions">
              {p.past_institutions.map(i => (
                <li key={i.id}>{i.name} <span>{i.from === i.to ? i.from : `${i.from}–${i.to}`}</span></li>
              ))}
              {today && <li>{today}</li>}
            </ul>
          )}
        </div>
        <Rewind p={p} rw={rw} />
      </section>

      {(c.topics?.length > 0 || c.venues?.length > 0) && (
        <section className="rp-band rp-tags rp-recomputed" aria-busy={rw.loading}>
          <Chips title="Topics" items={c.topics} note={then} />
          <Chips title="Venues" items={c.venues} note={then} />
        </section>
      )}

      <section className="rp-band" aria-labelledby="rp-signals">
        <h2 id="rp-signals">Signals{today}</h2>
        <dl className="rp-signals">
          <Signal label="Students" value={p.students} rule={RULES.students} />
          <Signal label="Openings" value={p.openings} />
          <Signal label="Group size" value={p.group_size} rule={RULES.group_size} />
          <Signal label="Upcoming talk" value={p.upcoming_talk} />
        </dl>
      </section>

      <div className="rp-split">
        <section aria-labelledby="rp-recent">
          <h2 id="rp-recent">Recent papers{then}</h2>
          <div className="rp-recomputed" aria-busy={rw.loading}><PaperList papers={c.recent_papers || []} /></div>
          <AllPapers id={p.author_id} />
        </section>
        <Collaborators id={p.author_id} name={p.name} load={() => getNeighbours(p.author_id, 10)} />
      </div>
    </article>
  );
}

function AsOf({ children }) {
  return <span className="rp-asof">{children}</span>;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const dateLabel = iso => `${Number(iso.slice(8, 10))} ${MONTHS[Number(iso.slice(5, 7)) - 1]} ${iso.slice(0, 4)}`;

/**
 * The FIRST rewind loads every paper in 1,000s; every later slider move is a pure recompute over
 * that ONE copy. The current year means today, which is the stored card, so nothing is loaded.
 */
function useRewind(p) {
  const thisYear = new Date().getFullYear();
  const [year, setYear] = useState(thisYear);
  const [all, setAll] = useState({ papers: null, loaded: 0, error: null, started: false });
  const rewound = year < thisYear;
  const asOf = `${year}-12-31`;

  useEffect(() => {
    if (!rewound || all.started) return;
    setAll(a => ({ ...a, started: true, error: null }));
    getAllPapersFor(p.author_id, loaded => setAll(a => ({ ...a, loaded })))
      .then(papers => setAll(a => ({ ...a, papers })), e => setAll(a => ({ ...a, error: e.message })));
  }, [rewound, all.started, p.author_id]);
  // A failed load keeps `started` set so it is NOT retried in a loop; ONLY Retry clears it.
  const retry = () => setAll({ papers: null, loaded: 0, error: null, started: false });

  const snap = useMemo(() => (rewound && all.papers ? rewind(all.papers, asOf) : null), [rewound, all.papers, asOf]);
  return {
    year, setYear, thisYear, rewound, snap, retry, label: dateLabel(asOf),
    loading: rewound && !all.papers && !all.error, loaded: all.loaded, error: rewound ? all.error : null, stored: all.papers?.length,
  };
}

function Rewind({ p, rw }) {
  const min = p.first_paper_year;
  if (!min || min >= rw.thisYear) return null;
  const big = (p.papers || 0) > 1000;
  return (
    <div className="rp-rewind">
      <label htmlFor="rp-rewind">Rewind</label>
      <input id="rp-rewind" type="range" min={min} max={rw.thisYear} step={1} value={rw.year}
        onChange={e => rw.setYear(Number(e.target.value))} aria-valuetext={rw.rewound ? rw.label : "Today"} />
      <div className="rp-rewind-row">
        <output htmlFor="rp-rewind">{rw.rewound ? rw.label : "Today"}</output>
        {rw.rewound && <button type="button" onClick={() => rw.setYear(rw.thisYear)}>Back to today</button>}
      </div>
      <p className="rp-rewind-note" role="status">
        {rw.error ? <>Could not load papers, so today&apos;s values stay up. <button type="button" onClick={rw.retry}>Retry</button></>
          : rw.loading ? (big ? `Loading papers… ${n(rw.loaded)} of about ${n(p.papers)}` : "Loading papers…")
          // The slim load can hold fewer papers than the card counted; say so rather than look precise.
          : rw.rewound && rw.stored < (p.papers || 0) ? `Recomputed from the ${n(rw.stored)} of ${n(p.papers)} papers loaded into the atlas.`
          : null}
      </p>
    </div>
  );
}

function Chips({ title, items, note }) {
  if (!items?.length) return null;
  return (
    <div>
      <h2>{title}{note}</h2>
      <ul className="rp-chips">{items.map(t => <li key={t}>{t}</li>)}</ul>
    </div>
  );
}

function Signal({ label, value, rule }) {
  const blank = value == null || value === "unknown" || value === "none";
  const shown = blank ? "—" : typeof value === "string" ? value[0].toUpperCase() + value.slice(1) : n(value);
  return (
    <div>
      <dt>{label}{rule && <Inferred rule={rule} />}</dt>
      <dd>{blank ? <span aria-label="unknown">—</span> : shown}</dd>
    </div>
  );
}

function PaperList({ papers }) {
  if (!papers.length) return <p className="rp-quiet">No papers on record.</p>;
  return (
    <ol className="rp-papers">
      {papers.map(w => (
        <li key={w.paper_id}>
          <Link href={`/p/${w.paper_id}`}>{w.title || w.paper_id}</Link>
          <span>{[w.year, w.venue].filter(Boolean).join(" · ")}</span>
        </li>
      ))}
    </ol>
  );
}

const STEP = 25;

function AllPapers({ id }) {
  const [papers, setPapers] = useState(null);
  const [done, setDone] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);

  async function more() {
    setBusy(true);
    setError(null);
    try {
      const from = papers?.length || 0;
      const page = await getPapersPage(id, from, from + STEP - 1);
      setPapers(prev => [...(prev || []), ...page]);
      if (page.length < STEP) setDone(true);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="rp-all">
      {papers && (
        <>
          <h3>All papers <span>{n(papers.length)} shown</span></h3>
          <PaperList papers={papers} />
        </>
      )}
      {error && <p className="rp-quiet" role="alert">{error}</p>}
      {!done && (
        <button type="button" className="rp-more" onClick={more} disabled={busy}>
          {busy ? "Loading…" : papers ? "Show 25 more" : "Show all papers"}
        </button>
      )}
    </div>
  );
}

/**
 * Up to ten people linked to `id`. getNeighbours leaves institution null on rows whose far end is
 * the edge's `a`, and cannot tell whether a `b` was expanded — ONE researchers lookup settles both.
 */
function Collaborators({ id, name, load }) {
  const [rows, setRows] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    let live = true;
    (async () => {
      const edges = await load();
      const found = await getResearchersByIds(edges.map(e => e.other));
      const byId = new Map(found.map(r => [r.author_id, r]));
      return edges.map(e => ({ ...e, expanded: byId.has(e.other), institution: e.institution || byId.get(e.other)?.institution || null }));
    })().then(r => live && setRows(r), e => live && setError(e.message));
    return () => { live = false; };
    // `load` is a fresh closure each render; `id` is what it depends on.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  return (
    <section className="rp-collab" aria-labelledby="rp-collab">
      <h2 id="rp-collab">Collaborators</h2>
      {error && <p className="rp-quiet" role="alert">{error}</p>}
      {!rows && !error && <p className="rp-quiet" role="status">Loading…</p>}
      {rows?.length === 0 && <p className="rp-quiet">No collaborators on record.</p>}
      {rows?.length > 0 && (
        <ul>
          {rows.map(r => (
            <li key={r.other}>
              <Link href={`/r/${r.other}`} className={r.expanded ? undefined : "rp-unexpanded"}>
                <Figure id={figureFor(r.other)} size={40} />
                <span className="rp-c-name">{r.name || r.other}</span>
                <span className="rp-c-inst">{r.institution || "Institution unknown"}</span>
                <span className="rp-c-meta">
                  {r.type === "same_department"
                    ? `same department: ${r.department}`
                    : [r.joint_papers != null && plural(r.joint_papers, "joint paper"), r.last_joint_year && `last ${r.last_joint_year}`].filter(Boolean).join(" · ")}
                  {r.supervised && (
                    <span className="rp-supervised" title={(r.supervisor_id === id ? `${name} supervised ${r.name}. ` : `${r.name} supervised ${name}. `) + RULES.supervised}>supervised (inferred)</span>
                  )}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
