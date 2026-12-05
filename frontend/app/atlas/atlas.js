"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { useSession } from "../use-session";
import { getResearcher, listSaved } from "../atlas-data";
import ResearcherSearch from "../researcher-search";
import Orbit from "./orbit";

export default function Atlas() {
  const router = useRouter();
  const { session, profile, loading, error } = useSession("profile");
  const userId = session?.user.id;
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
    listSaved(userId).then(rows => { if (live) setSaved(rows); }).catch(e => { if (live) setSavedError(e.message); });
    return () => { live = false; };
  }, [userId]);

  // useSession is redirecting to /login or /welcome; render nothing user-specific until it settles.
  if (!loading && !profile && error) return <p className="atlas-wait" role="alert">Your atlas could not be loaded. <a href="/atlas">Try again</a>.</p>;
  if (loading || !profile) return <p className="atlas-wait" role="status">Loading your atlas…</p>;

  const people = saved?.filter(s => s.kind === "researcher") ?? [];
  const paths = saved?.filter(s => s.kind === "path") ?? [];

  return (
    <div className="atlas-page">
      <section className="atlas-search" aria-labelledby="atlas-search-title">
        <ResearcherSearch
          label={<span id="atlas-search-title">Who do you want to reach?</span>} labelAs="h1"
          placeholder="Search a researcher" onPick={r => router.push(`/r/${encodeURIComponent(r.author_id)}`)}
        />
        {anchorId && anchorName && <p className="atlas-via">via {anchorName}</p>}
      </section>

      <Orbit sourceId={profile.author_id || profile.anchor_author_id} profile={profile} />

      <section className="atlas-saved" aria-labelledby="atlas-saved-title">
        <h2 id="atlas-saved-title">Saved</h2>
        {savedError ? <p className="atlas-empty" role="status">{savedError}</p>
          : !saved ? <p className="atlas-empty" role="status">Loading…</p>
          : !saved.length ? <p className="atlas-empty">Open a researcher and save them to see them here.</p>
          : (
            <div className="atlas-saved-lists">
              <SavedList title="People" rows={people} href={s => `/r/${encodeURIComponent(s.author_id)}`} />
              <SavedList title="Paths" rows={paths} href={s => `/r/${encodeURIComponent(s.author_id)}/path`} />
            </div>
          )}
      </section>
    </div>
  );
}

function SavedList({ title, rows, href }) {
  return (
    <div>
      <h3>{title}</h3>
      {rows.length ? (
        <ul>{rows.map(s => <li key={s.author_id}><a href={href(s)}>{s.label}</a></li>)}</ul>
      ) : <p className="atlas-empty">None yet.</p>}
    </div>
  );
}
