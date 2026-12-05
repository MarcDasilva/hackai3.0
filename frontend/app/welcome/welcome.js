"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useSession, invalidateProfile } from "../use-session";
import { resetUser, updateProfile, upsertProfile } from "../atlas-data";
import { PERSONALITIES, randomFigureId, resolveFigure } from "../mii/personalities";
import GlassSurface from "../glass/GlassSurface";
import { ConnectorInput, ConnectorRing, connectGitHub, githubIdentity } from "./connectors";
import AvatarStage, { entranceFor } from "../avatar-stage";

// ponytail: the figure's lines are scripted; answers land in profiles.onboarding and nothing reads them yet.
const SCRIPT = (name, guide) => [
  { key: "field", line: `Hi ${name}. I'm ${guide}, your guide here. What's your research about, in a sentence?` },
  { key: "reach", line: "Who is someone you would love an introduction to?" },
  { key: "goal", line: "Last one. What do you hope Prospect helps you do?" },
];
// What the figure says once the questions are done, by candidate-profile state.
const CLOSING = { working: "Give me a moment. I'm reading what you gave me.", ready: "Here's how I'd describe you, and a few ideas.", error: "I couldn't read your papers this time, but your atlas is ready." };
const GLASS = { width: 280, height: "auto", borderRadius: 22, brightness: 70, opacity: 0.9, blur: 9, displace: 0.4, distortionScale: -110 };
// The arrow IS the glass: GlassSurface masks itself to this silhouette and bends light along its edge.
const arrowShape = dir => `data:image/svg+xml;utf8,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 80"><g${dir < 0 ? ' transform="translate(100 0) scale(-1 1)"' : ""} fill="none" stroke="#000" stroke-width="26" stroke-linecap="round" stroke-linejoin="round"><path d="M22 40H66M50 20l20 20-20 20"/></g></svg>`)}`;
const ARROW = { width: 68, height: 56, borderRadius: 0, borderWidth: 0.16, brightness: 72, opacity: 0.92, blur: 8, displace: 0.6, distortionScale: -150 };

// A card is a slab in perspective: it drifts on its own phase and tilts toward the cursor. The tilt lives on
// a wrapper so the glass element itself keeps a plain transform — GlassSurface reads its own box to trace.
function Card({ phase, enter = phase, children, ...rest }) {
  const el = useRef(null);
  useEffect(() => {
    const node = el.current;
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const move = e => {
      const r = node.getBoundingClientRect();
      const dx = (e.clientX - (r.left + r.width / 2)) / innerWidth, dy = (e.clientY - (r.top + r.height / 2)) / innerHeight;
      node.style.setProperty("--tilt-x", `${-dy * 14}deg`);
      node.style.setProperty("--tilt-y", `${dx * 14}deg`);
      node.style.setProperty("--sheen", `${50 + dx * 90}%`); // the highlight slides across the face as the card turns
    };
    window.addEventListener("pointermove", move, { passive: true });
    return () => window.removeEventListener("pointermove", move);
  }, []);
  return (
    <div className="welcome-enter" style={{ "--enter": enter }}><div className="welcome-float" style={{ "--phase": phase }}>
      <div ref={el} className="welcome-tilt">
        {/* A real slab: glass front, back face --depth behind it, four side faces rotated into the gap. */}
        <div className="welcome-slab">
          <GlassSurface {...GLASS} className="welcome-glass" {...rest}>{children}</GlassSurface>
          <i className="slab-sheen" aria-hidden="true" />
          <i className="slab-back" aria-hidden="true" />
          <i className="slab-edge slab-top" aria-hidden="true" /><i className="slab-edge slab-bottom" aria-hidden="true" />
          <i className="slab-edge slab-left" aria-hidden="true" /><i className="slab-edge slab-right" aria-hidden="true" />
        </div>
      </div>
    </div></div>
  );
}

function Drop({ title, hint, accept, files, onFiles }) {
  return (
    <label className="welcome-drop">
      <input type="file" accept={accept} multiple onChange={e => onFiles([...files, ...e.target.files])} />
      <strong>{title}</strong>
      <span>{hint}</span>
      {files.length > 0 && <ul>{files.map((f, i) => <li key={i}>{f.name}</li>)}</ul>}
    </label>
  );
}

export default function Welcome() {
  const router = useRouter();
  const query = useSearchParams();
  const edit = query.get("edit") === "1";
  const preview = query.get("preview") === "1"; // ponytail: lets the page render without a session for design review; Continue stays disabled
  const { session, profile, loading, error } = useSession(preview ? undefined : "session");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  // Where they work and what they care about: written to the profile row and handed to the candidate step as context.
  const [work, setWork] = useState({ institution: "", department: "", career_stage: "", city: "", interests: "" });
  const setW = k => e => setWork(w => ({ ...w, [k]: e.target.value }));
  const [resume, setResume] = useState([]);
  const [figure, setFigure] = useState("newcomer");
  // Arrow history: next past the end makes a NEW random figure; prev walks back through the ones seen.
  const [history, setHistory] = useState(["newcomer"]);
  const [pos, setPos] = useState(0);
  const [mood, setMood] = useState("idle"); // the figure greets a pick and listens while the name is typed
  const [turn, setTurn] = useState(0); // which way the figure arrives from after an arrow press
  const [ready, setReady] = useState(preview);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState(null);
  // ponytail: uploads and links live in memory only — there is no storage bucket or profile column for them yet.
  const [photos, setPhotos] = useState([]);
  const [papers, setPapers] = useState([]);
  const [links, setLinks] = useState({}); // connector id -> url or handle, see connectors.js
  const [openConnector, setOpenConnector] = useState(null);
  const [githubToken, setGithubToken] = useState(null); // provider token from the GitHub link, for the profile build
  // After Continue the profile row exists and the figure takes over. ?preview=1&chat=1 opens straight here without a session.
  const [chatting, setChatting] = useState(preview && query.get("chat") === "1");
  const [answers, setAnswers] = useState({});
  const [candidate, setCandidate] = useState({ status: "idle" }); // idle | working | ready | error
  const [draft, setDraft] = useState("");
  const filled = useRef(false);

  // A returning user has nothing to claim. ONLY ?edit=1 keeps them here — the dock thumbnail opens that.
  const leaving = !loading && profile && !edit && !preview && !chatting;
  useEffect(() => { if (leaving) router.replace("/atlas"); }, [leaving, router]);

  // Prefill ONCE: a token refresh reloads the session and must not overwrite what the user has typed.
  useEffect(() => {
    if (preview || loading || !session || leaving || filled.current || error) return;
    filled.current = true;
    setEmail(profile?.email || session.user.email || "");
    if (profile) setWork(w => Object.fromEntries(Object.keys(w).map(k => [k, profile[k] || ""])));
    if (!profile) {
      setName(session.user.user_metadata?.full_name || session.user.email?.split("@")[0] || "");
      setReady(true);
      return;
    }
    setName(profile.display_name);
    setFigure(profile.figure || "newcomer"); setHistory([profile.figure || "newcomer"]); setPos(0);
    setReady(true);
  }, [preview, loading, session, profile, leaving, error]);

  useEffect(() => { if (mood !== "happy") return; const id = setTimeout(() => setMood("idle"), 2400); return () => clearTimeout(id); }, [mood]);

  const canContinue = name.trim() !== "" && /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim()) && !busy && !preview;

  async function submit(event) {
    event.preventDefault();
    if (!canContinue) return;
    setBusy(true);
    setStatus(null);
    try {
      // Nobody is asked whether they are in the atlas: the candidate step matches them to an author by chance
      // (ORCID, name) and writes author_id then. Requires the profiles check constraint to be dropped — see supabase_users.sql.
      await upsertProfile({ user_id: session.user.id, display_name: name.trim(), email: email.trim(), figure, ...Object.fromEntries(Object.entries(work).map(([k, v]) => [k, v.trim() || null])) });
      setBusy(false);
      setChatting(true); // the profile cache is refreshed when the chat hands over to /atlas, not before
    } catch (e) {
      setStatus(e.message);
      setBusy(false);
    }
  }

  const script = SCRIPT(name.trim() || "there", resolveFigure(figure).name);
  const step = script.findIndex(q => !(q.key in answers));
  const done = step === -1;

  async function answer(event) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || done) return;
    const next = { ...answers, [script[step].key]: text };
    setAnswers(next);
    setDraft("");
    if (!session) return; // preview: answers stay on screen only
    try { await updateProfile(session.user.id, { onboarding: next }); } catch (e) { setStatus(e.message); }
  }

  // The third answer is in: build the candidate profile from uploads, links, the matched author and the
  // answers, then keep it on the profile row. Runs ONCE; a failure still lets the user through.
  useEffect(() => {
    if (!chatting || !done || candidate.status !== "idle") return;
    setCandidate({ status: "working" });
    const body = new FormData();
    body.set("name", name.trim()); body.set("answers", JSON.stringify(answers)); body.set("work", JSON.stringify(work));
    for (const [k, v] of Object.entries(links)) if (v) body.set(k, v);
    if (githubToken) body.set("github_token", githubToken);
    for (const f of papers) body.append("papers", f);
    for (const f of resume) body.append("resume", f);
    fetch("/api/candidate", { method: "POST", body })
      .then(async res => { const json = await res.json(); if (!res.ok) throw new Error(json.error || res.statusText); return json; })
      .then(async ({ candidate: data, sources }) => {
        setCandidate({ status: "ready", data, sources });
        if (!session) return;
        await updateProfile(session.user.id, { candidate: data }).catch(e => setStatus(e.message));
        // The by-chance atlas match: only if OpenAlex named an author we already hold (the FK rejects anyone else).
        if (data.author_id) await updateProfile(session.user.id, { author_id: data.author_id }).catch(() => {});
      })
      .catch(e => setCandidate({ status: "error", error: e.message }));
  }, [chatting, done, candidate.status, name, answers, work, links, papers, resume, session, githubToken]);

  // Connecting GitHub leaves the page for GitHub and comes back. Text state survives in sessionStorage; chosen
  // files cannot be stored, so papers, resume and photos have to be picked again after connecting.
  const STASH = "welcome-draft";
  async function connect(id) {
    if (id !== "github" || !session) return setOpenConnector(id); // other tiles, preview or logged out: type it
    sessionStorage.setItem(STASH, JSON.stringify({ name, email, work, figure, links }));
    const error = await connectGitHub(edit ? "/welcome?edit=1&connected=github" : "/welcome?connected=github"); // keep edit mode, or the return bounces to /atlas
    if (error) { sessionStorage.removeItem(STASH); setStatus(`GitHub connect failed: ${error.message}`); setOpenConnector("github"); }
  }
  useEffect(() => {
    if (query.get("connected") !== "github" || !session) return;
    const stash = sessionStorage.getItem(STASH);
    if (stash) {
      try { const d = JSON.parse(stash); setName(d.name || ""); setEmail(d.email || ""); if (d.work) setWork(d.work); setFigure(d.figure || "newcomer"); setLinks(d.links || {}); } catch {}
      sessionStorage.removeItem(STASH);
      filled.current = true; // the stash is newer than any prefill, which would otherwise overwrite it
      setReady(true); // and the prefill is what normally flips this
    }
    const gh = githubIdentity(session);
    if (gh?.handle) { setLinks(l => ({ ...l, github: `github.com/${gh.handle}` })); setGithubToken(gh.token); setStatus(`Connected GitHub as ${gh.handle}.`); }
    else { setStatus(`GitHub connect failed: ${query.get("error_description") || query.get("error") || "no GitHub identity came back"}.`); setOpenConnector("github"); }
    router.replace(edit ? "/welcome?edit=1" : "/welcome"); // drop ?connected= so a reload does not replay this
  }, [query, session, router]);

  function openAtlas() {
    invalidateProfile(); // /atlas must read the row written at Continue, not the cached "no profile"
    router.push("/atlas");
  }

  // Shift+P anywhere outside a text field wipes this user's rows and restarts the setup, so the
  // one-time screen can be run again and again while it is being designed.
  useEffect(() => {
    if (!session) return;
    const onKey = async e => {
      if (!(e.shiftKey && e.key === "P") || /^(INPUT|TEXTAREA)$/.test(e.target.tagName)) return;
      e.preventDefault();
      try { await resetUser(session.user.id); invalidateProfile(); window.location.assign("/welcome"); } catch (err) { setStatus(err.message); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [session]);

  if (error && !profile) return <p className="welcome-wait" role="alert">Your profile could not be loaded, so nothing is shown here to avoid overwriting it. <a href={edit ? "/welcome?edit=1" : "/welcome"}>Try again</a>.</p>;
  if (!ready) return <p className="welcome-wait" role="status">Loading…</p>;

  const person = resolveFigure(figure);
  const step2 = dir => {
    const at = pos + dir, known = at >= 0 && at < history.length;
    const id = known ? history[at] : randomFigureId();
    if (!known) { const next = dir > 0 ? [...history, id] : [id, ...history]; setHistory(next); setPos(dir > 0 ? next.length - 1 : 0); } else setPos(at);
    setTurn(dir); setMood(entranceFor(id)); setFigure(id);
  };
  const arrowKeys = e => { if (e.key === "ArrowLeft") { e.preventDefault(); step2(-1); } if (e.key === "ArrowRight") { e.preventDefault(); step2(1); } };
  return (
    <form className={chatting ? "welcome-scene welcome-scene--chat" : "welcome-scene"} onSubmit={chatting ? answer : submit} aria-labelledby="welcome-title">
      {!chatting && <div className="welcome-side">
        <Card phase={0} enter={2}>
          <h2>About you</h2>
          <label className="welcome-field">Your name<input name="display_name" autoComplete="name" required value={name} onChange={e => setName(e.target.value)} onFocus={() => setMood("listening")} onBlur={() => setMood("idle")} /></label>
          <label className="welcome-field">Email<input type="email" name="email" autoComplete="email" required value={email} onChange={e => setEmail(e.target.value)} onFocus={() => setMood("listening")} onBlur={() => setMood("idle")} /></label>
        </Card>
        <Card phase={2} enter={3}>
          <Drop title="Resume or CV" hint="One PDF or Word file. We read education, positions and skills." accept=".pdf,.doc,.docx" files={resume} onFiles={files => setResume(files.slice(-1))} />
        </Card>
        <Card phase={4} enter={4}>
          <Drop title="Papers" hint="PDFs or a BibTeX file. We read titles and co-authors." accept=".pdf,.bib,.txt" files={papers} onFiles={setPapers} />
        </Card>
        <Card phase={3} enter={5}>
          <h2>Interests</h2>
          <label className="welcome-field"><span className="visually-hidden">Research interests</span>
            <textarea name="interests" rows={3} placeholder="Three to five topics, in your own words" value={work.interests} onChange={setW("interests")} onFocus={() => setMood("listening")} onBlur={() => setMood("idle")} /></label>
        </Card>
      </div>}

      <div className="welcome-center">
        <h1 id="welcome-title">{chatting ? `Hello, ${name.trim()}` : edit ? "Your figure" : "Welcome"}</h1>
        <div className="welcome-picker" role="group" aria-label="Pick your figure" onKeyDown={arrowKeys}>
          {!chatting && <span className="welcome-enter" style={{ "--enter": 0 }}><GlassSurface {...ARROW} shape={arrowShape(-1)} className="welcome-arrow welcome-arrow--prev"><button type="button" aria-label="Previous figure" onClick={() => step2(-1)} /></GlassSurface></span>}
          <div className="welcome-avatar">
            <AvatarStage figure={figure} state={mood} turn={turn} far={chatting} say={chatting ? (done ? CLOSING[candidate.status === "idle" ? "working" : candidate.status] : script[step].line) : null} />
          </div>
          {!chatting && <span className="welcome-enter" style={{ "--enter": 1 }}><GlassSurface {...ARROW} shape={arrowShape(1)} className="welcome-arrow welcome-arrow--next"><button type="button" aria-label="Next figure" onClick={() => step2(1)} /></GlassSurface></span>}
        </div>
        {chatting ? (
          <GlassSurface {...GLASS} width={420} className="welcome-chat">
            {done ? (<>
              {candidate.status === "ready" && <CandidateCard data={candidate.data} sources={candidate.sources} />}
              {candidate.status === "error" && <p className="candidate-note" role="alert">Profile not built: {candidate.error}</p>}
              {candidate.status === "ready" || candidate.status === "error"
                ? <button type="button" className="welcome-continue" onClick={openAtlas}>Open my atlas <span aria-hidden="true">→</span></button>
                : <p className="candidate-note" role="status" aria-busy="true">Reading your papers and links…</p>}
            </>) : (<>
              {/* ponytail: attach, model and voice are dressing for now — real buttons that do nothing, so the box reads as a chat. */}
              <div className="composer-bar">
                <button type="button" className="composer-icon" aria-label="Attach files" title="Attach files">
                  <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 4v12M4 10h12" /></svg>
                </button>
                <button type="button" className="composer-model" aria-haspopup="listbox" title="Model">
                  {person.name} <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M6 8l4 4 4-4" /></svg>
                </button>
                <button type="button" className="composer-icon" aria-label="Voice input" title="Voice input">
                  <svg viewBox="0 0 20 20" aria-hidden="true"><rect x="7" y="3" width="6" height="10" rx="3" /><path d="M4.5 10a5.5 5.5 0 0 0 11 0M10 15.5V18" /></svg>
                </button>
                <button type="submit" className="composer-send" disabled={!draft.trim()} aria-label="Send">
                  <svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 16V4M5 9l5-5 5 5" /></svg>
                </button>
              </div>
              {/* Enter sends, Shift+Enter breaks a line, as in any chat composer. */}
              <textarea name="reply" rows={1} autoFocus placeholder="Type your answer" value={draft} aria-label="Your answer"
                onChange={e => setDraft(e.target.value)}
                onKeyDown={e => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); e.currentTarget.form.requestSubmit(); } }} />
            </>)}
            {status && <p className="login-status" role="status">{status}</p>}
          </GlassSurface>
        ) : (<>
        <input type="hidden" name="figure" value={figure} />
        <ConnectorInput links={links} open={openConnector} onChange={setLinks} onClose={() => setOpenConnector(null)} />
        {status && <p className="login-status" role="status">{status}</p>}
        <button type="submit" className="welcome-continue" style={{ "--enter": 8 }} disabled={!canContinue} aria-busy={busy}>Continue <span aria-hidden="true">→</span></button>
        </>)}
      </div>

      {!chatting && <div className="welcome-side">
        <Card phase={1} enter={6}>
          <h2>Where you work</h2>
          <label className="welcome-field">Institution<input name="institution" autoComplete="organization" value={work.institution} onChange={setW("institution")} /></label>
          <label className="welcome-field">Department<input name="department" value={work.department} onChange={setW("department")} /></label>
          <div className="welcome-row">
            <label className="welcome-field">Career stage
              <select name="career_stage" value={work.career_stage} onChange={setW("career_stage")}>
                <option value="">Choose</option>
                {["Undergraduate", "Master's student", "PhD student", "Postdoc", "Research scientist", "Assistant professor", "Associate professor", "Professor", "Industry researcher", "Independent"].map(s => <option key={s}>{s}</option>)}
              </select>
            </label>
            <label className="welcome-field">City<input name="city" autoComplete="address-level2" placeholder="Toronto" value={work.city} onChange={setW("city")} /></label>
          </div>
        </Card>
        <Card phase={5} enter={7}>
          <Drop title="A photo" hint="Optional. We suggest the figure that matches it; the photo is never shown." accept="image/*" files={photos} onFiles={setPhotos} />
        </Card>
        <ConnectorRing Slab={Card} links={links} open={openConnector} onOpen={setOpenConnector} onConnect={connect} />
      </div>}
    </form>
  );
}

/** The candidate profile, laid out like the researcher card so the two read as one kind of thing. */
function CandidateCard({ data, sources }) {
  const row = (label, value) => value ? <div className="candidate-row"><dt>{label}</dt><dd>{value}</dd></div> : null;
  return (
    <section className="candidate" aria-label="Your candidate profile">
      {data.summary && <p className="candidate-summary">{data.summary}</p>}
      <dl>
        {row("Field", [data.field, data.subfield].filter(Boolean).join(" · "))}
        {row("Education", data.education?.length > 0 && data.education.map((e, i) => <span key={i}>{[e.degree, e.field].filter(Boolean).join(" in ")}{e.institution && `, ${e.institution}`}{e.year && ` (${e.year})`}</span>))}
        {row("Institution", [data.institutions?.current, ...(data.institutions?.past || []).map(p => `${p.name}${p.years ? ` ${p.years}` : ""}`)].filter(Boolean).join(" · "))}
        {row("Topics", data.topics?.join(", "))}
        {row("Skills", data.skills?.join(", "))}
        {row("Methods", data.methods?.join(", "))}
        {row("Venues", data.venues?.join(", "))}
        {row("Works", data.works?.length > 0 && `${data.works.length} recent, latest "${data.works[0].title}" (${data.works[0].year})`)}
      </dl>
      {data.suggestions?.length > 0 && (
        <ol className="candidate-ideas">{data.suggestions.map((s, i) => <li key={i}><strong>{s.title}</strong> {s.why}</li>)}</ol>
      )}
      <p className="candidate-source">{sources?.openalex ? "From your OpenAlex record" : "From your documents"}{sources?.model ? ", read by Claude." : ". Set ANTHROPIC_API_KEY for the CV reading and suggestions."}</p>
    </section>
  );
}
