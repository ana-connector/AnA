"use client";

import { TaskStatusMark } from "@/components/workbench-controls";
import { Button } from "@/components/ui/button";
import type { PendingRequest, TaskState } from "@/lib/development";
import { cn } from "@/lib/utils";

export const taskStatus: Record<string, string> = {
  queued: "대기", running: "실행 중", done: "완료", error: "실패", timeout: "시간 초과",
  blocked: "입력 필요", unknown: "상태 확인 중", empty: "변경 없음", merged: "병합 완료",
  conflict: "충돌", failed: "병합 실패", dirty: "미커밋 변경", moved: "기준 브랜치 변경",
};

export function TaskRecord({ task, onOpen }: { task: TaskState; onOpen?: () => void }) {
  const merge = task.merge;
  const status = merge?.status ?? (merge?.empty ? "empty" : merge?.merged ? "merged" : "");
  return <div className="space-y-1 rounded-md border px-3 py-2 text-sm">
    <div className="flex items-start justify-between gap-3">
      {onOpen ? <button type="button" onClick={onOpen} className="min-w-0 break-words text-left font-medium underline-offset-2 hover:underline focus-visible:underline">
        {task.title || task.id}
      </button> : <span className="min-w-0 break-words font-medium">{task.title || task.id}</span>}
      <span className={cn("inline-flex shrink-0 items-center gap-1.5 text-xs", task.status === "error" ? "text-destructive" : "text-muted-foreground")}>
        <TaskStatusMark state={task.status} />{taskStatus[task.status] ?? task.status}
      </span>
    </div>
    {task.branch && <span className="break-all font-mono text-xs text-muted-foreground">{task.branch}</span>}
    {status && <p className="text-xs">{taskStatus[status] ?? status} {merge?.commit?.slice(0, 12)}</p>}
    {(merge?.detail || merge?.reason || task.error) && <p className="break-words text-xs text-muted-foreground">{merge?.detail || merge?.reason || task.error}</p>}
    {task.verification && <details className="text-xs">
      <summary className="cursor-pointer">검증 {task.verification.command ?? ""} {task.verification.exit_code ?? ""}</summary>
      <pre className="max-h-40 overflow-auto whitespace-pre-wrap py-2">{task.verification.output || task.verification.reason || task.verification.status}</pre>
    </details>}
  </div>;
}
export function PendingList({ requests, onOpen }: { requests: PendingRequest[]; onOpen: (id: string) => void }) {
  return <div className="space-y-1">
    {requests.map((item) => <Button key={item.id} variant="outline" size="sm" className="w-full justify-start"
      onClick={() => onOpen(item.thread_id)}>
      <span className="min-w-0 truncate">{item.workspace || item.thread_id}</span>
      <span className="ml-auto text-xs">{item.kind === "approval" ? "승인 필요" : "답변 필요"}</span>
    </Button>)}
    {!requests.length && <p className="text-sm text-muted-foreground">입력을 기다리는 작업이 없습니다.</p>}
  </div>;
}
