import { supabase } from "./supabase";

/**
 * Every query the atlas pages make, one function each. All run in the browser with the anon key:
 * `researchers`, `papers` and `researcher_edges` are public-read, `profiles` and `saved` are
 * row-level-secured to the logged-in user. No caching — React state is enough.
 */

const fail = ({ data, error }) => { if (error) throw error; return data; };

export const RESEARCHER_CARD =
  "author_id,name,orcid,institution_id,institution,department,role,role_inferred,first_paper_year,papers," +
  "papers_last_2y,coauthors_per_paper,past_institutions,topics,venues,recent_papers,students,group_size," +
  "openings,upcoming_talk,depth,coauthors"; // coauthors: distinct co-author count for /graph

/** Expanded researchers whose name contains `term`. Only expanded people are searchable (spec non-goal). */
export async function searchResearchers(term, limit = 8) {
  const t = term.trim();
  if (!t) return [];
  // The REST layer stalls under crawler load and a stalled search looks like a broken one: give each attempt
  // 6 s, then try once more. The query itself is sub-second (trigram index on name).
  for (let attempt = 0; ; attempt++) {
    const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 6000);
    try {
      return fail(await supabase.from("researchers").select("author_id,name,institution").ilike("name", `%${t}%`).order("papers", { ascending: false, nullsFirst: false }).limit(limit).abortSignal(ctl.signal));
    } catch (e) {
      if (attempt >= 1) throw new Error(/abort/i.test(e.message) ? "Search timed out. The database is busy; try again in a moment." : e.message);
    } finally { clearTimeout(timer); }
  }
}

/**
 * Two different researchers at random for the /atlas "random pair" button. Drawn from the 1,700-odd people with
 * at least five atlas connections so the pair usually has a route; a random offset into that set keeps it one
 * cheap indexed read instead of an order-by-random scan.
 */
export async function randomPair() {
  const base = () => supabase.from("researchers").select("author_id,name,institution", { count: "exact", head: false }).gte("coauthors", 5).not("institution", "is", null);
  const { count, error } = await supabase.from("researchers").select("author_id", { count: "exact", head: true }).gte("coauthors", 5).not("institution", "is", null);
  if (error) throw new Error(error.message);
  const n = count || 0;
  if (n < 2) throw new Error("Not enough researchers to pick from.");
  let i = Math.floor(Math.random() * n), j = Math.floor(Math.random() * (n - 1));
  if (j >= i) j += 1;
  const [a, b] = await Promise.all([i, j].map(k => base().order("author_id").range(k, k).single().then(fail)));
  return [a, b];
}

export async function getResearcher(id) {
  return fail(await supabase.from("researchers").select(RESEARCHER_CARD).eq("author_id", id).maybeSingle());
}

export async function getResearchersByIds(ids) {
  if (!ids.length) return [];
  return fail(await supabase.from("researchers").select("author_id,name,institution").in("author_id", ids));
}

/** Name and institution for someone with no `researchers` row, read off any edge that points at them. */
export async function getStub(id) {
  const rows = fail(await supabase.from("researcher_edges").select("b,b_name,b_institution").eq("b", id).limit(1));
  return rows[0] ? { author_id: id, name: rows[0].b_name, institution: rows[0].b_institution, stub: true } : null;
}

/**
 * Coauthor edges touching `id`, strongest first, normalised so `other` is always the far end.
 * An edge's `a` is ALWAYS expanded, so when `id` sits on the b side the far end has a name but no
 * stored institution — callers fill it from getResearchersByIds if they need it.
 */
export async function getNeighbours(id, limit = 12) {
  const rows = fail(await supabase.from("researcher_edges")
    .select("a,b,a_name,b_name,b_institution,joint_papers,last_joint_year,probability,supervisor_id")
    .eq("type", "coauthor").or(`a.eq.${id},b.eq.${id}`)
    .order("probability", { ascending: false, nullsFirst: false }).limit(limit));
  return rows.map(e => {
    const onA = e.a === id;
    return {
      other: onA ? e.b : e.a, name: onA ? e.b_name : e.a_name, institution: onA ? e.b_institution : null,
      expanded: !onA || null, // null = unknown until looked up; b-side far ends are expanded by construction
      joint_papers: e.joint_papers, last_joint_year: e.last_joint_year, probability: e.probability,
      supervised: e.supervisor_id != null, supervisor_id: e.supervisor_id,
    };
  });
}

/**
 * Papers by one author, newest first. Uses the GIN index via `contains`; NEVER `= any`, which scans.
 * paper_id breaks year ties — without it, consecutive ranges overlap and skip rows.
 */
export async function getPapersFor(id, from = 0, to = 24) {
  return fail(await supabase.from("papers").select("paper_id,title,year,publication_date,venue,primary_topic,doi,cited_by_count,author_ids")
    .contains("author_ids", [id]).order("year", { ascending: false, nullsFirst: false }).order("paper_id").range(from, to));
}

export async function getPaper(id) {
  return fail(await supabase.from("papers").select("paper_id,title,year,publication_date,venue,primary_topic,doi,cited_by_count,author_ids,authorships,abstract").eq("paper_id", id).maybeSingle());
}

export async function getPapersByIds(ids) {
  if (!ids.length) return [];
  return fail(await supabase.from("papers").select("paper_id,title,year,venue,doi").in("paper_id", ids));
}

/** Most recent paper shared by two people; the evidence fallback for edges with no evidence_paper_ids. */
export async function getJointPaper(a, b) {
  const rows = fail(await supabase.from("papers").select("paper_id,title,year,venue,doi").contains("author_ids", [a, b]).order("year", { ascending: false, nullsFirst: false }).limit(1));
  return rows[0] || null;
}

/**
 * Rows from find_path: step 0 is the source, step n the node reached at hop n plus the edge that
 * reached it (via_type, joint_papers, last_joint_year, supervisor_id, source, probability,
 * evidence_paper_ids). Empty array = no route within max_hops.
 * Same depth as the pipeline (6 hops, one layer past the first meeting point, so a longer chain of
 * strong ties can beat a short weak one). A cold call can take ~10 s, which is why the authenticated
 * role's statement timeout is 30 s (database/supabase_users.sql).
 */
export async function findPath(source, target, exclude = []) {
  return fail(await supabase.rpc("find_path", { source, target, max_hops: 6, look_further: 1, exclude }));
}

export async function getProfile(userId) {
  return fail(await supabase.from("profiles").select("*").eq("user_id", userId).maybeSingle());
}

export async function upsertProfile(row) {
  return fail(await supabase.from("profiles").upsert(row).select().single());
}

/** Patch columns on an existing row (the /welcome chat writes `onboarding` after the row exists). */
export async function updateProfile(userId, patch) {
  return fail(await supabase.from("profiles").update(patch).eq("user_id", userId));
}

/** Shift+P on /welcome: drop the user's rows so the one-time setup can be run again. Auth user stays. */
export async function resetUser(userId) {
  fail(await supabase.from("saved").delete().eq("user_id", userId));
  fail(await supabase.from("profiles").delete().eq("user_id", userId));
}

export async function listSaved(userId) {
  return fail(await supabase.from("saved").select("kind,author_id,label,created_at").eq("user_id", userId).order("created_at", { ascending: false }));
}

export async function isSaved(userId, kind, authorId) {
  const rows = fail(await supabase.from("saved").select("author_id").match({ user_id: userId, kind, author_id: authorId }).limit(1));
  return rows.length > 0;
}

/** Returns the new saved state. */
export async function toggleSaved(userId, kind, authorId, label) {
  if (await isSaved(userId, kind, authorId)) {
    fail(await supabase.from("saved").delete().match({ user_id: userId, kind, author_id: authorId }));
    return false;
  }
  fail(await supabase.from("saved").insert({ user_id: userId, kind, author_id: authorId, label }));
  return true;
}
