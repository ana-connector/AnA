"use client";

import { useEffect, useRef, useState } from "react";
import { CopyIcon, KeyRoundIcon } from "lucide-react";
import { motion, useReducedMotion } from "motion/react";

type Props = { value: string; label: string; onCopyError?: (error: unknown) => void };

export default function KeyReveal({ value, label, onCopyError }: Props) {
  const [visible, setVisible] = useState(false);
  const [copied, setCopied] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const reduceMotion = useReducedMotion();

  const hide = () => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
    setVisible(false);
  };
  const show = () => {
    if (timer.current) clearTimeout(timer.current);
    setVisible(true);
    timer.current = setTimeout(hide, 5000);
  };

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch (error) {
      onCopyError?.(error);
    }
  };

  return (
    <div className="flex max-w-sm items-center gap-2 rounded-xl border bg-card px-3 py-2 text-card-foreground">
      <KeyRoundIcon className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
      <span className="min-w-0 flex-1 overflow-hidden font-mono text-sm whitespace-nowrap" aria-label={visible ? value : `${label} 가려짐`}>
        {[...value].map((character, index) => (
          <motion.span
            key={`${visible}-${index}`}
            className="inline-block"
            initial={visible && !reduceMotion ? { opacity: 0, y: 4, filter: "blur(3px)" } : false}
            animate={{ opacity: 1, y: 0, filter: "blur(0px)" }}
            transition={{ duration: reduceMotion ? 0 : 0.18, delay: visible && !reduceMotion ? Math.min(index * 0.016, 0.3) : 0 }}
            aria-hidden="true"
          >
            {visible ? character : "•"}
          </motion.span>
        ))}
      </span>
      <button
        type="button"
        className="rounded-md px-2 py-1 text-xs hover:bg-accent focus-visible:outline-2"
        aria-label={`${label} 길게 눌러 보기`}
        onPointerDown={show}
        onPointerUp={hide}
        onPointerCancel={hide}
        onPointerLeave={hide}
        onKeyDown={(event) => {
          if (event.key === " " || event.key === "Enter") { event.preventDefault(); show(); }
          if (event.key === "Escape") hide();
        }}
        onKeyUp={(event) => { if (event.key === " " || event.key === "Enter") hide(); }}
        onBlur={hide}
      >
        보기
      </button>
      <button type="button" className="rounded-md p-1 hover:bg-accent focus-visible:outline-2" aria-label={`${label} 복사`} onClick={() => void copy()}>
        <CopyIcon className="size-4" />
      </button>
      <span className="sr-only" role="status">{copied ? "복사됨" : ""}</span>
    </div>
  );
}
