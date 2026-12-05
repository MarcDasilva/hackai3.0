"use client";

import { useEffect, useId, useState } from "react";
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

  useEffect(() => {
    const t = term.trim();
    if (!t) return;
    let live = true;
    // Debounced so typing a name costs one query, not one per keystroke.
    const timer = setTimeout(() => {
      searchResearchers(t)
        .then(rows => { if (live) { setFound({ term: t, rows, error: null }); setActive(0); } })
        .catch(e => { if (live) setFound({ term: t, rows: [], error: e.message }); });
    }, 180);
    return () => { live = false; clearTimeout(timer); };
  }, [term]);

  // Results belong to the term that produced them; a stale list NEVER shows under a newer term.
  const settled = term.trim() !== "" && found.term === term.trim();
  const rows = settled ? found.rows : [];
  const expanded = open && rows.length > 0;

  function pick(row) {
    setTerm(""); setOpen(false);
    onPick(row);
  }

  function onKeyDown(e) {
    if (e.key === "ArrowDown" && rows.length) { e.preventDefault(); setOpen(true); setActive(i => (i + 1) % rows.length); }
    else if (e.key === "ArrowUp" && rows.length) { e.preventDefault(); setOpen(true); setActive(i => (i - 1 + rows.length) % rows.length); }
    else if (e.key === "Enter" && expanded) { e.preventDefault(); pick(rows[active]); }
    else if (e.key === "Escape") setOpen(false);
  }

  return (
    <div className="researcher-search">
      <Label className="researcher-search-label" id={`${id}-label`}>{label}</Label>
      {hint && <p className="researcher-hint" id={`${id}-hint`}>{hint}</p>}
      {picked ? (
        <p className="researcher-picked">
          <span>{picked.name}{picked.institution && <span className="muted"> · {picked.institution}</span>}</span>
          <button type="button" onClick={onClear} aria-label={`Clear ${picked.name}`}>✕</button>
        </p>
      ) : (
        <div className="researcher-field">
          <input
            type="search" role="combobox" autoComplete="off" spellCheck={false}
            aria-labelledby={`${id}-label`} aria-describedby={hint ? `${id}-hint` : undefined}
            aria-autocomplete="list" aria-expanded={expanded} aria-controls={`${id}-list`}
            aria-activedescendant={expanded ? `${id}-${active}` : undefined}
            placeholder={placeholder} value={term}
            onChange={e => { setTerm(e.target.value); setOpen(true); }}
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
          {open && settled && (found.error || !rows.length) && (
            <p className="researcher-empty" role="status">{found.error || `Nobody named “${term.trim()}” in the atlas.`}</p>
          )}
        </div>
      )}
    </div>
  );
}
