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
# A failed build must not take the tunnel down with it: the env vars are already set, so a later deploy picks them up.
vercel deploy --prod --yes || echo "deploy failed; fix the build and run: vercel deploy --prod --yes"
wait
