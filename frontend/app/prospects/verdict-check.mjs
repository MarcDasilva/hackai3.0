// node --experimental-strip-types is not needed: plain ESM. Run: node frontend/app/prospects/verdict-check.mjs
// Catches: a lab-capacity kind counted for a collaboration goal, a hold that is outscored, decay that never
// bites, a season firing for the wrong goal, and an attending match on a city mismatch.
import { verdict, seasonSignals, attendingSignals, decayed } from "./verdict.js";
const today = new Date("2026-12-05T12:00:00");
const sig = (kind, weight, happened_on = null, extra = {}) => ({ kind, key: kind, weight, happened_on, title: kind, ...extra });
const opening = sig("opening", 4, "2026-11-14"), moved = sig("moved", 2, "2025-01-01"), paper = sig("new_paper", 2, "2026-11-20");
console.assert(verdict([opening, moved, paper], "supervisor", today).level === "now", "supervisor: opening + paper + move is now");
console.assert(verdict([opening, moved, paper], "collaboration", today).level === "wait", "collaboration ignores openings and moves");
console.assert(verdict([opening, sig("status", 0)], "supervisor", today).level === "hold", "status holds whatever the score");
console.assert(verdict([sig("inactive", -3)], "job", today).level === "hold", "negative sum is a hold");
console.assert(Math.abs(decayed(moved, today) - 2 * Math.pow(0.5, 23 / 6)) < 0.05, "two years of decay");
console.assert(decayed(opening, today) === 4, "openings do not decay");
console.assert(seasonSignals("supervisor", today)[0].key === "open" && seasonSignals("collaboration", today).length === 0, "December is open for supervisors only");
const talk = sig("talk", 2, "2026-12-10", { title: "Talk at NeurIPS, Vancouver", detail: "" });
console.assert(attendingSignals([talk], [{ id: 1, title: "NeurIPS", starts_on: "2026-12-08", ends_on: "2026-12-13", city: "Vancouver" }]).length === 1, "talk inside the event");
console.assert(attendingSignals([talk], [{ id: 2, title: "ARO", starts_on: "2026-12-08", ends_on: "2026-12-13", city: "Orlando" }]).length === 0, "city mismatch");
console.assert(attendingSignals([sig("same_venue", 1, null, { key: "NeurIPS 2026", title: "Publishes in NeurIPS" })], [{ id: 3, title: "NeurIPS", starts_on: "2027-12-01", venue_hint: "neurips" }]).length === 1, "venue hint");
console.assert(verdict([opening, moved, paper], "supervisor", today).reasons.length === 3, "three reasons");
console.log("ok");
