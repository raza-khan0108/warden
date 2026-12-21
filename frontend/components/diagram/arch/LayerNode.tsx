"use client";

import type { Node, NodeProps } from "@xyflow/react";

export type LayerNodeData = { title: string; tint: string; dim: boolean; [k: string]: unknown };
export type LayerFlowNode = Node<LayerNodeData, "layer">;

export function LayerNode({ data }: NodeProps<LayerFlowNode>) {
  return (
    <div
      data-testid="layer-node"
      className={
        "relative h-full w-full overflow-hidden rounded-card border-2 border-line bg-bg-hatch transition-opacity motion-reduce:transition-none " +
        (data.dim ? "opacity-60" : "opacity-100")
      }
    >
      <span aria-hidden className="absolute inset-y-0 left-0 w-1.5" style={{ backgroundColor: data.tint }} />
      <h3 className="px-lg pt-sm text-xs font-bold uppercase tracking-wider text-muted">{data.title}</h3>
    </div>
  );
}
