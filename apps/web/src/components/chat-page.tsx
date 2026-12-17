"use client";

import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import dynamic from "next/dynamic";
import { CopyIcon, NetworkIcon } from "lucide-react";
import {
  useChatSocket,
  type MessageBlock,
  type SubagentTask,
  type ToolEvent,
  type ToolRun,
} from "@/hooks/useChatSocket";
import { AGENT_LABELS, type Agent } from "@/components/ui/agent-toggle";
import { ApprovalCard } from "@/components/ui/approval-card";
import { QuestionCard } from "@/components/ui/question-card";
import { Markdown } from "@/components/markdown";
import { ToolCalls } from "@/components/tool-calls";
import { fetchTurnDetail, type HistoryBlock, type HistoryTurn } from "@/lib/api";
import { useTabs } from "@/components/tabs";
import { agentHref } from "@/lib/workspace-routes";
import { dev, type TaskState } from "@/lib/development";
import { TaskRecord } from "@/components/workspace-task-status";
import { publishWorkspaceChange } from "@/lib/workspace-changes";
import { publishLiveAgents } from "@/lib/agent-live";
// Loaded when a turn actually has a fan-out to draw: the graph brings its own
// layout library (@xyflow) and its stylesheet, which is a large part of a
// first load that most conversations never render.
const PlanGraph = dynamic(
  () => import("@/components/plan-graph").then((module) => module.PlanGraph),
  { ssr: false }
);
import { Reasoning } from "@/components/reasoning";
import { PageShell } from "@/components/page-shell";
import { TurnStatusLine } from "@/components/turn-status";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle } from "@/components/ui/empty";
import { Skeleton } from "@/components/ui/skeleton";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { clockTime, duration, timeExact } from "@/lib/format";
import { notify } from "@/lib/notify";
import { Composer, type ComposerHandle } from "@/components/composer";
import { Marker, MarkerContent } from "@/components/ui/marker";
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
} from "@/components/ui/message-scroller";

/** What a fresh workspace can be asked for. Three concrete requests beat a
 *  blank rectangle: they say what this thing is for, and one click is faster
 *  than composing the first sentence. */
const STARTERS = [
  "이 폴더 구조를 읽고 무슨 프로젝트인지 한 단락으로 정리해줘",
  "테스트를 실행하고 실패하는 것만 보고해줘",
  "최근 커밋 5개를 읽고 지금 작업 중인 흐름을 설명해줘",
];

/** The arguments of one call inside a stored turn, wherever they sit: the
 *  turn's own blocks, its audit-derived list, or one of its sub-agents' runs.
 *  Searched rather than indexed because the same id appears in exactly one of
 *  those places and which one depends on when the turn was recorded. */
function findToolInput(
  turn: HistoryTurn,
  toolUseId: string
): Record<string, unknown> | null {
  const match = (record: { tool_use_id: string | null } | undefined) =>
    record?.tool_use_id === toolUseId;
  for (const record of turn.tools ?? []) {
    if (match(record)) return record.input ?? {};
  }
  for (const block of turn.meta?.blocks ?? []) {
    if (block.kind === "tool" && match(block.tool)) return block.tool.input ?? {};
  }
  for (const task of turn.meta?.subagents ?? []) {
    for (const record of task.tools ?? []) {
      if (match(record)) return record.input ?? {};
    }
    for (const block of task.blocks ?? []) {
      if (block.kind === "tool" && match(block.tool)) return block.tool.input ?? {};
    }
  }
  return null;
}

/** The runs of calls in a stored turn, numbered the way the server numbers
 *  them: the turn's own blocks first, then each sub-agent's in order. A
 *  summarized run carries that number, so this is how its rows are found. */
export function toolRuns(turn: HistoryTurn): ToolEvent[][] {
  const runs: ToolEvent[][] = [];
  const collect = (blocks: HistoryBlock[] | undefined) => {
    let current: ToolEvent[] = [];
    for (const block of blocks ?? []) {
      if (block.kind === "tool") {
        current.push(block.tool as ToolEvent);
        continue;
      }
      if (current.length) runs.push(current);
      current = [];
    }
    if (current.length) runs.push(current);
  };
  collect(turn.meta?.blocks);
  for (const task of turn.meta?.subagents ?? []) collect(task.blocks);
  return runs;
}

/** A reply's blocks with runs of consecutive tool calls merged into one group.
 *
 *  The socket records one block per call, in the order things happened, which is
 *  what keeps a command sitting between the two things the agent said around it.
 *  Rendering that list one-block-at-a-time gave a separate card per call, each
 *  headed "도구 1회" — a turn that ran eight commands looked like eight
 *  one-command turns. Grouping only merges neighbours, so the ordering that
 *  matters is untouched. */
type Grouped =
  | { kind: "text"; text: string }
  | { kind: "notice"; text: string }
  | { kind: "reasoning"; text: string }
  | { kind: "tools"; tools: ToolEvent[]; reasoning?: string }
  /** A run history summarized: already one card, with its rows still on the
   *  server. */
  | { kind: "tool_run"; run: ToolRun; reasoning?: string };

function groupBlocks(blocks: MessageBlock[]): Grouped[] {
  const grouped: Grouped[] = [];
  for (const block of blocks) {
    if (block.kind === "tool_run") {
      const last = grouped[grouped.length - 1];
      const reasoning = last?.kind === "reasoning" ? grouped.pop() as Extract<Grouped, { kind: "reasoning" }> : undefined;
      grouped.push({ ...block, reasoning: reasoning?.text });
      continue;
    }
    if (block.kind === "text" || block.kind === "notice" || block.kind === "reasoning") {
      grouped.push(block);
      continue;
    }
    const last = grouped[grouped.length - 1];
    if (last?.kind === "tools") last.tools.push(block.tool);
    else {
      const reasoning = last?.kind === "reasoning" ? grouped.pop() as Extract<Grouped, { kind: "reasoning" }> : undefined;
      grouped.push({ kind: "tools", tools: [block.tool], reasoning: reasoning?.text });
    }
  }
  return grouped;
}

/** One agent's record — text it wrote, calls the gate screened, dividers ANA
 *  inserted — in the order it happened. Used for the lead's reply and, by the
 *  sub-agent panel, for one worker's run: the same thing happened in both, so
 *  reading them should not be two different experiences. */
export function BlockList({
  blocks,
  defaultToolsOpen,
  running,
  startedAt,
  durationMs,
  loadFullInput,
  loadRun,
}: {
  blocks: MessageBlock[];
  defaultToolsOpen?: boolean;
  running?: boolean;
  startedAt?: number;
  durationMs?: number;
  /** Passed down to the tool card: a restored call carries only the
   *  label-sized part of its arguments until someone opens it. */
  loadFullInput?: (toolUseId: string) => Promise<Record<string, unknown> | null>;
  /** Fetches the calls of a run that history only summarized. */
  loadRun?: (run: ToolRun) => Promise<ToolEvent[]>;
}) {
  const grouped = groupBlocks(blocks);
  // One stopwatch per reply: keep it on the latest work card even when the
  // agent is thinking or writing after its last call.
  const workIndex = grouped.findLastIndex((block) => block.kind === "tools" || block.kind === "tool_run");
  return (
    <>
      {grouped.map((block, index) =>
        block.kind === "tool_run" ? (
          <ToolCalls
            key={index}
            tools={[]}
            run={block.run}
            reasoning={block.reasoning}
            loadRun={loadRun}
            loadFullInput={loadFullInput}
            durationMs={index === workIndex ? durationMs : undefined}
          />
        ) : block.kind === "tools" ? (
          <ToolCalls
            key={index}
            tools={block.tools}
            reasoning={block.reasoning}
            defaultOpen={defaultToolsOpen}
            active={running && index === workIndex}
            toolActive={running && index === grouped.length - 1}
            startedAt={startedAt}
            durationMs={index === workIndex ? durationMs : undefined}
            loadFullInput={loadFullInput}
          />
        ) : block.kind === "reasoning" ? (
          <Reasoning key={index} text={block.text} streaming={running && index === grouped.length - 1} />
        ) : block.kind === "notice" ? (
          // ANA talking about the turn, not an agent talking in it.
          <Marker key={index} variant="separator">
            <MarkerContent>{block.text}</MarkerContent>
          </Marker>
        ) : (
          block.text.trim().length > 0 && (
            <div key={index} data-answer-text><Markdown>{block.text}</Markdown></div>
          )
        )
      )}
    </>
  );
}

export default function ChatPage({ sessionId }: { sessionId: string }) {
  const { openSubagent } = useTabs();
  const {
    messages,
    connected,
    connectionVersion,
    streaming,
    queued,
    usage,
    failingAgents,
    turnsFinished,
    loadingHistory,
    hasOlderTurns,
    loadingOlder,
    loadOlder,
    workspaceName,
    preferredAgent,
    workerBranch,
    conversationContext,
    approvals,
    questions,
    status,
    plan,
    planOutcome,
    models,
    route,
    sendMessage,
    cancel,
    prioritize,
    answerApproval,
    answerQuestion,
  } = useChatSocket(sessionId);
  // A restored tool call's arguments, fetched when its dialog opens. Bound to
  // the turn the message came from, because that is where the untrimmed record
  // is — one turn, not the whole transcript again.
  // The rows of a run history only summarized. One request per turn, and the
  // same request backs the arguments dialog below it.
  const runLoader = useCallback(
    (turnId: number | undefined) =>
      turnId === undefined
        ? undefined
        : async (run: ToolRun) => {
            const turn = await fetchTurnDetail(sessionId, turnId);
            if (!turn) return [];
            return toolRuns(turn)[run.index] ?? [];
          },
    [sessionId]
  );
  const fullInputLoader = useCallback(
    (turnId: number | undefined) =>
      turnId === undefined
        ? undefined
        : async (toolUseId: string) => {
            const turn = await fetchTurnDetail(sessionId, turnId);
            return turn ? findToolInput(turn, toolUseId) : null;
          },
    [sessionId]
  );
  // The draft itself lives in the composer, so typing does not re-render the
  // transcript; this only lets the starter buttons fill it.
  const composerRef = useRef<ComposerHandle>(null);
  const conversationLayout = useRef<HTMLDivElement>(null);
  const conversationViewport = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const layout = conversationLayout.current;
    const viewport = conversationViewport.current;
    if (!layout || !viewport) return;
    const align = () => layout.style.setProperty(
      "--conversation-scrollbar", `${viewport.offsetWidth - viewport.clientWidth}px`,
    );
    const resize = new ResizeObserver(align);
    resize.observe(viewport);
    align();
    return () => resize.disconnect();
  }, []);
  const [selectedQuote, setSelectedQuote] = useState<{
    sessionId: string; text: string; x: number; y: number; answer: HTMLElement;
  } | null>(null);
  const quoteButtonRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const updateSelection = () => {
      const selection = window.getSelection();
      if (!selection || selection.isCollapsed || !selection.rangeCount) return;
      const element = (node: Node | null) => node instanceof Element ? node : node?.parentElement;
      const start = element(selection.anchorNode)?.closest("[data-answer-text]");
      const end = element(selection.focusNode)?.closest("[data-answer-text]");
      const answer = start?.closest("[data-answer-message]");
      if (!(answer instanceof HTMLElement) || answer.dataset.answerMessage !== sessionId
        || answer !== end?.closest("[data-answer-message]")) {
        setSelectedQuote(null);
        return;
      }
      const text = selection.toString().trim();
      if (!text) return;
      const rect = selection.getRangeAt(0).getBoundingClientRect();
      setSelectedQuote({
        sessionId,
        text,
        answer,
        x: Math.max(8, Math.min(rect.left, window.innerWidth - 160)),
        y: Math.max(8, Math.min(
          rect.bottom + 60 < window.innerHeight ? rect.bottom + 8 : rect.top - 52,
          window.innerHeight - 52
        )),
      });
    };
    const dismiss = (event: PointerEvent) => {
      if (!quoteButtonRef.current?.contains(event.target as Node)) setSelectedQuote(null);
    };
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") setSelectedQuote(null);
    };
    document.addEventListener("selectionchange", updateSelection);
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("selectionchange", updateSelection);
      document.removeEventListener("pointerdown", dismiss);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [sessionId]);
  const lastPromptAt = messages.findLast((message) => message.role === "user")?.at;
  useEffect(() => {
    const startedAt = lastPromptAt;
    publishLiveAgents(sessionId, { tasks: plan?.tasks ?? [], running: streaming, startedAt });
  }, [sessionId, plan, streaming, lastPromptAt]);

  const openTask = (task: SubagentTask, turnId?: number) => {
    openSubagent(task.workspace_id ? `/${encodeURIComponent(task.workspace_id)}` : agentHref(sessionId, task.id, turnId, lastPromptAt), { title: task.title, detail: task.branch ?? task.agent });
  };

  const [taskStates, setTaskStates] = useState<TaskState[]>([]);
  const activeTasks = taskStates.some((task) => task.status === "queued" || task.status === "running");
  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      if (document.visibilityState !== "visible") return;
      void dev<{ tasks: TaskState[] }>(sessionId, "/tasks", { signal: controller.signal })
        .then(({ tasks }) => {
          if (!controller.signal.aborted) setTaskStates(tasks.filter((task) => task.thread_id === sessionId));
        }).catch(() => {});
    };
    refresh();
    const timer = activeTasks || streaming ? window.setInterval(refresh, 2300) : undefined;
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [sessionId, activeTasks, streaming, turnsFinished]);
  const tasksByPrompt = useMemo(() => {
    const groups = new Map<string, TaskState[]>();
    for (const task of taskStates) {
      const siblings = groups.get(task.client_id) ?? [];
      groups.set(task.client_id, [...siblings, task]);
    }
    return groups;
  }, [taskStates]);

  const messagePrompts = useMemo(() => {
    const prompts: (string | undefined)[] = [];
    let current: string | undefined;
    for (const message of messages) {
      if (message.role === "user") current = message.clientId;
      prompts.push(current);
    }
    return prompts;
  }, [messages]);
  const currentPromptId = messagePrompts.at(-1);
  const durablePlan = currentPromptId ? tasksByPrompt.has(currentPromptId) : false;

  const taskWorkspaces = plan?.tasks.flatMap((task) => task.workspace_id ?? []).join(" ") ?? "";
  useEffect(() => {
    if (taskWorkspaces) publishWorkspaceChange({ list: true });
  }, [taskWorkspaces]);

  useEffect(() => {
    if (turnsFinished) publishWorkspaceChange({ list: true, files: "all" });
  }, [turnsFinished]);

  // Whether the lead has started writing its answer for the turn in flight.
  // Once it has, the plan card folds itself: its canvas and task list sit below
  // the reply, so an open card pushes the sentence you are waiting for out of
  // the viewport.
  const leadAnswering = useMemo(() => {
    if (!streaming) return false;
    const last = messages[messages.length - 1];
    return last?.role === "agent" && last.text.trim().length > 0;
  }, [messages, streaming]);

  const copyResponse = async (response: string) => {
    try {
      let copied = false;
      if (navigator.clipboard?.writeText) {
        try {
          await navigator.clipboard.writeText(response);
          copied = true;
        } catch {
          // Fall back below when browser permissions reject the async API.
        }
      }
      if (!copied) {
        // Clipboard API is unavailable on some HTTP LAN origins.
        const field = document.createElement("textarea");
        field.value = response;
        field.style.position = "fixed";
        field.style.opacity = "0";
        document.body.appendChild(field);
        field.select();
        copied = document.execCommand("copy");
        field.remove();
        if (!copied) throw new Error("clipboard unavailable");
      }
      notify.success("응답을 복사했습니다");
    } catch {
      notify.error("응답을 복사하지 못했습니다");
    }
  };

  return (
    <>
    <PageShell
      // Empty until the socket says what this workspace is called: the tab
      // was opened with its name already, and a placeholder here would
      // overwrite it for a moment on every visit.
      title={workspaceName ?? ""}
      fill
      usage={{
        refreshKey: turnsFinished,
        totalCostUsd: usage.totalCostUsd,
        totalTokens: usage.totalTokens,
        failingAgents,
      }}
      // Beside the tabs rather than under the page: what a tab cannot say —
      // whether the socket is up, and which CLI the ladder picked.
      barActions={
          <>
            {/* Silence while the socket is up: a badge that is always green
                says nothing. Only the broken state is worth a word, and it
                is a word rather than a badge -- the composer is disabled
                anyway. */}
            {!connected && (
              <span className="shrink-0 text-xs text-destructive">연결 끊김</span>
            )}

            {route && (
              // Which CLI the ladder picked, and why. Hidden below md: at
              // that width the tabs matter more than the explanation.
              <Tooltip>
                <TooltipTrigger
                  render={
                    <Badge variant="outline" className="hidden max-w-56 md:inline-flex">
                      <span className="truncate">
                        {models[route.agent] ?? AGENT_LABELS[route.agent as Agent] ?? route.agent}
                      </span>
                    </Badge>
                  }
                />
                <TooltipContent>자동 선택: {route.reason}</TooltipContent>
              </Tooltip>
            )}
          </>
      }
    >
      <div ref={conversationLayout} className="conversation-layout flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        {/* A phone shows one screen at a time, and the one thing that cannot
            wait is the request blocking the turn. Above the transcript, not
            inside it: the transcript is scrolled to its end, so anything
            placed at the top of it would be off screen. At md and up the
            cards stay in the flow, next to what they are about. */}
        {(questions.length > 0 || approvals.length > 0) && (
          <div className="flex max-h-[55vh] shrink-0 flex-col gap-4 overflow-y-auto border-b border-border px-4 py-3 md:hidden">
            {questions.map((request) => (
              <QuestionCard
                key={request.request_id}
                request={request}
                onAnswer={answerQuestion}
                connected={connected}
                connectionVersion={connectionVersion}
              />
            ))}
            {approvals.map((request) => (
              <ApprovalCard
                key={request.request_id}
                request={request}
                onAnswer={answerApproval}
                connected={connected}
                connectionVersion={connectionVersion}
              />
            ))}
          </div>
        )}

        <MessageScrollerProvider autoScroll>
          <MessageScroller className="min-h-0 flex-1">
            <MessageScrollerViewport ref={conversationViewport} style={{ scrollbarGutter: "stable both-edges" }} aria-label="대화 본문">
              <MessageScrollerContent className="conversation-column gap-8 pt-7 pb-12 text-base leading-[1.7]">
                {/* A fresh conversation used to be a blank rectangle above
                    the composer, which says nothing about what this thing
                    does or what it may do on your behalf. */}
                {/* A transcript being fetched, not a conversation that is
                    empty: the empty state used to flash on every switch, which
                    says the wrong thing about a workspace with a hundred
                    turns in it. */}
                {loadingHistory && messages.length === 0 && (
                  <MessageScrollerItem messageId="loading">
                    <div className="mx-auto flex w-full flex-col gap-6 py-6">
                      <div className="flex flex-col items-end gap-2">
                        <Skeleton className="h-9 w-2/5 rounded-xl" />
                      </div>
                      <div className="flex flex-col gap-2">
                        <Skeleton className="h-3 w-24" />
                        <Skeleton className="h-4 w-full" />
                        <Skeleton className="h-4 w-11/12" />
                        <Skeleton className="h-4 w-3/4" />
                      </div>
                      <div className="flex flex-col items-end gap-2">
                        <Skeleton className="h-9 w-1/3 rounded-xl" />
                      </div>
                      <div className="flex flex-col gap-2">
                        <Skeleton className="h-3 w-20" />
                        <Skeleton className="h-4 w-10/12" />
                        <Skeleton className="h-4 w-2/3" />
                      </div>
                    </div>
                  </MessageScrollerItem>
                )}

                {!loadingHistory && messages.length === 0 && (
                  <MessageScrollerItem messageId="empty">
                    <Empty className="py-10 sm:py-16">
                      <EmptyHeader>
                        <EmptyMedia variant="icon">
                          <NetworkIcon />
                        </EmptyMedia>
                        <EmptyTitle>
                          {workspaceName ? `${workspaceName}에서 시작` : "무엇을 해볼까요"}
                        </EmptyTitle>
                        <EmptyDescription>
                          프로젝트에 관해 질문하거나 필요한 작업을 요청하세요.
                          승인이 필요한 작업은 실행 전에 확인을 요청합니다.
                        </EmptyDescription>
                      </EmptyHeader>
                      <EmptyContent>
                        <div className="flex w-full flex-col gap-2">
                          {STARTERS.map((starter) => (
                            <Button
                              key={starter}
                              variant="outline"
                              size="sm"
                              className="workbench-touch h-auto min-h-10 justify-start whitespace-normal px-3 py-2 text-left font-normal motion-safe:active:scale-[.985]"
                              onClick={() => composerRef.current?.fill(starter)}
                            >
                              {starter}
                            </Button>
                          ))}
                        </div>
                      </EmptyContent>
                    </Empty>
                  </MessageScrollerItem>
                )}

                {/* No "handoff" divider: which CLI answered is already on the
                    reply's header, and the extra line said nothing more. */}
                {/* The page above the one on screen. A conversation opens on
                    its last dozen turns — the rest is a click, not a wait. */}
                {hasOlderTurns && (
                  <MessageScrollerItem messageId="older">
                    <div className="flex justify-center">
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={loadingOlder}
                        onClick={() => void loadOlder()}
                      >
                        {loadingOlder ? "불러오는 중…" : "이전 대화 더 보기"}
                      </Button>
                    </div>
                  </MessageScrollerItem>
                )}

                {messages.map((message, index) => (
                  <MessageScrollerItem
                    key={index}
                    messageId={`m-${index}`}
                    // No scrollAnchor: anchoring the user's message to the top
                    // of the viewport jumps the view on every send, and with
                    // full-width replies the jump landed somewhere in the
                    // middle of the previous answer. Following the bottom while
                    // a reply streams is the behavior people expect, and the
                    // jump-to-latest button covers the rest.
                  >
                    {message.role === "user" ? (
                      // One reading line down the page: what you asked and
                      // what came back are the same column, told apart by the
                      // label above each. A right-aligned bubble split the
                      // transcript into two columns, which is a chat app's
                      // shape, not a record of work.
                      <div className="flex min-w-0 flex-col items-end gap-1">
                        <div className="flex items-center gap-2 text-xs tracking-wide text-muted-foreground">
                          <span>{message.internal ? "시스템" : "나"}</span>
                          {message.at ? (
                            <Tooltip>
                              <TooltipTrigger
                                render={
                                  <span className="tabular-nums">· {clockTime(message.at)}</span>
                                }
                              />
                              <TooltipContent>{timeExact(message.at)}</TooltipContent>
                            </Tooltip>
                          ) : null}
                        </div>
                        {/* The user's own text is not markdown; showing it
                            verbatim keeps their formatting intact. */}
                        <p className="max-w-[85%] min-w-0 rounded-2xl rounded-tr-sm bg-muted px-4 py-2.5 text-left whitespace-pre-wrap wrap-anywhere">{message.text}</p>
                        {message.clientId && (tasksByPrompt.get(message.clientId)?.length ?? 0) > 0 && <section aria-label="하위 작업" className="mt-2 space-y-2">
                          <p className="text-xs font-medium text-muted-foreground">
                            완료 {tasksByPrompt.get(message.clientId)?.filter((task) => task.status === "done").length}/{tasksByPrompt.get(message.clientId)?.length}
                          </p>
                          {tasksByPrompt.get(message.clientId)?.map((task) => {
                            const branch = task.workspace_id;
                            const retired = task.merge?.status === "merged" || task.merge?.status === "empty";
                            return <TaskRecord key={task.id} task={task} onOpen={branch && !retired
                              ? () => openSubagent(`/${encodeURIComponent(branch)}`, { title: task.title, detail: task.branch })
                              : undefined} />;
                          })}
                        </section>}
                      </div>
                    ) : (
                      // The agent's reply is not a chat message, it is the
                      // document you asked for: a bubble put a hundred-line
                      // answer with tables and code inside a tinted box with a
                      // width of its own, and made long-form output look like
                      // an aside. Full width, plain body text.
                      <div className="flex min-w-0 flex-col gap-2">
                        {/* Who answered, as a quiet line above the text rather
                            than a label attached to a box. */}
                        {/* Who answered and when it landed. With the prompt's
                            own time above, the pair says how long the turn
                            took once the live counter is gone. */}
                        <div className="flex flex-wrap items-center gap-2 text-xs tracking-wide text-muted-foreground">
                          <span>
                            {message.model ??
                              models[message.agent] ??
                              AGENT_LABELS[message.agent]}
                          </span>
                          {message.at ? (
                            <Tooltip>
                              <TooltipTrigger
                                render={
                                  <span className="tabular-nums">
                                    {clockTime(message.at)}
                                    {message.durationMs != null && ` · ${duration(message.durationMs)}`}
                                  </span>
                                }
                              />
                              <TooltipContent>{timeExact(message.at)}</TooltipContent>
                            </Tooltip>
                          ) : null}
                          <Button
                            variant="ghost"
                            size="xs"
                            className="ml-auto"
                            disabled={!message.text.trim()}
                            onClick={() => void copyResponse(message.text)}
                            aria-label="응답 복사"
                            title="응답 복사"
                          >
                            <CopyIcon data-icon="inline-start" />
                            복사
                          </Button>
                        </div>
                        <div data-answer-message={sessionId} className="flex flex-col gap-2">
                          <BlockList
                            loadFullInput={fullInputLoader(message.turnId)}
                            loadRun={runLoader(message.turnId)}
                            blocks={
                              message.blocks ?? [{ kind: "text" as const, text: message.text }]
                            }
                            running={streaming && index === messages.length - 1 && message.turnId == null && message.durationMs == null}
                            startedAt={messages[index - 1]?.role === "user" ? messages[index - 1].at : undefined}
                            durationMs={message.durationMs}
                          />
                        </div>
                        {message.plan && !tasksByPrompt.has(messagePrompts[index] ?? "") && (
                          <PlanGraph
                            plan={message.plan}
                            onSelectTask={(task) => openTask(task, message.turnId)}
                            defaultOpen={false}
                          />
                        )}
                      </div>
                    )}
                  </MessageScrollerItem>
                ))}

                {/* The current turn's fan-out, above the approvals it may
                    still be waiting on. */}
                {planOutcome && !plan && !durablePlan && (
                  // A Plan toggle that silently changes nothing looks broken:
                  // say that the lead planned and chose to answer alone.
                  <MessageScrollerItem messageId="plan-outcome">
                    <Marker variant="separator">
                      <MarkerContent>
                        {planOutcome.mode === "execute" ? "ANA가 직접 작업합니다" : "ANA가 직접 답합니다"} · 하위 작업 없음{planOutcome.note ? ` (${planOutcome.note})` : ""}
                      </MarkerContent>
                    </Marker>
                  </MessageScrollerItem>
                )}

                {plan && !durablePlan && !workerBranch && (
                  <MessageScrollerItem messageId="plan">
                    <PlanGraph
                      plan={plan}
                      onSelectTask={(task) => openTask(task)}
                      autoCollapse={leadAnswering && !plan.tasks.some((task) => task.status === "running")}
                    />
                  </MessageScrollerItem>
                )}

                {workerBranch && plan?.tasks.map((task) => (
                  <MessageScrollerItem key={`worker-${task.id}`} messageId={`worker-${task.id}`}>
                    <div className="flex min-w-0 flex-col gap-3 rounded-lg border border-border p-4">
                      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        <Badge variant="outline">{task.agent}</Badge>
                        {task.model && <Badge variant="outline">{task.model}</Badge>}
                        <Badge variant="secondary">
                          {task.status === "running" ? "실행 중" : task.status === "done" ? "완료" : task.status === "timeout" ? "시간 초과" : task.status === "error" ? "실패" : task.status}
                        </Badge>
                        <span className="min-w-0 truncate">{task.title}</span>
                      </div>
                      {task.blocks?.length ? (
                        <BlockList blocks={task.blocks} running={task.status === "running"} startedAt={task.startedAt} durationMs={task.duration_ms} />
                      ) : task.tools?.length ? (
                        <ToolCalls tools={task.tools} active={task.status === "running"} startedAt={task.startedAt} durationMs={task.duration_ms} />
                      ) : (
                        <p className="text-sm text-muted-foreground">하위 에이전트가 작업을 준비하는 중…</p>
                      )}
                      {task.error && <p className="text-sm text-destructive">{task.error}</p>}
                    </div>
                  </MessageScrollerItem>
                ))}

                {/* Something is happening, and this is the only thing on screen
                    that says so while the lead plans, the workers run, or the
                    answer is being written but has not started arriving. */}
                {streaming && status && (
                  <MessageScrollerItem messageId="status">
                    <TurnStatusLine
                      status={status}
                      model={models[status.agent] ?? undefined}
                    />
                  </MessageScrollerItem>
                )}

                {/* The agent's own questions and the gate's approval requests
                    render after the transcript: both are what the conversation
                    is currently blocked on. Questions first — an approval is
                    about one command, a question is about what to build. */}
                {/* Hidden on a phone, where the same requests are pinned
                    above the transcript instead — see below. */}
                {questions.map((request) => (
                  <MessageScrollerItem
                    key={request.request_id}
                    messageId={request.request_id}
                    className="hidden min-w-0 md:block"
                  >
                    <QuestionCard request={request} onAnswer={answerQuestion} connected={connected} connectionVersion={connectionVersion} />
                  </MessageScrollerItem>
                ))}

                {approvals.map((request) => (
                  <MessageScrollerItem
                    key={request.request_id}
                    messageId={request.request_id}
                    className="hidden min-w-0 md:block"
                  >
                    <ApprovalCard request={request} onAnswer={answerApproval} connected={connected} connectionVersion={connectionVersion} />
                  </MessageScrollerItem>
                ))}
              </MessageScrollerContent>
            </MessageScrollerViewport>
            <MessageScrollerButton />
          </MessageScroller>
        </MessageScrollerProvider>

        {/* Outside the scroll area and never shrinking, so the composer stays
            on screen no matter how long the transcript gets. */}
        {queued.length > 0 && (
          <section aria-label="대기 중인 요청" className={`conversation-column pt-2${conversationContext ? " pb-8" : ""}`}>
            <p className="text-xs text-muted-foreground">대기 중인 요청 · 현재 작업이 끝나면 순서대로 실행됩니다</p>
            {queued.map((item) => (
              <div key={item.client_id} className="flex items-center gap-2 border-b py-2 text-sm">
                <span className="min-w-0 flex-1 whitespace-pre-wrap break-words">{item.text}</span>
                <button type="button" disabled={!connected} onClick={() => {
                  if (window.confirm("현재 작업을 중단하고 이 요청을 먼저 실행할까요? 이미 수행된 파일 변경과 다른 대기 요청은 유지됩니다.")) {
                    prioritize(item.client_id);
                  }
                }}
                  className="shrink-0 rounded border px-2 py-1 text-xs disabled:opacity-50"
                  title="현재 작업을 중단하고 이 요청을 먼저 실행합니다. 이미 수행된 변경은 유지됩니다.">
                  지금 바로 보내기
                </button>
              </div>
            ))}
          </section>
        )}
        <Composer
          key={sessionId}
          sessionId={sessionId}
          ref={composerRef}
          preferredAgent={preferredAgent}
          context={conversationContext}
          connectionVersion={connectionVersion}
          onSubmit={sendMessage}
          onCancel={cancel}
          streaming={streaming}
          connected={connected}
          placeholder="무엇을 해야 하는지 적으세요. Enter로 전송"
        />
        {selectedQuote?.sessionId === sessionId && selectedQuote.answer.isConnected && createPortal(
          <button
            ref={quoteButtonRef}
            type="button"
            className="fixed z-50 min-h-11 whitespace-nowrap rounded-md border border-border bg-popover px-3 text-sm font-medium text-popover-foreground shadow-md focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            style={{ left: selectedQuote.x, top: selectedQuote.y }}
            onPointerDown={(event) => { if (event.pointerType === "mouse") event.preventDefault(); }}
            onClick={() => {
              composerRef.current?.appendQuote(selectedQuote.text);
              setSelectedQuote(null);
              window.getSelection()?.removeAllRanges();
            }}
          >
            선택한 문장 인용
          </button>,
          selectedQuote.answer
        )}

      </div>
    </PageShell>

    </>
  );
}
