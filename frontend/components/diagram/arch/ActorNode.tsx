"use client";

import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";

export type ActorNodeData = { label: string; dim: boolean; [k: string]: unknown };
export type ActorFlowNode = Node<ActorNodeData, "actor">;

const hidden = "!pointer-events-none !h-1 !w-1 !min-h-0 !min-w-0 !border-0 !bg-transparent";

export function ActorNode({ data }: NodeProps<ActorFlowNode>) {
  return (
    <div
      data-testid="actor-node"
      title={data.label}
      className={
        "flex h-full w-full items-center justify-center rounded-pill border-2 border-line bg-bg-dark p-xs text-center text-xs font-bold text-light transition-opacity motion-reduce:transition-none " +
        (data.dim ? "opacity-30" : "opacity-100")
      }
    >
      <span className="line-clamp-3 break-words">{data.label}</span>
      <Handle type="source" position={Position.Bottom} isConnectable={false} className={hidden} />
      <Handle type="target" position={Position.Top} isConnectable={false} className={hidden} />
    </div>
  );
}
