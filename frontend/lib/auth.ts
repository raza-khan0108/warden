export const SESSION_COOKIE = "warden_session";

/** Pure redirect decision for the middleware: true when an /orgs/** request has no session cookie. */
export function shouldRedirectToLogin(pathname: string, hasSessionCookie: boolean): boolean {
  const protectedPath = pathname === "/orgs" || pathname.startsWith("/orgs/");
  return protectedPath && !hasSessionCookie;
}
