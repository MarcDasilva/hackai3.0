import { supabase } from "../../../supabase";
import { findPath, getJointPaper, getPapersByIds, getResearchersByIds, getStub } from "../../../atlas-data";

/**
 * Queries the path page needs beyond atlas-data.js. Everything here runs in the browser under the
 * logged-in user's session; find_path is only granted to `authenticated` (8 s statement timeout).
 */

const fail = ({ data, error }) => { if (error) throw error; return data; };

/**
 * Hop probability when a find_path row carries none. MUST match the SQL helper in
 * supabase_users.sql (spec "Path search" table) — the overall chance would disagree with the
 * ranking the search used otherwise.
 */
export function hopProbability(row) {
  if (row.probability != null) return Number(row.probability);
  if (row.via_type === "same_department") return 0.15;
  return 0.05 + 0.85 * (1 - Math.exp(-0.14 * (row.joint_papers || 0)));
}

/** Most likely path plus up to two alternatives, each found with the previous paths' middles excluded. */
export async function findPaths(source, target, onPath, max = 3) {
  const paths = [];
  const timings = [];
  let excluded = 0;
  for (let i = 0; i < max; i++) {
    // Only the intermediate nodes are excluded — source and target ALWAYS stay in the graph.
    const exclude = [...new Set(paths.flatMap(p => p.slice(1, -1).map(r => r.author_id)))];
    // A direct path adds no middles, so the next call would repeat it — skip the round trip.
    if (i > 0 && exclude.length === excluded) break;
    excluded = exclude.length;
    const started = performance.now();
    const rows = (await findPath(source, target, exclude)).toSorted((x, y) => x.step - y.step);
    const ms = Math.round(performance.now() - started);
    timings.push(ms);
    console.info(`[path] find_path call ${i + 1}: ${ms} ms, ${rows.length} rows, exclude=${exclude.length}`);
    const key = rows.map(r => r.author_id).join(">");
    if (!rows.length || paths.some(p => p.map(r => r.author_id).join(">") === key)) break;
    paths.push(rows);
    onPath?.(rows, paths.length - 1);
  }
  return { paths, timings };
}

/**
 * The department each same_department hop was found through. find_path does not return it, so it
 * is read off the edge itself — `a` is the expanded end, which may be either side of the hop.
 */
async function getDepartments(pairs) {
  if (!pairs.length) return new Map();
  const or = pairs.map(([x, y]) => `and(a.eq.${x},b.eq.${y}),and(a.eq.${y},b.eq.${x})`).join(",");
  const rows = fail(await supabase.from("researcher_edges").select("a,b,department").eq("type", "same_department").or(or));
  const map = new Map();
  for (const r of rows) { map.set(`${r.a}|${r.b}`, r.department); map.set(`${r.b}|${r.a}`, r.department); }
  return map;
}

/**
 * Everything one path needs on screen: evidence papers (ONE `in` query for the whole path, joint-paper
 * fallback only for coauthor hops none of whose evidence ids resolve), department names, and which
 * nodes are expanded.
 */
export async function describePath(rows) {
  const hops = rows.slice(1).map((row, i) => ({ from: rows[i], row }));
  const evidenceIds = [...new Set(hops.flatMap(h => h.row.via_type === "coauthor" ? (h.row.evidence_paper_ids || []).slice(0, 5) : []))];
  const deptPairs = hops.filter(h => h.row.via_type === "same_department").map(h => [h.from.author_id, h.row.author_id]);
  const [papers, departments, expanded] = await Promise.all([
    getPapersByIds(evidenceIds),
    getDepartments(deptPairs),
    getResearchersByIds(rows.map(r => r.author_id)),
  ]);
  const byId = new Map(papers.map(p => [p.paper_id, p]));
  const people = new Map(expanded.map(r => [r.author_id, r]));

  // Fallback covers BOTH no evidence ids and ids the slim `papers` load does not hold (e.g. W4403442510).
  const fallbacks = hops.filter(h => h.row.via_type === "coauthor" && !(h.row.evidence_paper_ids || []).some(id => byId.has(id)));
  const joint = await Promise.all(fallbacks.map(h => getJointPaper(h.from.author_id, h.row.author_id).catch(() => null)));
  const jointFor = new Map(fallbacks.map((h, i) => [h.row.author_id, joint[i]]));

  return {
    nodes: rows.map(r => {
      const known = people.get(r.author_id);
      return { id: r.author_id, name: r.name || known?.name || r.author_id, institution: r.institution || known?.institution || null, expanded: !!known };
    }),
    hops: hops.map(({ from, row }) => {
      const listed = (row.evidence_paper_ids || []).slice(0, 5).map(id => byId.get(id)).filter(Boolean)
        .toSorted((x, y) => (y.year || 0) - (x.year || 0));
      const fallback = jointFor.get(row.author_id);
      const evidence = listed.length ? listed : fallback ? [fallback] : [];
      return {
        type: row.via_type,
        probability: hopProbability(row),
        jointPapers: row.joint_papers,
        lastYear: row.last_joint_year,
        supervisorId: row.supervisor_id,
        department: departments.get(`${from.author_id}|${row.author_id}`) || null,
        newest: evidence[0] || null,
        // An OpenAlex work id the edge cites but `papers` lacks — still evidence, shown when nothing resolves.
        unloadedId: evidence.length ? null : row.evidence_paper_ids?.[0] || null,
        // Papers beyond the one shown: joint_papers when known, else what the evidence list holds.
        more: evidence.length ? Math.max(row.joint_papers || 0, evidence.length) - 1 : 0,
      };
    }),
  };
}

/** Name for the page heading before the search returns. Unexpanded people come off an edge. */
export async function getPerson(id) {
  const [row] = await getResearchersByIds([id]);
  return row || (await getStub(id));
}
