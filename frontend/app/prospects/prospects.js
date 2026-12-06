"use client";

import { useEffect, useMemo, useState } from "react";
import { useSession } from "../use-session";
import { useRun } from "../runs";
import { addAttending, listAttending, listProspects, listSignals, removeAttending, removeProspect, setStatus } from "./data";
import { LEVELS, attendingSignals, goalType, seasonSignals, verdict } from "./verdict";
import "./prospects.css";

const STATUSES = ["watching", "approached", "replied", "meeting", "closed"];
const KIND_LABEL = { new_paper: "paper", new_topic: "topic", joint_with_your_side: "your side", cites_you: "cites you", student_left: "lab", moved: "moved",
  promoted_to_pi: "new group", same_venue: "venue", same_city: "city", lab_full: "lab", inactive: "quiet", opening: "opening", grant: "grant", talk: "talk",
  student_note: "students", deadline: "deadline", lab_room: "lab", released: "code", organising: "organising", hiring_phrase: "hiring",
  status: "status", sabbatical: "leave", season: "season", attending_match: "in person", photo: "met" };

const when = d => (d ? new Date(d + (d.length === 10 ? "T00:00:00" : "")).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : null);
const pct = p => (p == null ? null : p * 100 < 1 ? "under 1%" : `${Math.round(p * 100)}%`);

export default function Prospects() {
  const { session, profile, loading, error: profileError } = useSession("profile");
  const { run, checkpoint } = useRun(session);
  useEffect(() => { if (run && run.checkpoint !== "prospects") checkpoint("prospects", "/prospects"); }, [run?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const userId = session?.user?.id;
  const [prospects, setProspects] = useState(null);
  const [signals, setSignals] = useState([]);
  const [attending, setAttending] = useState([]);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!userId) return;
    let live = true;
    Promise.all([listProspects(userId), listSignals(userId), listAttending(userId)])
      .then(([p, s, a]) => { if (live) { setProspects(p); setSignals(s); setAttending(a); } })
      .catch(e => live && setError(e.message));
    return () => { live = false; };
  }, [userId]);

  // graph.py stores goal_type after a run; before one, a student stage is the best guess (the capacity kinds matter to them).
  const goal = goalType(profile?.goal_type || (/undergrad|master|phd|student/i.test(profile?.career_stage || "") ? "supervisor" : null));
  const cards = useMemo(() => {
    if (!prospects) return [];
    const season = seasonSignals(goal);
    return prospects.map(p => {
      const own = signals.filter(s => s.author_id === p.author_id);
      const all = own.concat(season, attendingSignals(own, attending));
      return { ...p, signals: all, ...verdict(all, goal) };
    });
  }, [prospects, signals, attending, goal]);

  async function changeStatus(authorId, status) {
    const before = prospects;
    setProspects(ps => ps.map(p => (p.author_id === authorId ? { ...p, status } : p)));
    try { await setStatus(userId, authorId, status); } catch (e) { setProspects(before); setError(`Could not update the status: ${e.message}`); }
  }

  async function remove(authorId) {
    const before = prospects;
    setProspects(ps => ps.filter(p => p.author_id !== authorId));
    try { await removeProspect(userId, authorId); } catch (e) { setProspects(before); setError(`Could not remove them: ${e.message}`); }
  }

  if (!loading && !profile && profileError) return <section className="pr-page"><p role="alert">Your profile could not be loaded. <a href="/prospects">Try again</a>.</p></section>;
  if (loading || !profile || (!prospects && !error)) return <section className="pr-page" aria-busy="true" />;

  const lastRun = cards.reduce((m, c) => (c.checked_at && c.checked_at > m ? c.checked_at : m), "");
  const open = cards.filter(c => c.status !== "closed"), closed = cards.filter(c => c.status === "closed");

  return (
    <section className="pr-page" aria-labelledby="pr-title">
      <header className="pr-head">
        <h1 id="pr-title">Prospects</h1>
        <p className="pr-meta">
          {lastRun ? <>Signals checked {when(lastRun.slice(0, 10))}</> : "No signal run yet"}
          {cards.length ? <> · {cards.length} prospect{cards.length === 1 ? "" : "s"}</> : null}
          <> · weighed for {goal === "job" ? "a position" : goal === "supervisor" ? "a supervisor" : "collaboration"}</>
        </p>
      </header>

      <Attending userId={userId} rows={attending} onChange={setAttending} onError={setError} />

      {error && <p className="pr-error" role="alert">{error}</p>}

      {!cards.length ? (
        <div className="pr-empty">
          <p className="pr-lead">No prospects yet.</p>
          <p>They appear when your research run finishes, or open a researcher and choose <em>Add to prospects</em>.</p>
          <a className="pr-link" href="/atlas">Open the atlas</a>
        </div>
      ) : (
        <>
          {LEVELS.map(([level, label]) => {
            const group = open.filter(c => c.level === level);
            if (!group.length) return null;
            return (
              <section key={level} className="pr-group" data-level={level} aria-labelledby={`pr-${level}`}>
                <h2 id={`pr-${level}`}>{label} <small>{group.length}</small></h2>
                <ol className="pr-cards">
                  {group.sort((a, b) => b.score - a.score).map((c, i) => (
                    <Card key={c.author_id} c={c} i={i} onStatus={changeStatus} onRemove={remove} />
                  ))}
                </ol>
              </section>
            );
          })}
          {closed.length > 0 && (
            <section className="pr-group pr-closed" aria-labelledby="pr-closed">
              <h2 id="pr-closed">Closed <small>{closed.length}</small></h2>
              <ul>
                {closed.map(c => (
                  <li key={c.author_id}><a href={`/r/${encodeURIComponent(c.author_id)}`}>{c.label}</a>
                    <button type="button" className="pr-text-btn" onClick={() => changeStatus(c.author_id, "watching")}>Reopen</button></li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
    </section>
  );
}

function Card({ c, i, onStatus, onRemove }) {
  const rest = c.signals.filter(s => !c.reasons.includes(s));
  return (
    <li className="pr-card" style={{ "--i": i }}>
      <div className="pr-card-head">
        <h3><a href={`/r/${encodeURIComponent(c.author_id)}`}>{c.label}</a></h3>
        {c.institution && <span className="pr-inst">{c.institution}</span>}
        <label className="pr-status">
          <span className="visually-hidden">Status for {c.label}</span>
          <select value={c.status} onChange={e => onStatus(c.author_id, e.target.value)}>
            {STATUSES.map(s => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
      </div>
      {c.forecast && <Forecast f={c.forecast} />}
      {c.action && <Action a={c.action} />}
      {c.reasons.length ? (
        <ul className="pr-reasons">
          {c.reasons.map(s => <Signal key={s.kind + s.key} s={s} />)}
        </ul>
      ) : (
        <p className="pr-quiet">{c.signals.length ? "Nothing that counts for your goal yet." : `Nothing has changed since ${when(c.added_at.slice(0, 10))}.`}</p>
      )}
      <div className="pr-card-foot">
        {c.path_p != null
          ? <a className="pr-path" href={`/r/${encodeURIComponent(c.author_id)}/path`}>Path <strong>{pct(Number(c.path_p))}</strong></a>
          : <a className="pr-path" href={`/r/${encodeURIComponent(c.author_id)}/path`}>Find a path</a>}
        {rest.length > 0 && (
          <details className="pr-more">
            <summary>{rest.length} more signal{rest.length === 1 ? "" : "s"}</summary>
            <ul className="pr-reasons">{rest.map(s => <Signal key={s.kind + s.key} s={s} />)}</ul>
          </details>
        )}
        {c.origin === "user" && <button type="button" className="pr-text-btn" onClick={() => onRemove(c.author_id)}>Remove</button>}
      </div>
    </li>
  );
}

/** The one thing to do for this person, with where and when, written by prospect.py (action_for). */
export function Action({ a, className = "pr-action" }) {
  const where = [a.where, a.when && when(a.when)].filter(Boolean).join(" · ");
  return (
    <p className={className} data-kind={a.kind}>
      <strong>{a.text}</strong>
      {where && <span> {where}</span>}
      {a.url && <> <a href={a.url} target="_blank" rel="noreferrer">source</a></>}
    </p>
  );
}

/**
 * The backtested forecast (pipeline/backtest.py -> forecast_model.json, applied by prospect.py): the chance of the goal's
 * outcome in the next twelve months, against the base rate, with the features that moved it. The bar is p over 2x base.
 */
export function Forecast({ f, className = "pr-forecast" }) {
  if (!f) return null;
  const pct = Math.round(f.p * 100), base = Math.round(f.base_rate * 100);
  return (
    <div className={className} data-lift={f.lift >= 1.5 ? "high" : f.lift <= 0.7 ? "low" : "mid"}>
      <div className="pr-forecast-bar" role="img" aria-label={`${pct} percent, typical ${base} percent`}>
        <i style={{ width: `${Math.min(100, pct)}%` }} /><b style={{ left: `${Math.min(100, base)}%` }} />
      </div>
      <p>
        <strong>{pct}%</strong> chance they {f.label} in the next 12 months <span>· typical {base}% · {f.lift}×</span>
        {f.drivers?.length > 0 && <small> because of {f.drivers.slice(0, 3).map(d => d.text).join(", ")}</small>}
      </p>
    </div>
  );
}

function Signal({ s }) {
  const v = s.value ?? Number(s.weight);
  return (
    <li className="pr-signal" data-neg={v < 0 ? "" : undefined}>
      <span className="pr-kind">{KIND_LABEL[s.kind] || s.kind}</span>
      <span className="pr-signal-body">
        {s.source_url ? <a href={s.source_url} target="_blank" rel="noreferrer">{s.title}</a> : s.title}
        {s.happened_on && <time dateTime={s.happened_on}> · {when(s.happened_on)}</time>}
        {s.inferred && <em> · inferred</em>}
        {s.detail && <small>{s.detail}</small>}
      </span>
    </li>
  );
}

function Attending({ userId, rows, onChange, onError }) {
  const [form, setForm] = useState({ title: "", starts_on: "", ends_on: "", city: "", venue_hint: "" });
  const [busy, setBusy] = useState(false);
  const set = k => e => setForm(f => ({ ...f, [k]: e.target.value }));

  async function submit(e) {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    try {
      const row = await addAttending(userId, { ...form, ends_on: form.ends_on || null, city: form.city || null, venue_hint: form.venue_hint || null });
      onChange(rows.concat(row));
      setForm({ title: "", starts_on: "", ends_on: "", city: "", venue_hint: "" });
      e.target.closest("details")?.removeAttribute("open");
    } catch (err) { onError(`Could not save the event: ${err.message}`); } finally { setBusy(false); }
  }

  async function drop(id) {
    const before = rows;
    onChange(rows.filter(r => r.id !== id));
    try { await removeAttending(id); } catch (err) { onChange(before); onError(`Could not remove the event: ${err.message}`); }
  }

  return (
    <section className="pr-attending" aria-labelledby="pr-attending-title">
      <h2 id="pr-attending-title">Where you will be</h2>
      {rows.length ? (
        <ul className="pr-events">
          {rows.map(r => (
            <li key={r.id}>
              <strong>{r.title}</strong> · {when(r.starts_on)}{r.ends_on ? ` to ${when(r.ends_on)}` : ""}{r.city ? ` · ${r.city}` : ""}
              <button type="button" className="pr-text-btn" onClick={() => drop(r.id)} aria-label={`Remove ${r.title}`}>Remove</button>
            </li>
          ))}
        </ul>
      ) : <p className="pr-quiet">Add a conference or seminar you are attending; prospects who will be there get flagged.</p>}
      <details className="pr-add">
        <summary>Add an event</summary>
        <form onSubmit={submit} className="pr-form">
          <label>Event<input required value={form.title} onChange={set("title")} placeholder="NeurIPS 2026" /></label>
          <label>From<input required type="date" value={form.starts_on} onChange={set("starts_on")} /></label>
          <label>To<input type="date" value={form.ends_on} min={form.starts_on || undefined} onChange={set("ends_on")} /></label>
          <label>City<input value={form.city} onChange={set("city")} placeholder="Vancouver" /></label>
          <label>Venue hint<input value={form.venue_hint} onChange={set("venue_hint")} placeholder="NeurIPS" /></label>
          <button type="submit" className="pr-submit" disabled={busy}>{busy ? "Saving…" : "Save"}</button>
        </form>
      </details>
    </section>
  );
}
