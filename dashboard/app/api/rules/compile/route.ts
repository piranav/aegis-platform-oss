import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";
import { isCrossOriginRequest } from "@/lib/same-origin";
import { SESSION_COOKIE } from "@/lib/session";

export async function POST(request: NextRequest) {
  if (isCrossOriginRequest(request)) return NextResponse.json({ detail: "Cross-origin request denied" }, { status: 403 });
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) return NextResponse.json({ detail: "Sign in required" }, { status: 401 });
  const base = (process.env.AEGIS_API_URL ?? process.env.NEXT_PUBLIC_AEGIS_API_URL ?? "http://127.0.0.1:8080").replace(/\/$/, "");
  try {
    const response = await fetch(`${base}/v1/rules/compile`, { method: "POST", headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: await request.text(), cache: "no-store" });
    const payload = await response.json();
    return NextResponse.json(response.ok ? payload : { ok: false, turtle: "", diagnostics: [{ line: 1, message: typeof payload.detail === "string" ? payload.detail : "Unable to compile this rule" }] }, { status: response.status });
  } catch { return NextResponse.json({ ok: false, turtle: "", diagnostics: [{ line: 1, message: "Compiler service unavailable" }] }, { status: 502 }); }
}
