"""Replays a recorded --events run (one JSON object per line) with small pauses, so the welcome page
can be driven when OpenAlex is out of budget. Set RESEARCH_SCRIPT=pipeline/replay.py in the Next env;
EVENTS_FILE picks the recording (default .context/events-sample.jsonl). Arguments are ignored."""
import json, os, sys, time

path = os.environ.get("EVENTS_FILE", os.path.join(os.path.dirname(__file__), "..", ".context", "events-sample.jsonl"))
for line in open(path):
    if line.strip():
        print(line.rstrip(), flush=True)
        ev = json.loads(line)
        time.sleep(float(os.environ.get("REPLAY_PAUSE", {"tool": 0.25, "finding": 0.18, "enriched": 0.5, "embed": 1.2}.get(ev.get("type"), 0.15))))
