"use client";

import { useEffect, useState } from "react";
import { ChevronDownIcon } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import CallChip from "@/components/react-bits/CallChip";
import LatticeLoader from "@/components/react-bits/LatticeLoader";
import ThoughtLine from "@/components/react-bits/ThoughtLine";
import type { ToolEvent, ToolRun } from "@/hooks/useChatSocket";
import { formatDuration, toolDisplay, toolSummary } from "@/lib/tool-display";
import { Reasoning } from "@/components/reasoning";

const VERDICT_LABEL: Record<string, string> = {
  allow: "허용",
  deny: "거부",
  pending: "대기",
};

/** The one line under a call's name: who decided it was allowed to run.
 *
 *  Cursor and OpenCode have no hook for ANA's gate, so their calls are
 *  recorded after the fact, with `cli:<agent>` in place of a rule. Showing
 *  that as a plain "허용" would read as a decision ANA made, which is the one
 *  wrong thing to take from these rows. */
function decisionLine(tool: ToolEvent): string {
  const verdict = VERDICT_LABEL[tool.verdict] ?? tool.verdict;
  if (tool.decided_by?.startsWith("cli:")) {
    return `${tool.decided_by.slice(4)} CLI가 자체 실행 · ANA 게이트 미경유`;
  }
  return `${verdict} · ${tool.decided_by}${tool.rule_id ? ` · ${tool.rule_id}` : ""}`;
}

function commandOf(tool: ToolEvent): string {
  return toolDisplay(tool.tool_name, tool.input);
}

/** What the agent actually ran, as one card under its reply.
 *
 *  Every entry comes from the governance gate, so this is the same record the
 *  audit log keeps — not a separate, prettier story.
 *
 *  One card per run of calls, not one per call: the transcript used to render a
 *  card per tool block, so a turn that ran eight commands showed eight cards
 *  each headed "도구 1회". The header is the summary and the fold, and the rows
 *  are for when you stop to look. */
export function ToolCalls({
  tools,
  run,
  defaultOpen,
  loadFullInput,
  loadRun,
  active = false,
  reasoning,
}: {
  tools: ToolEvent[];
  /** A run restored from history, where the rows are not on the page yet:
   *  the header is drawn from this and `loadRun` fetches the calls when the
   *  card is opened. */
  run?: ToolRun;
  /** Overrides the length heuristic — the in-flight turn keeps its card open so
   *  you can watch what the agent is doing. */
  defaultOpen?: boolean;
  /** Fetches a restored call's whole arguments. History pages carry only the
   *  label-sized part of them — a long conversation's transcript is mostly
   *  tool arguments — so the dialog asks for the rest when it opens. */
  loadFullInput?: (toolUseId: string) => Promise<Record<string, unknown> | null>;
  /** Fetches the calls of a restored run, in the order they ran. */
  loadRun?: (run: ToolRun) => Promise<ToolEvent[]>;
  active?: boolean;
  reasoning?: string;
}) {
  const [selected, setSelected] = useState<ToolEvent | null>(null);
  // toolUseId -> the arguments as stored, once fetched.
  const [fullInputs, setFullInputs] = useState<Record<string, Record<string, unknown>>>({});
  const [loadingInput, setLoadingInput] = useState(false);
  // The rows of a restored run, once they have been asked for.
  const [fetched, setFetched] = useState<ToolEvent[] | null>(null);
  const [loadingRows, setLoadingRows] = useState(false);
  const count = run?.count ?? tools.length;
  const [open, setOpen] = useState(defaultOpen ?? false);
  const [observedStart] = useState(() => Date.now());
  const [now, setNow] = useState(observedStart);
  useEffect(() => {
    if (!active) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active]);

  const rows = fetched ?? tools;

  const toggle = () => {
    const next = !open;
    setOpen(next);
    if (!next || !run || !loadRun || fetched || loadingRows) return;
    setLoadingRows(true);
    void loadRun(run)
      .then((loaded) => setFetched(loaded))
      .finally(() => setLoadingRows(false));
  };

  const show = (tool: ToolEvent) => {
    setSelected(tool);
    const id = tool.tool_use_id;
    if (!tool.input_truncated || !loadFullInput || !id || fullInputs[id]) return;
    setLoadingInput(true);
    void loadFullInput(id)
      .then((input) => {
        if (input) setFullInputs((current) => ({ ...current, [id]: input }));
      })
      .finally(() => setLoadingInput(false));
  };

  const shownInput = (tool: ToolEvent): Record<string, unknown> =>
    (tool.tool_use_id ? fullInputs[tool.tool_use_id] : undefined) ?? tool.input ?? {};

  if (count === 0) return null;

  const denied = run ? run.denied : tools.filter((tool) => tool.verdict === "deny").length;
  const pending = run
    ? run.pending
    : tools.filter((tool) => tool.verdict === "pending").length;
  const lastLabel = run
    ? (run.last_label.startsWith("{") ? (run.last_tool_name ?? "도구 실행") : run.last_label)
    : commandOf(tools[tools.length - 1]);

  return (
    <>
      <div className="flex min-w-0 flex-col" data-tool-active={active}>
        <button
          type="button"
          onClick={toggle}
          aria-expanded={open}
          aria-label={`작업 ${count}회${active ? " · 실행 중" : ""}`}
          className="workspace-action workbench-touch flex min-w-0 cursor-pointer flex-wrap items-center gap-x-2 gap-y-1 rounded-lg py-2 text-left text-base text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
        >
          <ChevronDownIcon
            className={cn("size-4 shrink-0 motion-safe:transition-transform", !open && "-rotate-90")}
          />
          <LatticeLoader
            label={`작업 ${count}회 · 실행 중`}
            doneLabel={`작업 ${count}회`}
            errorLabel={`작업 ${count}회 · 거부됨`}
            status={active ? "working" : denied > 0 ? "error" : "done"}
            showTimer={active}
            elapsed={Math.max(0, now - (tools[0]?.started_at_ms ?? observedStart)) / 1000}
            cellSize={4}
            fontSize={14}
          />
          {denied > 0 && <span className="shrink-0 text-destructive">거부 {denied}</span>}
          {pending > 0 && <span className="shrink-0">승인 대기 {pending}</span>}
          {/* Closed, the card still says what the last thing it ran was: a bare
              count tells you nothing about whether to open it. */}
        </button>

        {!open && <ThoughtLine label={lastLabel} doneLabel={lastLabel} working={active}
          glyph="none" showTimer={false} collapsible={false} fontSize={13}
          className="ana-thought-line min-w-0 max-w-full" />}
        {open && reasoning && <Reasoning text={reasoning} streaming={active} />}
        {open && loadingRows && rows.length === 0 && (
          <p className="px-3 py-2 text-sm text-muted-foreground">불러오는 중…</p>
        )}

        {open && (
          <div className="workbench-expand flex max-h-72 min-w-0 flex-col gap-0.5 overflow-y-auto py-1.5">
            {rows.map((tool, index) => {
              const isDeny = tool.verdict === "deny";
              const summary = toolSummary(tool.tool_name, tool.input);
              const running = active && index === rows.length - 1 && tool.ended_at_ms == null && tool.verdict !== "deny";
              const icon = summary.icon === "read" ? "file" : summary.icon === "tool" ? "terminal" : summary.icon;
              return (
                <button
                  key={tool.tool_use_id ?? index}
                  type="button"
                  onClick={() => show(tool)}
                  className={cn(
                    "workspace-action workbench-touch flex w-full cursor-pointer items-start gap-2 rounded-md px-2 py-2 text-left text-base text-muted-foreground hover:bg-accent",
                    "focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
                  )}
                  data-verdict={tool.verdict}
                >
                  <CallChip
                    icon={icon}
                    name={tool.tool_name}
                    argument={tool.started_at_ms != null && tool.ended_at_ms != null && tool.ended_at_ms - tool.started_at_ms >= 10_000
                      ? `${summary.label} · ${formatDuration(tool.ended_at_ms - tool.started_at_ms)}` : summary.label}
                    status={isDeny ? "error" : running ? "running" : tool.verdict === "pending" ? "idle" : "done"}
                    showTimer={running}
                    surfaceColor="var(--card)"
                    size={34}
                    className="max-w-full"
                  />
                  {tool.verdict !== "allow" ? (
                    <Badge variant={isDeny ? "destructive" : "outline"} className="shrink-0">
                      {VERDICT_LABEL[tool.verdict] ?? tool.verdict}
                    </Badge>
                  ) : null}
                </button>
              );
            })}
          </div>
        )}
      </div>

      {/* The row is a one-line summary of a call that may carry a page of
          arguments; the title attribute it used to rely on could not show
          them. */}
      <Dialog open={selected !== null} onOpenChange={(isOpen) => !isOpen && setSelected(null)}>
        <DialogContent className="sm:max-w-2xl">
          <DialogHeader>
            <DialogTitle className="font-mono text-sm">{selected?.tool_name}</DialogTitle>
            <DialogDescription>
              {selected ? decisionLine(selected) : ""}
            </DialogDescription>
          </DialogHeader>
          {selected ? (
            <>
              <pre className="max-h-[60vh] overflow-auto rounded-md bg-muted p-3 font-mono text-xs whitespace-pre-wrap break-all">
                {JSON.stringify(shownInput(selected), null, 2)}
              </pre>
              {selected.input_truncated &&
              !(selected.tool_use_id && fullInputs[selected.tool_use_id]) ? (
                <p className="text-xs text-muted-foreground">
                  {loadingInput
                    ? "전체 인자를 불러오는 중…"
                    : "요약된 인자입니다. 전체 기록은 도구 로그에 있습니다."}
                </p>
              ) : null}
            </>
          ) : null}
        </DialogContent>
      </Dialog>
    </>
  );
}
