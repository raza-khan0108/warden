export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

/** fetch wrapper: a 401 from the API means the session is gone, so send the user to "/". */
export async function apiFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const res = await fetch(input, init);
  if (res && res.status === 401 && typeof window !== "undefined") {
    window.location.assign("/");
  }
  return res;
}
