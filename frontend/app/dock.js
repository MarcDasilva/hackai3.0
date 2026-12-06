"use client";

import { useState } from "react";
import Brand from "./brand";
import GlassSurface from "./glass/GlassSurface";
import { signInWithGoogle } from "./google-login";
import { supabase } from "./supabase";
import { useSession } from "./use-session";

// Sticky glass dock shared by every page that has a masthead. Height is fixed at
// 56px so .atlas can keep --mast-height in sync — change BOTH or the hero loses its fit.
export default function Dock() {
  // No `require`: the dock NEVER redirects. Until the session is known (and always during SSR of the
  // static landing page) it renders the logged-out links, then swaps once the browser client answers.
  const { session, profile } = useSession();
  const [logOutFailed, setLogOutFailed] = useState(false);

  async function logOut() {
    const { error } = await supabase.auth.signOut();
    // On failure supabase-js keeps the local session, so reloading would just show the logged-in dock again.
    if (error) return setLogOutFailed(true);
    // A full load, NOT router.push: signing out makes the current page's useSession("profile")
    // router.replace("/login"), and a soft push to "/" loses that race.
    window.location.assign("/");
  }

  return (
    <header className="masthead">
      <GlassSurface width="fit-content" height={56} borderRadius={31} brightness={70} opacity={0.9} blur={9} displace={0.4} distortionScale={-110} className="dock">
        <Brand />
        <nav aria-label="Main navigation">
          {session ? (
            <>
              <a href="/atlas">Atlas</a>
              <a href="/graph">Graph</a>
              <a href="/prospects">Prospects</a>
              <a href="/mii">Figures</a>
              {/* Logged in ONLY: a fresh form that carries over the account's name and email and nothing else saved. */}
              <a href="/welcome?new=1">New profile</a>
              <button type="button" className="dock-logout" onClick={logOut}>{logOutFailed ? "Log out failed, retry" : "Log out"}</button>
            </>
          ) : (
            <>
              {/* Atlas and Graph show logged out too; /atlas itself still sends a visitor to log in first. */}
              <a href="/atlas">Atlas</a>
              <a href="/graph">Graph</a>
              <a href="/#features">Features</a>
              <a className="external" href="https://github.com/MarcDasilva/hackai3.0">GitHub <span aria-hidden="true">↗</span></a>
              {/* Same Google hop as the hero button. The href stays as the no-JS and OAuth-failure fallback: the password page. */}
              <a className="login" href="/login" onClick={async e => { e.preventDefault(); if (await signInWithGoogle()) window.location.assign("/login"); }}>Log in</a>
            </>
          )}
        </nav>
      </GlassSurface>
    </header>
  );
}
