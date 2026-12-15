import type { ReactNode } from "react";

/** Full-width sage sheet; content is centered in the same container as DarkHeader. */
export function Panel({ children }: { children: ReactNode }) {
  return (
    <section className="flex w-full flex-1 flex-col rounded-t-panel bg-bg-panel pb-xl pt-xl text-ink">
      <div className="mx-auto flex w-full max-w-5xl flex-1 flex-col gap-lg px-lg">{children}</div>
    </section>
  );
}
