import { cookies } from "next/headers";
import { NextRequest, NextResponse } from "next/server";

import { isCrossOriginRequest } from "@/lib/same-origin";
import { SESSION_COOKIE } from "@/lib/session";

const RAW_API_URL = process.env.AEGIS_API_URL ?? process.env.NEXT_PUBLIC_AEGIS_API_URL ?? "http://127.0.0.1:8080";
const API_URL = RAW_API_URL.replace(/\/$/, "");

export async function GET(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  return proxy(request, context);
}

export async function POST(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  return proxy(request, context);
}

export async function PATCH(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  return proxy(request, context);
}

export async function PUT(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  return proxy(request, context);
}

export async function DELETE(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  return proxy(request, context);
}

async function proxy(request: NextRequest, context: { params: Promise<{ path: string[] }> }) {
  if (!["GET", "HEAD", "OPTIONS"].includes(request.method)) {
    if (isCrossOriginRequest(request)) {
      return NextResponse.json({ detail: "Cross-origin request denied" }, { status: 403 });
    }
  }
  const params = await context.params;
  if (params.path.some((part) => !/^[a-zA-Z0-9_-]+$/.test(part))) {
    return NextResponse.json({ detail: "Invalid API path" }, { status: 400 });
  }
  const path = `/v1/${params.path.join("/")}`;
  const url = new URL(request.url);
  const target = `${API_URL}${path}${url.search}`;
  const cookieStore = await cookies();
  const session = cookieStore.get(SESSION_COOKIE)?.value;
  const headers: Record<string, string> = { accept: "application/json" };
  if (session) headers.authorization = `Bearer ${session}`;
  const contentType = request.headers.get("content-type");
  if (contentType) headers["content-type"] = contentType;

  let response: Response;
  try {
    response = await fetch(target, {
      method: request.method,
      headers,
      body: request.method === "GET" ? undefined : await request.text(),
      cache: "no-store",
      redirect: "error"
    });
  } catch (error) {
    console.error("Aegis API proxy failed", { target, error });
    return NextResponse.json(
      {
        detail: `Aegis API is unavailable at ${API_URL}. Make sure the backend server is running.`
      },
      { status: 502 }
    );
  }

  const responseType = response.headers.get("content-type") ?? "application/json";
  if (responseType.includes("text/event-stream")) {
    return new NextResponse(response.body, {
      status: response.status,
      headers: {
        "content-type": responseType,
        "cache-control": response.headers.get("cache-control") ?? "no-store"
      }
    });
  }

  // 204 and 304 responses must not carry a body, not even an empty string.
  const text = response.status === 204 || response.status === 304 ? null : await response.text();
  const next = new NextResponse(text, {
    status: response.status,
    headers: {
      "content-type": responseType
    }
  });

  if (response.ok && (path === "/v1/auth/login" || path === "/v1/auth/signup/verify" || path === "/v1/invitations/accept" || path === "/v1/auth/organization")) {
    try {
      const parsed = JSON.parse(text ?? "") as { token?: string };
      if (parsed.token) setSessionCookie(next, parsed.token);
    } catch {
      // Keep the upstream response intact.
    }
  }
  if (path === "/v1/auth/logout") {
    next.cookies.set(SESSION_COOKIE, "", {
      httpOnly: true,
      sameSite: "lax",
      secure: process.env.NODE_ENV === "production" && process.env.AEGIS_LOCAL_HTTP !== "true",
      path: "/",
      maxAge: 0
    });
  }

  return next;
}

function setSessionCookie(response: NextResponse, token: string) {
  response.cookies.set(SESSION_COOKIE, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production" && process.env.AEGIS_LOCAL_HTTP !== "true",
    path: "/",
    maxAge: 60 * 60 * 24
  });
}
