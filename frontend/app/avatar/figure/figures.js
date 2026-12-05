"use client";

import { useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import AvatarStage, { STATES } from "../../avatar-stage";
import { PERSONALITIES } from "../../mii/personalities";

// Same demo as /avatar for the orb: the figure cycles through its states, click for the next one.
// ?who=<figure> picks the body, ?emotion=<state> locks one, ?sheet=1 shows every state at once.
export default function Figures() {
  const query = useSearchParams();
  const locked = STATES.includes(query.get("emotion")) ? query.get("emotion") : null;
  const sheet = query.get("sheet") === "1";
  const [who, setWho] = useState(PERSONALITIES.some(p => p.id === query.get("who")) ? query.get("who") : "maker");
  const [index, setIndex] = useState(Math.max(0, STATES.indexOf(locked)));
  const next = () => setIndex(i => (i + 1) % STATES.length);

  useEffect(() => {
    if (locked || sheet || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const id = setInterval(next, 3200);
    return () => clearInterval(id);
  }, [index, locked, sheet]);

  const person = PERSONALITIES.find(p => p.id === who);
  return (
    <main className="avatar-stage figure">
      {sheet ? (
        <div className="figure-sheet">
          {STATES.map(s => <figure key={s}><AvatarStage figure={who} state={s} /><figcaption>{s}</figcaption></figure>)}
        </div>
      ) : (
        <div onClick={next} role="button" tabIndex={0} aria-label="Next state" onKeyDown={e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); next(); } }}>
          <AvatarStage figure={who} state={STATES[index]} />
        </div>
      )}
      <div className="avatar-captions" aria-live="polite">
        <h2>{person.name}</h2>
        {!sheet && <p><b>{STATES[index]}</b></p>}
        <div className="figure-pick" role="radiogroup" aria-label="Pick a figure">
          {PERSONALITIES.map(p => (
            <label key={p.id} title={p.name}>
              <input type="radio" name="who" value={p.id} checked={who === p.id} onChange={() => setWho(p.id)} />
              <img src={`/miis/${p.id}.png`} alt="" width="40" height="40" />
            </label>
          ))}
        </div>
      </div>
    </main>
  );
}
