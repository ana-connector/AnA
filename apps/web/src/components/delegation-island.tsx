"use client";

import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import { AlertTriangleIcon, CheckIcon, Clock3Icon, LoaderCircleIcon } from "lucide-react";
import AgentRelay from "@/components/react-bits/AgentRelay";
import type { Delegation, DelegationItem } from "@/lib/delegation";
import { cn } from "@/lib/utils";

/** The one place delegated work shows up: a pill pinned to the top of the
 *  conversation that counts what is running and, on hover, keyboard focus or
 *  tap, opens into the Agent Relay card for reaching any of those tasks. */
export function DelegationIsland({ delegation, onOpen }: {
  delegation: Delegation;
  onOpen: (item: DelegationItem) => void;
}) {
  const { items, running, queued, done, total, attention } = delegation;
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const [hover, setHover] = useState(false);
  const [focused, setFocused] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [picked, setPicked] = useState<string>();
  const suppressFocus = useRef(false);
  useEffect(() => {
    if (!pinned) return;
    const close = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setPinned(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [pinned]);

  const open = hover || focused || pinned;
  const selected = items.find((item) => item.id === picked) ?? items[0];
  const agents = useMemo(() => items.map((item) => ({
    id: item.id, name: item.title, task: item.detail, color: item.color,
  })), [items]);

  if (!items.length) return null;

  const close = () => { setPinned(false); setHover(false); setFocused(false); };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "Escape" || !open) return;
    event.stopPropagation();
    close();
    suppressFocus.current = true;
    trigger.current?.focus({ preventScroll: true });
    suppressFocus.current = false;
  };
  // The relay selects on arrow keys, so a change only moves the highlight;
  // activating an option (click, Enter, Space) is what opens the task.
  const onActivate = (event: MouseEvent) => {
    const option = (event.target as Element).closest("[role=radio]");
    const index = option ? Array.prototype.indexOf.call(option.parentElement?.children ?? [], option) : -1;
    const item = items[index];
    if (!item) return;
    setPicked(item.id);
    if (item.openable) { onOpen(item); close(); }
  };

  const Icon = running > 0 ? LoaderCircleIcon : queued > 0 ? Clock3Icon : attention > 0 ? AlertTriangleIcon : CheckIcon;
  const summary = running > 0 ? String(running) : queued > 0 ? `대기 ${queued}` : attention > 0 ? `확인 필요 ${attention}` : `완료 ${done}/${total}`;
  const spoken = running > 0 ? `실행 중인 위임 작업 ${running}개`
    : queued > 0 ? `대기 중인 위임 작업 ${queued}개`
    : attention > 0 ? `확인이 필요한 위임 작업 ${attention}개` : `위임 작업 ${total}개 중 ${done}개 완료`;

  return (
    <div data-slot="delegation-island" className="pointer-events-none absolute inset-x-0 top-2 z-30 flex justify-center px-3 pt-[env(safe-area-inset-top)]">
      <div
        ref={root}
        data-open={open ? "" : undefined}
        className={cn(
          "pointer-events-auto min-w-0 overflow-hidden border border-border bg-popover text-popover-foreground shadow-lg",
          "w-[min(26rem,calc(100vw-1.5rem))] motion-safe:animate-in motion-safe:fade-in-0 motion-safe:slide-in-from-top-2",
          "motion-safe:transition-[max-width,border-radius] motion-safe:duration-300 motion-safe:ease-[cubic-bezier(.2,.8,.2,1)]",
          open ? "max-w-full rounded-3xl" : "max-w-36 rounded-full",
        )}
        onKeyDown={onKeyDown}
        onPointerEnter={(event) => { if (event.pointerType === "mouse") setHover(true); }}
        onPointerLeave={(event) => { if (event.pointerType === "mouse") setHover(false); }}
        onFocus={(event) => { if (!suppressFocus.current && event.target.matches(":focus-visible")) setFocused(true); }}
        onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false); }}
      >
        <button
          ref={trigger}
          type="button"
          aria-expanded={open}
          aria-label={spoken}
          onClick={() => setPinned((value) => !value)}
          className="flex min-h-10 w-full items-center gap-2 px-4 text-sm font-medium whitespace-nowrap focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
        >
          <Icon aria-hidden className={cn("size-4 shrink-0", running > 0 && "text-primary motion-safe:animate-spin", running === 0 && attention > 0 && "text-destructive")} />
          <span aria-hidden className="tabular-nums">{summary}</span>
          {open && <span aria-hidden className="ml-auto min-w-0 truncate text-xs font-normal text-muted-foreground">위임 작업 · 완료 {done}/{total}</span>}
        </button>
        <div className={cn(
          "grid motion-safe:transition-[grid-template-rows,opacity,visibility] motion-safe:duration-300",
          open ? "visible grid-rows-[1fr] opacity-100" : "invisible grid-rows-[0fr] opacity-0",
        )}>
          <div className="min-h-0 overflow-hidden">
            <div className="flex max-h-[min(60svh,30rem)] min-w-0 flex-col gap-2 px-3 pb-3">
              <div className="flex min-h-0 justify-center overflow-y-auto overscroll-contain py-1" onClick={onActivate}>
                <AgentRelay agents={agents} value={selected?.id} onChange={setPicked} label="위임" ariaLabel="위임 작업" width={392} />
              </div>
              {selected && (
                <div aria-live="polite" className="min-w-0 shrink-0 space-y-0.5 border-t border-border pt-2 text-xs">
                  <p className="line-clamp-2 font-medium wrap-anywhere">{selected.title}</p>
                  <p className="text-muted-foreground">{selected.statusLabel}{selected.commit ? ` · ${selected.commit}` : ""}</p>
                  {selected.branch && <p className="font-mono break-all text-muted-foreground">{selected.branch}</p>}
                  {selected.note && <p className="line-clamp-3 text-muted-foreground wrap-anywhere">{selected.note}</p>}
                  {selected.verification && <p className="text-muted-foreground wrap-anywhere">{selected.verification}</p>}
                  <p className="text-muted-foreground">{selected.openable ? "선택하면 작업 화면이 열립니다" : "열 수 있는 작업 화면이 없습니다"}</p>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
