"use client";

import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";

export type ArchNodeData = {
  name: string;
  path: string | null;
  external: boolean;
  dim: boolean;
  selected: boolean;
  [k: string]: unknown;
};
export type ArchFlowNode = Node<ArchNodeData, "arch">;

const hidden = "!pointer-events-none !h-1 !w-1 !min-h-0 !min-w-0 !border-0 !bg-transparent";

export function ArchNode({ data }: NodeProps<ArchFlowNode>) {
  const { name, path, external, dim, selected } = data;
  return (
    <div
      title={path ? `${name} (${path})` : name}
      data-testid="arch-node"
      data-selected={selected ? "true" : undefined}
      className={
        "flex h-full w-full cursor-pointer flex-col justify-center gap-0.5 rounded-card border-2 bg-bg-card px-md text-ink transition-opacity motion-reduce:transition-none " +
        (selected ? "border-accent " : external ? "border-dashed border-line " : "border-line ") +
        (dim ? "opacity-30" : "opacity-100")
      }
    >
      <Handle type="target" position={Position.Top} isConnectable={false} className={hidden} />
      <span className="truncate text-[14px] font-bold tracking-tight">{name}</span>
      {path && <span className="truncate font-mono text-[12px] text-muted">{path}</span>}
      <Handle type="source" position={Position.Bottom} isConnectable={false} className={hidden} />
    </div>
  );
}
