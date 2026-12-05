"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useSession, invalidateProfile } from "../use-session";
import { getResearcher, upsertProfile } from "../atlas-data";
import { Figure } from "../figure";
import { PERSONALITIES } from "../mii/personalities";
import ResearcherSearch from "../researcher-search";

const pickOf = r => r && { author_id: r.author_id, name: r.name, institution: r.institution };

export default function Welcome() {
  const router = useRouter();
  const edit = useSearchParams().get("edit") === "1";
  const { session, profile, loading, error } = useSession("session");
  const [name, setName] = useState("");
  const [self, setSelf] = useState(null);
  const [anchor, setAnchor] = useState(null);
  const [figure, setFigure] = useState("newcomer");
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);
  const filled = useRef(false);

  // A returning user has nothing to claim. ONLY ?edit=1 keeps them here — the dock thumbnail opens that.
  const leaving = !loading && profile && !edit;
  useEffect(() => { if (leaving) router.replace("/atlas"); }, [leaving, router]);

  // Prefill ONCE: a token refresh reloads the session and must not overwrite what the user has typed.
  useEffect(() => {
    if (loading || !session || leaving || filled.current || error) return;
    filled.current = true;
    if (!profile) {
      setName(session.user.email?.split("@")[0] || "");
      setReady(true);
      return;
    }
    setName(profile.display_name);
    setFigure(profile.figure || "newcomer");
    Promise.all([profile.author_id && getResearcher(profile.author_id), profile.anchor_author_id && getResearcher(profile.anchor_author_id)])
      .then(([s, a]) => { setSelf(pickOf(s)); setAnchor(pickOf(a)); })
      .catch(e => setStatus(e.message))
      .finally(() => setReady(true));
  }, [loading, session, profile, leaving, error]);

  const canContinue = Boolean(self || anchor) && name.trim() !== "" && !busy;

  async function submit(event) {
    event.preventDefault();
    if (!canContinue) return;
    setBusy(true);
    setStatus(null);
    try {
      // An anchor only matters when the user is NOT in the atlas; paths start from author_id when it is set.
      await upsertProfile({
        user_id: session.user.id, display_name: name.trim(),
        author_id: self?.author_id ?? null, anchor_author_id: self ? null : anchor?.author_id ?? null, figure,
      });
      invalidateProfile(); // /atlas must read the row just written, not the cached "no profile"
      router.push("/atlas");
    } catch (e) {
      setStatus(e.message);
      setBusy(false);
    }
  }

  if (error && !profile) return <p className="welcome-wait" role="alert">Your profile could not be loaded, so nothing is shown here to avoid overwriting it. <a href={edit ? "/welcome?edit=1" : "/welcome"}>Try again</a>.</p>;
  if (!ready) return <p className="welcome-wait" role="status">Loading…</p>;

  return (
    <form className="login-card welcome-card" onSubmit={submit} aria-labelledby="welcome-title">
      <h1 id="welcome-title">Welcome to Prospect</h1>
      <p className="introduction">Tell the atlas who you are.</p>

      <label>Your name <input name="display_name" autoComplete="name" required value={name} onChange={e => setName(e.target.value)} /></label>

      <ResearcherSearch label="Are you in the atlas?" placeholder="Search your name" picked={self} onPick={r => setSelf(pickOf(r))} onClear={() => setSelf(null)} />

      {!self && (
        <ResearcherSearch
          label="Who do you work with most?" placeholder="Search a name"
          hint="Pick your supervisor or the professor you publish with. Paths start from them."
          picked={anchor} onPick={r => setAnchor(pickOf(r))} onClear={() => setAnchor(null)}
        />
      )}

      <fieldset className="figure-picker">
        <legend>Pick your figure</legend>
        <div className="figure-grid">
          {PERSONALITIES.map((p, i) => (
            <label key={p.id} style={{ "--i": i }} title={p.name}>
              <input type="radio" name="figure" value={p.id} checked={figure === p.id} onChange={() => setFigure(p.id)} />
              <Figure id={p.id} size={48} />
              <span>{p.name.replace("The ", "")}</span>
            </label>
          ))}
        </div>
      </fieldset>

      {status && <p className="login-status" role="status">{status}</p>}
      <button type="submit" className="welcome-continue" disabled={!canContinue} aria-busy={busy}>Continue <span aria-hidden="true">→</span></button>
    </form>
  );
}
