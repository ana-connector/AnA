"use client";

import { useState } from "react";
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
  if (!text.trim()) return null;

  return (
    <div className="ms-4">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
        className="flex w-full cursor-pointer items-center gap-2 rounded-sm px-2 py-2 text-left text-base text-muted-foreground focus-visible:outline focus-visible:outline-2 focus-visible:outline-ring"
      >
        {open ? <ChevronDownIcon className="size-4" /> : <ChevronRightIcon className="size-4" />}
        <BrainIcon className="size-4" />
        <span className={streaming ? "shimmer" : undefined}>
          {streaming ? "Thinking…" : "생각 과정"}
        </span>
        <span className="ml-auto">{text.length.toLocaleString()}자</span>
      </button>
      {open && (
        <pre className="ms-4 max-h-64 overflow-auto px-2 py-2 text-base leading-relaxed whitespace-pre-wrap text-muted-foreground">
          {text}
        </pre>
      )}
    </div>
  );
}
