"use client";

import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";

export type FolderNodeData = {
  label: string;
  folder: string;
  count: number;
  collapsed: boolean;
  dim: boolean;
  matchCount: number;
  onToggle: (folder: string) => void;
  [k: string]: unknown;
};
export type FolderFlowNode = Node<FolderNodeData, "folder">;

const hidden = "!pointer-events-none !h-1 !w-1 !min-h-0 !min-w-0 !border-0 !bg-transparent";

export function FolderNode({ data }: NodeProps<FolderFlowNode>) {
  const { label, folder, count, collapsed, dim, matchCount, onToggle } = data;
  return (
    <div
      data-testid="folder-node"
      data-collapsed={collapsed ? "true" : "false"}
      className={
        "h-full w-full rounded-card border-2 transition-opacity motion-reduce:transition-none " +
        (matchCount > 0 ? "border-accent " : "border-line ") + +
        (collapsed ? "bg-bg-hatch " : "bg-hatched ") +
        (dim ? "opacity-40" : "opacity-100")
      }
    >
      <Handle type="target" position={Position.Left} isConnectable={false} className={hidden} />
      <button
        type="button"
        aria-expanded={!collapsed}
        aria-label={`${collapsed ? "Expand" : "Collapse"} folder ${label}, ${count} files`}
        onClick={(e) => {
          e.stopPropagation();
          onToggle(folder);
        }}
        className="nodrag nopan flex w-full items-center gap-xs rounded-card px-md py-xs text-left"
      >
        <span aria-hidden className="text-xs font-bold text-accent">
          {collapsed ? "+" : "-"}
        </span>
        <span className="min-w-0 flex-1 truncate text-lg font-bold tracking-tight text-ink" title={label}>{label}</span>
        <span className="shrink-0 rounded-pill bg-status-active px-xs text-[11px] font-bold text-status-active-text">
          {count}
        </span>
      </button>
      {collapsed && <p className="px-md text-sm text-muted" title={label}>{count} files{matchCount > 0 ? `, ${matchCount} ${matchCount === 1 ? "match" : "matches"}` : ", click to expand"}</p>}
      <Handle type="source" position={Position.Right} isConnectable={false} className={hidden} />
    </div>
  );
}
