"use client";

import { useLayoutEffect, useRef, type ComponentProps, type ReactNode } from "react";
import { CheckIcon, CircleDashedIcon, CircleIcon, Clock3Icon, LoaderCircleIcon, XIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";

export function WorkspaceAction({ caption, shortcut, className, children, ...props }: ComponentProps<typeof Button> & {
  caption: string;
  shortcut?: string;
}) {
  return <Tooltip>
    <TooltipTrigger render={<Button {...props} className={cn("workspace-action workbench-touch shrink-0", className)} aria-label={props["aria-label"] ?? caption} />}>
      {children}
    </TooltipTrigger>
    <TooltipContent side="bottom" sideOffset={7}>
      {caption}{shortcut && <kbd className="rounded bg-background/15 px-1.5 py-0.5 font-mono text-[10px]">{shortcut}</kbd>}
    </TooltipContent>
  </Tooltip>;
}

/** Shared moving selection for route links and inline groups of controls. */
export function SelectionRail({ children, className, label, selected }: {
  children: ReactNode; className?: string; label: string; selected: string;
}) {
  const rail = useRef<HTMLDivElement>(null);
  const indicator = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    const node = rail.current;
    const marker = indicator.current;
    if (!node || !marker) return;
    const active = Array.from(node.querySelectorAll<HTMLElement>("[data-rail-value]"))
      .find((item) => item.dataset.railValue === selected);
    if (!active) {
      marker.dataset.ready = "false";
      return;
    }
    const measure = () => {
      marker.style.setProperty("--indicator-x", `${active.offsetLeft}px`);
      marker.style.setProperty("--indicator-y", `${active.offsetTop}px`);
      marker.style.setProperty("--indicator-w", `${active.offsetWidth}px`);
      marker.style.setProperty("--indicator-h", `${active.offsetHeight}px`);
      marker.dataset.ready = "true";
    };
    measure();
    const scroller = node.parentElement;
    if (scroller) {
      const left = active.offsetLeft;
      const right = left + active.offsetWidth;
      if (right > scroller.scrollLeft + scroller.clientWidth) {
        scroller.scrollLeft = right - scroller.clientWidth;
      } else if (left < scroller.scrollLeft) {
        scroller.scrollLeft = left;
      }
    }
    const resize = new ResizeObserver(measure);
    resize.observe(node);
    for (const item of node.querySelectorAll("[data-rail-value]")) resize.observe(item);
    return () => resize.disconnect();
  }, [selected]);

  return <div className={cn("workbench-nav min-w-0 overflow-x-auto", className)} role="group" aria-label={label}>
    <div ref={rail} className="relative flex w-max min-w-full items-center gap-1 rounded-md bg-muted/70 p-1">
      <span ref={indicator} data-ready="false" aria-hidden className="workbench-indicator" />
      {children}
    </div>
  </div>;
}

export function TaskStatusMark({ state }: { state: string }) {
  const Icon = state === "done" || state === "merged" ? CheckIcon
    : state === "running" ? LoaderCircleIcon
    : state === "error" || state === "failed" || state === "conflict" ? XIcon
    : state === "queued" || state === "blocked" ? Clock3Icon
    : state === "empty" ? CircleIcon : CircleDashedIcon;
  return <Icon data-state={state} aria-hidden className={cn(
    "workbench-task-glyph size-3.5 shrink-0",
    state === "done" || state === "merged" ? "text-emerald-700 dark:text-emerald-400"
      : state === "running" ? "text-primary" : "",
  )} />;
}

export function ActivityLattice() {
  return <span aria-hidden className="workbench-lattice flex h-3 shrink-0 items-stretch gap-0.5 text-primary">
    <span className="w-0.5 rounded-full" /><span className="w-0.5 rounded-full" />
    <span className="w-0.5 rounded-full" /><span className="w-0.5 rounded-full" />
    <span className="w-0.5 rounded-full" />
  </span>;
}
