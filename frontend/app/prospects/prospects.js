"use client";

import { Fragment, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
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
      {c.irl?.length > 0 && <Meet irl={c.irl} />}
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
 * outcome in the next twelve months against the base rate, and "How this is calculated": every parameter with its value,
 * its learned weight and what it added to or took from the odds, plus the model's provenance.
 */
const SHORT = { hire: "hire", intake: "take on a student", collab: "start a collaboration" };
/** What each parameter means, in the words the "i" shows. All are computed from the person's papers up to this year. */
const HELP = {
  log_papers_total: "Natural log of their papers since 2010, all author positions. The size of the operation. The single strongest term: bigger groups do more of everything, which is also why the dialog shows the rate for groups this size.",
  last_share: "Share of this year's papers where they are last author, the PI position. High means a pure PI: more students, fewer established hires.",
  hire_y: "First authors new to their papers this year who already had three or more papers elsewhere: established people they brought in. Hiring predicts hiring again.",
  intake_y: "First authors new to their papers this year with at most two prior papers anywhere: students who joined.",
  new_first_y: "All first authors new to their papers this year, students and established alike.",
  departures_y: "First authors with two or more joint papers whose last one with them was last year: people who left, so there may be room.",
  group: "Coauthors with two or more joint papers who published with them in the last two years: the active group.",
  papers_y: "Their papers this year, all positions.",
  growth: "Change in papers this year against last year, as a fraction of last year.",
  career_age: "Years since their first paper in the window, which starts in 2010.",
  new_topic: "1 if a primary topic this year never appeared in their earlier papers: a group moving into something new.",
  moved: "1 if their last-author institution changed within the past three years. A move is the strongest single lift for every outcome.",
  collab_y: "First joint papers this year with authors who had ten or more prior papers and were not first author: new established collaborators.",
};
const OUTPUT_HELP = {
  hire: "The model's probability that, in the next twelve months, a first author new to their papers appears who already has an established record: the authorship trace of a postdoc or staff hire. It is a logistic regression over the parameters below, fit on the atlas and tested on a held-out year.",
  intake: "The model's probability that, in the next twelve months, a first author new to their papers appears with little prior record: a student joining.",
  collab: "The model's probability that, in the next twelve months, they publish a first joint paper with an established researcher who is not first author.",
};

export function Forecast({ f, className = "pr-forecast" }) {
  const [open, setOpen] = useState(false);
  if (!f) return null;
  const pct = Math.round(f.p * 100), base = Math.round(f.base_rate * 100);
  return (
    <div className={className} data-lift={f.lift >= 1.5 ? "high" : f.lift <= 0.7 ? "low" : "mid"}>
      <div className="pr-forecast-top">
        <strong className="pr-forecast-pct">{pct}%</strong>
        <div className="pr-forecast-what">
          <span>chance they {SHORT[f.outcome] || f.label} in the next year</span>
          <small>typical {base}% · {f.lift}×{f.size_base != null && <> · groups this size {Math.round(f.size_base * 100)}% · {f.size_lift}×</>}</small>
        </div>
        <button type="button" className="pr-forecast-how" aria-expanded={open} onClick={() => setOpen(o => !o)}>How</button>
      </div>
      <div className="pr-forecast-bar" role="img" aria-label={`${pct} percent, typical ${base} percent`}>
        <i style={{ width: `${Math.min(100, pct)}%` }} /><b style={{ left: `${Math.min(100, base)}%` }} />
      </div>
      {open && <CalcModal f={f} onClose={() => setOpen(false)} />}
    </div>
  );
}

/** The arithmetic behind the number, alone in a dialog: one row per parameter, then intercept, log-odds, probability. */
/** A small dialog over the page: title, close, children. Escape and the backdrop close it. */
export function Sheet({ title, onClose, children, wide = false }) {
  useEffect(() => {
    const onKey = e => { if (e.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return createPortal(
    <div className="pr-calc-back" onClick={onClose}>
      <section className={wide ? "pr-calc pr-calc--wide" : "pr-calc"} role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : undefined} onClick={e => e.stopPropagation()}>
        <header>
          <h2>{title}</h2>
          <button type="button" className="pr-calc-close" onClick={onClose} aria-label="Close">×</button>
        </header>
        {children}
      </section>
    </div>, document.body);
}

export function CalcModal({ f, onClose }) {
  const pct = Math.round(f.p * 100), base = Math.round(f.base_rate * 100);
  const terms = f.terms || [];
  const span = Math.max(0.2, ...terms.map(t => Math.abs(t.effect)));
  const [info, setInfo] = useState(null);   // which "i" is open: "output" or a feature name
  const Info = ({ id }) => <button type="button" className="pr-i" aria-label="What is this" aria-expanded={info === id} onClick={() => setInfo(info === id ? null : id)}>i</button>;
  return (
    <Sheet title={<>How <strong>{pct}%</strong> is calculated <Info id="output" /></>} onClose={onClose}>
      {info === "output" && (
        <p className="pr-i-card">{OUTPUT_HELP[f.outcome] || OUTPUT_HELP.collab} The overall rate on the test year was {base}%{f.size_base != null && <>; for groups this size (quartile {f.size_quartile} of 4 by total output) it was {Math.round(f.size_base * 100)}%, so against groups like theirs this is {f.size_lift}×</>}. AUC {f.auc}: the model ranks people usefully, it does not predict any one of them.</p>
      )}
        <table className="pr-terms">
          <thead><tr><th>parameter</th><th>value</th><th>weight</th><th>effect on the odds</th></tr></thead>
          <tbody>
            {terms.map(t => (
              <Fragment key={t.feature}>
                <tr data-sign={t.effect > 0 ? "up" : t.effect < 0 ? "down" : "zero"}>
                  <td>{t.text} <Info id={t.feature} /></td>
                  <td>{Math.abs(t.value) >= 10 ? Math.round(t.value) : t.value}</td>
                  <td>{t.weight > 0 ? "+" : ""}{t.weight}</td>
                  <td><span className="pr-term-bar"><i style={{ width: `${Math.min(100, Math.abs(t.effect) / span * 100)}%` }} /></span>{t.effect > 0 ? "+" : ""}{t.effect}</td>
                </tr>
                {info === t.feature && <tr className="pr-i-row"><td colSpan={4}><p className="pr-i-card">{HELP[t.feature] || t.text}</p></td></tr>}
              </Fragment>
            ))}
            <tr className="pr-terms-sum"><td>intercept</td><td /><td /><td>{f.intercept}</td></tr>
            <tr className="pr-terms-sum"><td>log-odds</td><td /><td /><td><strong>{f.logit}</strong> → <strong>{pct}%</strong></td></tr>
          </tbody>
        </table>
        <footer>Logistic model · {f.model?.n_train?.toLocaleString()} researcher-years · AUC {f.auc} · typical {base}% · orange raises the odds, grey lowers them</footer>
    </Sheet>
  );
}

/**
 * A calendar leaf: month over day. With an event behind it, the leaf opens Google Calendar's "add event" form filled in
 * (no account linking: the user saves it in their own calendar); for a past date it opens that day in the calendar.
 */
const pad = n => String(n).padStart(2, "0");
const ymd = iso => iso.replace(/-/g, "");
const addDays = (iso, n) => { const d = new Date(iso + "T00:00:00"); d.setDate(d.getDate() + n); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; };
export const calendarAddUrl = ({ title, start, end, where, details }) => {
  const q = new URLSearchParams({ action: "TEMPLATE", text: title || "", dates: `${ymd(start)}/${ymd(addDays(end || start, 1))}`, ...(where ? { location: where } : {}), ...(details ? { details } : {}) });
  return `https://calendar.google.com/calendar/render?${q}`;
};
export const calendarDayUrl = iso => { const [y, m, d] = iso.split("-"); return `https://calendar.google.com/calendar/u/0/r/day/${Number(y)}/${Number(m)}/${Number(d)}`; };

export function CalLeaf({ date, href, title }) {
  const d = date ? new Date(date.slice(0, 10) + "T00:00:00") : null;
  const inner = d
    ? <><span className="cal-month">{d.toLocaleDateString(undefined, { month: "short" })}</span><span className="cal-day">{d.getDate()}</span></>
    : <><span className="cal-month">date</span><span className="cal-day cal-day--tba">tba</span></>;
  return href && d
    ? <a className="cal" href={href} target="_blank" rel="noreferrer" title={title || "Open in Google Calendar"}>{inner}</a>
    : <span className="cal cal--off">{inner}</span>;
}

const span = (when, until) => {
  if (!when) return null;
  const f = iso => new Date(iso + "T00:00:00").toLocaleDateString(undefined, { month: "short", day: "numeric" });
  return until && until !== when ? `${f(when)} to ${f(until)}` : f(when);
};
const MEET_KIND = { talk: "their talk", conference: "they publish here", field: "field meeting", attending: "your event", city: "your city" };

/** In person (pipeline/irl.py): a calendar leaf per opportunity, soonest first; the leaf adds it to Google Calendar. */
export function Meet({ irl, className = "pr-meet" }) {
  if (!irl?.length) return null;
  return (
    <ul className={`${className} cal-list`} aria-label="Where to meet them">
      {irl.map((o, i) => (
        <li key={i} data-kind={o.kind}>
          <CalLeaf date={o.when} title={`Add ${o.title} to Google Calendar`}
            href={o.when ? calendarAddUrl({ title: o.title.replace(/^Speaking: /, ""), start: o.when, end: o.until, where: o.where, details: [o.note, o.url].filter(Boolean).join("\n") }) : null} />
          <div className="cal-body">
            <p className="cal-title">{o.url ? <a href={o.url} target="_blank" rel="noreferrer">{o.title}</a> : o.title}<span className="cal-kind">{MEET_KIND[o.kind] || o.kind}</span></p>
            <p className="cal-meta">{[span(o.when, o.until), o.where].filter(Boolean).join(" · ") || "dates not announced yet"}</p>
            {o.note && <p className="cal-note">{o.note}</p>}
          </div>
        </li>
      ))}
    </ul>
  );
}

/** What they did lately: a leaf per dated signal (the leaf opens that day in Google Calendar), newest first. */
export function Seen({ signals, className = "pr-seen" }) {
  const rows = (signals || []).filter(s => s.happened_on).sort((a, b) => b.happened_on.localeCompare(a.happened_on));
  if (!rows.length) return null;
  return (
    <ul className={`${className} cal-list`} aria-label="Recent signals">
      {rows.map(s => (
        <li key={s.kind + s.key}>
          <CalLeaf date={s.happened_on} href={calendarDayUrl(s.happened_on.slice(0, 10))} title="Open this day in Google Calendar" />
          <div className="cal-body">
            <p className="cal-title">{s.source_url ? <a href={s.source_url} target="_blank" rel="noreferrer">{s.title}</a> : s.title}<span className="cal-kind">{KIND_LABEL[s.kind] || s.kind}{s.inferred ? " · inferred" : ""}</span></p>
            {s.detail && <p className="cal-note">{s.detail}</p>}
          </div>
        </li>
      ))}
    </ul>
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
