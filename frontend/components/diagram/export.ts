import type { Layout } from "./layout";
import type { Model } from "./model";

const esc = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

function token(name: string, fallback: string): string {
  if (typeof document === "undefined") return fallback;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

/** Standalone SVG of the current layout, built from escaped strings (no DOM serialisation). */
export function buildSvg(model: Model, layout: Layout): string {
  const pad = 24;
  const c = {
    card: token("--bg-card", "white"),
    hatch: token("--bg-hatch", "white"),
    line: token("--border-soft", "gray"),
    dark: token("--bg-dark", "black"),
    ink: token("--text-dark", "black"),
    panel: token("--bg-panel", "white"),
  };
  const boxes = layout.boxes;
  let maxX = layout.width;
  let maxY = layout.height;
  for (const b of Object.values(boxes)) {
    maxX = Math.max(maxX, b.ax + b.w);
    maxY = Math.max(maxY, b.ay + b.h);
  }
  const W = Math.ceil(maxX + pad * 2);
  const H = Math.ceil(maxY + pad * 2);
  const out: string[] = [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" font-family="sans-serif">`,
    `<rect width="${W}" height="${H}" fill="${esc(c.panel)}"/>`,
    `<g transform="translate(${pad} ${pad})">`,
  ];
  for (const f of model.folders) {
    const b = boxes[f.id];
    if (!b) continue;
    out.push(
      `<rect x="${b.ax}" y="${b.ay}" width="${b.w}" height="${b.h}" rx="22" fill="${esc(c.hatch)}" stroke="${esc(c.line)}" stroke-width="2"/>`,
      `<text x="${b.ax + 16}" y="${b.ay + (f.collapsed ? 28 : 26)}" font-size="14" font-weight="700" fill="${esc(c.ink)}">${esc(f.label)}</text>`,
    );
    if (f.collapsed)
      out.push(`<text x="${b.ax + 16}" y="${b.ay + 48}" font-size="12" fill="${esc(c.ink)}">${f.count} files</text>`);
  }
  for (const e of model.edges) {
    const s = boxes[e.source];
    const t = boxes[e.target];
    if (!s || !t) continue;
    const x1 = s.ax + s.w;
    const y1 = s.ay + s.h / 2;
    const x2 = t.ax;
    const y2 = t.ay + t.h / 2;
    const mx = (x1 + x2) / 2;
    out.push(
      `<path d="M${x1} ${y1} C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}" fill="none" stroke="${esc(c.dark)}" stroke-opacity="0.45" stroke-width="${Math.min(1 + e.count / 3, 4)}"/>`,
    );
  }
  for (const n of model.files) {
    const b = boxes[n.id];
    if (!b) continue;
    out.push(
      `<rect x="${b.ax}" y="${b.ay}" width="${b.w}" height="${b.h}" rx="16" fill="${esc(c.card)}" stroke="${esc(c.line)}" stroke-width="2"/>`,
      `<text x="${b.ax + 12}" y="${b.ay + b.h / 2 + 5}" font-size="13" font-weight="700" fill="${esc(c.ink)}">${esc(n.label.length > 24 ? n.label.slice(0, 23) + "..." : n.label)}</text>`,
    );
  }
  out.push("</g></svg>");
  return out.join("");
}

export function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export async function svgToPng(svg: string, width: number, height: number): Promise<Blob> {
  const url = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
  try {
    const img = new Image();
    await new Promise<void>((resolve, reject) => {
      img.onload = () => resolve();
      img.onerror = () => reject(new Error("image"));
      img.src = url;
    });
    const scale = 2;
    const canvas = document.createElement("canvas");
    canvas.width = width * scale;
    canvas.height = height * scale;
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("canvas");
    ctx.scale(scale, scale);
    ctx.drawImage(img, 0, 0, width, height);
    return await new Promise<Blob>((resolve, reject) =>
      canvas.toBlob((b) => (b ? resolve(b) : reject(new Error("blob"))), "image/png"),
    );
  } finally {
    URL.revokeObjectURL(url);
  }
}
