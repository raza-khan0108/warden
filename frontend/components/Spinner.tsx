/** Small busy ring. Inherits text colour; stops spinning under prefers-reduced-motion. */
export function Spinner({ className = "" }: { className?: string }) {
  return (
    <span
      aria-hidden
      data-testid="spinner"
      className={`spinner inline-block h-4 w-4 shrink-0 rounded-pill border-2 border-current border-t-transparent ${className}`}
    />
  );
}
