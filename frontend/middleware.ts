import { NextResponse, type NextRequest } from "next/server";
import { SESSION_COOKIE, shouldRedirectToLogin } from "./lib/auth";

// Presence check only; the backend validates the session on every API call.
export function middleware(req: NextRequest) {
  if (shouldRedirectToLogin(req.nextUrl.pathname, req.cookies.has(SESSION_COOKIE))) {
    return NextResponse.redirect(new URL("/login", req.url));
  }
  return NextResponse.next();
}

export const config = {
  matcher: ["/orgs", "/orgs/:path*", "/home", "/home/:path*"],
};
