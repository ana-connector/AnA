import type { SubagentTask } from "@/hooks/useChatSocket";
import type { TaskState } from "@/lib/development";

const STATUS_LABEL: Record<string, string> = {
  queued: "대기", running: "실행 중", done: "완료", error: "실패", timeout: "시간 초과",
  blocked: "입력 필요", unknown: "상태 확인 중",
};
const MERGE_LABEL: Record<string, string> = {
  merged: "병합 완료", empty: "변경 없음", conflict: "충돌", failed: "병합 실패",
  dirty: "미커밋 변경", moved: "기준 브랜치 변경",
};
const STATUS_COLOR: Record<string, string> = {
  queued: "#8b8b94", running: "#4f8cff", done: "#2fa87f", error: "#e5534b",
  timeout: "#d9822b", blocked: "#d9822b", unknown: "#8b8b94",
};

export type PlanTaskRef = { task: SubagentTask; turnId?: number };

export type DelegationItem = {
  id: string;
  title: string;
  status: string;
  /** Needs a person: stopped, failed, or finished with a merge to resolve. */
  attention: boolean;
  statusLabel: string;
  detail: string;
  /** Why it needs attention, when the record says. */
  note?: string;
  commit?: string;
  verification?: string;
  color: string;
  branch?: string;
  workspaceId?: string;
  /** False for a merged or empty branch (it is gone, so opening it would be a
   *  dead link) and for a task with nowhere to open. */
  openable: boolean;
  plan?: PlanTaskRef;
};

export type Delegation = {
  items: DelegationItem[];
  running: number;
  queued: number;
  done: number;
  total: number;
  attention: number;
};

/** One list out of the places delegation lives: the turn in flight, the plans
 *  finished replies kept, and the durable task records. Tasks of the latest
 *  prompt stay for review; older ones only while something is left to do
 *  (running, queued, blocked, or a merge to resolve). */
export function buildDelegation({ live, finished, durable, latestPrompt }: {
  live: PlanTaskRef[];
  finished: PlanTaskRef[];
  durable: TaskState[];
  latestPrompt?: string;
}): Delegation {
  const group = latestPrompt ?? durable[0]?.client_id;
  const liveIds = new Set(live.map((ref) => ref.task.id));
  const plans = new Map<string, PlanTaskRef>();
  for (const ref of [...finished, ...live]) plans.set(ref.task.id, ref);
  const records = new Map<string, TaskState>();
  for (const task of durable) if (!records.has(task.id)) records.set(task.id, task);

  const items: DelegationItem[] = [];
  for (const id of new Set([...records.keys(), ...plans.keys()])) {
    const record = records.get(id);
    const plan = plans.get(id);
    const status = (liveIds.has(id) ? plan?.task.status : record?.status) ?? plan?.task.status ?? "unknown";
    const merge = record?.merge;
    const mergeStatus = merge?.status ?? (merge?.empty ? "empty" : merge?.merged ? "merged" : "");
    const retired = mergeStatus === "merged" || mergeStatus === "empty";
    const mergePending = !retired && (Boolean(mergeStatus) || (status === "done" && Boolean(record?.workspace_id || plan?.task.workspace_id)));
    const active = status === "running" || status === "queued";
    const stopped = status === "error" || status === "timeout" || status === "blocked";
    const recent = !record || record.client_id === group || liveIds.has(id);
    if (!active && !stopped && !mergePending && !recent) continue;
    const branch = record?.branch ?? plan?.task.branch ?? undefined;
    const workspaceId = record?.workspace_id ?? plan?.task.workspace_id ?? undefined;
    const label = mergePending && status === "done" ? `완료 · 병합 대기 · ${MERGE_LABEL[mergeStatus] ?? (mergeStatus || "검토 필요")}`
      : status === "done" && mergeStatus ? `완료 · ${MERGE_LABEL[mergeStatus] ?? (mergeStatus || "검토 필요")}`
      : STATUS_LABEL[status] ?? status;
    const attention = stopped || mergePending;
    const model = plan?.task.model;
    const agent = [record?.agent ?? plan?.task.agent, model].filter(Boolean).join("/");
    const check = record?.verification;
    items.push({
      id,
      title: record?.title || plan?.task.title || id,
      status,
      attention,
      statusLabel: label,
      detail: [label, agent, branch].filter(Boolean).join(" · "),
      note: merge?.detail || merge?.reason || record?.error || plan?.task.error || undefined,
      commit: merge?.commit?.slice(0, 12),
      verification: check ? `검증 ${check.command ?? ""} ${check.exit_code ?? ""}`.trim() : undefined,
      color: stopped ? STATUS_COLOR[status] : mergePending ? STATUS_COLOR.blocked : STATUS_COLOR[status] ?? STATUS_COLOR.unknown,
      branch,
      workspaceId: retired ? undefined : workspaceId,
      openable: Boolean(plan || (!retired && workspaceId)),
      plan,
    });
  }
  const rank = (item: DelegationItem) => item.status === "running" ? 0 : item.status === "queued" ? 1 : item.attention ? 2 : 3;
  items.sort((a, b) => rank(a) - rank(b));
  const count = (test: (item: DelegationItem) => boolean) => items.filter(test).length;
  return {
    items,
    running: count((item) => item.status === "running"),
    queued: count((item) => item.status === "queued"),
    done: count((item) => item.status === "done"),
    total: items.length,
    attention: count((item) => item.attention),
  };
}
