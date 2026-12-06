import { supabase } from "../supabase";
import rules from "./signal-rules.json" with { type: "json" };

const fail = ({ data, error }) => { if (error) throw new Error(error.message); return data ?? []; };

export async function listProspects(userId) {
  return fail(await supabase.from("prospects").select("author_id,label,institution,origin,path_p,status,note,added_at,checked_at,action,forecast,irl").eq("user_id", userId).order("added_at", { ascending: false }));
}

export async function listSignals(userId) {
  return fail(await supabase.from("signals").select("author_id,kind,key,happened_on,title,detail,source_url,inferred,weight").eq("user_id", userId));
}

export async function setStatus(userId, authorId, status) {
  fail(await supabase.from("prospects").update({ status }).match({ user_id: userId, author_id: authorId }));
}

export async function isProspect(userId, authorId) {
  return fail(await supabase.from("prospects").select("author_id").match({ user_id: userId, author_id: authorId }).limit(1)).length > 0;
}

/**
 * A prospect the user adds by hand: the row, then the graph signals at once so the card has reasons before
 * the next pipeline run. Web kinds (openings, talks) are the pipeline's to write — the signals policy refuses
 * them from the browser — so they arrive on the next `prospect.py` run.
 */
export async function addProspect(userId, { author_id, label, institution }) {
  fail(await supabase.from("prospects").upsert({ user_id: userId, author_id, label, institution: institution || null, origin: "user" }, { onConflict: "user_id,author_id", ignoreDuplicates: true }));
  const rows = fail(await supabase.rpc("prospect_graph_signals", { target: author_id, me: userId }));
  const weighted = rows.map(r => ({ ...r, user_id: userId, author_id,
    weight: r.kind === "new_paper" && r.title.startsWith("New preprint") ? rules.weights.new_preprint : rules.weights[r.kind] }));
  if (weighted.length) fail(await supabase.from("signals").upsert(weighted, { onConflict: "user_id,author_id,kind,key" }));
  return weighted.length;
}

export async function removeProspect(userId, authorId) {
  fail(await supabase.from("signals").delete().match({ user_id: userId, author_id: authorId }));
  fail(await supabase.from("prospects").delete().match({ user_id: userId, author_id: authorId }));
}

export async function listAttending(userId) {
  return fail(await supabase.from("attending").select("id,title,starts_on,ends_on,city,venue_hint").eq("user_id", userId).order("starts_on"));
}

export async function addAttending(userId, row) {
  return fail(await supabase.from("attending").insert({ user_id: userId, ...row }).select("id,title,starts_on,ends_on,city,venue_hint").single());
}

export async function removeAttending(id) {
  fail(await supabase.from("attending").delete().eq("id", id));
}

/** The one automation per prospect (approach_rules). The browser arms and clears it; the pipeline fires it. */
export async function listRules(userId) {
  return fail(await supabase.from("approach_rules").select("author_id,trigger,on_date,draft,triggers,created_at,fired_at,fired_reason,draft_subject,draft_body").eq("user_id", userId));
}

export async function armRule(userId, authorId, { trigger, on_date, draft, triggers = null }) {
  // triggers: the watch sentence ({odds, travel, interest, draft, hop}); `trigger` stays set so older readers see a rule.
  return fail(await supabase.from("approach_rules").upsert({ user_id: userId, author_id: authorId, trigger, on_date: on_date || null, draft, triggers, fired_at: null, fired_reason: null, draft_subject: null, draft_body: null }, { onConflict: "user_id,author_id" })
    .select("author_id,trigger,on_date,draft,triggers,created_at,fired_at,fired_reason,draft_subject,draft_body").single());
}

export async function clearRule(userId, authorId) {
  fail(await supabase.from("approach_rules").delete().match({ user_id: userId, author_id: authorId }));
}

/**
 * The face service (backend/faces/web.py): the user's own face once, then group photos. Both take the Supabase
 * session so the service can write under the user. Local by default; set NEXT_PUBLIC_FACES_URL when deployed.
 */
const FACES = process.env.NEXT_PUBLIC_FACES_URL || "http://localhost:8001";

async function postPhoto(path, file) {
  const { data: { session } } = await supabase.auth.getSession();
  const body = new FormData();
  body.append("file", file);
  const res = await fetch(`${FACES}${path}`, { method: "POST", body, headers: { authorization: `Bearer ${session?.access_token || ""}` } });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(json.detail || res.statusText);
  return json;
}

export const enrollSelf = file => postPhoto("/self", file);
export const uploadGroupPhoto = file => postPhoto("/photos", file);

/** true, false, or null when the row cannot be read (RLS may hide it): then the service's own 409 decides. */
export async function hasSelfFace(userId) {
  const { data, error } = await supabase.from("user_faces").select("user_id").eq("user_id", userId).limit(1);
  if (error) return null;
  return (data || []).length > 0;
}
