"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import GlassSurface from "./glass/GlassSurface";
import RunHistory from "./run-history";
import { routeFor, useRun } from "./runs";
import { supabase } from "./supabase";
import { useSession } from "./use-session";

// Hero sign-in. Supabase owns the OAuth hop (its /auth/v1/authorize endpoint sends the user on to Google),
// so the Google provider MUST be enabled in the Supabase dashboard and the site origin listed under
// redirect URLs — otherwise Supabase bounces back with "provider is not enabled" or to its default site URL.
/** Starts the Google hop; resolves with the error (if any) instead of throwing so callers pick their own fallback. */
export async function signInWithGoogle() {
  const { error } = await supabase.auth.signInWithOAuth({
    provider: "google",
    // /atlas sends a user with no profiles row on to /welcome, same as the password form does.
    options: { redirectTo: `${window.location.origin}/atlas` },
  });
  return error;
}

export default function GoogleLogin() {
  const router = useRouter();
  const { session, profile } = useSession();
  const { run } = useRun(session);
  const [failed, setFailed] = useState(false);
  // Right-click on the Google pill toggles the run history; it is hidden otherwise so the hero stays one button.
  const [history, setHistory] = useState(false);

  // Logged out: the Google hop. Logged in: the SAME pill continues the current run at its last checkpoint
  // (a user with no run yet goes to /welcome, which starts v1). The history list appears beneath on right-click.
  async function act() {
    if (session) return router.push(routeFor(run));
    if (await signInWithGoogle()) setFailed(true);
  }

  return (<>
    <GlassSurface width="fit-content" height={56} borderRadius={28} brightness={70} opacity={0.9} blur={9} displace={0.4} distortionScale={-110} className="google-login">
      <button type="button" onClick={act} onContextMenu={e => { e.preventDefault(); setHistory(h => !h); }} title={session ? "Right-click for run history" : undefined}>
        <svg viewBox="0 0 48 48" width="24" height="24" aria-hidden="true">
          <path fill="#EA4335" d="M24 9.5c3.5 0 6.7 1.2 9.2 3.6l6.9-6.9C35.9 2.4 30.3 0 24 0 14.6 0 6.5 5.4 2.6 13.2l8 6.2C12.5 13.6 17.8 9.5 24 9.5z"/>
          <path fill="#4285F4" d="M46.5 24.5c0-1.6-.1-3.1-.4-4.5H24v9h12.7c-.6 3-2.3 5.5-4.8 7.2l7.6 5.9c4.5-4.1 7-10.2 7-17.6z"/>
          <path fill="#FBBC05" d="M10.6 28.6A14.5 14.5 0 0 1 9.5 24c0-1.6.3-3.1.8-4.6l-8-6.2A24 24 0 0 0 0 24c0 3.9.9 7.5 2.6 10.8l8-6.2z"/>
          <path fill="#34A853" d="M24 48c6.3 0 11.7-2.1 15.5-5.7l-7.6-5.9c-2.1 1.4-4.8 2.3-7.9 2.3-6.2 0-11.5-4.1-13.4-9.9l-8 6.2C6.5 42.6 14.6 48 24 48z"/>
        </svg>
        <span>{session ? (run ? `Continue ${run.label}` : "Continue") : failed ? "Retry log in" : "Log in"}</span>
      </button>
    </GlassSurface>
    {history && <RunHistory session={session} name={profile?.display_name} expanded />}
  </>);
}
