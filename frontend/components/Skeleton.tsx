/** Hatched placeholder block (pulses only when motion is allowed). */
export function Skeleton({ className = "" }: { className?: string }) {
  return <div aria-hidden className={`skeleton bg-hatched rounded-card ${className}`} />;
}
