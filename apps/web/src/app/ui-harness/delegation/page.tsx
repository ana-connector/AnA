"use client";

import { useState } from "react";
import { DelegationIsland } from "@/components/delegation-island";
import { buildDelegation, type DelegationItem } from "@/lib/delegation";
import type { SubagentTask } from "@/hooks/useChatSocket";
import type { TaskState } from "@/lib/development";

const LONG = "아주 긴 이름의 하위 작업: 저장소 전체의 설정 파일과 문서를 읽고 서로 어긋나는 항목을 모두 찾아 한 번에 정리하는 작업";

const task = (id: string, title: string, status: SubagentTask["status"]): SubagentTask =>
  ({ id, title, status, agent: "codex", model: "gpt-6", branch: `feat/${id}`, workspace_id: `ws-${id}` });
const record = (id: string, title: string, status: string, merge?: TaskState["merge"]): TaskState =>
  ({ id, title, status, client_id: "c1", thread_id: "t", agent: "codex", branch: `feat/${id}`, workspace_id: `ws-${id}`, merge });

const SCENES: Record<string, { live: SubagentTask[]; durable: TaskState[] }> = {
  zero: { live: [], durable: [] },
  one: { live: [task("a", "브랜치 이름 규칙 적용", "running")], durable: [] },
  many: {
    live: [
      task("a", "브랜치 이름 규칙 적용", "running"), task("b", "초시계 수정", "running"),
      task("c", LONG, "running"), task("d", "문서 정리", "done"), task("e", "테스트 보강", "error"),
      task("removed", "삭제된 과거 실행 작업", "running"),
    ],
    durable: [record("f", "병합 대기 작업", "done", { status: "conflict", detail: "충돌 해결 필요" }),
      record("old-error", "삭제된 과거 실패", "error"),
      record("merged", "병합 완료 브랜치", "done", { status: "merged" })],
  },
  settled: { live: [], durable: [record("a", "끝난 작업", "done", { status: "merged" })] },
};

export default function DelegationHarness() {
  const [scene, setScene] = useState("one");
  const [opened, setOpened] = useState("");
  if (process.env.NODE_ENV === "production") return null;
  const data = SCENES[scene];
  const delegation = buildDelegation({
    live: data.live.map((item) => ({ task: item })), finished: [], durable: data.durable, visibleWorkspaceIds: scene === "settled" ? [] : ["ws-a", "ws-b", "ws-c", "ws-d", "ws-e", "ws-f", "ws-merged"],
  });
  return <div className="relative flex h-svh flex-col bg-background p-4">
    <div className="flex gap-2">
      {Object.keys(SCENES).map((name) => <button key={name} id={`scene-${name}`} onClick={() => setScene(name)}>{name}</button>)}
      <output id="opened">{opened}</output>
    </div>
    <DelegationIsland delegation={delegation} onOpen={(item: DelegationItem) => setOpened(item.id)} />
    <div className="mt-auto rounded border p-4" id="composer">입력창</div>
  </div>;
}
