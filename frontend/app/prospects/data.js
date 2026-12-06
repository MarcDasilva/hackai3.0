import { supabase } from "../supabase";
import rules from "./signal-rules.json" with { type: "json" };

const fail = ({ data, error }) => { if (error) throw new Error(error.message); return data ?? []; };

export async function listProspects(userId) {
  return fail(await supabase.from("prospects").select("author_id,label,institution,origin,path_p,status,note,added_at,checked_at").eq("user_id", userId).order("added_at", { ascending: false }));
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
  return fail(await supabase.from("approach_rules").select("author_id,trigger,on_date,draft,created_at,fired_at,fired_reason,draft_subject,draft_body").eq("user_id", userId));
}

export async function armRule(userId, authorId, { trigger, on_date, draft }) {
  return fail(await supabase.from("approach_rules").upsert({ user_id: userId, author_id: authorId, trigger, on_date: on_date || null, draft, fired_at: null, fired_reason: null, draft_subject: null, draft_body: null }, { onConflict: "user_id,author_id" })
    .select("author_id,trigger,on_date,draft,created_at,fired_at,fired_reason,draft_subject,draft_body").single());
}

export async function clearRule(userId, authorId) {
  fail(await supabase.from("approach_rules").delete().match({ user_id: userId, author_id: authorId }));
}
