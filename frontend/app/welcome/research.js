"use client";

import { useEffect, useRef, useState } from "react";
import { figureFor } from "../figure";

/**
 * The research run, live. POSTs the user to /api/research and reads the event stream back; the
 * pipeline emits one JSON object per step (see pipeline/graph.py emit()). Three regions fill in the
 * order the figure promised: the tool calls as they happen, then every researcher found, then the
 * embedding's ranked twenty, which the homepage reads then annotate in place.
 */
export default function Research({ payload, onStatus }) {
  const [steps, setSteps] = useState([]);
  const [found, setFound] = useState([]);
  const [kept, setKept] = useState(null);     // openalex ids the shortlist embedding kept, for the dimming
  const [ranked, setRanked] = useState([]);
  const [phase, setPhase] = useState("searching"); // searching | embedding | reading | done | error
  const started = useRef(false);
  const log = useRef(null);
  // The parent passes a fresh arrow every render; reading it through a ref keeps the effect's dependency
  // list empty, because its cleanup ABORTS the stream and the run must not restart on a re-render.
  const status = useRef(onStatus);
  status.current = onStatus;

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const ctrl = new AbortController();
    const step = s => setSteps(list => [...list.slice(-39), { at: Date.now(), ...s }]);
    (async () => {
      try {
        const res = await fetch("/api/research", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload), signal: ctrl.signal });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).error || res.statusText);
        const reader = res.body.getReader(), dec = new TextDecoder();
        let buf = "";
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          let i;
          while ((i = buf.indexOf("\n\n")) >= 0) {
            const frame = buf.slice(0, i); buf = buf.slice(i + 2);
            if (!frame.startsWith("data: ")) continue;
            let ev; try { ev = JSON.parse(frame.slice(6)); } catch { continue; }
            handle(ev);
          }
        }
      } catch (e) {
        if (e.name !== "AbortError") { setPhase("error"); step({ kind: "error", text: e.message }); status.current?.("error"); }
      }
    })();
    function handle(ev) {
      switch (ev.type) {
        case "node": step({ kind: "node", text: NODE_LABEL[ev.name] || ev.name }); if (ev.name === "enrich") setPhase("reading"); break;
        case "queries": step({ kind: "tool", tool: "claude.plan", text: `${ev.queries.length} search queries · goal ${ev.goal_type} · stage ${ev.stage}`, detail: ev.queries }); break;
        case "tool": step({ kind: "tool", tool: ev.name, text: TOOL_TEXT[ev.name]?.(ev) || ev.input }); break;
        case "candidates": setFound(ev.people); step({ kind: "list", text: `${ev.people.length} researchers found` }); break;
        case "embed": setPhase("embedding"); step({ kind: "embed", tool: ev.model.split("/").pop(), text: `embedding ${ev.texts} texts (${ev.stage})` }); break;
        case "shortlist": setKept(new Set(ev.kept)); break;
        case "ranked": setRanked(ev.people.map(p => ({ ...p }))); step({ kind: "list", text: `ranked ${ev.people.length} by fit` }); break;
        case "enriched": setRanked(list => list.map(p => (p.openalex_id === ev.openalex_id ? { ...p, ...ev, role: ev.role || p.role } : p))); step({ kind: "tool", tool: "web.read", text: `${ev.name}${ev.role ? ` · ${ev.role}` : ""}${ev.openings ? " · hiring" : ""}` }); break;
        case "done": setPhase("done"); step({ kind: "done", text: `saved ${ev.written} · $${ev.spent_usd}` }); status.current?.("done"); break;
        case "log": if (/failed|error/i.test(ev.text)) step({ kind: "log", text: ev.text.slice(0, 160) }); break;
        case "error": setPhase("error"); step({ kind: "error", text: ev.text }); status.current?.("error"); break;
        case "exit": if (ev.code) { setPhase(p => (p === "done" ? p : "error")); step({ kind: "error", text: `pipeline exited ${ev.code}` }); status.current?.("error"); } break;
        default: break;
      }
    }
    // Dev StrictMode mounts, unmounts and mounts again: the first stream is aborted here and the guard is
    // reset so the second mount opens the one that lives.
    return () => { ctrl.abort(); started.current = false; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Scroll the log's own box, never the page: scrollIntoView walks every ancestor and yanked the figure off screen.
  useEffect(() => { const el = log.current; if (el) el.scrollTo({ top: el.scrollHeight, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }); }, [steps]);

  const running = phase !== "done" && phase !== "error";
  // Two asides, not one block: the form is a three-column grid in the research phase and these take the
  // outer columns either side of the figure (CSS order -1 and 1), each scrolling inside its own height.
  return (<>
    <aside className="research research--left" aria-label="Research steps" data-phase={phase}>
      <div className="research-steps">
        <h3>Steps{running && <i className="research-live" aria-hidden="true" />}</h3>
        <ol ref={log} aria-live="polite" aria-busy={running}>
          {steps.map((s, i) => (
            <li key={s.at + "-" + i} className={`step step--${s.kind}`}>
              {s.tool && <code>{s.tool}</code>}<span>{s.text}</span>
              {s.detail && <ul className="step-detail">{s.detail.map((d, j) => <li key={j}>{d}</li>)}</ul>}
            </li>
          ))}
        </ol>
      </div>
      {found.length > 0 && (
        <div className="research-found">
          <h3>{found.length} researchers found{kept && <small> · {kept.size} kept by the embedding</small>}</h3>
          <ul>
            {found.map((p, i) => (
              <li key={p.openalex_id} className={kept && !kept.has(p.openalex_id) ? "found found--out" : "found"} style={{ "--i": i }}>
                <img src={`/miis/${figureFor(p.openalex_id)}.png`} alt="" width={22} height={22} />
                <span>{p.name}</span>{p.institution && <small>{p.institution}</small>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </aside>
    <aside className="research research--right" aria-label="Best fit" data-phase={phase}>
      {ranked.length > 0 ? (
        <div className="research-ranked">
          <h3>Best fit{phase === "reading" && <small> · reading homepages</small>}</h3>
          <ol>
            {ranked.map((p, i) => (
              <li key={p.openalex_id} className="pick" style={{ "--i": i, "--score": p.score }}>
                <b>{i + 1}</b>
                <img src={`/miis/${figureFor(p.openalex_id)}.png`} alt="" width={36} height={36} />
                <div className="pick-who">
                  <strong>{p.name}</strong>
                  <span title={[p.role, p.institution].filter(Boolean).join(" · ")}>{[p.role, p.institution].filter(Boolean).join(" · ")}</span>
                  {p.openings && <em>{p.openings}</em>}
                </div>
                <i className="pick-bar" aria-hidden="true" /><code>{p.score.toFixed(2)}</code>
              </li>
            ))}
          </ol>
        </div>
      ) : (
        <p className="research-wait" role="status">{found.length ? "Ranking by fit…" : "The best matches land here."}</p>
      )}
    </aside>
  </>);
}

const NODE_LABEL = { load_user: "profile read", plan: "queries written", search: "OpenAlex searched", shortlist: "first embedding pass done", build_profiles: "profiles built", rank: "ranked by fit", enrich: "homepages read", write: "saved" };
const TOOL_TEXT = {
  "openalex.works.search": ev => `“${ev.input}” · ${ev.works} papers · ${ev.new_authors} new authors`,
  "openalex.authors": ev => `${ev.input} → ${ev.active} active, ${ev.dropped} dropped`,
  "openalex.works.author": ev => `${ev.input} · ${ev.papers} recent papers${ev.role ? ` · ${ev.role}` : ""}`,
};
