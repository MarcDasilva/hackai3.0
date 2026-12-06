import { spawn } from "node:child_process";
import { mkdtemp, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

export const runtime = "nodejs";
// Vercel Hobby caps functions at 300 s; the route only runs on the local server, where Node ignores this.
export const maxDuration = 300;

/**
 * Runs pipeline/graph.py for one user and streams its events to the page as server-sent events.
 * The Python side is the engine (LangGraph, OpenAlex, the matcher model); this is only the host, so
 * the keys it needs (OPENROUTER_API_KEY, OPENALEX_API_KEYS, SUPABASE_URL, SUPABASE_SERVICE_KEY) are
 * server-only entries in .env.local and never reach the browser. Body: {user_id, display_name,
 * question, candidate, work} — see the graph.py docstring. The run needs the pipeline venv on the
 * machine running Next, so this is a `next dev` route, not a Vercel one.
 */
/**
 * One pipeline per user at a time. React StrictMode mounts the panel twice in dev, and the first mount's
 * aborted fetch does NOT reliably cancel the stream on the server, so without this two pipelines ran
 * for one click and raced on the same `candidates` rows (409). A second POST for a run in flight
 * attaches to it: it replays the lines so far, then follows live.
 */
const runs = (globalThis.__researchRuns ||= new Map());

export async function POST(req) {
  const body = await req.json();
  if (!body?.display_name) return Response.json({ error: "display_name is required" }, { status: 400 });
  const key = body.user_id || `${body.display_name}|${body.question}`;
  let run = runs.get(key);
  if (!run || run.done) {
    run = await start(body);
    runs.set(key, run);
    run.child.on("close", () => setTimeout(() => { if (runs.get(key) === run) runs.delete(key); }, 60_000));
  }
  const enc = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      const sub = line => { try { controller.enqueue(enc.encode(`data: ${line}\n\n`)); } catch {} };
      for (const line of run.lines) sub(line);
      if (run.done) { try { controller.close(); } catch {} return; }
      run.subs.add(sub);
      run.closers.add(() => { try { controller.close(); } catch {} });
    },
    cancel() { /* a viewer leaving does not stop the run; the next mount re-attaches */ },
  });
  return new Response(stream, { headers: { "content-type": "text/event-stream", "cache-control": "no-cache, no-transform", connection: "keep-alive" } });
}

async function start(body) {
  // No user_id (the /welcome preview) is allowed: graph.py then writes nothing and only streams.
  const dir = await mkdtemp(path.join(os.tmpdir(), "research-"));
  const file = path.join(dir, "user.json");
  await writeFile(file, JSON.stringify(body));
  const root = path.resolve(process.cwd(), "..", "pipeline");
  // RESEARCH_SCRIPT lets a recorded run be replayed when OpenAlex is out of budget.
  const python = process.env.RESEARCH_PYTHON || path.join(root, ".venv", "bin", "python");
  const script = process.env.RESEARCH_SCRIPT || path.join(root, "graph.py");
  const child = spawn(python, [script, "--events", file], { cwd: root, env: { ...process.env, TOKENIZERS_PARALLELISM: "false", PYTHONUNBUFFERED: "1" } });
  const run = { child, lines: [], subs: new Set(), closers: new Set(), done: false };
  const send = obj => { const line = typeof obj === "string" ? obj : JSON.stringify(obj); run.lines.push(line); for (const s of run.subs) s(line); };
  // The ten agents exist from the first frame: python takes ~5 s to import and the plan step longer still, and a
  // stage that fills in all at once looks staged. graph.py sends the same shape again with the real briefs.
  send({ type: "agents", agents: Array.from({ length: 10 }, (_, i) => ({ agent: i, label: `Agent ${i + 1} · warming up`, query: "" })) });
  for (let i = 0; i < 10; i++) send({ type: "tool", agent: i, name: "boot", input: "loading the models", ms: 0 });
  let buf = "";
  child.stdout.on("data", chunk => {
    buf += chunk;
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i).trim();
      // graph.py announces the agents at its own start too (for the desktop grid and CLI runs); the page already
      // has them from the lines sent above, so its warm-up copies are dropped here rather than shown twice.
      if (/"name": ?"boot"/.test(line) || /warming up/.test(line)) { buf = buf.slice(i + 1); continue; }
      buf = buf.slice(i + 1);
      if (line.startsWith("{")) {
        send(line);
        // The ten are selected at `ranked`; the candidates rows are written just before it. connect and prospect start
        // now, alongside the homepage reads and pitches still running in graph.py.
        if (body.user_id && !run.connected && /"type":\s*"ranked"/.test(line)) { run.connected = true; connect(body.user_id, python, root); }
      }
    }
  });
  // stderr carries "profile failed" / "enrich failed" notes and library warnings; the page shows them muted.
  child.stderr.on("data", chunk => { for (const line of String(chunk).split("\n")) if (line.trim()) send({ type: "log", text: line.trim() }); });
  const finish = obj => { if (run.done) return; send(obj); run.done = true; for (const c of run.closers) c(); run.subs.clear(); };
  child.on("error", err => finish({ type: "error", text: err.message }));
  child.on("close", code => { finish({ type: "exit", code }); if (code === 0 && body.user_id && !run.connected) connect(body.user_id, python, root); });
  return run;
}

/**
 * The candidates are written; now route them. connect.py joins the top ten to the atlas and stores each path
 * on its `candidates` row, which /matches polls for. ONE per user at a time: a second research run while the
 * first is still routing would race on the same rows.
 */
const connects = (globalThis.__connectRuns ||= new Map());
function connect(userId, python, root) {
  if (connects.has(userId)) return;
  // CONNECT_FACES=0: connect routes and prospects first (what the page waits for); the headshot scrape, minutes of
  // Modal time, runs after it and nothing waits on it.
  const env = { ...process.env, TOKENIZERS_PARALLELISM: "false", PYTHONUNBUFFERED: "1", CONNECT_FACES: "0" };
  const child = spawn(python, [path.join(root, "connect.py"), userId], { cwd: root, env });
  connects.set(userId, child);
  child.stderr.on("data", c => process.stderr.write(`[connect ${userId.slice(0, 8)}] ${c}`));
  child.on("close", code => {
    connects.delete(userId); console.log(`[connect ${userId.slice(0, 8)}] exit ${code}`);
    if (code === 0) spawn(python, [path.join(root, "headshots.py"), userId], { cwd: root, env, stdio: "ignore", detached: true }).unref();
  });
  child.on("error", err => { connects.delete(userId); console.error("[connect]", err.message); });
}
