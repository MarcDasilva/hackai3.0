"""What prospecting wrote for one user, per prospect: verdict, action, and every signal with its evidence.
The check behind docs/superpowers/specs/2026-12-05-goal-signals-design.md: is each row a real, dated, linked
reason to act, and does the action say where and when?

    cd pipeline && .venv/bin/python audit_signals.py <user_id> [--goal job]
"""
import datetime as dt
import json
import sys

from graph import sb_get
from prospect import goal_type, season_rows, verdict

uid = sys.argv[1]
profile = sb_get("profiles", user_id=uid, select="goal_type,onboarding,city,institution")[0]
goal = sys.argv[sys.argv.index("--goal") + 1] if "--goal" in sys.argv else (profile.get("onboarding") or {}).get("goal_type") or profile.get("goal_type")
goal = goal_type(goal)
day = dt.date.today()
print(f"goal {goal} · message: {((profile.get('onboarding') or {}).get('goal') or '')[:100]}")
prospects = sorted(sb_get("prospects", user_id=uid), key=lambda p: p["label"])
rules = {r["author_id"]: r for r in sb_get("approach_rules", user_id=uid)}
kinds, dated, linked = {}, 0, 0
for p in prospects:
    sigs = sb_get("signals", user_id=uid, author_id=p["author_id"])
    level, score, reasons = verdict(sigs + season_rows(goal, day), goal, day)
    a = p.get("action") or {}
    r = rules.get(p["author_id"])
    print(f"\n{p['label']} · {p.get('institution') or '-'} · {level.upper()} {score:.1f} · checked {str(p.get('checked_at') or '')[:16]}")
    f = p.get("forecast") or {}
    if f:
        print(f"  FORECAST {int(round(f['p']*100))}% {f['outcome']} (base {int(round(f['base_rate']*100))}%, {f['lift']}x, auc {f['auc']}) · " + ", ".join(f"{d['feature']}={d['value']}" for d in f.get('drivers', [])) + f" · others {f.get('others')}")
    print(f"  ACTION [{a.get('kind')}] {a.get('text')}" + (f" · {a.get('where')}" if a.get('where') else "") + (f" · {a.get('when')}" if a.get('when') else "")
          + (f" · watch={a.get('watch')}" if a.get('watch') else "") + (f" · rule={r['trigger']}{' fired' if r.get('fired_at') else ''}" if r else ""))
    for s in sorted(sigs, key=lambda s: -abs(float(s["weight"]))):
        kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
        dated += bool(s.get("happened_on")); linked += bool(s.get("source_url"))
        print(f"  {float(s['weight']):+.0f} {s['kind']:<14} {s['title'][:80]}" + (f" · {s['happened_on']}" if s.get("happened_on") else "")
              + (" · inferred" if s.get("inferred") else "") + (f"\n       {s['source_url'][:100]}" if s.get("source_url") else ""))
total = sum(kinds.values())
print(f"\n{len(prospects)} prospects · {total} signals · {dated} dated · {linked} linked · kinds {json.dumps(dict(sorted(kinds.items(), key=lambda kv: -kv[1])))}")
