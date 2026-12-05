import { spawn } from "node:child_process";
import { mkdtemp, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";

export const runtime = "nodejs";
export const maxDuration = 600;

/**
 * Runs pipeline/graph.py for one user and streams its events to the page as server-sent events.
 * The Python side is the engine (LangGraph, OpenAlex, the matcher model); this is only the host, so
 * the keys it needs (OPENROUTER_API_KEY, OPENALEX_API_KEYS, SUPABASE_URL, SUPABASE_SERVICE_KEY) are
 * server-only entries in .env.local and never reach the browser. Body: {user_id, display_name,
 * question, candidate, work} — see the graph.py docstring. The run needs the pipeline venv on the
 * machine running Next, so this is a `next dev` route, not a Vercel one.
 */
export async function POST(req) {
  const body = await req.json();
  if (!body?.display_name) return Response.json({ error: "display_name is required" }, { status: 400 });
  // No user_id (the /welcome preview) is allowed: graph.py then writes nothing and only streams.
  const dir = await mkdtemp(path.join(os.tmpdir(), "research-"));
  const file = path.join(dir, "user.json");
  await writeFile(file, JSON.stringify(body));

  const root = path.resolve(process.cwd(), "..", "pipeline");
  // RESEARCH_SCRIPT lets a recorded run be replayed when OpenAlex is out of budget.
  const python = process.env.RESEARCH_PYTHON || path.join(root, ".venv", "bin", "python");
  const script = process.env.RESEARCH_SCRIPT || path.join(root, "graph.py");
  const child = spawn(python, [script, "--events", file], { cwd: root, env: { ...process.env, TOKENIZERS_PARALLELISM: "false", PYTHONUNBUFFERED: "1" } });

  const enc = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      const send = obj => controller.enqueue(enc.encode(`data: ${typeof obj === "string" ? obj : JSON.stringify(obj)}\n\n`));
      let buf = "";
      child.stdout.on("data", chunk => {
        buf += chunk;
        let i;
        while ((i = buf.indexOf("\n")) >= 0) {
          const line = buf.slice(0, i).trim();
          buf = buf.slice(i + 1);
          if (line.startsWith("{")) send(line);
        }
      });
      // stderr carries "profile failed" / "enrich failed" notes and library warnings; the page shows them muted.
      child.stderr.on("data", chunk => { for (const line of String(chunk).split("\n")) if (line.trim()) send({ type: "log", text: line.trim() }); });
      child.on("error", err => { send({ type: "error", text: err.message }); controller.close(); });
      child.on("close", code => { send({ type: "exit", code }); controller.close(); });
    },
    cancel() { child.kill(); },
  });
  return new Response(stream, { headers: { "content-type": "text/event-stream", "cache-control": "no-cache, no-transform", connection: "keep-alive" } });
}
