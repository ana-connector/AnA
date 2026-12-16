"use client";

import { useState, type FormEvent } from "react";
import { useTabs } from "@/components/tabs";
import { AGENT_CHOICES, AGENT_LABELS, type AgentChoice } from "@/components/ui/agent-toggle";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { rememberWorkspace, useWorkspaces } from "@/hooks/use-workspaces";
import type { WorkspaceSummary } from "@/lib/api";
import { devWrite } from "@/lib/development";
import { publishWorkspaceChange } from "@/lib/workspace-changes";

export function WorkspaceConversations({ workspace, onClose }: { workspace: WorkspaceSummary; onClose: () => void }) {
  const { open } = useTabs();
  const { workspaces } = useWorkspaces();
  const [name, setName] = useState("");
  const [model, setModel] = useState("");
  const [agent, setAgent] = useState<AgentChoice>("auto");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const openChat = (row: WorkspaceSummary) => {
    open(`/${encodeURIComponent(row.id)}`, { title: row.name, icon: workspace.icon, scopeId: workspace.id });
    onClose();
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy || !name.trim()) return;
    setBusy(true);
    setError("");
    try {
      const created = await devWrite<WorkspaceSummary>(workspace.id, "/conversations", { name, agent, model: agent === "auto" ? "" : model.trim() });
      rememberWorkspace({ ...workspace, ...created });
      publishWorkspaceChange({ list: true });
      openChat(created);
    } catch (cause) {
      setError(String(cause));
    } finally { setBusy(false); }
  };
  return <Dialog open onOpenChange={(value) => { if (!value && !busy) onClose(); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>작업 공간 대화</DialogTitle>
        <DialogDescription>{workspace.name}의 같은 체크아웃을 사용하는 대화입니다.</DialogDescription>
      </DialogHeader>
      <div className="flex max-h-56 flex-col gap-1 overflow-auto">
        <Button variant="ghost" size="sm" className="justify-start" onClick={() => openChat(workspace)}>기본 대화</Button>
        {workspaces?.filter((item) => item.conversation_of === workspace.id).map((item) =>
          <Button key={item.id} variant="ghost" size="sm" className="justify-start" onClick={() => openChat(item)}>{item.name}</Button>)}
      </div>
      <form className="space-y-3" onSubmit={submit}>
        <Input aria-label="새 대화 이름" value={name} onChange={(event) => setName(event.target.value)} placeholder="새 대화 이름" required />
        <label className="flex items-center gap-2 text-sm">
          에이전트
          <select className="min-w-0 flex-1 rounded-md border bg-background px-2 py-2" value={agent} onChange={(event) => setAgent(event.target.value as AgentChoice)}>
            {AGENT_CHOICES.map((id) => <option key={id} value={id}>{id === "auto" ? "자동 라우팅" : AGENT_LABELS[id]}</option>)}
          </select>
        </label>
        {agent !== "auto" && <Input aria-label="대화 모델" placeholder="모델 ID (선택)" value={model} onChange={(event) => setModel(event.target.value)} />}
        <Button type="submit" disabled={busy || !name.trim()}>대화 만들기</Button>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      </form>
    </DialogContent>
  </Dialog>;
}
