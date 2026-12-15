import type { Config } from "tailwindcss";

const config: Config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        bg: {
          cream: "var(--bg-cream)",
          dark: "var(--bg-dark)",
          card: "var(--bg-card)",
          panel: "var(--bg-panel)",
          "panel-light": "var(--bg-panel-light)",
          hatch: "var(--bg-hatch)",
        },
        muted: { DEFAULT: "var(--text-muted)", dark: "var(--text-muted-dark)" },
        danger: "var(--danger)",
        overlay: "var(--overlay)",
        line: "var(--border-soft)",
        accent: {
          // Function form so `bg-accent/15` works with a CSS-variable colour;
          // without an opacity modifier it renders exactly var(--accent).
          DEFAULT: (({ opacityValue }: { opacityValue?: string }) =>
            opacityValue === undefined || opacityValue === "1"
              ? "var(--accent)"
              : `color-mix(in srgb, var(--accent) calc(${opacityValue} * 100%), transparent)`) as unknown as string,
          hover: "var(--accent-hover)",
        },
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
      borderRadius: {
        card: "var(--radius-card)",
        panel: "var(--radius-panel)",
        field: "var(--radius-field)",
        pill: "var(--radius-pill)",
      },
      fontFamily: { sans: ["var(--font-sans)"], mono: ["var(--font-mono)"] },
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
