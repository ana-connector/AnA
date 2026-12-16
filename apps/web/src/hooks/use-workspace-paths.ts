"use client";

import { useEffect, useState } from "react";
import { dev } from "@/lib/development";

export function useWorkspacePaths(workspaceId: string | undefined, query: string, enabled: boolean) {
  const input = query.trim();
  const [result, setResult] = useState<{ key: string; paths: string[]; error?: string }>();
  const key = JSON.stringify([workspaceId, input]);

  useEffect(() => {
    if (!enabled || !workspaceId || !input) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void dev<{ paths: string[] }>(workspaceId, `/search?q=${encodeURIComponent(input)}`, { signal: controller.signal })
        .then(({ paths }) => { if (!controller.signal.aborted) setResult({ key, paths }); })
        .catch((cause: Error) => { if (!controller.signal.aborted) setResult({ key, paths: [], error: cause.message }); });
    }, 180);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [enabled, workspaceId, input, key]);

  const current = result?.key === key ? result : undefined;
  return { paths: input ? current?.paths ?? [] : [], loading: Boolean(enabled && workspaceId && input && !current), error: current?.error };
}
