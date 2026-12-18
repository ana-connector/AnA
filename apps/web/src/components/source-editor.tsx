"use client";

import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { renderSyntax } from "@/components/syntax-text";
import { tokenize } from "@/lib/syntax";

// The native textarea exposes LF only. Reapply physical line endings to the
// edited range while leaving the unchanged prefix and suffix byte-for-byte.
function applyTextareaEdit(source: string, previous: string, next: string) {
  if (source === previous) return next;
  if (previous === next) return source;

  let start = 0;
  while (start < previous.length && start < next.length && previous[start] === next[start]) start++;
  let end = previous.length;
  let nextEnd = next.length;
  while (end > start && nextEnd > start && previous[end - 1] === next[nextEnd - 1]) {
    end--;
    nextEnd--;
  }

  let rawStart = start;
  let rawEnd = end;
  const endings: string[] = [];
  let nearby: string | undefined;
  for (const match of source.matchAll(/\r\n|\r|\n/g)) {
    const extra = match[0].length - 1;
    if (match.index < rawEnd) {
      rawEnd += extra;
      if (match.index < rawStart) {
        rawStart += extra;
        nearby = match[0];
      } else {
        endings.push(match[0]);
      }
    } else {
      nearby ??= match[0];
      break;
    }
  }
  let ending = 0;
  const replacement = next.slice(start, nextEnd).replace(/\n/g, () => endings[ending++] ?? nearby ?? "\n");
  return source.slice(0, rawStart) + replacement + source.slice(rawEnd);
}

export function SourceEditor({ name, source, language, onChange }: {
  name: string;
  source: string;
  language: string | undefined;
  onChange: (source: string) => void;
}) {
  const textarea = useRef<HTMLTextAreaElement>(null);
  const backdrop = useRef<HTMLPreElement>(null);
  const [composing, setComposing] = useState(false);
  const value = useMemo(() => source.includes("\r") ? source.replace(/\r\n?/g, "\n") : source, [source]);
  const runs = useMemo(() => composing ? undefined : tokenize(value, language), [composing, value, language]);
  const highlighted = Boolean(runs);

  const sync = () => {
    const input = textarea.current;
    const mirror = backdrop.current;
    if (!input || !mirror) return;
    mirror.style.width = `${input.clientWidth}px`;
    mirror.style.height = `${input.clientHeight}px`;
    mirror.scrollTop = input.scrollTop;
    mirror.scrollLeft = input.scrollLeft;
  };

  useLayoutEffect(() => {
    if (!highlighted || !textarea.current) return;
    sync();
    const observer = new ResizeObserver(sync);
    observer.observe(textarea.current);
    return () => observer.disconnect();
  }, [highlighted]);

  // A new line can add a scrollbar or move the caret before the scroll event.
  useLayoutEffect(sync, [runs]);

  return <div className="source-editor relative min-h-0 min-w-0 flex-1 bg-background" data-highlighted={highlighted}>
    {runs && <pre ref={backdrop} aria-hidden="true"
      className="source-editor-content pointer-events-none absolute top-0 left-0 overflow-hidden select-none">
      {renderSyntax(runs, value)}{"\n"}
    </pre>}
    <textarea ref={textarea}
      aria-label={`${name} 편집`}
      spellCheck={false}
      value={value}
      onChange={(event) => onChange(applyTextareaEdit(source, value, event.target.value))}
      onScroll={sync}
      onCompositionStart={() => setComposing(true)}
      onCompositionEnd={() => setComposing(false)}
      className="source-editor-content relative block h-full w-full resize-none bg-transparent focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
    />
  </div>;
}
