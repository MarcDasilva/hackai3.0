"use client";

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { supabase } from "./supabase";
import { getProfile } from "./atlas-data";

/**
 * Session plus the user's `profiles` row. `loading` stays true until BOTH are known, so a page
 * NEVER redirects on a half-loaded state — the redirect effect runs only once loading is false.
 *   require: "session" sends a logged-out visitor to /login;
 *            "profile" also sends a user with no profiles row to /welcome.
 * Call refreshProfile() after writing the profiles row so the dock and pages pick it up.
 */
// ONE profile read per user per page load: the dock and the page each call useSession, and without this
// every mount fired its own query against the database that is already the bottleneck.
let profileCache = { userId: null, promise: null };
function readProfile(userId) {
  if (profileCache.userId !== userId || !profileCache.promise) {
    profileCache = { userId, promise: getProfile(userId).catch(error => { profileCache = { userId: null, promise: null }; throw error; }) };
  }
  return profileCache.promise;
}
export function invalidateProfile() { profileCache = { userId: null, promise: null }; }

export function useSession(require) {
  const router = useRouter();
  const [state, setState] = useState({ session: undefined, profile: undefined, error: null });

  // A failed profile read must NEVER look like "no profile": that would send a real user to /welcome,
  // where Continue overwrites their row. On failure keep the last known profile (the read reruns on
  // every auth event, including token refresh) and surface `error` for pages that want to say so.
  const load = useCallback(async session => {
    if (!session) return setState({ session, profile: null, error: null });
    try {
      const profile = await readProfile(session.user.id);
      setState({ session, profile, error: null });
    } catch (error) {
      console.error("profile load failed", error);
      setState(s => ({ session, profile: s.profile === undefined ? null : s.profile, error }));
      // First load failed: `profile` is null but `error` is set, so the redirect below is skipped.
    }
  }, []);

  useEffect(() => {
    supabase.auth.getSession().then(({ data }) => load(data.session));
    const { data: sub } = supabase.auth.onAuthStateChange((_event, session) => load(session));
    return () => sub.subscription.unsubscribe();
  }, [load]);

  const loading = state.session === undefined || state.profile === undefined;
  useEffect(() => {
    if (loading || !require) return;
    if (!state.session) router.replace("/login");
    else if (require === "profile" && !state.profile && !state.error) router.replace("/welcome");
  }, [loading, require, state, router]);

  const refreshProfile = useCallback(async () => {
    invalidateProfile();
    const { data } = await supabase.auth.getSession();
    await load(data.session);
  }, [load]);

  return { session: state.session, profile: state.profile, error: state.error, loading, refreshProfile };
}
