"use client";

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import GlassSurface from "../glass/GlassSurface";
import { figureFor } from "../figure";
import { PERSONALITIES } from "../mii/personalities";
import AgentHeads from "./agent-heads";

// The SAME glass as the welcome cards and the chat box, sized to its column.
const PANEL = { width: "100%", height: "auto", borderRadius: 22, brightness: 70, opacity: 0.9, blur: 9, displace: 0.4, distortionScale: -110 };
const TRACE_LINES = 4;
const STEPS_KEPT = 240;
// The pipeline searches, judges and sends twenty people in about two seconds; shown at that speed the
// agents stage is a flicker. Events queue and play at a readable cadence (ms after each kind), so the
// page runs a few seconds behind the machine and the dots, judgments and hand-off can be watched.
const PACE = { tool: 80, finding: 260, agent_done: 250, candidates: 400, embed: 700, shortlist: 900, ranked: 1200, enriched: 300, pitched: 600, node: 120, queries: 300, agents: 200, user: 0 };
// The pace is for a trickle. The judge now scores a whole batch at once, so a run arrives as bursts of a hundred
// events; paced one by one they played for a minute after the machine had finished and the agents looked stalled.
// Once the page falls this far behind, events show as they come until it has caught up.
const LAG_MAX = 1500;

/**
 * The research run, live. POSTs the user to /api/research and reads the event stream back; the
 * pipeline emits one JSON object per step (see pipeline/graph.py emit()).
 *
 * Three looks, in order. While the ten researcher agents search, five figures stand either side of
 * the user's, each with its own trace of tool calls, and every person an agent finds flies as a dot
 * from that figure's head to the user's figure. Once the embedding has ranked, the agents step aside:
 * left shows the full step log (top half) and the run's numbers (bottom half), right shows ONE list
 * that was there from the first find and re-sorts itself into the ranked finalists. A row opens on
 * click to show the pitch; nothing scores or descriptions by default.
 *
 * Every panel is the same GlassSurface as the chat box (Marc: the glass is the look). The lag came from
 * rows keyed by position remounting on every event, not from the glass; those keys are stable now.
 */
export default function Research({ payload, onStatus }) {
  const [steps, setSteps] = useState([]);
  // Ten placeholders from the first frame, so the stage is set the instant the answer is sent; Sonnet's
  // plan fills in each agent's brief a few seconds later.
  const [agents, setAgents] = useState(() => Array.from({ length: 10 }, (_, i) => ({ agent: i, label: "", query: "" })));
  const [traces, setTraces] = useState({});   // agent -> [{tool, text, ms, kind}]
  const [sent, setSent] = useState({});       // agent -> people sent
  const [summary, setSummary] = useState({}); // agent -> closing line
  const [mood, setMood] = useState({});       // agent -> idle | thinking | happy | surprised | sad
  const moodTimers = useRef({});
  const [found, setFound] = useState([]);
  const [kept, setKept] = useState(null);     // openalex ids the shortlist embedding kept
  const [ranked, setRanked] = useState(null); // openalex id -> {rank, score, role, openings, homepage, ...}
  const [phase, setPhase] = useState("searching"); // searching | embedding | reading | done | error
  const [stats, setStats] = useState({ queries: 0, searches: 0, papers: 0, judged: 0, fit: 0, sent: 0, readLocal: 0, readSonnet: 0, pitched: 0, pages: 0, source: "OpenAlex", spent: null, saved: null });
  const [elapsed, setElapsed] = useState(0);
  const started = useRef(false);
  const queue = useRef([]);                   // events waiting to be shown; see PACE
  const draining = useRef(false);
  const seq = useRef(0);                      // stable keys: a row keyed by its position remounts, and re-fades, on every event
  const heads = useRef({});                   // agent -> its head anchor (<span>), the dots' launch pads and the live heads' frames
  const status = useRef(onStatus);
  status.current = onStatus;

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    const ctrl = new AbortController();
    const t0 = Date.now();
    const clock = setInterval(() => setElapsed(Math.round((Date.now() - t0) / 1000)), 1000);
    const step = s => setSteps(list => [...list.slice(-(STEPS_KEPT - 1)), { id: ++seq.current, ...s }]);
    const trace = (agent, line) => setTraces(t => ({ ...t, [agent]: [...(t[agent] || []).slice(-(TRACE_LINES * 3)), { id: ++seq.current, ...line }] }));
    const bump = patch => setStats(s => ({ ...s, ...Object.fromEntries(Object.entries(patch).map(([k, v]) => [k, typeof v === "number" ? (s[k] || 0) + v : v])) }));
    // Three feelings only (Marc, 2026-12-06): thinking while a tool runs, happy at a find, idle when nothing has
    // happened for a moment; never scared or sad. A passing feeling holds, then settles back; a settled "thinking"
    // drifts to idle after a quiet spell, so the heads keep moving between events.
    const feel = (agent, m, back = "thinking", hold = 1500) => {
      setMood(x => ({ ...x, [agent]: m }));
      clearTimeout(moodTimers.current[agent]);
      const rest = () => { moodTimers.current[agent] = setTimeout(() => setMood(x => (x[agent] === "thinking" ? { ...x, [agent]: "idle" } : x)), 2600 + Math.random() * 1400); };
      if (back) moodTimers.current[agent] = setTimeout(() => { setMood(x => (x[agent] === m ? { ...x, [agent]: back } : x)); if (back === "thinking") rest(); }, hold);
      else if (m === "thinking") rest();
    };
    (async () => {
      try {
        const res = await fetch(`${process.env.NEXT_PUBLIC_API_ORIGIN || ""}/api/research`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(payload), signal: ctrl.signal });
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
            enqueue(ev);
          }
        }
      } catch (e) {
        if (e.name !== "AbortError") { setPhase("error"); step({ kind: "error", text: e.message }); status.current?.("error"); }
      }
    })();
    const instant = matchMedia("(prefers-reduced-motion: reduce)").matches;
    function enqueue(ev) {
      ev.at = Date.now();
      queue.current.push(ev);
      if (!draining.current) drain();
    }
    function drain() {
      const ev = queue.current.shift();
      if (!ev) { draining.current = false; return; }
      draining.current = true;
      handle(ev);
      setTimeout(drain, instant || Date.now() - ev.at > LAG_MAX ? 0 : (PACE[ev.type] ?? 0));
    }
    function handle(ev) {
      switch (ev.type) {
        case "node":
          step({ kind: "node", text: NODE_LABEL[ev.name] || ev.name });
          if (ev.name === "rank") { setPhase("reading"); status.current?.("consolidating"); }   // reads and pitches now overlap
          break;
        case "queries": step({ kind: "tool", tool: "claude.plan", text: `${ev.queries.length} search queries · goal ${ev.goal_type} · stage ${ev.stage}`, detail: ev.queries }); bump({ queries: ev.queries.length }); break;
        case "agents": setAgents(ev.agents); setMood(Object.fromEntries(ev.agents.map(a => [a.agent, "thinking"]))); break;
        case "tool": {
          const text = TOOL_TEXT[ev.name]?.(ev) || ev.input;
          step({ kind: "tool", tool: ev.name, text });
          if (/\.(works\.search|paper\.search|papers\.search)$/.test(ev.name)) bump({ searches: 1, papers: ev.works || 0 });
          if (ev.name === "judge") bump({ judged: 1, fit: ev.fit ? 1 : 0 });
          if (ev.name === "web.read") bump({ pages: 1 });
          if (ev.name === "source") bump({ source: ev.input.split(" (")[0] });
          if (ev.agent != null) {
            trace(ev.agent, { tool: ev.name.split(".").pop(), text, ms: ev.ms, kind: "tool" });
            if (ev.name === "judge" && ev.fit) feel(ev.agent, "happy", "thinking", 700);   // a fit: a quick smile, back to work
            else feel(ev.agent, "thinking", null);
          }
          break;
        }
        case "finding":
          trace(ev.agent, { tool: "sent", text: `${ev.person.name} · ${ev.why || ev.person.institution || ""}`, kind: "finding" });
          setSent(s => ({ ...s, [ev.agent]: (s[ev.agent] || 0) + 1 }));
          bump({ sent: 1 });
          feel(ev.agent, "happy", "thinking", 1400);
          fly(heads.current[ev.agent]);
          break;
        case "agent_done": setSummary(s => ({ ...s, [ev.agent]: ev.summary })); feel(ev.agent, ev.sent ? "happy" : "idle", "idle", 2200); break;
        case "candidates": setFound(ev.people); step({ kind: "list", text: `${ev.people.length} researchers found` }); break;
        case "embed": setPhase("embedding"); step({ kind: "embed", tool: ev.model.split("/").pop(), text: `embedding ${ev.texts} texts (${ev.stage})` }); break;
        case "shortlist": setKept(new Set(ev.kept)); break;
        case "ranked": setRanked(r => Object.fromEntries(ev.people.map((p, i) => [p.openalex_id, { ...p, ...(r?.[p.openalex_id] || {}), rank: i + 1 }]))); step({ kind: "list", text: `ranked ${ev.people.length} by fit` }); break;
        case "pitched":
          setRanked(r => ({ ...(r || {}), [ev.openalex_id]: { ...(r?.[ev.openalex_id] || {}), pitch: ev } }));
          step({ kind: "tool", tool: "sonnet.consolidate", text: ev.who });
          bump({ pitched: 1 });
          break;
        case "enriched":
          // Reads now start before the ranking exists: keep the facts keyed by person and merge at rank time.
          setRanked(r => ({ ...(r || {}), [ev.openalex_id]: { ...(r?.[ev.openalex_id] || {}), ...ev, role: ev.role || r?.[ev.openalex_id]?.role } }));
          step({ kind: "tool", tool: ev.via === "sonnet" ? "sonnet.read" : "desktop.read", text: `${ev.name}${ev.role ? ` · ${ev.role}` : ""}${ev.openings ? " · hiring" : ""}` });
          bump(ev.via === "sonnet" ? { readSonnet: 1 } : { readLocal: 1 });
          if (ev.agent != null) trace(ev.agent, { tool: "read", text: `${ev.name}${ev.role ? ` · ${ev.role}` : ""}`, ms: ev.ms, kind: "tool" });
          break;
        case "done": setPhase("done"); step({ kind: "done", text: `saved ${ev.written} · $${ev.spent_usd}` }); bump({ spent: ev.spent_usd, saved: ev.written }); status.current?.("done"); break;
        case "log": if (/failed|error/i.test(ev.text)) step({ kind: "log", text: ev.text.slice(0, 160) }); break;
        case "error": setPhase("error"); step({ kind: "error", text: ev.text }); status.current?.("error"); break;
        case "exit":
          // A non-zero exit AFTER the results were saved is a trailing failure worth a log line, not a
          // "broke off" verdict on a run the user is already reading.
          if (ev.code) { step({ kind: "error", text: `pipeline exited ${ev.code}` }); setPhase(p => { if (p !== "done") status.current?.("error"); return p === "done" ? p : "error"; }); }
          break;
        default: break;
      }
    }
    // Dev StrictMode mounts, unmounts and mounts again: the first stream is aborted here and the guard is
    // reset so the second mount opens the one that lives.
    return () => { ctrl.abort(); clearInterval(clock); started.current = false; queue.current = []; draining.current = false; };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { if (phase === "done" || phase === "error") setElapsed(e => e); }, [phase]);

  // The right-hand list: discovery order until the embedding ranks, then the ranked finalists on top in
  // rank order and everyone else gone. Shortlist losers dim in place before that.
  const people = useMemo(() => {
    const rows = found.map(p => ({ ...p, ...(ranked?.[p.openalex_id] || {}), out: kept ? !kept.has(p.openalex_id) : false }));
    if (!ranked || !Object.values(ranked).some(p => p.rank)) return rows;
    return rows.filter(p => p.rank).sort((a, b) => a.rank - b.rank);
  }, [found, kept, ranked]);
  const rankedCount = ranked ? Object.values(ranked).filter(p => p.rank).length : 0;

  const running = phase !== "done" && phase !== "error";
  const link = p => p.homepage || p.url || `https://openalex.org/${p.openalex_id}`;
  // The agents hold the stage until the ranking lands; then the results take their columns.
  const showAgents = agents.length > 0 && !rankedCount;
  const half = Math.ceil(agents.length / 2);
  const panel = a => (
    <AgentPanel key={a.agent} agent={a} lines={traces[a.agent] || []} sent={sent[a.agent] || 0} summary={summary[a.agent]}
      mood={mood[a.agent] || "thinking"} side={a.agent < half ? "left" : "right"}
      headRef={el => { if (el) heads.current[a.agent] = el; else delete heads.current[a.agent]; }} />
  );

  const orderOf = n => (n % half) * 2 + (n < half ? 0 : 1); // top to bottom, alternating sides
  return (<>
    {showAgents && <AgentHeads agents={agents} moods={mood} anchors={heads} orderOf={orderOf} />}
    <aside className={`research research--left${showAgents ? " research--agents" : " research--split"}`} aria-label="Research" data-phase={phase}>
      {showAgents ? agents.slice(0, half).map(panel) : (<>
        <Steps steps={steps} running={running} />
        <Stats stats={stats} elapsed={elapsed} found={found.length} ranked={rankedCount} people={Object.values(ranked || {}).filter(p => p.rank)} sent={sent} agents={agents} running={running} />
      </>)}
    </aside>
    <aside className={`research research--right${showAgents ? " research--agents" : ""}`} aria-label="People" data-phase={phase}>
      {showAgents ? agents.slice(half).map(panel) : (
        <GlassSurface {...PANEL} className="panel research-ranked">
          <div className="panel-body">
            <h3>{rankedCount ? "Best fit" : found.length ? "Found so far" : "People"}{phase === "reading" && <small> · reading homepages</small>}{!rankedCount && found.length > 0 && <small> · ranking next</small>}</h3>
            {people.length > 0
              ? <People people={people} link={link} />
              : <p className="research-wait" role="status">The people it finds land here.</p>}
          </div>
        </GlassSurface>
      )}
    </aside>
  </>);
}

/** The full step log, newest at the bottom, scrolling inside the top half of the left column. */
function Steps({ steps, running }) {
  const box = useRef(null);
  const pinned = useRef(true);   // follow the newest line unless the reader has scrolled up to look back
  useEffect(() => {
    const el = box.current;
    if (el && pinned.current) el.scrollTop = el.scrollHeight;
  }, [steps]);
  return (
    <GlassSurface {...PANEL} className="panel research-steps">
      <div className="panel-body">
        <h3>Steps{running && <i className="research-live" aria-hidden="true" />}<small> · {steps.length}</small></h3>
        <ol ref={box} aria-live="polite" aria-busy={running}
          onScroll={e => { const el = e.currentTarget; pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40; }}>
          {steps.map(s => (
            <li key={s.id} className={`step step--${s.kind}`}>
              {s.tool && <code>{s.tool}</code>}<span>{s.text}</span>
              {s.detail && <ul className="step-detail">{s.detail.map((d, j) => <li key={j}>{d}</li>)}</ul>}
            </li>
          ))}
        </ol>
      </div>
    </GlassSurface>
  );
}

/** The run in numbers: what it searched, judged, sent, read and wrote, and what each agent contributed. */
function Stats({ stats, elapsed, found, ranked, people = [], sent, agents, running }) {
  // Four more tiles read off the ranked list itself, so the grid fills the panel without new pipeline events.
  const institutions = new Set(people.map(p => p.institution).filter(Boolean)).size || null;
  const hiring = people.filter(p => p.openings).length;
  const professors = people.filter(p => /prof/i.test(p.role || "")).length;
  const topicCounts = {};
  for (const p of people) for (const t of p.topics || []) topicCounts[t] = (topicCounts[t] || 0) + 1;
  const [topTopic, topN] = Object.entries(topicCounts).sort((a, b) => b[1] - a[1])[0] || [null, 0];
  const tile = (label, value, note) => (
    <div className="stat"><b>{value ?? "–"}</b><span>{label}</span>{note && <small>{note}</small>}</div>
  );
  const fitPct = stats.judged ? Math.round(100 * stats.fit / stats.judged) : null;
  const maxSent = Math.max(1, ...Object.values(sent));
  return (
    <GlassSurface {...PANEL} className="panel research-stats">
      <div className="panel-body">
      <h3>Run{running ? <small> · {elapsed}s and counting</small> : <small> · {elapsed}s</small>}</h3>
      <div className="stat-grid">
        {/* The funnel only: how wide the net was, who came back, who made the cut, how deeply they were checked.
            Queries, judged, pitches and saved are constants or duplicates of these and were cut (2026-12-06). */}
        {tile("papers searched", stats.papers, `${stats.searches} searches`)}
        {tile("sent by agents", stats.sent, [found ? `${found} after merge` : null, fitPct != null ? `${fitPct}% judged a fit` : null].filter(Boolean).join(" · ") || null)}
        {tile("ranked", ranked || null, ranked ? "by the matcher model" : null)}
        {tile("homepages read", stats.readLocal + stats.readSonnet || null, `${stats.pages} pages`)}
        {tile("institutions", institutions, institutions ? "among the ranked" : null)}
        {tile("professors", people.length ? professors : null, people.length ? `${people.length - professors} other roles` : null)}
        {tile("hiring now", people.length ? hiring : null, hiring ? "openings found on their pages" : people.length ? "no openings posted" : null)}
        {tile("top topic", topN ? topN : null, topTopic ? `${topTopic}` : null)}
      </div>
      {running && agents.some(a => a.label) && (
        <ol className="stat-agents" aria-label="Sent per agent">
          {agents.map(a => (
            <li key={a.agent}><span>{a.label || PERSONALITIES[a.agent % PERSONALITIES.length].name}</span><i style={{ "--w": `${100 * (sent[a.agent] || 0) / maxSent}%` }} /><b>{sent[a.agent] || 0}</b></li>
          ))}
        </ol>
      )}
      </div>
    </GlassSurface>
  );
}

/**
 * One researcher agent: its corner of the field, what it has sent, its last tool calls. The figure's head
 * stands OUTSIDE the glass on the edge facing the user's figure, and changes face with the work:
 * thinking while it searches, happy at a find, idle in a quiet spell; never surprised or sad
 * empty, idle once done. The head itself is LIVE, drawn by AgentHeads (one WebGL context for all ten) into
 * the empty .agent-face-wrap anchor here; the anchor is also where a find's dot takes off from.
 */
function AgentPanel({ agent, lines, sent, summary, mood, side, headRef }) {
  const who = PERSONALITIES[agent.agent % PERSONALITIES.length];
  const list = useRef(null);
  useEffect(() => { const el = list.current; if (el) el.scrollTop = el.scrollHeight; }, [lines]);
  return (
    // --order staggers the arrival: faces pop in one by one, top to bottom, alternating sides; the glass follows
    // once the last face is in (welcome.css, .agent-face-wrap / .agent .panel).
    <div className={`agent agent--${side}`} data-mood={mood}>
      <span className="agent-face-wrap" ref={headRef} role="img" aria-label={`${who.name}, ${mood}`} />
      <GlassSurface {...PANEL} className="research-glass agent-glass">
        <div className="agent-body" data-done={!!summary}>
          <header className="agent-head">
            <div>
              <strong>{agent.label || "Getting the brief…"}</strong>
              <small>{who.name}</small>
            </div>
          </header>
          <ol ref={list} className="agent-trace" aria-live="polite">
            {lines.slice(-TRACE_LINES).map(l => (
              <li key={l.id} className={`trace trace--${l.kind}`}>
                <code>{l.tool}</code><span>{l.text}</span>{l.ms != null && <em>{(l.ms / 1000).toFixed(1)}s</em>}
              </li>
            ))}
          </ol>
          <p className="agent-summary">{summary || agent.query || "waiting for the main agent's plan"}</p>
        </div>
      </GlassSurface>
    </div>
  );
}

/**
 * A dot leaves the agent's head and lands on the user's figure's head. The target is the avatar canvas:
 * the head sits at about forty percent of its height when the camera is dollied back for the chat.
 */
function fly(from) {
  if (!from || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const stage = document.querySelector(".welcome-avatar canvas, .welcome-avatar");
  if (!stage) return;
  const a = from.getBoundingClientRect(), b = stage.getBoundingClientRect();
  const x0 = a.left + a.width / 2, y0 = a.top + a.height / 2;
  const x1 = b.left + b.width / 2, y1 = b.top + b.height * 0.4;
  const dot = document.createElement("i");
  dot.className = "research-dot";
  dot.style.left = `${x0}px`; dot.style.top = `${y0}px`;
  document.body.appendChild(dot);
  const dx = x1 - x0, dy = y1 - y0;
  dot.animate([
    { transform: "translate(-50%, -50%) scale(.6)", opacity: 0 },
    { transform: "translate(-50%, -50%) scale(1.1)", opacity: 1, offset: 0.12 },
    { transform: `translate(calc(-50% + ${dx * 0.5}px), calc(-50% + ${dy * 0.5 - 70}px)) scale(1)`, opacity: 1, offset: 0.55 },
    { transform: `translate(calc(-50% + ${dx}px), calc(-50% + ${dy}px)) scale(.4)`, opacity: 0.1 },
  ], { duration: 1100 + Math.random() * 300, easing: "cubic-bezier(.3,.1,.3,1)" }).onfinish = () => dot.remove();
}

/**
 * The list with FLIP: when the order changes, each row slides from where it was to where it is now.
 * Rows are closed by default and show no score; a click opens the pitch and the facts for that person.
 */
function People({ people, link }) {
  const rows = useRef(new Map());
  const before = useRef(new Map());
  const [open, setOpen] = useState(() => new Set());
  before.current = new Map([...rows.current].map(([id, el]) => [id, el.getBoundingClientRect().top]));
  useLayoutEffect(() => {
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    for (const [id, el] of rows.current) {
      const was = before.current.get(id);
      if (was == null) continue;
      const dy = was - el.getBoundingClientRect().top;
      if (Math.abs(dy) > 1) el.animate([{ transform: `translateY(${dy}px)` }, { transform: "none" }], { duration: 650, easing: "cubic-bezier(.2,.7,.2,1)" });
    }
  });
  const toggle = id => setOpen(s => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });
  return (
    <ol>
      {people.map((p, i) => {
        const isOpen = open.has(p.openalex_id);
        return (
          <li key={p.openalex_id} ref={el => (el ? rows.current.set(p.openalex_id, el) : rows.current.delete(p.openalex_id))}
            className={`pick${p.out ? " pick--out" : ""}${p.rank ? " pick--ranked" : ""}${isOpen ? " pick--open" : ""}`} style={{ "--i": i }}>
            <button type="button" className="pick-row" onClick={() => toggle(p.openalex_id)} aria-expanded={isOpen}>
              <b>{p.rank ?? i + 1}</b>
              <img src={`/miis/${figureFor(p.openalex_id)}.png`} alt="" width={30} height={30} />
              <div className="pick-who">
                <strong>{p.name}</strong>
                <span title={[p.role, p.institution].filter(Boolean).join(" · ")}>{[p.role, p.institution].filter(Boolean).join(" · ") || p.topics?.slice(0, 2).join(" · ")}</span>
              </div>
              <i className="pick-chevron" aria-hidden="true" />
            </button>
            {isOpen && (
              <div className="pick-more">
                {p.pitch ? <p className="pick-pitch"><span>{p.pitch.who}</span><span>{p.pitch.why}</span><small>{p.pitch.way_in}</small></p>
                  : <p className="pick-pitch"><span>{(p.why || []).join(" · ") || p.topics?.join(", ")}</span></p>}
                {p.openings && <p className="pick-fact">{p.openings}</p>}
                {p.upcoming_talk && p.upcoming_talk !== "none" && <p className="pick-fact">Talk: {p.upcoming_talk}</p>}
                <a href={link(p)} target="_blank" rel="noreferrer" className="pick-link">{p.homepage ? "Homepage" : p.url?.startsWith("/") ? "Atlas profile" : "Record"} ↗</a>
              </div>
            )}
          </li>
        );
      })}
    </ol>
  );
}

// LangGraph reports a node when it has FINISHED, so these read as completions under the tool calls they close.
const NODE_LABEL = { load_user: "profile read", plan: "queries written", search: "agents reported", shortlist: "first embedding pass done", build_profiles: "profiles built", rank: "ranked by fit", enrich: "homepages read", consolidate: "consolidated", write: "saved" };
const TOOL_TEXT = {
  "openalex.works.search": ev => `“${ev.input}” · ${ev.works} papers · ${ev.new_authors} authors`,
  "openalex.authors": ev => `${ev.input} → ${ev.active} active, ${ev.dropped} dropped`,
  "openalex.works.author": ev => `${ev.input} · ${ev.papers} recent papers${ev.role ? ` · ${ev.role}` : ""}`,
  "web.read": ev => { try { return `${new URL(ev.input).hostname} · ${ev.chars} chars`; } catch { return ev.input; } },
  "judge": ev => `${ev.input} · ${ev.fit ? "fits" : "no"} · ${ev.why}`,
  "source": ev => ev.input,
  "anchor": ev => `your paths will start from ${ev.input}`,
  "s2.paper.search": ev => `“${ev.input}” · ${ev.works} papers · ${ev.new_authors} authors`,
  "s2.authors": ev => `${ev.input} → ${ev.active} active, ${ev.dropped} dropped`,
  "atlas.papers.search": ev => `“${ev.input}” · ${ev.works} papers · ${ev.new_authors} authors`,
  "atlas.researchers": ev => `${ev.input} → ${ev.active} active, ${ev.dropped} dropped`,
  "refine": ev => `rewrote the search: “${ev.input}”`,
};
