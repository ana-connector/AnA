"use client";

import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent } from "react";
import StatusMark from "@/components/react-bits/StatusMark";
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
  const { items, running, queued, done, total, failed, review, cancelled } = delegation;
  const root = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const [hover, setHover] = useState(false);
  const [focused, setFocused] = useState(false);
  const [pinned, setPinned] = useState(false);
  const [picked, setPicked] = useState<string>();
  const suppressFocus = useRef(false);
  const leaveTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const cancelLeave = () => clearTimeout(leaveTimer.current);
  useEffect(() => () => clearTimeout(leaveTimer.current), []);
  useEffect(() => {
    if (!pinned) return;
    const close = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) setPinned(false);
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, [pinned]);

  const hasItems = items.length > 0;
  // Many tasks scroll without a bar: the edges fade where more is hidden.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const fade = () => {
      const edge = (distance: number) => `${Math.min(24, Math.max(0, distance))}px`;
      el.style.setProperty("--fade-top", edge(el.scrollTop));
      el.style.setProperty("--fade-bottom", edge(el.scrollHeight - el.clientHeight - el.scrollTop));
    };
    fade();
    el.addEventListener("scroll", fade, { passive: true });
    const observer = new ResizeObserver(fade);
    observer.observe(el);
    if (el.firstElementChild) observer.observe(el.firstElementChild);
    return () => { el.removeEventListener("scroll", fade); observer.disconnect(); };
  }, [hasItems]);

  const open = hover || focused || pinned;
  const selected = items.find((item) => item.id === picked) ?? items[0];
  const agents = useMemo(() => items.map((item) => ({
    id: item.id, name: item.title, task: item.detail, color: item.color,
  })), [items]);

  if (!items.length) return null;

  const close = () => { cancelLeave(); setPinned(false); setHover(false); setFocused(false); };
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

  const status = running > 0 ? "running" : queued > 0 ? "pending" : failed > 0 ? "failed" : review > 0 ? "review" : cancelled > 0 ? "cancelled" : "done";
  const groups: [number, string, string][] = [
    [running, "실행 중인", ""], [queued, "대기 중인", `대기 ${queued}`], [failed, "실패한", `실패 ${failed}`],
    [review, "병합 대기 중인", `병합 대기 ${review}`], [cancelled, "취소된", `취소 ${cancelled}`],
  ];
  const parts = groups.filter(([count, , text]) => count > 0 && text).map(([, , text]) => text);
  const summary = running > 0 ? String(running) : parts.join(" · ") || `완료 ${done}/${total}`;
  const spoken = groups.filter(([count]) => count > 0).map(([count, noun]) => `${noun} 위임 작업 ${count}개`).join(", ")
    || `위임 작업 ${total}개 중 ${done}개 완료`;
  const pillWidth = running > 0 || parts.length < 2 ? "9rem" : parts.length === 2 ? "13rem" : "17rem";

  return (
    <div data-slot="delegation-island" className="pointer-events-none absolute inset-x-0 top-2 bottom-3 z-30 flex items-start justify-center px-3 pt-[env(safe-area-inset-top)]" style={{ containerType: "size" }}>
      <div
        ref={root}
        data-open={open ? "" : undefined}
        style={{ width: open ? "var(--island-width)" : pillWidth }}
        className={cn(
          "pointer-events-auto min-w-0 overflow-hidden border border-border bg-popover text-popover-foreground shadow-lg",
          "[--island-width:min(26rem,calc(100cqw-1.5rem))] max-w-full",
          "motion-safe:transition-[width,border-radius] motion-safe:duration-250 motion-safe:ease-[cubic-bezier(.2,.8,.2,1)]",
          open ? "rounded-3xl" : "rounded-[1.375rem]",
        )}
        onKeyDown={onKeyDown}
        onPointerEnter={(event) => { if (event.pointerType === "mouse") { cancelLeave(); setHover(true); } }}
        onPointerLeave={(event) => { if (event.pointerType === "mouse") leaveTimer.current = setTimeout(() => setHover(false), 120); }}
        onFocus={(event) => { if (!suppressFocus.current && event.target.matches(":focus-visible")) setFocused(true); }}
        onBlur={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false); }}
      >
        <button
          ref={trigger}
          type="button"
          aria-expanded={open}
          aria-label={spoken}
          onClick={() => setPinned((value) => !value)}
          className="relative flex min-h-11 w-full items-center gap-2 px-4 text-sm font-medium whitespace-nowrap focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
        >
          <StatusMark status={status} label={summary} size={18} strike={false} className="min-w-0 tabular-nums [&_.status-mark__label]:truncate" doneColor="var(--primary)" errorColor="var(--destructive)" reviewColor="var(--muted-foreground)" />
          <span aria-hidden className={cn("pointer-events-none absolute right-4 text-xs font-normal text-muted-foreground motion-safe:transition-[opacity,visibility] motion-safe:duration-150", open && parts.length < 2 ? "visible opacity-100 delay-100 @max-sm:hidden" : "invisible opacity-0")}>위임 작업 · 완료 {done}/{total}</span>
        </button>
        <div inert={!open} aria-hidden={!open} className={cn(
          "grid motion-safe:transition-[grid-template-rows,opacity,visibility] motion-safe:duration-250 motion-safe:ease-[cubic-bezier(.2,.8,.2,1)]",
          open ? "visible grid-rows-[1fr] opacity-100" : "invisible pointer-events-none grid-rows-[0fr] opacity-0",
        )}>
          <div className="min-h-0 overflow-hidden">
            <div className="flex max-h-[calc(max(14rem,min(40rem,100cqh-6rem))-2.75rem)] w-(--island-width) flex-col gap-2 px-3 pb-3">
              <div
                ref={scroller}
                onClick={onActivate}
                className={cn(
                  "flex min-h-0 shrink items-start justify-center overflow-y-auto overscroll-contain scroll-py-6 px-1 pt-1 pb-8 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden",
                  "[--fade-top:0px] [--fade-bottom:0px] [mask-image:linear-gradient(to_bottom,transparent,#000_var(--fade-top),#000_calc(100%-var(--fade-bottom)),transparent)]",
                )}
              >
                <AgentRelay agents={agents} value={selected?.id} onChange={setPicked} label="위임" ariaLabel="위임 작업" width={392} spacing={8} />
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
