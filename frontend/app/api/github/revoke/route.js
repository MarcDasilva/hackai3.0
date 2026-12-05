export const runtime = "nodejs";

/**
 * Revokes Prospect's grant on the user's GitHub account, so the next connect shows GitHub's consent screen
 * again instead of auto-authorizing. GitHub only accepts this with the app's client secret, which is why it is
 * a server route; it needs the user's provider token, which the browser holds only while the session that
 * linked GitHub is alive (see /welcome's Shift+P reset).
 */
export async function POST(req) {
  const { token } = await req.json().catch(() => ({}));
  const id = process.env.GITHUB_CLIENT_ID, secret = process.env.GITHUB_CLIENT_SECRET;
  if (!token) return Response.json({ error: "no token" }, { status: 400 });
  if (!id || !secret) return Response.json({ error: "GITHUB_CLIENT_ID / GITHUB_CLIENT_SECRET are not set" }, { status: 503 });
  const res = await fetch(`https://api.github.com/applications/${id}/grant`, {
    method: "DELETE",
    headers: { accept: "application/vnd.github+json", "user-agent": "prospect", authorization: `Basic ${Buffer.from(`${id}:${secret}`).toString("base64")}`, "content-type": "application/json" },
    body: JSON.stringify({ access_token: token }),
  });
  // 204 revoked; 404 or 422 means GitHub no longer knows the token, which is the same end state.
  if ([204, 404, 422].includes(res.status)) return Response.json({ revoked: res.status === 204 });
  return Response.json({ error: `GitHub answered ${res.status}` }, { status: 502 });
}
