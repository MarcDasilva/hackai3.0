import { supabase } from "../../supabase";

/** Profile-only queries that atlas-data.js does not carry. Same rules: browser client, anon key, no cache. */

const fail = ({ data, error }) => { if (error) throw error; return data; };

/**
 * Edges pointing AT `id`: the expanded people who link to someone the crawler never expanded.
 * One person can reach the stub over several edge types — ONE row per person survives, the strongest.
 */
export async function getInboundEdges(id, limit = 10) {
  const rows = fail(await supabase.from("researcher_edges")
    .select("a,a_name,type,department,joint_papers,last_joint_year,probability,supervisor_id")
    .eq("b", id).neq("type", "same_lab")
    .order("probability", { ascending: false, nullsFirst: false })
    .order("joint_papers", { ascending: false, nullsFirst: false })
    .limit(limit * 3));
  const seen = new Set();
  return rows.filter(e => !seen.has(e.a) && seen.add(e.a)).slice(0, limit).map(e => ({
    other: e.a, name: e.a_name, institution: null, expanded: true, type: e.type, department: e.department,
    joint_papers: e.joint_papers, last_joint_year: e.last_joint_year, probability: e.probability,
    supervised: e.supervisor_id != null, supervisor_id: e.supervisor_id,
  }));
}
