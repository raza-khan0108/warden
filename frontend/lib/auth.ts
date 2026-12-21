export const SESSION_COOKIE = "warden_session";

const PROTECTED = ["/orgs", "/home"];

/** Pure redirect decision for the middleware: true when a protected request has no session cookie. */
export function shouldRedirectToLogin(pathname: string, hasSessionCookie: boolean): boolean {
  const protectedPath = PROTECTED.some((p) => pathname === p || pathname.startsWith(`${p}/`));
  return protectedPath && !hasSessionCookie;
}
