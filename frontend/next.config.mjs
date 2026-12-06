// Vercel serves the pages; the API routes still run on the local machine (the research route spawns the
// pipeline venv and talks to the desktop grid). The deployed site reaches them through a tunnel, so the
// local server must answer cross-origin for /api, and /faces fronts the face service (port 8001) so one
// tunnel covers both. CORS_ORIGIN is the deployed origin; the browser fetches with NEXT_PUBLIC_API_ORIGIN.
const ORIGIN = process.env.CORS_ORIGIN || "https://getprospect.vercel.app";

export default {
  agentRules: false,
  experimental: { agentUpgrade: false },
  devIndicators: false,
  allowedDevOrigins: ["*.trycloudflare.com"],
  async headers() {
    return [{ source: "/api/:path*", headers: [
      { key: "Access-Control-Allow-Origin", value: ORIGIN },
      { key: "Access-Control-Allow-Methods", value: "GET, POST, OPTIONS" },
      { key: "Access-Control-Allow-Headers", value: "content-type, authorization" },
    ] }];
  },
  async rewrites() {
    return [{ source: "/faces/:path*", destination: `${process.env.FACES_ORIGIN || "http://localhost:8001"}/:path*` }];
  },
};
