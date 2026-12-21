export type ParsedRepo =
  | { ok: true; owner: string; name: string; fullName: string; url: string }
  | { ok: false; error: string };

const OWNER_RE = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$/;
const NAME_RE = /^[A-Za-z0-9_.-]{1,100}$/;
const HOSTS = new Set(["github.com", "www.github.com"]);
const EXTRA_OK = new Set(["tree", "blob"]);

export const REPO_URL_HELP = "Enter a link like https://github.com/owner/name, or owner/name.";

function build(owner: string, rawName: string): ParsedRepo {
  const name = rawName.replace(/\.git$/i, "");
  if (!OWNER_RE.test(owner) || owner.endsWith("-") || !NAME_RE.test(name) || name === "." || name === "..") {
    return { ok: false, error: `That does not look like a GitHub repository. ${REPO_URL_HELP}` };
  }
  return { ok: true, owner, name, fullName: `${owner}/${name}`, url: `https://github.com/${owner}/${name}` };
}

/** Client-side check only; the backend re-validates strictly. Never fetches the typed URL. */
export function parseRepoUrl(input: string): ParsedRepo {
  const text = input.trim();
  if (!text) return { ok: false, error: "Paste a GitHub repository link." };
  if (/\s/.test(text)) return { ok: false, error: `Remove the spaces. ${REPO_URL_HELP}` };

  const short = text.match(/^([^/:@\s]+)\/([^/:@\s]+)$/);
  if (short) return build(short[1], short[2]);

  let candidate = text;
  if (/^(www\.)?github\.com\//i.test(candidate)) candidate = `https://${candidate}`;
  let u: URL;
  try {
    u = new URL(candidate);
  } catch {
    return { ok: false, error: `That does not look like a GitHub link. ${REPO_URL_HELP}` };
  }
  if (u.protocol !== "https:") return { ok: false, error: "Only https://github.com links are supported." };
  if (!HOSTS.has(u.hostname.toLowerCase())) return { ok: false, error: "Only github.com repositories are supported." };
  if (u.username || u.password || u.port) return { ok: false, error: `That does not look like a GitHub link. ${REPO_URL_HELP}` };

  const parts = u.pathname.split("/").filter(Boolean);
  if (parts.length < 2) return { ok: false, error: `Add the repository name. ${REPO_URL_HELP}` };
  if (parts.length > 2 && !EXTRA_OK.has(parts[2])) {
    return { ok: false, error: `That link does not point at a repository. ${REPO_URL_HELP}` };
  }
  return build(parts[0], parts[1]);
}
