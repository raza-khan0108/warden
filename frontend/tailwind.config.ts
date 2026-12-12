import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: { cream: "var(--bg-cream)", dark: "var(--bg-dark)" },
        line: "var(--border-soft)",
        accent: { DEFAULT: "var(--accent)", hover: "var(--accent-hover)" },
        ink: "var(--text-dark)",
        light: "var(--text-light)",
        chip: { blue: "var(--chip-blue)", green: "var(--chip-green)" },
        status: {
          pending: "var(--status-pending-bg)",
          "pending-text": "var(--status-pending-text)",
          active: "var(--status-active-bg)",
          "active-text": "var(--status-active-text)",
        },
      },
      borderRadius: { card: "var(--radius-card)", pill: "var(--radius-pill)" },
      spacing: {
        xs: "var(--space-xs)",
        sm: "var(--space-sm)",
        md: "var(--space-md)",
        lg: "var(--space-lg)",
        xl: "var(--space-xl)",
      },
    },
  },
  plugins: [],
};
export default config;
