"use client";

import { Handle, Position, type Node, type NodeProps } from "@xyflow/react";
import type { GraphNodeOut } from "../../lib/viewer";
import { LANG_DOT, LANG_LABEL, languageKey } from "./model";

export type FileNodeData = {
  node: GraphNodeOut;
  dim: boolean;
  selected: boolean;
  match: boolean;
  [k: string]: unknown;
};
export type FileFlowNode = Node<FileNodeData, "file">;

const hidden = "!pointer-events-none !h-1 !w-1 !min-h-0 !min-w-0 !border-0 !bg-transparent";

export function FileNode({ data }: NodeProps<FileFlowNode>) {
  const { node, dim, selected, match } = data;
  const lang = languageKey(node.language);
  const degree = node.in_degree + node.out_degree;
  return (
    <div
      title={node.path}
      aria-label={`${node.path}, imports ${node.out_degree}, imported by ${node.in_degree}`}
      data-testid="file-node"
      data-selected={selected ? "true" : undefined}
      data-match={match ? "true" : undefined}
      className={
        "flex h-full w-full items-center gap-xs rounded-field border-2 bg-bg-card px-sm text-ink transition-opacity motion-reduce:transition-none " +
        (selected ? "border-accent " : match ? "border-ink " : "border-line ") +
        (dim ? "opacity-30" : "opacity-100")
      }
    >
      <Handle type="target" position={Position.Left} isConnectable={false} className={hidden} />
      <span
        aria-label={LANG_LABEL[lang]}
        title={LANG_LABEL[lang]}
        className={`h-2.5 w-2.5 shrink-0 rounded-pill ${LANG_DOT[lang]}`}
      />
      <span className="min-w-0 flex-1 truncate text-[13px] font-bold tracking-tight">{node.label}</span>
      <span
        title={`${node.out_degree} imports, ${node.in_degree} imported by`}
        className="shrink-0 rounded-pill bg-status-pending px-xs text-[11px] font-bold text-status-pending-text"
      >
        {degree}
      </span>
      <Handle type="source" position={Position.Right} isConnectable={false} className={hidden} />
    </div>
  );
}
