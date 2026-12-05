"use client";

import { useEffect, useId, useRef, useState } from "react";
import { searchResearchers } from "./atlas-data";
import "./researcher-search.css";

/**
 * Name search over expanded researchers as a keyboard-operable combobox (arrows, Enter, Escape).
 * With `picked` set it shows the choice as a chip with a clear button instead of the input — the
 * /welcome fields. Without `picked`, each choice goes to `onPick` and the box resets — the /atlas search.
 */
export default function ResearcherSearch({ label, labelAs: Label = "span", hint, placeholder, picked, onPick, onClear }) {
  const id = useId();
  const [term, setTerm] = useState("");
  const [found, setFound] = useState({ term: "", rows: [], error: null });
  const [active, setActive] = useState(0);
  const [open, setOpen] = useState(false);
  const input = useRef(null), clear = useRef(null);
  const enterPending = useRef(false); // Enter pressed before results arrived: take the top row when they do.
  const moveFocus = useRef(false);

  useEffect(() => {
    const t = term.trim();
    if (!t) return;
    let live = true;
    // Debounced so typing a name costs one query, not one per keystroke.
    const timer = setTimeout(() => {
      searchResearchers(t)
        .then(rows => {
          if (!live) return;
          setFound({ term: t, rows, error: null }); setActive(0);
          if (enterPending.current && rows.length) pick(rows[0]);
          enterPending.current = false;
        })
        .catch(e => { if (live) { enterPending.current = false; setFound({ term: t, rows: [], error: e.message }); } });
    }, 180);
    return () => { live = false; clearTimeout(timer); };
  }, [term]);

  // A pick swaps the input for the chip and ✕ swaps it back; without this, focus falls to <body> both times.
  useEffect(() => {
    if (!moveFocus.current) return;
    moveFocus.current = false;
    (picked ? clear : input).current?.focus();
  }, [picked]);

  // Results belong to the term that produced them; a stale list NEVER shows under a newer term.
  const settled = term.trim() !== "" && found.term === term.trim();
  const rows = settled ? found.rows : [];
  const expanded = open && rows.length > 0;

  function pick(row) {
    setTerm(""); setOpen(false);
    moveFocus.current = true;
    onPick(row);
  }

  function onKeyDown(e) {
    if (e.key === "ArrowDown" && rows.length) { e.preventDefault(); setOpen(true); setActive(i => (i + 1) % rows.length); }
    else if (e.key === "ArrowUp" && rows.length) { e.preventDefault(); setOpen(true); setActive(i => (i - 1 + rows.length) % rows.length); }
    else if (e.key === "Enter") {
      // ALWAYS swallowed: on /welcome an Enter that reached the form would save a half-filled profile.
      e.preventDefault();
      if (rows.length) pick(rows[Math.min(active, rows.length - 1)]);
      else if (term.trim() && !settled) enterPending.current = true;
    }
    // First Escape closes the list; only a second one lets the browser clear the field.
    else if (e.key === "Escape" && expanded) { e.preventDefault(); setOpen(false); }
  }

  const message = !open ? "" : !settled ? (term.trim() ? "Searching…" : "")
    : found.error || (rows.length ? `${rows.length} result${rows.length > 1 ? "s" : ""}` : `Nobody named “${term.trim()}” in the atlas.`);

  return (
    <div className="researcher-search">
      <Label className="researcher-search-label" id={`${id}-label`}>{label}</Label>
      {hint && <p className="researcher-hint" id={`${id}-hint`}>{hint}</p>}
      {picked ? (
        <p className="researcher-picked">
          <span>{picked.name}{picked.institution && <span className="muted"> · {picked.institution}</span>}</span>
          <button ref={clear} type="button" onClick={() => { moveFocus.current = true; onClear(); }} aria-label={`Clear ${picked.name}`}>✕</button>
        </p>
      ) : (
        <div className="researcher-field">
          <input
            ref={input} type="search" role="combobox" autoComplete="off" spellCheck={false}
            aria-labelledby={`${id}-label`} aria-describedby={hint ? `${id}-hint` : undefined}
            aria-autocomplete="list" aria-expanded={expanded} aria-controls={`${id}-list`}
            aria-activedescendant={expanded ? `${id}-${active}` : undefined}
            placeholder={placeholder} value={term}
            onChange={e => { setTerm(e.target.value); setOpen(true); enterPending.current = false; }}
            onFocus={() => setOpen(true)} onBlur={() => setOpen(false)} onKeyDown={onKeyDown}
          />
          <ul id={`${id}-list`} role="listbox" aria-labelledby={`${id}-label`} hidden={!expanded}>
            {rows.map((r, i) => (
              // mousedown, not click: the input's blur closes the list before a click would land.
              <li key={r.author_id} id={`${id}-${i}`} role="option" aria-selected={i === active}
                onMouseDown={e => { e.preventDefault(); pick(r); }} onMouseEnter={() => setActive(i)}>
                <span>{r.name}</span>{r.institution && <span className="muted">{r.institution}</span>}
              </li>
            ))}
          </ul>
          {/* Mounted ALWAYS so screen readers announce text changes; a region mounted with its text is often skipped. */}
          <p className={rows.length ? "visually-hidden" : "researcher-empty"} role="status" aria-live="polite">{message}</p>
        </div>
      )}
    </div>
  );
}
