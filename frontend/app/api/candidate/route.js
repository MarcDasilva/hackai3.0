import Anthropic from "@anthropic-ai/sdk";
import { zodOutputFormat } from "@anthropic-ai/sdk/helpers/zod";
import { z } from "zod";

export const runtime = "nodejs";
export const maxDuration = 120;

/**
 * Builds the user's candidate profile in the SAME shape as a researcher card, so both sides of a
 * path use the same words: field and subfield from the OpenAlex taxonomy, venues, institutions with
 * years, topics, works. Two sources, in order of trust:
 *   1. OpenAlex, when the user matched an author id or gave an ORCID: real works, venues, topics and
 *      affiliations ("embed the user the same way" in the crawler spec).
 *   2. Claude reading the CV, papers and BibTeX for what OpenAlex cannot know: education, skills and
 *      methods (kept apart from topics), plus anything OpenAlex left empty.
 * Claude also writes the suggestions, grounded in the user's three onboarding answers.
 * Google Scholar links are accepted but unused: OpenAlex has no Scholar ids and Scholar has no API.
 */
const Candidate = z.object({
  summary: z.string().describe("Two sentences on who this researcher is, in plain words."),
  field: z.string().describe("OpenAlex field name, e.g. Computer Science, Neuroscience, Engineering."),
  subfield: z.string().describe("OpenAlex subfield name under that field, e.g. Artificial Intelligence, Sensory Systems."),
  topics: z.array(z.string()).describe("Up to five research topics, OpenAlex topic names where known."),
  skills: z.array(z.string()).describe("Tools, languages, frameworks and techniques from the CV, e.g. PyTorch, GNNs, wet-lab assays. NOT topics."),
  methods: z.array(z.string()).describe("Research methods, e.g. randomized trials, finite element modelling, ethnography."),
  education: z.array(z.object({ degree: z.string(), field: z.string(), institution: z.string(), year: z.string().describe("Completion year or expected year; empty if unknown.") })),
  venues: z.array(z.string()).describe("Journals and conferences published in or attended, most frequent first."),
  institutions: z.object({
    current: z.string().describe("Current institution; empty if unknown."),
    past: z.array(z.object({ name: z.string(), years: z.string().describe("e.g. 2015-2018") })),
  }),
  works: z.array(z.object({ title: z.string(), year: z.string(), venue: z.string() })).describe("Up to ten most recent works."),
  known_people: z.array(z.object({ name: z.string(), relation: z.string().describe("How the user knows them, in their words; empty if not said."), institution: z.string() })).describe("Professors and researchers the user says they know, from the contacts text or file. Names exactly as written; never add people the user did not name."),
  suggestions: z.array(z.object({ title: z.string(), why: z.string() })).describe("Three to five concrete next steps tied to the user's stated goals: people or groups to approach, venues to target, how to frame an introduction."),
});

const FIELDS = "Agricultural and Biological Sciences; Arts and Humanities; Biochemistry, Genetics and Molecular Biology; Business, Management and Accounting; Chemical Engineering; Chemistry; Computer Science; Decision Sciences; Dentistry; Earth and Planetary Sciences; Economics, Econometrics and Finance; Energy; Engineering; Environmental Science; Health Professions; Immunology and Microbiology; Materials Science; Mathematics; Medicine; Neuroscience; Nursing; Pharmacology, Toxicology and Pharmaceutics; Physics and Astronomy; Psychology; Social Sciences; Veterinary";

const OPENALEX = "https://api.openalex.org";
const polite = url => fetch(`${url}${url.includes("?") ? "&" : "?"}mailto=prospect@callio.dev`, { headers: { accept: "application/json" } });
const short = id => String(id || "").replace("https://openalex.org/", "");
const count = (items, key) => {
  const m = new Map();
  for (const it of items) { const k = key(it); if (k) m.set(k, (m.get(k) || 0) + 1); }
  return [...m.entries()].sort((a, b) => b[1] - a[1]).map(([k]) => k);
};

/** What OpenAlex knows about the author, already shaped like the card. Null when nobody matches. */
async function fromOpenAlex({ authorId, orcid }) {
  const key = authorId ? short(authorId) : orcid ? `orcid:${orcid.replace(/^https?:\/\/orcid\.org\//, "")}` : null;
  if (!key) return null;
  const a = await polite(`${OPENALEX}/authors/${key}?select=id,display_name,topics,affiliations,last_known_institutions,works_count`).then(r => (r.ok ? r.json() : null));
  if (!a) return null;
  const works = await polite(`${OPENALEX}/works?filter=author.id:${short(a.id)}&sort=publication_year:desc&per-page=50&select=title,publication_year,primary_location,primary_topic`)
    .then(r => (r.ok ? r.json() : { results: [] })).then(j => j.results || []);
  const topics = (a.topics || []).slice(0, 10);
  const fields = count(topics.flatMap(t => Array(t.count || 1).fill(t)), t => t.field?.display_name);
  const subfields = count(topics.flatMap(t => Array(t.count || 1).fill(t)), t => t.subfield?.display_name);
  return {
    author_id: short(a.id), name: a.display_name, works_count: a.works_count,
    field: fields[0] || "", subfield: subfields[0] || "",
    topics: topics.slice(0, 5).map(t => t.display_name),
    venues: count(works, w => w.primary_location?.source?.display_name).slice(0, 6),
    institutions: {
      current: a.last_known_institutions?.[0]?.display_name || "",
      past: (a.affiliations || []).map(x => ({ name: x.institution?.display_name || "", years: x.years?.length ? `${Math.min(...x.years)}-${Math.max(...x.years)}` : "" })).filter(x => x.name),
    },
    works: works.slice(0, 10).map(w => ({ title: w.title || "", year: String(w.publication_year || ""), venue: w.primary_location?.source?.display_name || "" })),
  };
}

/** Public GitHub: languages and repo topics as a skills signal. Null when no handle or the API says no. */
async function fromGitHub(link, token) {
  const user = String(link || "").replace(/^(https?:\/\/)?(www\.)?github\.com\//, "").replace(/^@/, "").split(/[/?#]/)[0];
  if (!user && !token) return null;
  // With the token from the GitHub connect, read the user's own repos (private ones included, 5000 req/h);
  // otherwise the public listing by handle (60 req/h per IP).
  const headers = { accept: "application/vnd.github+json", "user-agent": "prospect", ...(token ? { authorization: `Bearer ${token}` } : {}) };
  const url = token ? "https://api.github.com/user/repos?per_page=100&sort=pushed&affiliation=owner" : `https://api.github.com/users/${encodeURIComponent(user)}/repos?per_page=100&sort=pushed`;
  const repos = await fetch(url, { headers }).then(r => (r.ok ? r.json() : null)).catch(() => null);
  if (!Array.isArray(repos) || !repos.length) return null;
  const own = repos.filter(r => !r.fork);
  return { user: user || own[0]?.owner?.login || "", repos: own.length, languages: count(own, r => r.language).slice(0, 8), topics: count(own.flatMap(r => r.topics || []), t => t).slice(0, 12),
    recent: own.slice(0, 5).map(r => ({ name: r.name, description: r.description || "", stars: r.stargazers_count })) };
}

export async function POST(req) {
  const form = await req.formData();
  const name = String(form.get("name") || "");
  const links = {};
  for (const k of ["orcid", "github", "scholar", "linkedin", "arxiv", "huggingface", "semanticscholar", "researchgate"]) if (form.get(k)) links[k] = String(form.get(k));
  let answers = {}, work = {};
  try { answers = JSON.parse(String(form.get("answers") || "{}")); } catch {}
  try { work = JSON.parse(String(form.get("work") || "{}")); } catch {}
  // Resume first so it survives the cap; the model is told which document is which by title.
  const files = [...form.getAll("resume"), ...form.getAll("papers")].filter(f => typeof f === "object" && f.size > 0).slice(0, 6);
  const contacts = String(form.get("contacts") || "");
  const contactFiles = form.getAll("contacts_files").filter(f => typeof f === "object" && f.size > 0).slice(0, 2);

  const [openalex, github] = await Promise.all([
    fromOpenAlex({ authorId: form.get("author_id"), orcid: links.orcid }).catch(e => (console.error("openalex", e), null)),
    fromGitHub(links.github, form.get("github_token")).catch(() => null),
  ]);

  // ponytail: no key means the OpenAlex half still ships; the CV half and the suggestions wait for one.
  // Claude is reached through OpenRouter's Anthropic-compatible API with the OpenRouter key.
  const llmKey = process.env.OPENROUTER_API_KEY || process.env.ANTHROPIC_API_KEY;
  if (!llmKey) {
    if (!openalex && !github) return Response.json({ error: "OPENROUTER_API_KEY is not set and neither OpenAlex nor GitHub matched." }, { status: 503 });
    const empty = { name, field: "", subfield: "", topics: [], venues: [], institutions: { current: "", past: [] }, works: [] };
    // Typed names plus any plain-text contact files, one name per line or comma; PDFs and Word files need the model.
    let listed = contacts;
    for (const f of contactFiles) if (!/\.(pdf|docx?)$/i.test(f.name) && !/^image\//.test(f.type)) listed += "\n" + Buffer.from(await f.arrayBuffer()).toString("utf8").slice(0, 100_000);
    const known_people = listed.split(/[\n,;]+/).map(x => x.trim()).filter(Boolean).map(x => { const m = x.match(/^(.*?)\s*\((.*)\)\s*$/); return { name: m ? m[1] : x, relation: m ? m[2] : "", institution: "" }; });
    return Response.json({ candidate: { summary: "", skills: github?.languages || [], methods: [], education: [], suggestions: [], known_people, ...empty, ...openalex }, sources: { openalex: !!openalex, github: !!github, model: false } });
  }

  const content = [];
  for (const f of files) {
    const buf = Buffer.from(await f.arrayBuffer());
    if (f.type === "application/pdf" || /\.pdf$/i.test(f.name)) {
      if (buf.length > 10 * 1024 * 1024) continue; // keep the request under the API's 32 MB limit
      content.push({ type: "document", source: { type: "base64", media_type: "application/pdf", data: buf.toString("base64") }, title: f.name });
    } else {
      content.push({ type: "text", text: `File ${f.name}:\n${buf.toString("utf8").slice(0, 200_000)}` });
    }
  }
  for (const f of contactFiles) {
    const buf = Buffer.from(await f.arrayBuffer());
    if (f.type === "application/pdf" || /\.pdf$/i.test(f.name)) content.push({ type: "document", source: { type: "base64", media_type: "application/pdf", data: buf.toString("base64") }, title: `People the user knows: ${f.name}` });
    else if (/^image\/(png|jpeg|webp|gif)$/.test(f.type)) content.push({ type: "image", source: { type: "base64", media_type: f.type, data: buf.toString("base64") } }, { type: "text", text: `The image above lists people the user knows (${f.name}); read the names from it.` });
    else content.push({ type: "text", text: `People the user knows (file ${f.name}):\n${buf.toString("utf8").slice(0, 100_000)}` });
  }
  content.push({ type: "text", text: [
    `Name: ${name || "unknown"}`,
    contacts ? `People the user says they know (professors and researchers):\n${contacts}` : "No contacts listed.",
    `Links: ${Object.entries(links).filter(([, v]) => v).map(([k, v]) => `${k} ${v}`).join("; ") || "none"}`,
    `Self-reported (trust for institution, department, career stage and city; interests are in their own words): ${JSON.stringify(work)}`,
    `Onboarding answers: ${JSON.stringify(answers)}`,
    github ? `GitHub (languages and repo topics are skills, not research topics):\n${JSON.stringify(github)}` : "No GitHub account given.",
    openalex ? `OpenAlex record (trust this over the documents for field, subfield, topics, venues, institutions and works):\n${JSON.stringify(openalex)}` : "No OpenAlex record matched; derive everything from the documents.",
    "Build the candidate profile.",
  ].join("\n\n") });

  const client = new Anthropic({ baseURL: "https://openrouter.ai/api", apiKey: llmKey });
  const response = await client.messages.parse({
    model: "anthropic/claude-sonnet-5.5",
    max_tokens: 16000,
    output_config: { effort: "medium", format: zodOutputFormat(Candidate) },
    system: [
      "You turn a researcher's CV, papers, links and public record into a candidate profile that lines up field for field with the researcher cards in Prospect's atlas.",
      `Field and subfield MUST be names from the OpenAlex taxonomy. Fields: ${FIELDS}. Pick the subfield that OpenAlex lists under that field.`,
      "Skills and methods come from the documents and are never topic labels. Education lists each degree with institution and year.",
      "When an OpenAlex record is supplied, copy its field, subfield, topics, venues, institutions and works rather than re-deriving them, and use the documents only to add what it lacks.",
      "Suggestions are three to five concrete next steps that follow from the onboarding answers: who to approach and why, which venues fit, how to frame the introduction. Name real venues and groups only when the evidence supports them; otherwise describe the kind.",
      "Leave a string empty and an array empty when the evidence is missing. Never invent degrees, employers or papers.",
    ].join("\n"),
    messages: [{ role: "user", content }],
  });
  if (response.stop_reason === "refusal" || !response.parsed_output) {
    return Response.json({ error: "The model did not return a profile." }, { status: 502 });
  }
  return Response.json({ candidate: { ...response.parsed_output, author_id: openalex?.author_id || null }, sources: { openalex: !!openalex, github: !!github, model: true } });
}
