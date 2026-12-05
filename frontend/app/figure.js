import { PERSONALITIES } from "./mii/personalities";

/**
 * Which of the ten figures stands for a researcher. Assigned by a hash of the id, NEVER by any
 * trait of the person (spec anti-goal). The same function is used everywhere a researcher is drawn,
 * so one person always has one figure. A user's own figure comes from profiles.figure instead.
 */
export function figureFor(authorId) {
  let h = 0;
  for (const ch of String(authorId || "")) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return PERSONALITIES[h % PERSONALITIES.length].id;
}

/** The figure's PNG from public/miis. Decorative: the name is always rendered as text beside it. */
export function Figure({ id, size = 40, className }) {
  const known = PERSONALITIES.some(p => p.id === id) ? id : "newcomer";
  return <img className={className} src={`/miis/${known}.png`} alt="" aria-hidden="true" width={size} height={size} loading="lazy" />;
}
