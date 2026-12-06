#!/bin/sh
# Exposes the local Next server (API routes + /faces) to the Vercel site through a Cloudflare quick tunnel.
# Quick tunnels get a NEW random hostname each start, so this pushes it into the Vercel env and redeploys;
# the site is wrong until that deploy finishes (~1 min). Run from frontend/ with `next dev` already up.
# ponytail: random hostname + redeploy per start; an ngrok static domain removes the redeploy step.
set -u
PORT=${PORT:-3000}
LOG=$(mktemp)
# Provisioning answers 429 after a few tunnels from one address; it clears within a couple of minutes.
for attempt in $(seq 1 12); do
  : >"$LOG"
  cloudflared tunnel --url "http://localhost:$PORT" --http-host-header "localhost:$PORT" >>"$LOG" 2>&1 &
  CF=$!
  for _ in $(seq 1 30); do
    URL=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' "$LOG" | head -1)
    [ -n "$URL" ] && break 2
    grep -q "429\|failed" "$LOG" && break
    sleep 1
  done
  kill "$CF" 2>/dev/null; wait "$CF" 2>/dev/null
  echo "tunnel attempt $attempt failed, retrying in 30 s"; sleep 30
done
[ -n "${URL:-}" ] || { cat "$LOG"; exit 1; }
trap 'kill $CF' EXIT INT TERM
echo "tunnel: $URL"
printf '%s' "$URL" | vercel env add NEXT_PUBLIC_API_ORIGIN production --force >/dev/null
printf '%s' "$URL/faces" | vercel env add NEXT_PUBLIC_FACES_URL production --force >/dev/null
# Rebuild the current production deployment so the new hostname is baked in. A redeploy (not `vercel deploy`)
# because the project's Root Directory is frontend/ and the git integration owns the uploads now. A failed build
# must not take the tunnel down with it: the env vars are already set, so the next push to main picks them up.
LATEST=$(vercel ls --prod 2>/dev/null | grep -m1 -o 'https://prospect-[a-z0-9-]*\.vercel\.app')
vercel redeploy "$LATEST" || echo "redeploy failed; the next push to main picks up the new hostname"
wait
