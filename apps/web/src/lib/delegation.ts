import type { SubagentTask } from "@/hooks/useChatSocket";
import type { TaskState } from "@/lib/development";

const STATUS_LABEL: Record<string, string> = {
  queued: "대기", running: "실행 중", done: "완료", error: "실패", timeout: "시간 초과",
  blocked: "입력 필요", cancelled: "취소됨", interrupted: "중단됨", unknown: "상태 확인 중",
};
const MERGE_LABEL: Record<string, string> = {
  merged: "병합 완료", empty: "변경 없음", conflict: "충돌", failed: "병합 실패",
  dirty: "미커밋 변경", moved: "기준 브랜치 변경",
};
const STATUS_COLOR: Record<string, string> = {
  queued: "#8b8b94", running: "#4f8cff", done: "#2fa87f", error: "#e5534b",
  timeout: "#d9822b", blocked: "#d9822b", cancelled: "#8b8b94", interrupted: "#8b8b94", unknown: "#8b8b94",
};
const REVIEW_COLOR = "#6f7fb8";
const MERGE_FAILED = new Set(["conflict", "failed", "dirty", "moved"]);
// delegation.py records a stopped worker as status "error" with one of these.
const STOPPED_BY_USER = /^(작업이 취소|하위 작업이 중지)/;

/** What the task's own record says happened, not how much is left to do.
 *  A finished task waiting for its branch to be merged is "review", never
 *  "failed": only a stop, a failed check or a failed merge is a failure. */
export type DelegationKind = "running" | "queued" | "failed" | "review" | "cancelled" | "done" | "unknown";

export type PlanTaskRef = { task: SubagentTask; turnId?: number };

export type DelegationItem = {
  id: string;
  title: string;
  status: string;
  kind: DelegationKind;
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
  /** Stopped with an error, failed its check, or could not be merged. */
  failed: number;
  /** Finished fine; only the branch merge is left. */
  review: number;
  cancelled: number;
};

/** Join task status with the current sidebar branch list. Historical records
 *  cannot keep a removed or merged branch in the island. */
export function buildDelegation({ live, finished, durable, visibleWorkspaceIds }: {
  live: PlanTaskRef[];
  finished: PlanTaskRef[];
  durable: TaskState[];
  visibleWorkspaceIds: readonly string[];
}): Delegation {
  const visible = new Set(visibleWorkspaceIds);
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
    const workspaceId = record?.workspace_id ?? plan?.task.workspace_id ?? undefined;
    if (retired || !workspaceId || !visible.has(workspaceId)) continue;
    const mergePending = Boolean(mergeStatus) || (status === "done" && Boolean(record?.workspace_id || plan?.task.workspace_id));
    const check = record?.verification;
    const checkFailed = Boolean(check) && (check?.failed === true || check?.status === "failed" || check?.status === "error"
      || (check?.exit_code != null && check.exit_code !== 0) || (check?.passed === false && check?.ran !== false));
    const error = record?.error || plan?.task.error;
    const cancelled = status === "cancelled" || status === "interrupted" || (status === "error" && !checkFailed && STOPPED_BY_USER.test(error ?? ""));
    const kind: DelegationKind = status === "running" ? "running" : status === "queued" ? "queued"
      : cancelled ? "cancelled"
      : status === "error" || status === "timeout" || status === "blocked" || checkFailed || MERGE_FAILED.has(mergeStatus) ? "failed"
      : mergePending ? "review" : status === "done" ? "done" : "unknown";
    const branch = record?.branch ?? plan?.task.branch ?? undefined;
    const label = cancelled ? STATUS_LABEL[status === "error" ? "cancelled" : status]
      : kind === "failed" && status === "done" ? `${checkFailed ? "검증 실패" : "병합 실패"}${MERGE_LABEL[mergeStatus] && !checkFailed ? ` · ${MERGE_LABEL[mergeStatus]}` : ""}`
      : status === "done" && mergePending ? `완료 · 병합 대기${MERGE_LABEL[mergeStatus] ? ` · ${MERGE_LABEL[mergeStatus]}` : ""}`
      : STATUS_LABEL[status] ?? status;
    const model = plan?.task.model;
    const agent = [record?.agent ?? plan?.task.agent, model].filter(Boolean).join("/");
    items.push({
      id,
      title: record?.title || plan?.task.title || id,
      status,
      kind,
      statusLabel: label,
      detail: [label, agent, branch].filter(Boolean).join(" · "),
      note: merge?.detail || merge?.reason || error || undefined,
      commit: merge?.commit?.slice(0, 12),
      verification: check ? `검증 ${check.command ?? ""} ${check.exit_code ?? ""}`.trim() : undefined,
      color: kind === "review" ? REVIEW_COLOR : kind === "failed" && (status === "done" || status === "running") ? STATUS_COLOR.error : STATUS_COLOR[status] ?? STATUS_COLOR.unknown,
      branch,
      workspaceId: retired ? undefined : workspaceId,
      openable: Boolean(plan || (!retired && workspaceId)),
      plan,
    });
  }
  const order: DelegationKind[] = ["running", "queued", "failed", "review", "cancelled", "done", "unknown"];
  items.sort((a, b) => order.indexOf(a.kind) - order.indexOf(b.kind));
  const count = (test: (item: DelegationItem) => boolean) => items.filter(test).length;
  return {
    items,
    running: count((item) => item.kind === "running"),
    queued: count((item) => item.kind === "queued"),
    done: count((item) => item.kind === "done" || item.kind === "review"),
    total: items.length,
    failed: count((item) => item.kind === "failed"),
    review: count((item) => item.kind === "review"),
    cancelled: count((item) => item.kind === "cancelled"),
  };
}
