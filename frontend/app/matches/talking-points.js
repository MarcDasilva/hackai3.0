import { supabase } from "../supabase";

/**
 * Talking points for the people on one route, shown when a figure on the map is hovered. The page gathers the
 * facts (who each person is, what each pair shares, from Supabase rows it can already read) and
 * /api/talking-points turns them into one point per person, about the connections around them. Same grounding
 * as the intro draft in pipeline/prospect.py: a point may only cite a thread that is really there.
 */
const norm = s => String(s || "").toLowerCase().split(/\s+/).filter(Boolean).join(" ");

/** Topic names at the grains two people can share: OpenAlex topics, then subfields, then fields. */
function interests(p) {
  if (!p) return [];
  const rt = Array.isArray(p.research_topics) ? p.research_topics : [];
  const all = [...(p.topics || []), ...rt.map(t => t?.display_name), p.subfield, ...rt.map(t => t?.subfield?.display_name),
    p.field, ...rt.map(t => t?.field?.display_name)];
  const seen = new Set(), keep = [];
  for (const t of all) if (t && !seen.has(norm(t))) { seen.add(norm(t)); keep.push(String(t).trim()); }
  return keep;
}
const shared = (a, b, n = 3) => { const theirs = new Set(interests(b).map(norm)); return interests(a).filter(t => theirs.has(norm(t))).slice(0, n); };

/** The link itself, in words, from the hop describePath built. */
function linkText(hop) {
  switch (hop.type) {
    case "coauthor": {
      const n = hop.jointPapers || 1, p = hop.newest;
      return `wrote ${n === 1 ? "a paper" : `${n} papers`} together${hop.lastYear && n > 1 ? `, last in ${hop.lastYear}` : ""}${p?.title ? `${n > 1 ? ", including" : ":"} "${p.title}"${p.year ? ` (${p.year})` : ""}` : ""}`;
    }
    case "same_department": return `work in the same department${hop.department ? `: ${hop.department}` : ""}`;
    case "instructor": return `one likely took a course the other taught${hop.course ? `: ${hop.course}` : ""} (an inference from course listings)`;
    case "supervisor": return "supervisor and student";
    case "photo": return "appear in a photo together (a face match)";
    case "similar": return "work on the same problem, with no joint paper yet (an inference from their research)";
    default: return hop.type || "linked";
  }
}

const routeKey = view => view.nodes.map(n => n.id).join(">");
const memo = new Map();   // route key -> Promise<{ author_id: point }>, for the page's lifetime

/** A point for every person on `view` after the first, keyed by author id. Cached per route. */
export function talkingPoints(view, profile, target) {
  const key = routeKey(view);
  if (!memo.has(key)) memo.set(key, build(view, profile, target).catch(e => { memo.delete(key); throw e; }));
  return memo.get(key);
}

async function build(view, profile, target) {
  const ids = view.nodes.map(n => n.id);
  const { data } = await supabase.from("researchers").select("author_id,topics,research_topics").in("author_id", ids);
  const rows = new Map((data || []).map(r => [r.author_id, r]));
  const anchored = !profile.author_id;
  const cand = profile.candidate || {};
  const me = {
    topics: [...(cand.topics || []), ...String(profile.interests || "").split(/[,;\n]/).map(s => s.trim()).filter(Boolean)],
    subfield: cand.subfield, field: cand.field,
    research_topics: anchored ? null : rows.get(ids[0])?.research_topics,
  };
  // In the graph, the first node IS the user; anchored, it is the person the user already knows.
  const card = i => (i === 0 && !anchored ? me : i === ids.length - 1 && target.profile ? { ...rows.get(ids[i]), ...target.profile } : rows.get(ids[i]) || null);
  const people = view.nodes.map((n, i) => ({
    name: i === 0 ? (anchored ? n.name : "you") : n.name,
    institution: i === 0 && !anchored ? profile.institution : n.institution,
    works_on: i === 0 && !anchored ? [] : interests(card(i)).slice(0, 4),
  }));
  const links = view.hops.map((hop, i) => ({ link: linkText(hop), both_work_on: shared(card(i), card(i + 1)) }));
  const body = {
    me: { name: profile.display_name, stage: profile.career_stage, institution: profile.institution,
      goal: profile.onboarding?.goal || profile.interests, works_on: interests(me).slice(0, 6), knows_first: anchored },
    people, links,
  };
  const res = await fetch(`${process.env.NEXT_PUBLIC_API_ORIGIN || ""}/api/talking-points`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body) });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(json.error || `talking points: ${res.status}`);
  return Object.fromEntries(ids.slice(1).map((id, i) => [id, json.points?.[i] || null]).filter(([, t]) => t));
}
