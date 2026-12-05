"use client";

import { useCallback, useEffect, useState } from "react";
import { supabase } from "./supabase";

/**
 * A run is one pass through Prospect by one user, versioned by their name: marc-da-silva-v1, -v2, …
 * Every page that matters calls checkpoint(); the run remembers the LAST checkpoint and the route to
 * resume at, plus a state blob that each checkpoint merges into. Checkpoints, in the order a run meets them:
 *   welcome     /welcome            the form; state.form holds the draft so a reload keeps what was typed
 *   chat        /welcome?stage=chat the figure's three questions; state.answers
 *   candidate   /welcome?stage=chat the candidate profile is built; state.candidate
 *   matches     /matches            the five best matches, where prospecting is set up
 *   atlas       /atlas              the atlas opened
 *   researcher  /r/<id>             a researcher was viewed; state.visited (last 20)
 *   path        /r/<id>/path        a path was viewed; state.paths (last 20)
 *   prospects   /prospects          the prospects list
 * "Current" is the run with the latest resumed_at; resuming an old one just bumps that.
 */
export const CHECKPOINTS = ["welcome", "chat", "candidate", "matches", "atlas", "researcher", "path", "prospects"];

export const slug = name => (name || "user").toLowerCase().normalize("NFKD").replace(/\p{M}/gu, "").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "user";
const fail = ({ data, error }) => { if (error) throw error; return data; };

export async function listRuns(userId) {
  return fail(await supabase.from("runs").select("*").eq("user_id", userId).order("version", { ascending: false }));
}
export async function currentRun(userId) {
  const rows = fail(await supabase.from("runs").select("*").eq("user_id", userId).order("resumed_at", { ascending: false }).limit(1));
  return rows[0] ?? null;
}
/** New version for this user, labelled from their display name at the time. */
export async function startRun(userId, name) {
  const rows = fail(await supabase.from("runs").select("version").eq("user_id", userId).order("version", { ascending: false }).limit(1));
  const version = (rows[0]?.version ?? 0) + 1;
  return fail(await supabase.from("runs").insert({ user_id: userId, version, label: `${slug(name)}-v${version}`, checkpoint: "welcome", route: "/welcome" }).select().single());
}
export async function resumeRun(run) {
  return fail(await supabase.from("runs").update({ resumed_at: new Date().toISOString() }).eq("id", run.id).select().single());
}
/** Record a checkpoint. `patch` merges into state; array fields are replaced, so callers pass the whole list. */
export async function saveCheckpoint(run, checkpoint, route, patch = {}) {
  const state = { ...(run.state || {}), ...patch };
  return fail(await supabase.from("runs").update({ checkpoint, route, state, updated_at: new Date().toISOString() }).eq("id", run.id).select().single());
}

// ONE run read per user per page load, shared by the dock, the hero button and the page (same idea as profileCache).
let cache = { userId: null, promise: null };
const read = userId => (cache.userId === userId && cache.promise) ? cache.promise : (cache = { userId, promise: Promise.all([currentRun(userId), listRuns(userId)]) }).promise;
export const invalidateRuns = () => { cache = { userId: null, promise: null }; };

/**
 * The user's current run and history. `ensure` creates v1 when a logged-in user has no run yet (the welcome page
 * passes it; read-only pages do not, so a stale tab never spawns runs). checkpoint() is a no-op without a run.
 */
export function useRun(session, { ensure = false, name } = {}) {
  const userId = session?.user?.id;
  const [data, setData] = useState({ run: null, runs: [], loading: true });

  const refresh = useCallback(async () => {
    if (!userId) return setData({ run: null, runs: [], loading: false });
    let [run, runs] = await read(userId);
    if (!run && ensure) { run = await startRun(userId, name); runs = [run]; invalidateRuns(); }
    setData({ run, runs, loading: false });
  }, [userId, ensure, name]);
  useEffect(() => { refresh().catch(e => { console.error("runs", e); setData(d => ({ ...d, loading: false })); }); }, [refresh]);

  const checkpoint = useCallback(async (cp, route, patch) => {
    if (!data.run) return null;
    const run = await saveCheckpoint(data.run, cp, route, patch);
    invalidateRuns();
    setData(d => ({ ...d, run, runs: d.runs.map(r => r.id === run.id ? run : r) }));
    return run;
  }, [data.run]);
  const start = useCallback(async displayName => {
    const run = await startRun(userId, displayName ?? name);
    invalidateRuns();
    setData(d => ({ run, runs: [run, ...d.runs], loading: false }));
    return run;
  }, [userId, name]);
  const resume = useCallback(async run => {
    const next = await resumeRun(run);
    invalidateRuns();
    setData(d => ({ ...d, run: next, runs: d.runs.map(r => r.id === next.id ? next : r) }));
    return next;
  }, []);

  return { ...data, checkpoint, start, resume, refresh };
}

/** Route a run resumes at. Older rows may predate `route`; fall back by checkpoint. */
export const routeFor = run => run?.route || ({ chat: "/welcome?stage=chat", candidate: "/welcome?stage=chat", matches: "/matches", atlas: "/atlas", prospects: "/prospects" }[run?.checkpoint] ?? "/welcome");
