import "./globals.css";
import type { ReactNode } from "react";

export const metadata = { title: "Warden", description: "AI Software Engineering Command Center" };

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body className="bg-bg-cream text-ink min-h-screen">{children}</body>
    </html>
  );
}
