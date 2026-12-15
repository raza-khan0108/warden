"use client";

import { useEffect, useRef, useState, type ReactNode } from "react";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Modal: bottom sheet on phones, centered card on md+. Mount it only while open
 * (state resets on reopen). Focus moves to [data-autofocus] (or first focusable),
 * is trapped, and returns to the previously focused element on unmount.
 */
export function Dialog({
  onClose,
  labelledBy,
  wide = false,
  children,
}: {
  onClose: () => void;
  labelledBy: string;
  wide?: boolean;
  children: ReactNode;
}) {
  const card = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const [entered, setEntered] = useState(false);

  useEffect(() => {
    const trigger = document.activeElement as HTMLElement | null;
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const first =
      card.current?.querySelector<HTMLElement>("[data-autofocus]") ??
      card.current?.querySelector<HTMLElement>(FOCUSABLE);
    first?.focus();
    const raf = requestAnimationFrame(() => setEntered(true));

    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        e.preventDefault();
        onCloseRef.current();
        return;
      }
      if (e.key !== "Tab" || !card.current) return;
      const items = Array.from(card.current.querySelectorAll<HTMLElement>(FOCUSABLE));
      if (items.length === 0) return;
      const firstEl = items[0];
      const last = items[items.length - 1];
      const active = document.activeElement;
      if (!card.current.contains(active)) {
        e.preventDefault();
        firstEl.focus();
      } else if (e.shiftKey && active === firstEl) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && active === last) {
        e.preventDefault();
        firstEl.focus();
      }
    }
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      cancelAnimationFrame(raf);
      document.body.style.overflow = prevOverflow;
      if (trigger?.isConnected) trigger.focus();
    };
  }, []);

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center md:items-center md:p-lg">
      <div
        data-testid="dialog-backdrop"
        aria-hidden
        onClick={() => onClose()}
        className={
          "absolute inset-0 bg-overlay transition-opacity duration-200 motion-reduce:transition-none " +
          (entered ? "opacity-100" : "opacity-0")
        }
      />
      <div
        ref={card}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
        className={
          "relative max-h-[92vh] w-full overflow-y-auto rounded-t-panel bg-bg-card p-xl text-ink transition-all duration-200 motion-reduce:transition-none md:rounded-panel " +
          (wide ? "md:max-w-4xl " : "md:max-w-lg ") +
          (entered
            ? "translate-y-0 opacity-100"
            : "translate-y-full opacity-100 md:translate-y-2 md:opacity-0")
        }
      >
        {children}
      </div>
    </div>
  );
}
