"use client";

import { useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "../use-session";
import { startRun, invalidateRuns } from "../runs";

/**
 * /new: a fresh run from the top. Same action as "Start a new run" in the run history, as a URL, so the
 * platform can be restarted from the address bar during a demo. Logged out goes to /login as usual.
 */
export default function NewRun() {
  const router = useRouter();
  const { session, profile, loading } = useSession("session");
  const once = useRef(false); // StrictMode mounts twice; ONE run per visit.
  useEffect(() => {
    if (loading || !session || once.current) return;
    once.current = true;
    const name = profile?.display_name || session.user.user_metadata?.full_name || session.user.email;
    startRun(session.user.id, name).catch(e => console.error("new run", e))
      .finally(() => { invalidateRuns(); router.replace("/welcome?edit=1"); });
  }, [loading, session, profile, router]);
  return <main className="shell"><p className="welcome-wait" role="status">Starting over…</p></main>;
}
