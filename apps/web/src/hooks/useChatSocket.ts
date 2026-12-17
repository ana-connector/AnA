"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AGENTS, type Agent } from "@/components/ui/agent-toggle";
import { fetchThreadHistory, type ConversationContext, type HistoryTurn, wsBase } from "@/lib/api";
import { newId } from "@/lib/ids";
import { withQuery } from "@/lib/urls";

export type ChatEvent =
  // The backend's call_lead_agent (apps/server/app/graph.py) only writes
  // the full session_id/is_error/agent payload for non-"text" events — a
  // "text" chunk (a content delta appended as-is) is always just {type, text}.
  | { type: "text"; text: string }
  | { type: "context"; context: ConversationContext }
  | {
      type:
        | "result"
        | "usage"
        | "error"
        | "thread_id"
        | "cancelled"
        | "approval_request"
        | "question"
        | "request_resolved"
        | "status"
        | "replay"
        | "prompt"
        | "prompt_ack"
        | "queue"
        | "failover"
        | "plan"
        | "subagent"
        | "route"
        | "model"
        | "tool"
        | "reasoning";
      text: string;
      session_id: string | null;
      is_error: boolean;
      agent?: Agent;
      usage?: Record<string, number>;
      workspace?: string;
      workspace_id?: string;
      workspace_name?: string;
      preferred_agent?: string;
      worker_branch?: boolean;
      internal?: boolean;
      from_rung?: string;
      to_rung?: string;
      /** The divider text for a model switch, composed by the server. */
      notice?: string;
      /** Set when the switch happened inside one sub-agent's run. */
      task_id?: string;
      mode?: string;
      tasks?: {
        id: string;
        title: string;
        agent: string;
        prompt?: string;
        scope?: { mode: string; paths: string[] };
        needs?: string[];
      }[];
      task?: SubagentTask;
      questions?: AgentQuestion[];
      count?: number;
      /** Frames of a turn that ran while this browser was away. */
      frames?: ChatEvent[];
      /** Whether the conversation being opened is mid-turn right now. */
      running?: boolean;
      role?: string;
      request_id?: string;
      client_id?: string;
      accepted?: boolean;
      items?: { client_id: string; text: string; agent: string; started_at: number }[];
      /** Epoch seconds, by the server's clock: when a phase started, or when
       *  a prompt was submitted. Read through the offset learned on connect. */
      started_at?: number;
      /** The server's clock at connect time (thread_id frame only). */
      server_now?: number;
      rule_id?: string | null;
      tool?: ToolEvent;
      cost_usd?: number | null;
      total_cost_usd?: number;
      turn_tokens?: number;
      total_tokens?: number;
    };

/** A reply is a sequence of what the agent said and what it did, in the order
 *  it happened: text, then a tool call, then more text is exactly how an agent
 *  works, and flattening that into "answer plus a list of tools" loses which
 *  command belonged to which step. */
export type ToolRun = {
  /** Which run of the turn this is, counting the lead's blocks first and then
   *  each sub-agent's. The transcript numbers the untrimmed turn the same way
   *  to find the rows. */
  index: number;
  count: number;
  denied: number;
  pending: number;
  last_tool_name?: string | null;
  last_label: string;
};

export type MessageBlock =
  | { kind: "text"; text: string }
  | { kind: "reasoning"; text: string }
  | { kind: "tool"; tool: ToolEvent }
  /** Something ANA said about the turn rather than something an agent said in
   *  it: the divider marking where the work moved to another model. Part of the
   *  reply's blocks, so it is saved with the turn and comes back with it — it
   *  used to live only in this tab, and vanished when you opened another
   *  conversation. */
  | { kind: "notice"; text: string }
  /** A run of calls as history hands it back: the count and the last command,
   *  with the ids to fetch the rows if somebody opens the card. A reopened
   *  conversation used to carry every argument of every call it had ever
   *  made — 1.9 MB of a 2.4 MB transcript, for cards that render closed. */
  | { kind: "tool_run"; run: ToolRun };

export type ChatMessage = {
  role: "user" | "agent";
  clientId?: string;
  internal?: boolean;
  /** The reply as one string — what history restore has, and what a copy of
   *  the message should contain. `blocks` carries the ordering. */
  text: string;
  /** Which CLI this message was sent to (user) or produced by (agent). */
  agent: Agent;
  /** The model that actually answered, when the CLI reported one. */
  model?: string;
  blocks?: MessageBlock[];
  /** The agent's thinking, when the CLI reported any. */
  reasoning?: string;
  /** The sub-agent fan-out this turn ran, restored from history too — a
   *  reopened conversation should show the work, not just the answer. */
  plan?: PlanState;
  /** When this was sent (user) or finished (agent), in epoch milliseconds.
   *  Absent on messages restored from before this was recorded. */
  at?: number;
  /** The turn this message was restored from, so a trimmed tool call can be
   *  asked for in full. Absent on messages from the live socket, whose tool
   *  records arrived whole. */
  turnId?: number;
};

/** A tool call the governance gate is holding until the user answers. */
export type ApprovalRequest = {
  request_id: string;
  workspace?: string | null;
  tool_name: string;
  tool_input: Record<string, unknown>;
  /** What the matched rule says this is about, for the person answering. */
  description?: string;
  rule_id: string | null;
  category: string | null;
  agent: Agent | null;
  cwd: string | null;
};

/** One question the agent asked the user, waiting for an answer.
 *
 *  The counterpart of an approval: an approval is the machine asking permission
 *  for something it already decided to do, a question is the agent admitting it
 *  cannot decide without the person. Both reach the browser over this socket
 *  and block the turn until they are answered. */
export type AgentQuestion = {
  question: string;
  options: (string | { value: string; label: string; description?: string })[];
  input?: { label: string; placeholder?: string } | null;
  required?: boolean;
  /** Whether several options may be picked at once. */
  multi: boolean;
  /** Why it is being asked, or what the options imply. */
  note: string;
};

export type QuestionRequest = {
  request_id: string;
  questions: AgentQuestion[];
  agent: string | null;
  role: string;
};

/** One planned sub-task and how it is going. The lead plans them; the
 *  supervisor runs them with a concurrency cap. */
export type SubagentTask = {
  id: string;
  title: string;
  workspace_id?: string | null;
  branch?: string | null;
  prompt?: string;
  agent: string;
  /** The permission scope the lead gave this sub-agent, enforced at the gate
   *  (packages/governance/subagent_scope.py). Absent means unrestricted. */
  scope?: { mode: string; paths: string[] };
  /** Task ids this one waited for. Empty means it started immediately. */
  needs?: string[];
  /** The model that answered this task, as its CLI reported it (or the one the
   *  ladder asked for). A plan routes its tasks to different models on purpose,
   *  so "codex" alone does not say what ran. */
  model?: string;
  status: "running" | "done" | "error" | "timeout" | "blocked" | "unknown";
  error?: string;
  output?: string;
  cost_usd?: number;
  tokens?: number;
  tools?: ToolEvent[];
  /** What this sub-agent said and did, in order — the same shape a lead reply
   *  uses, so one worker's panel reads like the lead's transcript instead of a
   *  final answer with its work in a separate list. */
  blocks?: MessageBlock[];
};

/** One tool call as the governance gate saw it. */
export type ToolEvent = {
  started_at_ms?: number;
  ended_at_ms?: number;
  /** The CLI's id for this call. A call that needs approval is reported twice
   *  (pending, then the decision); the list updates that entry instead of
   *  showing the same command twice. */
  tool_use_id?: string | null;
  tool_name: string;
  input: Record<string, unknown>;
  verdict: string;
  decided_by: string;
  rule_id: string | null;
  category: string | null;
  agent_id?: string | null;
  /** Restored from history with only the label-sized part of `input`: the
   *  dialog asks the server for the rest when it is opened. */
  input_truncated?: boolean;
};

export type PlanState = {
  mode: string;
  note: string;
  tasks: SubagentTask[];
};

/** Which phase the turn in flight is in, as the server reports it.
 *
 *  A turn can spend a minute planning and another few running workers before a
 *  single character of the answer exists. Without this the screen says nothing
 *  for that whole time, which is indistinguishable from a broken connection. */
export type TurnStatus = {
  /** "thinking" is the browser's own: the gap between pressing Enter and the
   *  server's first frame, before anyone knows which phase this turn will take. */
  phase:
    | "thinking"
    | "planning"
    | "delegating"
    | "replanning"
    | "synthesizing"
    | "answering"
    | "cancelling";
  agent: string;
  count: number;
  /** When this phase started, for the elapsed counter. */
  since: number;
};

/** What the planning call decided, kept even when it decided *not* to split:
 *  a Plan toggle that silently changes nothing looks broken. */
export type PlanOutcome = {
  mode: string;
  note: string;
  taskCount: number;
};

export type UsageTotals = {
  /** Only the Claude CLI reports a dollar figure; Codex turns add nothing. */
  totalCostUsd: number;
  /** Both CLIs report tokens, so this covers the whole thread. */
  totalTokens: number;
};

const THREAD_STORAGE_KEY = "ana_thread_id";

/** CLIs that report tokens but no price, so a turn they answered makes the
 *  thread's dollar total an understatement rather than a figure. OpenCode is
 *  not among them: it reports a cost per step, and a free model's zero is a
 *  real zero. */
const UNPRICED_AGENTS = new Set<string>(["codex", "kimi", "cursor"]);

/** How many turns a conversation opens with.
 *
 *  Reopening a long thread used to rebuild every turn it ever had — 50 turns
 *  of transcript, most of it tool calls, before anything appeared on screen.
 *  A screenful is what someone is actually looking at; the rest is one click
 *  away. */
const HISTORY_PAGE_TURNS = 12;

/** One page of stored turns as chat messages, oldest-first.
 *
 *  Shared by the first page and by "이전 대화 더 보기", which is the whole
 *  reason it is a function: the two used to be the same inline loop, and only
 *  one of them existed. */
function messagesFromTurns(turns: HistoryTurn[]): ChatMessage[] {
  const restored: ChatMessage[] = [];
  for (const turn of turns) {
    const agent: Agent = isAgentName(turn.agent) ? turn.agent : "codex";
    const finishedAt = Date.parse(turn.created_at);
    restored.push({
      role: "user",
      clientId: turn.meta?.client_id,
      internal: turn.meta?.internal_turn,
      text: turn.meta?.internal_turn ? "하위 작업 결과 취합" : turn.prompt,
      agent,
      at: Number.isNaN(finishedAt) ? undefined : finishedAt,
    });

    // Older turns have no ordered blocks. Fall back to their audit tools and
    // final answer; new turns restore the recorded sequence.
    const oldBlocks: MessageBlock[] = (turn.tools ?? []).map((tool) => ({
      kind: "tool" as const,
      tool: {
        tool_use_id: tool.tool_use_id,
        tool_name: tool.tool_name,
        input: tool.input,
        verdict: tool.verdict,
        decided_by: tool.decided_by,
        rule_id: tool.rule_id,
        category: tool.category,
        input_truncated: tool.input_truncated,
      },
    }));
    if (turn.response) oldBlocks.push({ kind: "text", text: turn.response });
    const blocks: MessageBlock[] = turn.meta?.blocks?.length
      ? (turn.meta.blocks as MessageBlock[])
      : oldBlocks;

    const subagents = turn.meta?.subagents ?? [];
    restored.push({
      role: "agent",
      text: turn.response,
      agent,
      model: turn.meta?.model ?? undefined,
      blocks,
      turnId: turn.id,
      plan: subagents.length
        ? {
            mode: "delegate",
            note: "",
            tasks: subagents.map((task) => ({
              id: task.id,
              title: task.title,
              branch: task.branch,
              workspace_id: task.workspace_id,
              prompt: task.prompt,
              agent: task.agent,
              model: task.model ?? undefined,
              status: (task.status as SubagentTask["status"]) ?? "done",
              error: task.error,
              output: task.output,
              tokens: task.tokens,
              cost_usd: task.cost_usd,
              tools: task.tools,
              blocks: task.blocks,
            })),
          }
        : undefined,
    });
  }
  return restored;
}

function appendText(blocks: MessageBlock[], text: string): MessageBlock[] {
  const last = blocks[blocks.length - 1];
  if (last?.kind === "text") {
    // Streaming deltas extend the current paragraph rather than starting a new
    // block per chunk.
    return [...blocks.slice(0, -1), { kind: "text", text: last.text + text }];
  }
  return [...blocks, { kind: "text", text }];
}

function appendTool(blocks: MessageBlock[], tool: ToolEvent): MessageBlock[] {
  // A call that needed approval is reported twice (pending, then the
  // decision): update that block in place instead of adding a second one.
  const index = tool.tool_use_id
    ? blocks.findIndex((b) => b.kind === "tool" && b.tool.tool_use_id === tool.tool_use_id)
    : -1;
  if (index === -1) return [...blocks, { kind: "tool", tool }];
  const next = [...blocks];
  next[index] = { kind: "tool", tool };
  return next;
}

function isAgentName(value: string): value is Agent {
  return (AGENTS as readonly string[]).includes(value);
}

export function useChatSocket(initialThreadId: string) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [connected, setConnected] = useState(false);
  // A queued reply may never reach the server if the connection drops. Cards
  // use this to allow a retry on the next socket without losing form input.
  const [connectionVersion, setConnectionVersion] = useState(0);
  const [streaming, setStreaming] = useState(false);
  const [queued, setQueued] = useState<{ client_id: string; text: string; agent: string; started_at: number }[]>([]);
  const [usage, setUsage] = useState<UsageTotals>({ totalCostUsd: 0, totalTokens: 0 });
  const [hasUnpricedUsage, setHasUnpricedUsage] = useState(false);
  // Agents whose last attempt ended in an error, and what it said. A remote
  // provider's failure should remain visible until the next successful turn.
  const [failingAgents, setFailingAgents] = useState<Record<string, string>>({});
  // clientNow - serverNow, learned from the thread_id frame on every connect.
  // Everything the server timestamps is read through it, so the two clocks
  // never have to agree.
  const serverOffsetRef = useRef(0);
  // Bumped when a turn finishes: that is the moment the usage windows have
  // new numbers in them, and the status bar was previously keyed on the count
  // of prompts *sent*, which is the wrong end of the turn.
  const [turnsFinished, setTurnsFinished] = useState(0);
  // True from the moment a conversation starts opening until its history is on
  // screen. Without it the empty-state ("무엇을 해볼까요") rendered for the
  // fraction of a second between clearing one transcript and loading the next,
  // which reads as "this workspace is empty" for every switch.
  const [loadingHistory, setLoadingHistory] = useState(true);
  // The page above the one on screen: the cursor to ask for it, whether there
  // is one, and whether it is being fetched right now.
  const [olderCursor, setOlderCursor] = useState<number | null>(null);
  const [hasOlderTurns, setHasOlderTurns] = useState(false);
  const [loadingOlder, setLoadingOlder] = useState(false);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);
  // Questions the agent is waiting on. Plural because one call can ask several,
  // and a second call can arrive while the first is unanswered.
  const [questions, setQuestions] = useState<QuestionRequest[]>([]);
  // The current turn's fan-out, or null when the turn is running solo.
  const [plan, setPlan] = useState<PlanState | null>(null);
  const planRef = useRef<PlanState | null>(null);
  const [planOutcome, setPlanOutcome] = useState<PlanOutcome | null>(null);
  // Which model each CLI is running right now, as reported by the CLI or
  // learned from a hook payload.
  const [models, setModels] = useState<Record<string, string>>({});
  const [status, setStatus] = useState<TurnStatus | null>(null);
  // How the current turn was routed, when the rules chose.
  const [route, setRoute] = useState<{ agent: string; reason: string } | null>(null);
  // The directory this conversation works in, and which conversation it is.
  // Both come from the server's first frame.
  const [workspace, setWorkspace] = useState<string | null>(null);
  const [conversationContext, setConversationContext] = useState<ConversationContext | null>(null);
  const [threadId, setThreadId] = useState<string | null>(null);
  // A workspace owns exactly one conversation, so its name is the name of the
  // conversation too.
  const [workspaceName, setWorkspaceName] = useState<string | null>(null);
  const [preferredAgent, setPreferredAgent] = useState<Agent | "auto">("auto");
  const [workerBranch, setWorkerBranch] = useState(false);

  const socketRef = useRef<WebSocket | null>(null);
  const pendingAckRef = useRef<{ id: string; resolve: (accepted: boolean) => void; onAccepted: () => void } | null>(null);
  const retryPromptRef = useRef<{ id: string; text: string; agent: Agent | "auto"; tier: string } | null>(null);
  // Total number of messages appended so far, kept in sync by hand next to
  // every setMessages call that appends one. React state (`messages`) can't
  // serve this purpose here: it's only guaranteed current after a render,
  // but onmessage needs the *next* index synchronously, before that render
  // happens, to record where the in-progress agent message lives.
  const messageCountRef = useRef(0);
  // Index of the in-progress agent message in `messages`, or null when no
  // agent turn is currently streaming. Both this and messageCountRef above
  // are read and written from the onmessage handler itself, never from
  // inside a setMessages updater: React requires updaters to be pure, and
  // React 18+ StrictMode invokes them twice in development specifically to
  // surface impure updaters.
  const agentMessageIndexRef = useRef<number | null>(null);
  // Where the turn in flight starts in `messages` (the index of its user
  // message), so a replay can discard what this browser rendered for that turn
  // and rebuild it from the server's own buffer. Without it a reconnect
  // mid-turn — a wifi blip, a laptop waking up — would append the replayed
  // prompt and text on top of the copy already on screen.
  const turnStartRef = useRef<number | null>(null);
  // Which agent the in-flight turn was sent to. A "text" frame carries no
  // agent field (it's a bare content delta), so the label for a streaming
  // reply comes from the request, not the response.
  const pendingAgentRef = useRef<Agent>("codex");
  // Thinking can arrive before the reply it belongs to exists, so it is held
  // until there is a message to attach it to.
  const pendingReasoningRef = useRef<string>("");
  // Mirrors `models` for the onmessage handler, which needs the current value
  // synchronously rather than after a render.
  const modelsRef = useRef<Record<string, string>>({});
  // The URL chooses the conversation. Keep the connected id for reconnects.
  const activeThreadRef = useRef<string | null>(initialThreadId);

  useEffect(() => {
    let disposed = false;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    // Grows per failed attempt so a server that is down does not get hammered,
    // and resets on a successful open.
    let retryDelayMs = 1000;

    const scheduleReconnect = () => {
      if (disposed || retryTimer !== null) return;
      retryTimer = setTimeout(() => {
        retryTimer = null;
        void connect();
      }, retryDelayMs);
      retryDelayMs = Math.min(retryDelayMs * 2, 10000);
    };

    const connect = async () => {
      // History is loaded *before* the socket opens, not in parallel: both
      // paths append to the same message list through messageCountRef, and a
      // streamed turn arriving mid-fetch would be indexed against a list that
      // is about to be replaced. Fetch again on reconnect: a turn may have
      // finished while this socket was away, after its replay buffer cleared.
      const openingThreadId = activeThreadRef.current;

      if (openingThreadId) {
        setLoadingHistory(true);
        try {
          const { turns, totals, hasMore, oldestId, context } = await fetchThreadHistory(
            openingThreadId,
            { limit: HISTORY_PAGE_TURNS }
          );
          if (disposed) return;
          // The thread's running totals, so reopening a conversation does not
          // read "$0.0000 · 0 tok" for work that already happened.
          setUsage({ totalCostUsd: totals.cost_usd, totalTokens: totals.tokens });
          setHasUnpricedUsage(turns.some((turn) =>
            UNPRICED_AGENTS.has(turn.agent ?? "")
            || (turn.meta?.subagents ?? []).some((task) => UNPRICED_AGENTS.has(task.agent ?? ""))
          ));
          const restored = messagesFromTurns(turns);
          setConversationContext(context);
          setOlderCursor(oldestId);
          setHasOlderTurns(hasMore);
          messageCountRef.current = restored.length;
          agentMessageIndexRef.current = null;
          turnStartRef.current = null;
          pendingReasoningRef.current = "";
          const lastAgent = turns.at(-1)?.agent;
          if (lastAgent && isAgentName(lastAgent)) pendingAgentRef.current = lastAgent;
          setMessages(restored);
          setApprovals([]);
          setQuestions([]);
          planRef.current = null;
          setPlan(null);
          setPlanOutcome(null);
          setStatus(null);
          setRoute(null);
          setStreaming(false);
        } catch {
          // A failed history fetch is not worth blocking the chat over: the
          // conversation itself lives server-side either way.
        } finally {
          if (!disposed) setLoadingHistory(false);
        }
      } else {
        setLoadingHistory(false);
      }

      if (disposed) return;

      const url = withQuery(wsBase(), { workspace: openingThreadId ?? "" });

      const socket = new WebSocket(url);
      socketRef.current = socket;

      socket.onopen = () => {
        retryDelayMs = 1000;
        setConnectionVersion((version) => version + 1);
        setConnected(true);
      };
      socket.onclose = () => {
        pendingAckRef.current?.resolve(false);
        pendingAckRef.current = null;
        setConnected(false);
        setStreaming(false);
        setStatus(null);
        // A server restart (or any dropped connection) used to leave the page
        // reading "disconnected" until someone refreshed it.
        scheduleReconnect();
      };
      // onerror fires before onclose for a refused connection; the close
      // handler above is what schedules the retry.
      socket.onerror = () => setConnected(false);

      // Named, because a replay feeds the same handler: a frame that arrived
      // while this browser was elsewhere has to be processed exactly like one
      // arriving now, or the two paths drift.
      const handleEvent = (event: ChatEvent) => {
        if (event.type === "context") {
          setConversationContext(event.context);
          return;
        }
        if (event.type === "prompt_ack") {
          const pending = pendingAckRef.current;
          if (pending && pending.id === event.client_id) {
            if (event.accepted) pending.onAccepted();
            pending.resolve(true);
            pendingAckRef.current = null;
            retryPromptRef.current = null;
          }
          return;
        }
        if (event.type === "queue") {
          setQueued(event.items ?? []);
          return;
        }
        if (event.type === "replay") {
          // Everything that happened while nobody was watching, in order. The
          // turn kept running server-side; this is the catch-up, and the
          // server's buffer is the authority — so anything this browser had
          // already drawn for the turn in flight is dropped first.
          const start = turnStartRef.current;
          if (start !== null) {
            messageCountRef.current = start;
            agentMessageIndexRef.current = null;
            pendingReasoningRef.current = "";
            planRef.current = null;
            setPlan(null);
            setMessages((prev) => prev.slice(0, start));
          }
          setApprovals([]);
          setQuestions([]);
          for (const frame of event.frames ?? []) handleEvent(frame);
          return;
        }

        if (event.type === "prompt") {
          // A prompt enters the transcript only when its turn actually starts.
          turnStartRef.current = messageCountRef.current;
          messageCountRef.current += 1;
          const agent = isAgentName(event.agent ?? "") ? (event.agent as Agent) : pendingAgentRef.current;
          pendingAgentRef.current = agent;
          setStreaming(true);
          pendingReasoningRef.current = "";
          planRef.current = null;
          setPlan(null);
          setPlanOutcome(null);
          setRoute(null);
          setStatus({ phase: "thinking", agent, count: 0, since: Date.now() });
          setMessages((prev) => [
            ...prev,
            {
              role: "user",
              clientId: event.client_id,
              internal: event.internal,
              text: event.internal ? "하위 작업 결과 취합" : event.text,
              agent,
              at:
                typeof event.started_at === "number"
                  ? event.started_at * 1000 + serverOffsetRef.current
                  : Date.now(),
            },
          ]);
          return;
        }

        if (event.type === "thread_id") {
          window.localStorage.setItem(THREAD_STORAGE_KEY, event.text);
          activeThreadRef.current = event.text;
          setThreadId(event.text);
          if (event.workspace) setWorkspace(event.workspace);
          if (event.workspace_name) setWorkspaceName(event.workspace_name);
          if (event.preferred_agent && isAgentName(event.preferred_agent)) setPreferredAgent(event.preferred_agent);
          setWorkerBranch(event.worker_branch === true);
          if (typeof event.server_now === "number") {
            serverOffsetRef.current = Date.now() - event.server_now * 1000;
          }
          // A conversation can be mid-turn when it is opened: the work belongs
          // to the thread, not to whoever is looking at it, so the composer has
          // to come up in its streaming state rather than pretending it is idle.
          if (event.running) {
            setStreaming(true);
            setStatus((previous) => previous ?? {
              phase: "answering",
              agent: event.agent ?? pendingAgentRef.current,
              count: 0,
              since: Date.now(),
            });
          } else {
            setStreaming(false);
            setStatus(null);
          }
          return;
        }

        if (event.type === "status") {
          const phase = event.text as TurnStatus["phase"];
          setStatus({
            phase,
            agent: event.agent ?? pendingAgentRef.current,
            count: event.count ?? 0,
            // The server says when the phase started. Stamping it on arrival
            // is what made the counter restart at zero every time you came
            // back to a conversation that was still working.
            since:
              typeof event.started_at === "number"
                ? event.started_at * 1000 + serverOffsetRef.current
                : Date.now(),
          });
          return;
        }

        if (event.type === "route") {
          setRoute({ agent: event.agent ?? "codex", reason: event.text });
          pendingAgentRef.current = (event.agent as Agent) ?? pendingAgentRef.current;
          return;
        }

        if (event.type === "model") {
          const agent = event.agent ?? pendingAgentRef.current;
          modelsRef.current = { ...modelsRef.current, [agent]: event.text };
          setModels((prev) => (prev[agent] === event.text ? prev : { ...prev, [agent]: event.text }));
          return;
        }

        if (event.type === "tool" && event.tool) {
          const tool = event.tool;
          if (tool.agent_id) {
            const current = planRef.current ?? { mode: "delegate", note: "", tasks: [] };
            // A planned task is told its own id, so its calls land on the card
            // the plan already drew. A CLI's own sub-agent has no card yet and
            // gets one under the "native:" id it reports.
            const existing = current.tasks.find(
              (task) => task.id === tool.agent_id || task.id === `native:${tool.agent_id}`
            );
            const id = existing?.id ?? `native:${tool.agent_id}`;
            const tools = [...(existing?.tools ?? [])];
            const toolIndex = tool.tool_use_id
              ? tools.findIndex((item) => item.tool_use_id === tool.tool_use_id)
              : -1;
            if (toolIndex >= 0) tools[toolIndex] = tool;
            else tools.push(tool);
            // And in order, beside what the worker said around them: the panel
            // reads like a transcript, which needs the interleaving.
            const blocks = [...(existing?.blocks ?? [])];
            const blockIndex = tool.tool_use_id
              ? blocks.findIndex(
                  (block) => block.kind === "tool"
                    && block.tool.tool_use_id === tool.tool_use_id
                )
              : -1;
            if (blockIndex >= 0) blocks[blockIndex] = { kind: "tool", tool };
            else blocks.push({ kind: "tool", tool });
            const agent = event.agent ?? "codex";
            const task: SubagentTask = existing
              ? { ...existing, tools, blocks }
              : {
                  id,
                  title: "하위 에이전트",
                  agent,
                  // A native sub-agent runs inside the lead's own process, so
                  // the model the lead reported is the one it runs on.
                  model: modelsRef.current[agent],
                  status: "running",
                  tools,
                  blocks,
                };
            planRef.current = {
              ...current,
              tasks: existing
                ? current.tasks.map((item) => item.id === id ? task : item)
                : [...current.tasks, task],
            };
            setPlan(planRef.current);
            return;
          }
          if (agentMessageIndexRef.current === null) {
            // Tool calls usually land before any reply text — agents act
            // first and narrate after — so the reply is created here rather
            // than dropping the call.
            agentMessageIndexRef.current = messageCountRef.current;
            messageCountRef.current += 1;
            const agent = pendingAgentRef.current;
            const reasoning = pendingReasoningRef.current || undefined;
            setMessages((prev) => [
              ...prev,
              {
                role: "agent",
                text: "",
                agent,
                model: modelsRef.current[agent],
                blocks: [{ kind: "tool", tool }],
                reasoning,
              },
            ]);
            return;
          }
          const index = agentMessageIndexRef.current;
          setMessages((prev) => {
            if (!prev[index]) return prev;
            const next = [...prev];
            next[index] = {
              ...next[index],
              blocks: appendTool(next[index].blocks ?? [], tool),
            };
            return next;
          });
          return;
        }

        if (event.type === "reasoning") {
          if (!event.text) return;
          if (agentMessageIndexRef.current === null) {
            agentMessageIndexRef.current = messageCountRef.current;
            messageCountRef.current += 1;
            const agent = pendingAgentRef.current;
            setMessages((prev) => [...prev, { role: "agent", text: "", agent,
              model: modelsRef.current[agent], blocks: [{ kind: "reasoning", text: event.text }] }]);
          } else {
            const index = agentMessageIndexRef.current;
            setMessages((prev) => {
              if (!prev[index]) return prev;
              const next = [...prev];
              const blocks = next[index].blocks ?? [];
              const last = blocks[blocks.length - 1];
              next[index] = { ...next[index], blocks: last?.kind === "reasoning"
                ? [...blocks.slice(0, -1), { kind: "reasoning", text: `${last.text}\n\n${event.text}` }]
                : [...blocks, { kind: "reasoning", text: event.text }] };
              return next;
            });
          }
          return;
        }

        if (event.type === "plan") {
          setPlanOutcome({
            mode: event.mode ?? "direct",
            note: event.text ?? "",
            taskCount: event.tasks?.length ?? 0,
          });
          const existing = planRef.current?.tasks ?? [];
          const nativeTasks = existing.filter((task) => task.id.startsWith("native:"));
          // A turn can plan more than once: the lead is shown the first round's
          // results and may add the step they revealed, and the server resends
          // the whole graph. Tasks already on screen keep their own state —
          // replacing the list wholesale reset finished tasks to "running".
          planRef.current = event.mode === "delegate" && event.tasks?.length
            ? {
                mode: event.mode,
                note: event.text,
                tasks: [
                  ...event.tasks.map((task) => {
                    const known = existing.find((item) => item.id === task.id);
                    return known
                      ? { ...known, ...task, status: known.status, tools: known.tools }
                      : { ...task, status: "running" as const };
                  }),
                  ...nativeTasks,
                ],
              }
            : nativeTasks.length ? { mode: "delegate", note: "", tasks: nativeTasks } : null;
          setPlan(planRef.current);
          return;
        }

        if (event.type === "subagent" && event.task) {
          const task = event.task;
          const current = planRef.current ?? { mode: "delegate", note: "", tasks: [] };
          const exists = current.tasks.some((item) => item.id === task.id);
          planRef.current = {
            ...current,
            tasks: exists
              ? current.tasks.map((item) => item.id === task.id
                ? {
                    ...item,
                    ...task,
                    // A status update carries an empty list until the run is
                    // over, and an empty list is not news: what the gate and
                    // the stream have already reported stays.
                    tools: task.tools?.length ? task.tools : item.tools,
                    blocks: task.blocks?.length ? task.blocks : item.blocks,
                  }
                : item)
              : [...current.tasks, task],
          };
          setPlan(planRef.current);
          return;
        }

        if (event.type === "approval_request") {
          setApprovals((prev) => [...prev, event as unknown as ApprovalRequest]);
          return;
        }

        if (event.type === "request_resolved") {
          // Someone answered this from somewhere else — a phone, or another
          // tab. The card goes, because the decision is already made.
          const requestId = event.request_id ?? "";
          setApprovals((prev) => prev.filter((item) => item.request_id !== requestId));
          setQuestions((prev) => prev.filter((item) => item.request_id !== requestId));
          return;
        }

        if (event.type === "question") {
          const request: QuestionRequest = {
            request_id: event.request_id ?? "",
            questions: event.questions ?? [],
            agent: event.agent ?? null,
            role: event.role ?? "lead",
          };
          if (request.request_id && request.questions.length) {
            setQuestions((prev) => [...prev, request]);
          }
          return;
        }

        if (event.type === "text") {
          // The answer has started: the phase line has served its purpose.
          setStatus(null);
          if (agentMessageIndexRef.current === null) {
            agentMessageIndexRef.current = messageCountRef.current;
            messageCountRef.current += 1;
            const agent = pendingAgentRef.current;
            setMessages((prev) => [
              ...prev,
              {
                role: "agent",
                text: event.text,
                agent,
                model: modelsRef.current[agent],
                blocks: [{ kind: "text", text: event.text }],
                reasoning: pendingReasoningRef.current || undefined,
              },
            ]);
          } else {
            const index = agentMessageIndexRef.current;
            setMessages((prev) => {
              if (!prev[index]) return prev;
              const next = [...prev];
              next[index] = {
                ...next[index],
                text: next[index].text + event.text,
                blocks: appendText(next[index].blocks ?? [], event.text),
              };
              return next;
            });
          }
          return;
        }

        if (event.type === "failover") {
          const authFailure = /failed to authenticate|api error:\s*40[13]|일시정지/i.test(event.text || "");
          const reason = authFailure ? "인증 오류" : (event.text || "오류");
          // from_rung is the rung being left, as "agent/model": that agent is
          // the one that just failed, not event.agent, which is where the turn
          // is going next.
          const failed = (event.from_rung ?? "").split("/")[0];
          if (failed) {
            setFailingAgents((prev) => ({ ...prev, [failed]: reason }));
          }
          // Composed by the server, so the divider on screen is the same
          // sentence the transcript keeps. The local fallback covers a server
          // that has not been updated yet.
          const notice = event.notice
            ?? `${event.from_rung} → ${event.to_rung} 전환 (${reason})`;
          // A worker changed model, not the lead: the divider belongs on that
          // sub-agent's own record, next to what it had already done.
          if (event.task_id) {
            const current = planRef.current;
            const task = current?.tasks.find((item) => item.id === event.task_id);
            if (current && task) {
              planRef.current = {
                ...current,
                tasks: current.tasks.map((item) => item.id === event.task_id
                  ? { ...item, blocks: [...(item.blocks ?? []), { kind: "notice" as const, text: notice }] }
                  : item),
              };
              setPlan(planRef.current);
            }
            return;
          }
          // The turn is continuing on another rung, so this is a divider inside
          // the reply rather than an error: the answer still arrives, and it is
          // the same turn. Kept in one message for that reason — the server
          // records one ordered transcript per turn, and a second message here
          // is what made the restored version look different from the live one.
          if (agentMessageIndexRef.current === null) {
            agentMessageIndexRef.current = messageCountRef.current;
            messageCountRef.current += 1;
            const agent = event.agent ?? pendingAgentRef.current;
            setMessages((prev) => [
              ...prev,
              {
                role: "agent",
                text: "",
                agent,
                model: modelsRef.current[agent],
                blocks: [{ kind: "notice", text: notice }],
              },
            ]);
          } else {
            const index = agentMessageIndexRef.current;
            setMessages((prev) => {
              if (!prev[index]) return prev;
              const next = [...prev];
              next[index] = {
                ...next[index],
                blocks: [...(next[index].blocks ?? []), { kind: "notice" as const, text: notice }],
              };
              return next;
            });
          }
          // A rung label is "<agent>" or "<agent>/<mode>", so the agent is
          // whatever precedes the slash.
          const rungAgent = event.to_rung?.split("/")[0];
          if (rungAgent && isAgentName(rungAgent)) {
            pendingAgentRef.current = rungAgent;
            setRoute({ agent: rungAgent, reason: notice });
          }
          return;
        }

        if (event.type === "error") {
          setStatus(null);
          messageCountRef.current += 1;
          const agent = event.agent ?? pendingAgentRef.current;
          const reason = /failed to authenticate|api error:\s*40[13]|일시정지/i.test(event.text || "")
            ? "인증 오류로 요청을 완료하지 못했습니다."
            : (event.text || "요청을 완료하지 못했습니다.");
          setFailingAgents((prev) => ({ ...prev, [agent]: reason }));
          setMessages((prev) => [...prev, { role: "agent", text: `⚠️ ${reason}`, agent }]);
          agentMessageIndexRef.current = null;
          setStreaming(false);
          return;
        }

        if (event.type === "cancelled") {
          setStatus(null);
          const cancelledPlan = planRef.current;
          if (cancelledPlan) {
            const index = agentMessageIndexRef.current;
            if (index === null) {
              messageCountRef.current += 1;
              setMessages((prev) => [...prev, {
                role: "agent", text: "", agent: pendingAgentRef.current,
                plan: cancelledPlan,
              }]);
            } else {
              setMessages((prev) => prev.map((message, at) =>
                at === index ? { ...message, plan: cancelledPlan } : message
              ));
            }
          }
          planRef.current = null;
          setPlan(null);
          agentMessageIndexRef.current = null;
          setStreaming(false);
          return;
        }

        if (event.type === "result") {
          setTurnsFinished((count) => count + 1);
          // It answered, so whatever it was is over.
          if (event.agent) {
            setFailingAgents((prev) => {
              if (!(event.agent! in prev)) return prev;
              const next = { ...prev };
              delete next[event.agent!];
              return next;
            });
          }
          // The fan-out belongs to the turn that ran it: moving it onto the
          // message keeps it on screen after the turn ends and through a
          // reload, instead of vanishing with the next prompt.
          const index = agentMessageIndexRef.current;
          const finishedPlan = planRef.current;
          if (UNPRICED_AGENTS.has(event.agent ?? "")
            || finishedPlan?.tasks.some((task) => UNPRICED_AGENTS.has(task.agent ?? ""))) {
            setHasUnpricedUsage(true);
          }
          if (index !== null) {
            // When it finished, on the reply itself: with the prompt's own
            // time above it, the pair says how long the turn took long after
            // the live counter is gone.
            const finishedAt = Date.now();
            setMessages((prev) => {
              if (!prev[index]) return prev;
              const next = [...prev];
              next[index] = {
                ...next[index],
                at: finishedAt,
                ...(finishedPlan ? { plan: finishedPlan } : {}),
              };
              return next;
            });
          } else if (event.text || finishedPlan) {
            // A worker branch streams as a subagent record rather than a lead
            // reply, so no agent message existed yet. Materialize the finished
            // record so the branch does not go blank when the live plan clears.
            const blocks: MessageBlock[] = (finishedPlan?.tasks ?? []).flatMap((task) =>
              task.blocks?.length
                ? task.blocks
                : (task.tools ?? []).map((tool) => ({ kind: "tool" as const, tool }))
            );
            const text = event.text ?? finishedPlan?.tasks.map((task) => task.output ?? "").join("\n\n") ?? "";
            if (text && !blocks.some((block) => block.kind === "text" && block.text.includes(text))) {
              blocks.push({ kind: "text", text });
            }
            if (blocks.length === 0 && text) blocks.push({ kind: "text", text });
            messageCountRef.current += 1;
            setMessages((prev) => [...prev, {
              role: "agent",
              text,
              agent: event.agent ?? pendingAgentRef.current,
              model: modelsRef.current[event.agent ?? pendingAgentRef.current],
              blocks,
              plan: finishedPlan ?? undefined,
              at: Date.now(),
            }]);
          }
          planRef.current = null;
          setPlan(null);
          setStatus(null);
          agentMessageIndexRef.current = null;
          pendingReasoningRef.current = "";
          turnStartRef.current = null;
          setStreaming(false);
          // Server-side totals, not locally accumulated: they come from the
          // checkpointed graph state, so they stay right across reconnects.
          setUsage({
            totalCostUsd: event.total_cost_usd ?? 0,
            totalTokens: event.total_tokens ?? 0,
          });
        }
      };

      socket.onmessage = (raw) => handleEvent(JSON.parse(raw.data) as ChatEvent);
    };

    void connect();

    return () => {
      disposed = true;
      if (retryTimer !== null) clearTimeout(retryTimer);
      socketRef.current?.close();
      pendingAckRef.current?.resolve(false);
      pendingAckRef.current = null;
    };
  }, [initialThreadId]);

  const sendMessage = useCallback(
    (text: string, agent: Agent | "auto", tier = ""): Promise<boolean> => {
      const socket = socketRef.current;
      if (!socket || socket.readyState !== WebSocket.OPEN || pendingAckRef.current) return Promise.resolve(false);
      const previous = retryPromptRef.current;
      const retrying = previous?.text === text && previous.agent === agent && previous.tier === tier;
      const id = retrying ? previous.id : newId();
      retryPromptRef.current = { id, text, agent, tier };
      try {
        socket.send(JSON.stringify({ prompt: text, agent, tier, client_id: id }));
      } catch {
        return Promise.resolve(false);
      }
      return new Promise<boolean>((resolve) => {
        pendingAckRef.current = { id, resolve, onAccepted: () => {} };
      });
    },
    []
  );

  const cancel = useCallback(() => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    try {
      socket.send(JSON.stringify({ type: "cancel" }));
      setStatus({ phase: "cancelling", agent: pendingAgentRef.current, count: 0, since: Date.now() });
    } catch {
      return false;
    }
    return true;
  }, []);

  const prioritize = useCallback((clientId: string) => {
    const socket = socketRef.current;
    if (socket?.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify({ type: "prioritize", client_id: clientId }));
    }
  }, []);

  /** The server's request_resolved frame removes the card after the gate has
   *  settled it. A successful socket.send only queues bytes in this tab. */
  const answerQuestion = useCallback((requestId: string, answers: (string | string[])[]) => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    try {
      socket.send(JSON.stringify({ type: "answer", request_id: requestId, answers }));
    } catch {
      return false;
    }
    return true;
  }, []);

  const answerApproval = useCallback((requestId: string, decision: "allow" | "deny") => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) return false;
    try {
      socket.send(JSON.stringify({ type: "approval", request_id: requestId, decision }));
    } catch {
      return false;
    }
    return true;
  }, []);

  /** Prepends the page of turns above the ones on screen.
   *
   *  The streamed-message bookkeeping is by index, so everything that points
   *  into the list moves by however many messages arrive at the top — without
   *  that shift, a reply still streaming while someone reads back through the
   *  conversation would append itself to a message further down. */
  const loadOlder = useCallback(async () => {
    const threadId = activeThreadRef.current;
    if (!threadId || olderCursor === null || loadingOlder) return;
    setLoadingOlder(true);
    try {
      const page = await fetchThreadHistory(threadId, {
        limit: HISTORY_PAGE_TURNS,
        before: olderCursor,
      });
      const older = messagesFromTurns(page.turns);
      if (older.length === 0) {
        setHasOlderTurns(false);
        setOlderCursor(null);
        return;
      }
      setMessages((current) => [...older, ...current]);
      messageCountRef.current += older.length;
      if (agentMessageIndexRef.current !== null) {
        agentMessageIndexRef.current += older.length;
      }
      setOlderCursor(page.oldestId);
      setHasOlderTurns(page.hasMore);
    } catch {
      // Nothing is lost: the page on screen is still the page on screen.
    } finally {
      setLoadingOlder(false);
    }
  }, [olderCursor, loadingOlder]);

  return {
    messages,
    connected,
    connectionVersion,
    streaming,
    queued,
    usage,
    hasUnpricedUsage,
    failingAgents,
    turnsFinished,
    loadingHistory,
    hasOlderTurns,
    loadingOlder,
    loadOlder,
    workspace,
    workspaceName,
    preferredAgent,
    workerBranch,
    conversationContext,
    threadId,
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
  };
}
