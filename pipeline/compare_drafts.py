"""Same draft prompt, two models: the local 4B (LM Studio) against Sonnet (OpenRouter), side by side.

    cd pipeline && python compare_drafts.py <user_id> [rank ...]      # default: every routed candidate of that user
    -> compare_drafts.md (each route: its shared threads, then both drafts and how long each took)

Needs SUPABASE_URL, SUPABASE_SERVICE_KEY and OPENROUTER_API_KEY, plus LM Studio reachable at LMSTUDIO_URL.
Reads Supabase only; writes nothing to it. One Sonnet call per route (cents); the 4B is free.
"""
import sys
import time
from pathlib import Path

import graph
import prospect
from graph import sb_get

MODELS = [("local 4B", "local"), ("Sonnet", "openrouter")]


def drafts_for(profile: dict, cand: dict) -> tuple[list[dict], list[str], dict]:
    steps, carried = prospect.route_threads(profile, cand["path"], cand.get("profile"))
    target = {"author_id": cand["author_id"], "label": cand["name"], "institution": (cand.get("profile") or {}).get("institution")}
    prompts = []
    real = prospect._call
    prospect._call = lambda prompt, schema, **kw: prompts.append(prompt) or schema(subject="", body="")
    try:
        prospect.draft_message(profile, target, cand, "The verdict is approach now.")   # only to build the prompt
    finally:
        prospect._call = real
    out = {}
    for label, main in MODELS:
        graph.MAIN = main                      # _call(main=True) reads this at call time
        t0 = time.time()
        try:
            d = graph._call(prompts[0], prospect.Draft, main=True)
            out[label] = (d.subject, d.body, time.time() - t0)
        except Exception as ex:
            out[label] = ("(failed)", f"{type(ex).__name__}: {ex}", time.time() - t0)
    return steps, carried, out


def main():
    user_id, ranks = sys.argv[1], sys.argv[2:]
    profile = sb_get("profiles", user_id=user_id)[0]
    cands = [c for c in sb_get("candidates", user_id=user_id, order="rank") if c.get("path") and c.get("author_id")]
    if ranks:
        cands = [c for c in cands if str(c["rank"]) in ranks]
    md = [f"# Draft quality: local 4B vs Sonnet\n\n{len(cands)} routes for {profile.get('display_name')}. Same prompt to both.\n"]
    for c in cands:
        print(f"rank {c['rank']}: {c['name']}", flush=True)
        steps, carried, out = drafts_for(profile, c)
        md.append(f"\n## {c['rank']}. {c['name']}\n")
        md += [f"- {s['from']} → {s['to']}: {s['link']}" + (f"; both work on {', '.join(s['both_work_on'])}" if s["both_work_on"] else "") for s in steps]
        md.append(f"- shared with the target: {', '.join(carried) or 'nothing on record'}\n")
        for label, (subject, body, secs) in out.items():
            md.append(f"### {label} ({secs:.1f} s, {len(body.split())} words)\n\n**{subject}**\n\n{body}\n")
    Path("compare_drafts.md").write_text("\n".join(md), encoding="utf-8")
    print("wrote compare_drafts.md")


if __name__ == "__main__":
    main()
