"use client";

import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from "react";
import { createPortal } from "react-dom";
import { QuoteIcon } from "lucide-react";
import { Button } from "@/components/ui/button";

const GAP = 8;

function textBlock(node: Node) {
  return (node instanceof Element ? node : node.parentElement)?.closest("[data-answer-text]");
}

function readQuote(viewport: HTMLElement, sessionId: string) {
  const selection = window.getSelection();
  if (!selection || selection.isCollapsed || selection.rangeCount !== 1) return null;

  const range = selection.getRangeAt(0);
  const start = textBlock(range.startContainer);
  const end = textBlock(range.endContainer);
  const answer = start?.closest("[data-answer-message]");
  if (!(answer instanceof HTMLElement) || answer.dataset.answerMessage !== sessionId ||
    !viewport.contains(answer) || !end || end.closest("[data-answer-message]") !== answer) return null;

  const slices: Range[] = [];
  if (start === end) {
    slices.push(range);
  } else {
    // Keep the selected parts of the text blocks, excluding any work cards or
    // app notices between them. A backward drag has the same range order.
    for (const block of answer.querySelectorAll("[data-answer-text]")) {
      if (!range.intersectsNode(block)) continue;
      const slice = document.createRange();
      slice.selectNodeContents(block);
      if (block === start) slice.setStart(range.startContainer, range.startOffset);
      if (block === end) slice.setEnd(range.endContainer, range.endOffset);
      slices.push(slice);
    }
  }
  const text = start === end ? selection.toString() : slices.map((slice) => slice.toString()).join("\n");
  if (!text.trim()) return null;

  const clip = viewport.getBoundingClientRect();
  const rects = slices.flatMap((slice) => Array.from(slice.getClientRects())).filter((rect) =>
    rect.width > 0 && rect.height > 0 && rect.bottom > Math.max(clip.top, 0) &&
    rect.top < Math.min(clip.bottom, window.innerHeight) && rect.right > Math.max(clip.left, 0) &&
    rect.left < Math.min(clip.right, window.innerWidth),
  );
  if (!rects.length) return null;
  return {
    answer, text,
    left: Math.max(clip.left, Math.min(...rects.map((rect) => rect.left))),
    top: Math.max(clip.top, Math.min(...rects.map((rect) => rect.top))),
    bottom: Math.min(clip.bottom, Math.max(...rects.map((rect) => rect.bottom))),
  };
}

export function ReplyQuoteAction({ viewportRef, sessionId, onQuote }: {
  viewportRef: RefObject<HTMLDivElement | null>;
  sessionId: string;
  onQuote: (text: string) => void;
}) {
  const [quote, setQuote] = useState<ReturnType<typeof readQuote>>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport) return;
    let mouseDown = false;
    let frame = 0;
    const schedule = (refreshOnly = false) => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (mouseDown) return;
        const next = readQuote(viewport, sessionId);
        setQuote((current) => refreshOnly && !current ? null : next);
      });
    };
    const onSelectionChange = () => { if (!mouseDown) schedule(); };
    const onPointerDown = (event: PointerEvent) => {
      if (buttonRef.current?.contains(event.target as Node)) return;
      cancelAnimationFrame(frame);
      mouseDown = event.pointerType === "mouse" && event.button === 0;
      setQuote(null);
    };
    const onPointerUp = () => {
      if (!mouseDown) return;
      mouseDown = false;
      schedule();
    };
    const dismiss = () => {
      cancelAnimationFrame(frame);
      mouseDown = false;
      setQuote(null);
    };
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === "Escape") dismiss(); };
    const refreshPosition = () => { if (buttonRef.current) schedule(true); };
    const resize = new ResizeObserver(refreshPosition);
    resize.observe(viewport);
    document.addEventListener("selectionchange", onSelectionChange);
    document.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("pointerup", onPointerUp);
    window.addEventListener("pointercancel", dismiss);
    window.addEventListener("blur", dismiss);
    document.addEventListener("keydown", onKeyDown);
    window.addEventListener("scroll", refreshPosition, true);
    window.addEventListener("resize", refreshPosition);
    return () => {
      cancelAnimationFrame(frame);
      resize.disconnect();
      document.removeEventListener("selectionchange", onSelectionChange);
      document.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("pointerup", onPointerUp);
      window.removeEventListener("pointercancel", dismiss);
      window.removeEventListener("blur", dismiss);
      document.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("scroll", refreshPosition, true);
      window.removeEventListener("resize", refreshPosition);
    };
  }, [viewportRef, sessionId]);

  useLayoutEffect(() => {
    const button = buttonRef.current;
    if (!quote || !button) return;
    const { width, height } = button.getBoundingClientRect();
    const maxTop = window.innerHeight - height - GAP;
    const below = quote.bottom + GAP;
    button.style.left = `${Math.max(GAP, Math.min(quote.left, window.innerWidth - width - GAP))}px`;
    button.style.top = `${Math.max(GAP, below <= maxTop ? below : quote.top - height - GAP)}px`;
  }, [quote]);

  if (!quote?.answer.isConnected) return null;
  return createPortal(
    <Button ref={buttonRef} type="button" variant="secondary"
      className="fixed z-50 h-auto min-h-11 max-w-[calc(100vw-1rem)] border-border shadow-md focus-visible:ring-ring"
      onMouseDown={(event) => event.preventDefault()}
      onClick={() => {
        const current = viewportRef.current && readQuote(viewportRef.current, sessionId);
        setQuote(null);
        if (current?.answer !== quote.answer || current.text !== quote.text) return;
        window.getSelection()?.removeAllRanges();
        onQuote(current.text);
      }}>
      <QuoteIcon aria-hidden="true" data-icon="inline-start" />
      질문하기
    </Button>,
    // The scroller uses CSS containment, which would trap a fixed child.
    document.body,
  );
}
