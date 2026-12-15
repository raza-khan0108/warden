export function EmptyRow({ label }: { label: string }) {
  return (
    <div className="bg-hatched rounded-pill px-lg py-sm text-center text-sm text-muted">
      {label}
    </div>
  );
}
