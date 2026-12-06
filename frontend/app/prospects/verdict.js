import rules from "./signal-rules.json" with { type: "json" };

/**
 * The verdict for one prospect from its signal rows: approach now, soon, wait, or hold. Pure, so the page
 * and verdict-check.mjs share it. Weights, goal masks, decay and thresholds come from signal-rules.json —
 * the SAME file pipeline/prospect.py reads — so a number changed there changes both sides at once.
 */

const MONTH = 1000 * 60 * 60 * 24 * 30.44;

/** feedback and an unclassified goal weigh like collaboration: none of the lab-capacity kinds apply. */
export const goalType = goal => (goal === "supervisor" || goal === "job" ? goal : "collaboration");

export const applies = (kind, goal) => !rules.goals[kind] || rules.goals[kind].includes(goal);

/** A row's weight today: halved every half_life_months since it happened, unless its kind is timeless. */
export function decayed(sig, today = new Date()) {
  if (rules.no_decay.includes(sig.kind) || !sig.happened_on) return Number(sig.weight);
  const months = Math.max(0, (today - new Date(sig.happened_on)) / MONTH);
  return Number(sig.weight) * Math.pow(0.5, months / rules.half_life_months);
}

/** The calendar's say, never stored: application windows assume North American cycles and a start next cycle. */
export function seasonSignals(goal, today = new Date()) {
  const s = rules.season[goal];
  if (!s) return [];
  const m = today.getMonth() + 1;
  if (s.open.includes(m)) return [{ kind: "season", key: "open", weight: rules.weights.season, title: "Application season is open", detail: goal === "supervisor" ? "Supervisors fill next year's places between September and January." : "Postdoc hiring follows the new year's grant decisions." }];
  if (s.closed.includes(m)) return [{ kind: "season", key: "closed", weight: rules.weights.season_closed, title: "Between application cycles", detail: "Cohorts are set by February; a note now is remembered for the autumn, rarely answered." }];
  return [];
}

const day = s => (s ? new Date(s + "T00:00:00") : null);
const within = (d, from, to, slackDays = 1) => d && from && d >= new Date(from.getTime() - slackDays * 864e5) && d <= new Date((to || from).getTime() + slackDays * 864e5);

/** Where the user will be meets where the prospect will be: a talk inside the event's dates and city, or a shared venue. */
export function attendingSignals(signals, attending) {
  const out = [];
  for (const ev of attending || []) {
    const from = day(ev.starts_on), to = day(ev.ends_on);
    const hint = (ev.venue_hint || "").trim().toLowerCase();
    for (const s of signals) {
      const text = `${s.title} ${s.detail || ""} ${s.key}`.toLowerCase();
      const cityOk = !ev.city || text.includes(ev.city.toLowerCase());
      const talkThere = s.kind === "talk" && within(day(s.happened_on), from, to) && cityOk;
      const venueThere = hint && (s.kind === "same_venue" || s.kind === "talk") && text.includes(hint);
      if (talkThere || venueThere) {
        out.push({ kind: "attending_match", key: String(ev.id), weight: rules.weights.attending_match, happened_on: ev.starts_on,
          title: `You are both at ${ev.title}`, detail: talkThere ? `Their talk falls inside ${ev.title}.` : `They publish where ${ev.title} meets.` });
        break;
      }
    }
  }
  return out;
}

/**
 * @returns {{ level: 'now'|'soon'|'wait'|'hold', score: number, reasons: object[] }} reasons are the three
 * largest absolute contributions, negative ones included, so a "wait" explains itself.
 */
export function verdict(signals, goal, today = new Date()) {
  const g = goalType(goal);
  const scored = signals.filter(s => applies(s.kind, g)).map(s => ({ ...s, value: decayed(s, today) }));
  const hold = scored.find(s => s.kind === "status");
  // A kind's total is capped (rules.caps): five new papers say "active", not "five times as approachable".
  const byKind = new Map();
  for (const s of scored) byKind.set(s.kind, (byKind.get(s.kind) || 0) + s.value);
  const caps = rules.caps || {};
  let score = 0;
  for (const [k, v] of byKind) score += k in caps && v > 0 ? Math.min(v, caps[k]) : v;
  const reasons = (hold ? [hold] : [])
    .concat(scored.filter(s => s !== hold).sort((a, b) => Math.abs(b.value) - Math.abs(a.value) || String(b.happened_on || "").localeCompare(String(a.happened_on || ""))))
    .slice(0, 3);
  const level = hold || score < rules.thresholds.wait ? "hold" : score >= rules.thresholds.now ? "now" : score >= rules.thresholds.soon ? "soon" : "wait";
  return { level, score, reasons };
}

export const LEVELS = [["now", "Approach now"], ["soon", "Approach soon"], ["wait", "Wait"], ["hold", "Hold"]];
