'use client';
import { useState, type CSSProperties } from 'react';
import { Popover } from '@base-ui/react/popover';
import { motion, useReducedMotion } from 'motion/react';
import { HugeiconsIcon } from '@hugeicons/react';
import { ArrowUp01Icon } from '@hugeicons/core-free-icons';

export interface ContextItem {
  label: string;
  tokens: number;
  color?: string;
}
export interface ContextMeterProps {
  items?: readonly ContextItem[];
  limit?: number;
  title?: string;
  defaultOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  onSelect?: (item: ContextItem | null) => void;
  segments?: number;
  showRemaining?: boolean;
  width?: number;
  radius?: number;
  duration?: number;
  color?: string;
  surfaceColor?: string;
  className?: string;
  style?: CSSProperties;
}

const examples = [
  { label: 'Conversation', tokens: 43200 },
  { label: 'Files', tokens: 24800 },
  { label: 'Tool calls', tokens: 10800 },
  { label: 'Instructions', tokens: 3120 }
];
const palette = ['#688dff', '#3ec8ab', '#ffb254', '#c68fff'];
const amount = (n: number) => (Number.isFinite(n) ? Math.max(0, Math.round(n)) : 0);
const format = (n: number) => n.toLocaleString('ko-KR');

export default function ContextMeter({
  items = examples,
  limit = 128000,
  title = 'Context window',
  defaultOpen = false,
  onOpenChange,
  onSelect,
  segments = 48,
  showRemaining = true,
  width = 320,
  radius = 22,
  duration = 360,
  surfaceColor = 'light-dark(#f5f5f6, #19191b)',
  color = 'light-dark(#18181b, #fafafa)',
  className = '',
  style
}: ContextMeterProps = {}) {
  const [open, setOpen] = useState(defaultOpen);
  const [hover, setHover] = useState(-1);
  const [focused, setFocused] = useState(-1);
  const [pinned, setPinned] = useState(-1);
  const max = Math.max(1, amount(limit));
  const count = Math.max(16, Math.min(96, amount(segments)));
  const data = items.map((item, i) => ({
    ...item,
    tokens: amount(item.tokens),
    color: item.color ?? palette[i % palette.length]
  }));
  const cumulative = [0];
  for (const item of data) {
    cumulative.push(cumulative[cumulative.length - 1] + item.tokens);
  }
  const total = cumulative[cumulative.length - 1];
  const ends = cumulative.slice(1).map(tokens => tokens / max);
  const current = hover >= 0 ? hover : focused >= 0 ? focused : pinned;
  const chosen = data[current];
  const percentage = (value: number) => {
    const pct = Math.round((value / max) * 100);
    return pct > 999 ? '999%+' : `${pct}%`;
  };
  const over = total > max;
  const pctText = percentage(chosen?.tokens ?? total);
  const reduce = useReducedMotion();
  const time = reduce ? 0 : Math.max(0, duration) / 1000;
  const changeOpen = (next: boolean) => {
    if (!next) {
      setHover(-1);
      setFocused(-1);
      setPinned(-1);
      if (pinned !== -1) onSelect?.(null);
    }
    setOpen(next);
    onOpenChange?.(next);
  };
  const meterStyle = {
    '--cm-ink': color,
    '--cm-bg': surfaceColor,
    '--cm-muted': 'color-mix(in srgb, var(--cm-ink) 68%, transparent)',
    '--cm-empty': 'color-mix(in srgb, var(--cm-ink) 14%, transparent)',
    '--cm-alert': 'light-dark(#ba3538, #ff8888)',
    '--cm-radius': `${radius}px`,
    ...style
  } as CSSProperties;
  const ring = (detailed: boolean) => (
    <svg viewBox="0 0 80 80" width="100%" height="100%" aria-hidden="true">
      {Array.from({ length: count }, (_, i) => {
        const owner = ends.findIndex(end => end > (i + 0.5) / count);
        const segment = data[owner];
        const lit = detailed && chosen && owner === current;
        return (
          <g key={i} transform={`rotate(${(360 * i) / count} 40 40)`}>
            <motion.line
              x1="40"
              y1="3"
              x2="40"
              y2="12"
              stroke={segment?.color ?? 'var(--cm-empty)'}
              strokeWidth={Math.min(5, 138 / count)}
              strokeLinecap="round"
              initial={false}
              animate={{ opacity: detailed && chosen && !lit ? 0.24 : 1, y2: lit ? 15 : 12 }}
              transition={{ duration: time * 0.5 }}
            />
          </g>
        );
      })}
    </svg>
  );

  return (
    <Popover.Root open={open} onOpenChange={changeOpen}>
      <Popover.Trigger
        className={`inline-flex min-h-11 cursor-pointer touch-manipulation items-center gap-1.5 rounded-full px-2.5 text-xs font-medium tabular-nums text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring ${className}`}
        style={meterStyle}
        aria-label={`${title}, ${format(total)} / ${format(max)} 토큰 사용${over ? ', 한도 초과' : ''}`}
      >
        <span className="size-5 shrink-0">{ring(false)}</span>
        <span style={{ color: over ? 'var(--cm-alert)' : undefined }}>컨텍스트 {percentage(total)}</span>
        <HugeiconsIcon icon={ArrowUp01Icon} size={12} strokeWidth={1.85} aria-hidden="true"
          className={open ? 'rotate-180' : undefined} />
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Positioner
          side="top"
          align="end"
          sideOffset={4}
          collisionPadding={12}
          collisionAvoidance={{ side: 'none', align: 'shift', fallbackAxisSide: 'none' }}
          className="z-50"
        >
          <Popover.Popup
            initialFocus={(interaction) => interaction === 'keyboard'}
            className="max-h-[var(--available-height)] max-w-[var(--available-width)] origin-[var(--transform-origin)] overflow-y-auto overscroll-contain rounded-[var(--cm-radius)] border bg-[var(--cm-bg)] p-2 text-[var(--cm-ink)] shadow-lg motion-safe:transition-[opacity,scale] motion-safe:duration-150 data-[starting-style]:scale-95 data-[starting-style]:opacity-0 data-[ending-style]:scale-95 data-[ending-style]:opacity-0"
            style={{ ...meterStyle, width }}
          >
            <div className="flex items-center gap-3 px-2 pb-2 pt-1">
              <div className="relative grid size-14 shrink-0 place-items-center" aria-hidden="true">
                {ring(true)}
                <span className="absolute text-xs font-semibold tabular-nums"
                  style={{ color: over && !chosen ? 'var(--cm-alert)' : undefined }}>{pctText}</span>
              </div>
              <div className="min-w-0">
                <Popover.Title className="text-sm font-semibold">{title}</Popover.Title>
                <p className="text-xs tabular-nums text-[var(--cm-muted)]">
                  {chosen ? `${chosen.label} · ${format(chosen.tokens)} 토큰` : `${format(total)} / ${format(max)} 토큰`}
                </p>
              </div>
            </div>
            <div className="grid gap-0.5 rounded-lg bg-background p-1" onPointerLeave={() => setHover(-1)}>
              {data.map((item, i) => (
                <button
                  key={i}
                  type="button"
                  className="box-border cursor-pointer touch-manipulation [-webkit-tap-highlight-color:transparent] border-0 m-0 [font-family:inherit] flex items-center gap-[9px] [padding:0_10px] min-w-0 min-h-11 rounded-md [color:inherit] bg-transparent tracking-[-.01em] text-[13px] text-left tabular-nums motion-safe:[transition:background_160ms_ease] data-[active]:[background:color-mix(in_srgb,var(--cm-ink)_7%,transparent)] focus-visible:[outline:2px_solid_color-mix(in_srgb,currentColor_40%,transparent)] focus-visible:[outline-offset:1px]"
                  data-active={current === i ? '' : undefined}
                  aria-pressed={pinned === i}
                  onPointerMove={e => {
                    if (e.pointerType === 'mouse') setHover(i);
                  }}
                  onFocus={e => {
                    if (e.currentTarget.matches(':focus-visible')) setFocused(i);
                  }}
                  onBlur={() => setFocused(-1)}
                  onClick={() => {
                    const next = pinned === i ? -1 : i;
                    setPinned(next);
                    onSelect?.(items[next] ?? null);
                  }}
                >
                  <span className="w-[9px] h-[9px] shrink-0 rounded-[3px]" style={{ background: item.color }} />
                  <span className="min-w-0 overflow-hidden text-ellipsis whitespace-nowrap flex-1">{item.label}</span>
                  <span className="flex w-[24%] h-[5px] rounded-[5px] [background:var(--cm-empty)] overflow-hidden">
                    <motion.span
                      initial={false}
                      animate={{
                        width: `${Math.min(100, (item.tokens / max) * 100)}%`,
                        opacity: chosen && current !== i ? 0.45 : 1
                      }}
                      className="block h-full [border-radius:inherit]"
                      style={{ background: item.color }}
                      transition={{ duration: time * 0.55 }}
                    />
                  </span>
                  <span className="min-w-[52px] [text-align:right] text-[12px] font-[500] tracking-[-.02em]">
                    {format(item.tokens)}
                  </span>
                </button>
              ))}
              {(!data.length || showRemaining || over) && (
                <div
                  className="flex justify-between items-center gap-[8px] [padding:9px_10px_8px] text-[12px] leading-[16px] [color:var(--cm-muted)]"
                  onPointerEnter={() => setHover(-1)}
                  style={{ color: over ? 'var(--cm-alert)' : undefined }}
                >
                  <span>{over ? '한도 초과' : '남은 예산'}</span>
                  <span>{format(Math.abs(max - total))} 토큰</span>
                </div>
              )}
            </div>
          </Popover.Popup>
        </Popover.Positioner>
      </Popover.Portal>
    </Popover.Root>
  );
}

