export const SLUG_RE = /^[a-z0-9]+(-[a-z0-9]+)*$/;

export function slugify(input: string): string {
  return input
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "");
}

export function isValidSlug(slug: string): boolean {
  return SLUG_RE.test(slug);
}

// Mirrors backend OrgCreate (schemas.py): slug 2-50 chars, name 1-100 chars.
export const SLUG_MIN = 2;
export const SLUG_MAX = 50;
export const NAME_MAX = 100;

export type SlugRule = { id: string; label: string; met: boolean };

/** Per-rule status for the live checklist. Empty input satisfies nothing. */
export function slugRules(slug: string): SlugRule[] {
  const has = slug.length > 0;
  return [
    { id: "chars", label: "Lowercase letters, numbers, dashes", met: has && /^[a-z0-9-]+$/.test(slug) },
    { id: "edges", label: "No leading or trailing dash", met: has && !/^-|-$/.test(slug) },
    { id: "double", label: "No double dashes", met: has && !/--/.test(slug) },
    { id: "length", label: `${SLUG_MIN}-${SLUG_MAX} characters`, met: slug.length >= SLUG_MIN && slug.length <= SLUG_MAX },
  ];
}

/** Full gate for submit: pattern (isValidSlug) plus the backend length bounds. */
export function isSubmittableSlug(slug: string): boolean {
  return isValidSlug(slug) && slug.length >= SLUG_MIN && slug.length <= SLUG_MAX;
}
