const KEY = "warden.pendingRepoUrl";

export function savePendingRepo(url: string): void {
  try {
    sessionStorage.setItem(KEY, url);
  } catch {
    /* storage unavailable: user just pastes again */
  }
}

/** Returns and clears the URL pasted before sign-in, if any. */
export function takePendingRepo(): string | null {
  try {
    const v = sessionStorage.getItem(KEY);
    if (v) sessionStorage.removeItem(KEY);
    return v;
  } catch {
    return null;
  }
}
