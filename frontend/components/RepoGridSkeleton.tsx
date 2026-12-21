import { Skeleton } from "./Skeleton";

export function RepoGridSkeleton() {
  return (
    <div role="status" aria-label="Loading repositories" className="grid grid-cols-1 gap-md md:grid-cols-2 xl:grid-cols-3">
      <Skeleton className="h-40" />
      <Skeleton className="hidden h-40 md:block" />
      <Skeleton className="hidden h-40 xl:block" />
    </div>
  );
}
