export type AvatarTone = "blue" | "green";

const tones: Record<AvatarTone, string> = {
  blue: "bg-chip-blue",
  green: "bg-chip-green",
};

function initials(name: string) {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] ?? "") + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
}

export function AvatarChip({ name, tone = "blue" }: { name: string; tone?: AvatarTone }) {
  return (
    <span
      aria-label={name}
      className={`inline-flex h-10 w-10 items-center justify-center rounded-card text-sm font-bold text-ink ${tones[tone]}`}
    >
      {initials(name)}
    </span>
  );
}
