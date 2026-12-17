"use client";

import { useState } from "react";
import { DelegationIsland } from "@/components/delegation-island";
import { buildDelegation, type DelegationItem } from "@/lib/delegation";
import type { SubagentTask } from "@/hooks/useChatSocket";
import type { TaskState } from "@/lib/development";

const LONG = "아주 긴 이름의 하위 작업: 저장소 전체의 설정 파일과 문서를 읽고 서로 어긋나는 항목을 모두 찾아 한 번에 정리하는 작업";

const task = (id: string, title: string, status: SubagentTask["status"], extra: Partial<SubagentTask> = {}): SubagentTask =>
  ({ id, title, status, agent: "codex", model: "gpt-6", branch: `feat/${id}`, workspace_id: `ws-${id}`, ...extra });
const record = (id: string, title: string, status: string, extra: Partial<TaskState> = {}): TaskState =>
  ({ id, title, status, client_id: "c1", thread_id: "t", agent: "codex", branch: `feat/${id}`, workspace_id: `ws-${id}`, ...extra });

type Scene = { live: SubagentTask[]; durable: TaskState[] };
const SCENES: Record<string, Scene> = {
  zero: { live: [], durable: [] },
  one: { live: [task("a", "브랜치 이름 규칙 적용", "running")], durable: [] },
  many: {
    live: [
      task("a", "브랜치 이름 규칙 적용", "running"), task("b", "초시계 수정", "running"),
      task("c", LONG, "running"), task("d", "문서 정리", "done"), task("e", "테스트 보강", "error"),
      task("removed", "삭제된 과거 실행 작업", "running"),
    ],
    durable: [record("f", "병합 대기 작업", "done", { merge: { status: "conflict", detail: "충돌 해결 필요" } }),
      record("old-error", "삭제된 과거 실패", "error"),
      record("merged", "병합 완료 브랜치", "done", { merge: { status: "merged" } })],
  },
  settled: { live: [], durable: [record("a", "끝난 작업", "done", { merge: { status: "merged" } })] },
  // A successful CLI run whose branch only waits for the lead to merge it.
  review: { live: [], durable: [record("a", "성공한 작업", "done", { verification: { command: "npm test", ran: true, passed: true, exit_code: 0 } })] },
  retired: { live: [], durable: [record("a", "병합된 작업", "done", { merge: { status: "merged" } })] },
  // One task per way the record can end.
  outcomes: {
    live: [],
    durable: [
      record("pending", "병합 대기", "done"),
      record("error", "오류 종료", "error", { error: "CLI 종료 코드 1" }),
      record("timeout", "시간 초과", "timeout"),
      record("blocked", "입력 필요", "blocked"),
      record("cancelled", "취소한 작업", "error", { error: "작업이 취소되었습니다." }),
      record("checked", "검증 실패", "done", { verification: { command: "npm test", ran: true, passed: false, exit_code: 1 } }),
      record("conflict", "병합 충돌", "done", { merge: { status: "conflict" } }),
      record("ok", "검증 통과 후 병합 대기", "done", { verification: { command: "npm test", ran: true, passed: true, exit_code: 0 } }),
    ],
  },
};
for (const name of ["error", "timeout", "blocked", "cancelled", "checked", "conflict"]) {
  const only = SCENES.outcomes.durable.find((item) => item.id === name)!;
  SCENES[`only-${name}`] = { live: [], durable: [only] };
}
// n running tasks, for checking the relay at any list length.
for (const n of [1, 3, 6, 12]) {
  SCENES[`n${n}`] = { live: Array.from({ length: n }, (_, i) => task(`t${i}`, `작업 ${i + 1}`, "running")), durable: [] };
}

const ALL_WORKSPACES = Object.values(SCENES).flatMap((scene) => [...scene.live, ...scene.durable])
  .flatMap((item) => item.workspace_id ?? []).filter((id) => id !== "ws-removed" && id !== "ws-old-error");

export default function DelegationHarness() {
  const [scene, setScene] = useState("one");
  const [opened, setOpened] = useState("");
  if (process.env.NODE_ENV === "production") return null;
  const data = SCENES[scene] ?? SCENES.zero;
  const delegation = buildDelegation({
    live: data.live.map((item) => ({ task: item })), finished: [], durable: data.durable, visibleWorkspaceIds: scene === "settled" ? [] : ALL_WORKSPACES,
  });
  return <div className="relative flex h-svh flex-col bg-background p-4">
    <div className="order-last mt-2 flex gap-2 overflow-x-auto whitespace-nowrap">
      {Object.keys(SCENES).map((name) => <button key={name} id={`scene-${name}`} className="text-xs" onClick={() => setScene(name)}>{name}</button>)}
      <output id="opened">{opened}</output>
    </div>
    <DelegationIsland delegation={delegation} onOpen={(item: DelegationItem) => setOpened(item.id)} />
    <div className="mt-auto rounded border p-4" id="composer">입력창</div>
  </div>;
}
