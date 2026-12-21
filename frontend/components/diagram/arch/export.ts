import type { ArchOut } from "../../../lib/viewer";
import { ACTOR_ID, layerKey, tintFor, type Layout } from "./layout";
import { validEdges } from "./layout";

const esc = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

function token(name: string, fallback: string): string {
  if (typeof document === "undefined") return fallback;
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}
const resolve = (v: string) => {
  const m = /^var\((--[\w-]+)\)$/.exec(v);
  return m ? token(m[1], "gray") : v;
};
const clip = (s: string, n: number) => (s.length > n ? s.slice(0, n - 1) + "..." : s);

/** Standalone SVG of the architecture diagram, built from escaped strings. */
export function buildArchSvg(arch: ArchOut, layout: Layout): { svg: string; width: number; height: number } {
  const pad = 24;
  const c = {
    cream: token("--bg-cream", "white"),
    card: token("--bg-card", "white"),
    hatch: token("--bg-hatch", "white"),
    line: token("--border-soft", "gray"),
    dark: token("--bg-dark", "black"),
    ink: token("--text-dark", "black"),
    muted: token("--text-muted", "gray"),
    light: token("--text-light", "white"),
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
    `<defs><marker id="ah" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L10 5L0 10z" fill="${esc(c.dark)}"/></marker></defs>`,
    `<rect width="${W}" height="${H}" fill="${esc(c.cream)}"/>`,
    `<g transform="translate(${pad} ${pad})">`,
  ];
  arch.layers.forEach((l, i) => {
    const b = boxes[layerKey(l.id)];
    if (!b) return;
    out.push(
      `<rect x="${b.ax}" y="${b.ay}" width="${b.w}" height="${b.h}" rx="22" fill="${esc(c.hatch)}" stroke="${esc(c.line)}" stroke-width="2"/>`,
      `<rect x="${b.ax}" y="${b.ay + 12}" width="6" height="${Math.max(b.h - 24, 0)}" fill="${esc(resolve(tintFor(i)))}"/>`,
      `<text x="${b.ax + 20}" y="${b.ay + 28}" font-size="11" font-weight="700" letter-spacing="1" fill="${esc(c.muted)}">${esc(l.title.toUpperCase())}</text>`,
    );
  });
  for (const e of validEdges(arch)) {
    const s = boxes[e.source];
    const t = boxes[e.target];
    if (!s || !t) continue;
    const x1 = s.ax + s.w / 2;
    const y1 = s.ay + s.h;
    const x2 = t.ax + t.w / 2;
    const y2 = t.ay;
    const my = (y1 + y2) / 2;
    out.push(
      `<path d="M${x1} ${y1} C${x1} ${my} ${x2} ${my} ${x2} ${y2}" fill="none" stroke="${esc(c.dark)}" stroke-width="1.5"${e.style === "dotted" ? ' stroke-dasharray="5 5"' : ""} marker-end="url(#ah)"/>`,
      `<text x="${(x1 + x2) / 2}" y="${my}" font-size="11" font-weight="700" text-anchor="middle" fill="${esc(c.ink)}" stroke="${esc(c.cream)}" stroke-width="4" paint-order="stroke">${esc(clip(e.label, 24))}</text>`,
    );
  }
  const node = (id: string, name: string, path: string | null, dashed: boolean) => {
    const b = boxes[id];
    if (!b) return;
    out.push(
      `<rect x="${b.ax}" y="${b.ay}" width="${b.w}" height="${b.h}" rx="22" fill="${esc(c.card)}" stroke="${esc(c.line)}" stroke-width="2"${dashed ? ' stroke-dasharray="6 4"' : ""}/>`,
      `<text x="${b.ax + 16}" y="${b.ay + (path ? 26 : 35)}" font-size="13" font-weight="700" fill="${esc(c.ink)}">${esc(clip(name, 26))}</text>`,
    );
    if (path)
      out.push(`<text x="${b.ax + 16}" y="${b.ay + 44}" font-size="11" font-family="monospace" fill="${esc(c.muted)}">${esc(clip(path, 30))}</text>`);
  };
  for (const l of arch.layers) for (const n of l.nodes) node(n.id, n.name, n.path, false);
  for (const n of arch.externals) node(n.id, n.name, n.path, true);
  const a = arch.actor && boxes[ACTOR_ID];
  if (arch.actor && a) {
    out.push(
      `<ellipse cx="${a.ax + a.w / 2}" cy="${a.ay + a.h / 2}" rx="${a.w / 2}" ry="${a.h / 2}" fill="${esc(c.dark)}"/>`,
      `<text x="${a.ax + a.w / 2}" y="${a.ay + a.h / 2 + 4}" font-size="12" font-weight="700" text-anchor="middle" fill="${esc(c.light)}">${esc(clip(arch.actor.label, 14))}</text>`,
    );
  }
  out.push("</g></svg>");
  return { svg: out.join(""), width: W, height: H };
}
