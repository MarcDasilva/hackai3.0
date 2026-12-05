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
export function useSession(require) {
  const router = useRouter();
  const [state, setState] = useState({ session: undefined, profile: undefined });

  // A failed profile read resolves to null rather than hanging `loading` forever — the page then
  // treats the user as having no profile and /welcome lets them write one, which is the safe default.
  const load = useCallback(async session => {
    let profile = null;
    if (session) {
      try { profile = await getProfile(session.user.id); }
      catch (error) { console.error("profile load failed", error); }
    }
    setState({ session, profile });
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
    else if (require === "profile" && !state.profile) router.replace("/welcome");
  }, [loading, require, state, router]);

  const refreshProfile = useCallback(async () => {
    const { data } = await supabase.auth.getSession();
    await load(data.session);
  }, [load]);

  return { session: state.session, profile: state.profile, loading, refreshProfile };
}
