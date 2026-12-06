"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "../use-session";
import { getResearcher, listSaved } from "../atlas-data";
import { listProspects } from "../prospects/data";
import ResearcherSearch from "../researcher-search";
import RunHistory from "../run-history";
import { useRun } from "../runs";
import Orbit from "./orbit";

export default function Atlas() {
  const router = useRouter();
  // No `require`: the atlas is open to visitors (Marc, 2026-12-06). The search and any researcher page work without an
  // account; the orbit, run history and saved lists need a session, and the orbit needs a profile with an anchor.
  const { session, profile, loading, error } = useSession();
  const userId = session?.user.id;
  const { run, checkpoint } = useRun(session);
  useEffect(() => { if (run && run.checkpoint !== "atlas") checkpoint("atlas", "/atlas"); }, [run?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const anchorId = profile && !profile.author_id ? profile.anchor_author_id : null;
  const [anchorName, setAnchorName] = useState(null);
  const [saved, setSaved] = useState(null);
  const [savedError, setSavedError] = useState(null);

  useEffect(() => {
    if (!anchorId) return;
    let live = true;
    getResearcher(anchorId)
      .then(r => { if (live) setAnchorName(r?.name ?? null); })
      .catch(e => { if (live) setAnchorName(`your anchor (could not load: ${e.message})`); });
    return () => { live = false; };
  }, [anchorId]);

  useEffect(() => {
    if (!userId) return;
    let live = true;
    // Bookmarks and prospects are two tables; a failure in either shows in the same place.
    Promise.all([listSaved(userId), listProspects(userId)])
      .then(([rows, prospects]) => { if (live) setSaved(rows.filter(s => s.kind === "researcher").concat(prospects.map(p => ({ kind: "prospect", author_id: p.author_id, label: p.label })))); })
      .catch(e => { if (live) setSavedError(e.message); });
    return () => { live = false; };
  }, [userId]);

  if (loading) return <p className="atlas-wait" role="status">Loading the atlas…</p>;
  if (session && !profile && error) return <p className="atlas-wait" role="alert">Your atlas could not be loaded. <a href="/atlas">Try again</a>.</p>;

  const people = saved?.filter(s => s.kind === "researcher") ?? [];
  const prospects = saved?.filter(s => s.kind === "prospect") ?? [];
  const sourceId = profile ? profile.author_id || profile.anchor_author_id : null;

  return (
    <div className="atlas-page">
      <section className="atlas-search" aria-labelledby="atlas-search-title">
        <ResearcherSearch
          label={<span id="atlas-search-title">Who do you want to reach?</span>} labelAs="h1"
          placeholder="Search a researcher" onPick={r => router.push(`/r/${encodeURIComponent(r.author_id)}`)}
        />
        {anchorId && anchorName && <p className="atlas-via">via {anchorName}</p>}
        {session
          ? <RunHistory session={session} name={profile?.display_name} />
          : <p className="atlas-empty"><a href="/login">Log in</a> to see your own orbit, saved people and prospects. Searching needs no account.</p>}
        {session && !profile && <p className="atlas-empty"><a href="/welcome">Finish your profile</a> to see your orbit.</p>}
      </section>

      {sourceId && <Orbit sourceId={sourceId} profile={profile} />}

      {session && <section className="atlas-saved" aria-labelledby="atlas-saved-title">
        <h2 id="atlas-saved-title">Saved</h2>
        {savedError ? <p className="atlas-empty" role="status">{savedError}</p>
          : !saved ? <p className="atlas-empty" role="status">Loading…</p>
          : !saved.length ? <p className="atlas-empty">Open a researcher and save them to see them here.</p>
          : (
            <div className="atlas-saved-lists">
              <SavedList title="Saved people" rows={people} href={s => `/r/${encodeURIComponent(s.author_id)}`} />
              <SavedList title="Prospects" rows={prospects} href={s => `/r/${encodeURIComponent(s.author_id)}/path`} more={<a href="/prospects">All prospects and signals</a>} />
            </div>
          )}
      </section>}
    </div>
  );
}

function SavedList({ title, rows, href, more }) {
  return (
    <div>
      <h3>{title}</h3>
      {rows.length ? (
        <>
          <ul>{rows.map(s => <li key={s.author_id}><a href={href(s)}>{s.label}</a></li>)}</ul>
          {more && <p className="atlas-empty">{more}</p>}
        </>
      ) : <p className="atlas-empty">None yet.</p>}
    </div>
  );
}
