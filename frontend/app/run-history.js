"use client";

import { useRouter } from "next/navigation";
import { useRun, routeFor } from "./runs";

const ago = iso => { const m = Math.round((Date.now() - new Date(iso)) / 60000); return m < 1 ? "just now" : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} d ago`; };
const where = run => run.checkpoint === "researcher" || run.checkpoint === "path" ? `${run.checkpoint}: ${run.state?.last_name || run.route.split("/")[2]}` : run.checkpoint;

/**
 * The run history as a native disclosure: current run on the summary line, every version below, newest first,
 * plus "Start a new run". Picking a run makes it current and goes to its last checkpoint.
 */
export default function RunHistory({ session, name, className = "", expanded = false }) {
  const router = useRouter();
  const { run, runs, loading, resume, start } = useRun(session, { name });
  if (!session || loading || runs.length === 0) return null;
  const open = async r => { if (r.id !== run?.id) await resume(r); router.push(routeFor(r)); };
  const fresh = async () => { const r = await start(name); router.push("/welcome?edit=1"); return r; };
  return (
    <details className={`run-history ${className}`} open={expanded}>
      <summary><span>Run history</span><b>{run?.label}</b> <i>{run && where(run)}</i></summary>
      <ul>
        {runs.map(r => (
          <li key={r.id} aria-current={r.id === run?.id ? "true" : undefined}>
            <button type="button" onClick={() => open(r)}>
              <b>{r.label}</b><span>{where(r)}</span><time dateTime={r.updated_at}>{ago(r.updated_at)}</time>
            </button>
          </li>
        ))}
        <li><button type="button" className="run-new" onClick={fresh}>Start a new run <span aria-hidden="true">→</span></button></li>
      </ul>
    </details>
  );
}
