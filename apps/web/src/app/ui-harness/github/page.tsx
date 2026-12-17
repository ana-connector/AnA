"use client";

import { useRef, useState } from "react";
import PromptBar from "@/components/react-bits/PromptBar";
import { WorkspaceCreateForm } from "@/components/workspace-create-form";
import { ToolCalls } from "@/components/tool-calls";
import { Reasoning } from "@/components/reasoning";
import { WorkspaceIcon } from "@/components/workspace-icon";
import { Marker, MarkerContent } from "@/components/ui/marker";

export default function GitHubHarness() {
  const [draft, setDraft] = useState("");
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const [opened, setOpened] = useState("");
  const [active, setActive] = useState(true);
  const [started] = useState(() => Date.now() - 11000);
  if (process.env.NODE_ENV === "production") return null;
  return <div className="mx-auto flex w-full max-w-xl min-w-0 flex-col gap-6 p-4">
    <WorkspaceCreateForm onCreated={(item) => setOpened(`created:${item.id}`)} onOpen={(item) => setOpened(`opened:${item.id}`)} />
    <output id="opened">{opened}</output>
    <Marker variant="separator"><MarkerContent>Medium · codex/gpt-6-sol/medium → Low · opencode/opencode/mimo-v2.6-flash-free/default 전환 (사용량 한도)</MarkerContent></Marker>
    <WorkspaceIcon icon="data:image/svg+xml,%3Csvg xmlns=%27http://www.w3.org/2000/svg%27 viewBox=%270 0 10 10%27%3E%3Crect width=%2710%27 height=%2710%27/%3E%3C/svg%3E" />
    <PromptBar draft={draft} setDraft={setDraft} inputRef={inputRef} defaultEffort="Max" efforts={["Low", "Medium", "High", "Extra", "Max"]} onSend={async () => true} />
    <button id="settle" onClick={() => setActive(false)}>완료</button>
    <Reasoning text="파일과 기존 동작을 확인합니다." streaming={active} />
    <ToolCalls active={active} startedAt={started} durationMs={11000} reasoning="연결된 작업의 생각 과정" tools={[{ tool_use_id: "fixture", tool_name: "read_file", input: { path: "/project/" + "long-path/".repeat(20) }, verdict: "allow", decided_by: "rule", rule_id: null, category: "read", started_at_ms: started, ...(active ? {} : { ended_at_ms: started + 11000 }) }]} />
  </div>;
}
