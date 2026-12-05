"use client";

import "./paper.css";
import Link from "next/link";
import { useEffect, useState } from "react";
import { Figure, figureFor } from "../../figure";
import { getPaper, getResearchersByIds } from "../../atlas-data";

const short = id => String(id || "").replace(/^https:\/\/openalex\.org\//, "");
const CHUNK = 100; // keeps each `in (...)` list well inside the URL length limit

export default function Paper({ id }) {
  const [state, setState] = useState({ status: "loading" });

  useEffect(() => {
    let live = true;
    setState({ status: "loading" });
    (async () => {
      const paper = await getPaper(id);
      if (!paper) return { status: "missing" };
      const ids = paper.author_ids || [];
      const chunks = [];
      for (let i = 0; i < ids.length; i += CHUNK) chunks.push(ids.slice(i, i + CHUNK));
      const found = (await Promise.all(chunks.map(getResearchersByIds))).flat();
      return { status: "ok", paper, people: new Map(found.map(r => [r.author_id, r])) };
    })().then(next => live && setState(next), error => live && setState({ status: "error", message: error.message }));
    return () => { live = false; };
  }, [id]);

  useEffect(() => {
    if (state.paper?.title) document.title = `${state.paper.title} — Prospect`;
  }, [state.paper]);

  if (state.status === "loading") return <p className="pp-quiet" role="status">Loading…</p>;
  if (state.status === "missing") return <p className="pp-quiet">No paper by that id in the atlas.</p>;
  if (state.status === "error") return <p className="pp-quiet" role="alert">Could not load this paper: {state.message}</p>;

  const { paper: w, people } = state;
  // The slim load leaves authorships empty; per-author institutions show ONLY when a full upload fills it.
  const insts = new Map((w.authorships || []).map(a => [short(a.author?.id), (a.institutions || []).map(i => i.display_name).filter(Boolean)]));
  const facts = [
    w.year && <span key="y">{w.year}</span>,
    w.venue && <span key="v">{w.venue}</span>,
    w.primary_topic && <span key="t">{w.primary_topic}</span>,
    w.cited_by_count != null && <span key="c">{w.cited_by_count.toLocaleString("en-US")} citation{w.cited_by_count === 1 ? "" : "s"}</span>,
  ].filter(Boolean);

  return (
    <article className="pp" aria-labelledby="pp-title">
      <h1 id="pp-title">{w.title || w.paper_id}</h1>
      <p className="pp-facts">{facts}</p>
      {w.doi && <a className="pp-doi" href={w.doi}>{w.doi.replace(/^https?:\/\/(dx\.)?doi\.org\//, "doi:")} <span aria-hidden="true">↗</span></a>}

      {w.abstract && (
        <section className="pp-band" aria-labelledby="pp-abstract">
          <h2 id="pp-abstract">Abstract</h2>
          <p className="pp-abstract">{w.abstract}</p>
        </section>
      )}

      <section className="pp-band" aria-labelledby="pp-authors">
        <h2 id="pp-authors">Authors <span>{(w.author_ids || []).length}</span></h2>
        <ol className="pp-authors">
          {(w.author_ids || []).map(aid => {
            const r = people.get(aid);
            const where = insts.get(aid)?.join(" · ");
            return (
              <li key={aid}>
                <Link href={`/r/${aid}`} className={r ? undefined : "pp-stub"}>
                  {r ? <Figure id={figureFor(aid)} size={40} /> : <span className="pp-dot" aria-hidden="true" />}
                  <span className="pp-name">{r ? r.name : aid}</span>
                  {(r?.institution || where) && <span className="pp-inst">{where || r.institution}</span>}
                </Link>
              </li>
            );
          })}
        </ol>
      </section>
    </article>
  );
}
