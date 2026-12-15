"use client";

import { useEffect, useState } from "react";
import { exactTime, relativeTime } from "../lib/time";

/** "2 min ago" with the exact timestamp in the title; refreshes every 30 s. */
export function RelativeTime({ iso, className }: { iso: string | null; className?: string }) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 30000);
    return () => clearInterval(t);
  }, []);
  if (!iso) return null;
  return (
    <time dateTime={iso} title={exactTime(iso)} className={className}>
      {relativeTime(iso, now)}
    </time>
  );
}
