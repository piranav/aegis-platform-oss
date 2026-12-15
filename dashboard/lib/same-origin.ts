import type { NextRequest } from "next/server";

// Behind a reverse proxy, request.nextUrl.origin is the server's internal address
// (e.g. http://0.0.0.0:3000), not the public one browsers send in Origin. Accept the
// configured public dashboard URL as well; AEGIS_DASHBOARD_URL is set in production.
function allowedOrigins(request: NextRequest): Set<string> {
  const allowed = new Set([request.nextUrl.origin]);
  const configured = process.env.AEGIS_DASHBOARD_URL;
  if (configured) {
    try {
      allowed.add(new URL(configured).origin);
    } catch {
      // Ignore a malformed setting; the request's own origin still applies.
    }
  }
  return allowed;
}

/** True for a state-changing request sent from another site. */
export function isCrossOriginRequest(request: NextRequest): boolean {
  if (request.headers.get("sec-fetch-site") === "cross-site") return true;
  const origin = request.headers.get("origin");
  return Boolean(origin) && !allowedOrigins(request).has(origin as string);
}
