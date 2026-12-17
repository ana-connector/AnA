"use client";

import { useEffect, useState } from "react";
import { BrainIcon, ChevronDownIcon, ChevronRightIcon } from "lucide-react";

/** The agent's thinking, collapsed by default.
 *
 *  Shown separately from the answer rather than mixed into it: it is useful
 *  while a long turn runs and noise afterwards, which is exactly what a
 *  collapsed block is for. `streaming` shimmers the label so a silent turn
 *  still looks alive. */
export function Reasoning({
  text,
  streaming = false,
}: {
  text: string;
  streaming?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [startedAt] = useState(() => Date.now());
  const [elapsed, setElapsed] = useState(0);
  useEffect(() => {
    if (!streaming) return;
    const timer = window.setInterval(() => setElapsed(Math.floor((Date.now() - startedAt) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [streaming, startedAt]);
  if (!text.trim()) return null;

  return (
    <div className="min-w-0">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="workspace-action workbench-touch flex w-full cursor-pointer items-center gap-2 rounded-lg py-2 text-left text-base text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
      >
        {open ? <ChevronDownIcon className="size-4" /> : <ChevronRightIcon className="size-4" />}
        <BrainIcon className="size-4" />
        <span className={streaming ? "shimmer" : undefined}>
          {streaming ? "생각 중…" : "생각 과정"}
        </span>
        {streaming && <span className="text-sm tabular-nums">{Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, "0")}</span>}
        <span className="ml-auto text-sm tabular-nums">{text.length.toLocaleString()}자</span>
      </button>
      {open && (
        <pre className="workbench-expand max-h-64 overflow-auto py-3 font-sans text-base leading-relaxed whitespace-pre-wrap wrap-anywhere text-muted-foreground">
          {text}
        </pre>
      )}
    </div>
  );
}
