"use client";

import { supabase } from "../supabase";
import { siArxiv, siGithub, siGooglescholar, siHuggingface, siOrcid, siResearchgate, siSemanticscholar } from "simple-icons";

// Brand marks from simple-icons where it has them. LinkedIn is drawn here: simple-icons dropped it at the
// company's request. `reads` says whether the candidate route
// can pull data from it TODAY (api/candidate/route.js); the rest are stored on the profile for later.
const brand = (icon, placeholder, extra = {}) => ({ path: icon.path, color: `#${icon.hex}`, placeholder, ...extra });
export const CONNECTORS = [
  { id: "orcid", label: "ORCID", reads: true, ...brand(siOrcid, "0000-0002-1825-0097") },
  { id: "github", label: "GitHub", reads: true, oauth: true, ...brand(siGithub, "github.com/you") },
  { id: "scholar", label: "Google Scholar", ...brand(siGooglescholar, "scholar.google.com/citations?user=…") },
  { id: "linkedin", label: "LinkedIn", color: "#0A66C2", placeholder: "linkedin.com/in/you",
    path: "M20.45 20.45h-3.56v-5.57c0-1.33-.02-3.04-1.85-3.04-1.85 0-2.14 1.45-2.14 2.94v5.67H9.35V9h3.41v1.56h.05c.48-.9 1.64-1.85 3.37-1.85 3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.13 2.06 2.06 0 0 1 0 4.13zM7.12 20.45H3.56V9h3.56v11.45zM22.22 0H1.77C.79 0 0 .77 0 1.73v20.54C0 23.23.79 24 1.77 24h20.45c.98 0 1.78-.77 1.78-1.73V1.73C24 .77 23.2 0 22.22 0z" },
  { id: "arxiv", label: "arXiv", ...brand(siArxiv, "arxiv.org/a/you") },
  { id: "huggingface", label: "Hugging Face", ...brand(siHuggingface, "huggingface.co/you") },
  { id: "semanticscholar", label: "Semantic Scholar", ...brand(siSemanticscholar, "semanticscholar.org/author/…") },
  { id: "researchgate", label: "ResearchGate", ...brand(siResearchgate, "researchgate.net/profile/you") },
];

/**
 * The connectors as a 4 x 2 grid of small slabs in the right column, under the photo card. `Slab` is the Card
 * from welcome.js — the SAME built slab as the cards (glass front, back face, four edges, sliding sheen, cursor
 * tilt) — passed in rather than imported so the two files do not import each other.
 */
/**
 * GitHub connects for real, in a popup: Supabase links a GitHub identity to the signed-in user and sends the
 * popup back to /welcome?connected=github, where the page posts the handle and token to its opener and closes.
 * The window MUST be opened synchronously in the click, before the await, or popup blockers eat it; when it is
 * blocked anyway the link falls back to navigating this tab. Scope `repo` is what GitHub requires to read
 * private repositories (there is no read-only variant for OAuth apps); public ones need nothing extra.
 */
export const POPUP_NAME = "prospect-github";
export async function connectGitHub(returnTo = "/welcome?connected=github") {
  const popup = window.open("", POPUP_NAME, "popup,width=620,height=760,left=" + Math.max(0, (screen.width - 620) / 2) + ",top=" + Math.max(0, (screen.height - 760) / 2));
  const { data, error } = await supabase.auth.linkIdentity({ provider: "github", options: { redirectTo: `${window.location.origin}${returnTo}`, scopes: "read:user repo", skipBrowserRedirect: !!popup } });
  if (error) { popup?.close(); return error; }
  if (popup) popup.location = data.url; else window.location.assign(data.url);
  return null;
}

/** The linked GitHub identity on a session's user, if any: `{ handle, token }`. The token is ONLY present right after the redirect. */
export function githubIdentity(session) {
  const id = session?.user?.identities?.find(i => i.provider === "github");
  if (!id) return null;
  return { handle: id.identity_data?.user_name || id.identity_data?.preferred_username || "", token: session.provider_token || null };
}

export function ConnectorRing({ Slab, links, open, onOpen, onConnect }) {
  return (
    <div className="connector-grid" role="group" aria-label="Connect your profiles">
      {CONNECTORS.map((c, i) => (
        <div key={c.id} className="connector-cell" style={{ "--brand": c.color }}>
          <Slab phase={i + 4} width={60} height={60} className="welcome-glass connector-glass">
            <button type="button" className="connector" aria-pressed={open === c.id} data-linked={links[c.id] ? "" : undefined}
              title={c.label} aria-label={links[c.id] ? `${c.label}, connected` : c.label}
              onClick={() => (c.oauth && onConnect ? onConnect(c.id) : onOpen(open === c.id ? null : c.id))}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d={c.path} /></svg>
            </button>
          </Slab>
        </div>
      ))}
    </div>
  );
}

/** The one input for whichever square is open; rendered under the figure, not in the ring. */
export function ConnectorInput({ links, open, onChange, onClose }) {
  const active = CONNECTORS.find(c => c.id === open);
  if (!active) return null;
  return (
    <label className="connector-input">
      <span>{active.label}{active.reads ? "" : " · stored for later"}</span>
      <input autoFocus type="text" inputMode="url" placeholder={active.placeholder} value={links[active.id] || ""}
        onChange={e => onChange({ ...links, [active.id]: e.target.value })}
        onKeyDown={e => { if (e.key === "Enter") { e.preventDefault(); onClose(); } }} />
    </label>
  );
}
