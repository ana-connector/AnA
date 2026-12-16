"use client";

import { useCallback, useEffect, useState } from "react";
import { GitBranchPlusIcon, SettingsIcon } from "lucide-react";
import { createBranch, fetchBranchCapability, fetchWorkspaces, type WorkspaceSummary } from "@/lib/api";
import { useTabs } from "@/components/tabs";
import { WorkspaceEditor } from "@/components/workspace-editor";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { AGENTS_CHANGED } from "@/lib/agent-live";

export function GitBranches({ workspaceId, revision, showProject = true, showBranches = true }: { workspaceId: string; revision: number; showProject?: boolean; showBranches?: boolean }) {
  const { open, close } = useTabs();
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[]>([]);
  const [capabilityState, setCapabilityState] = useState<{ id: string; can_branch: boolean; reason: string } | null>(null);
  const [editing, setEditing] = useState<WorkspaceSummary | null>(null);
  const [name, setName] = useState("");
  const [ref, setRef] = useState("");
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const refresh = useCallback(async () => {
    const items = await fetchWorkspaces();
    setWorkspaces(items);
    setEditing((current) => current ? items.find((item) => item.id === current.id) ?? null : null);
    return items;
  }, []);
  useEffect(() => {
    let live = true;
    void fetchWorkspaces().then((items) => { if (live) setWorkspaces(items); })
      .catch(() => { if (live) setError("브랜치를 불러오지 못했습니다."); });
    return () => { live = false; };
  }, [revision, workspaceId]);
  const selected = workspaces.find((item) => item.id === workspaceId);
  const project = workspaces.find((item) => item.id === (selected?.parent_id ?? workspaceId));
  const projectId = project?.id;
  const capability = capabilityState?.id === projectId ? capabilityState : null;
  useEffect(() => {
    if (!projectId) return;
    let live = true;
    void fetchBranchCapability(projectId).then((value) => { if (live) setCapabilityState({ id: projectId, ...value }); });
    return () => { live = false; };
  }, [projectId]);
  if (!project) return null;
  const branches = workspaces.filter((item) => item.parent_id === project.id);
  const base = branches.find((item) => item.base_branch)?.base_branch || "main";
  const visit = (item: WorkspaceSummary) => open(`/${encodeURIComponent(item.id)}`, {
    title: project.name, icon: project.icon, detail: item.parent_id ? item.branch : base,
  });
  const add = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!name.trim() || adding) return;
    setAdding(true);
    setError(null);
    try {
      await createBranch(project.id, name, ref);
      setName(""); setRef("");
      await refresh();
      window.dispatchEvent(new Event(AGENTS_CHANGED));
      window.dispatchEvent(new Event("ana:files-changed"));
    } catch (cause) { setError(cause instanceof Error ? cause.message : String(cause)); }
    finally { setAdding(false); }
  };
  return <section aria-label="프로젝트 브랜치" className="min-w-0 px-2 py-2 text-xs">
    <h3 className="px-1 pb-1 font-medium">브랜치</h3>
    {[...(showProject ? [project] : []), ...(showBranches ? branches : [])].map((item) => <div key={item.id} className="group flex min-w-0 items-center gap-1">
      <button type="button" onClick={() => visit(item)} title={`${item.name} · ${item.parent_id ? item.branch : base}`}
        aria-current={item.id === workspaceId ? "page" : undefined}
        className={cn("min-h-11 min-w-0 flex-1 rounded px-2 py-1.5 text-left hover:bg-accent focus-visible:outline-2 focus-visible:outline-primary", item.id === workspaceId && "bg-accent")}>
        <span className="block truncate font-mono">{item.parent_id ? item.branch : base}</span>
        {item.parent_id && <span className="block truncate text-muted-foreground">{item.name}</span>}
      </button>
      {item.parent_id && <Button variant="ghost" size="icon-sm" className="size-11 shrink-0 md:size-8" title={`${item.name} 설정`} aria-label={`${item.name} 설정`} onClick={() => setEditing(item)}><SettingsIcon /></Button>}
    </div>)}
    <form onSubmit={add} className="mt-2 flex min-w-0 flex-col gap-1.5 border-t pt-2">
      <label className="font-medium" htmlFor={`branch-name-${workspaceId}`}>브랜치 추가</label>
      <Input id={`branch-name-${workspaceId}`} value={name} onChange={(event) => setName(event.target.value)} placeholder="작업 이름" disabled={!capability?.can_branch || adding} />
      <Input value={ref} onChange={(event) => setRef(event.target.value)} aria-label="Git 브랜치명" placeholder="Git 브랜치명 (선택)" className="font-mono" disabled={!capability?.can_branch || adding} />
      <Button type="submit" size="sm" disabled={!capability?.can_branch || !name.trim() || adding}><GitBranchPlusIcon />{adding ? "만드는 중…" : "만들기"}</Button>
      {capability && !capability.can_branch && <p className="text-muted-foreground">{capability.reason}</p>}
      {error && <p role="alert" className="text-destructive">{error}</p>}
    </form>
    <Dialog open={editing !== null} onOpenChange={(value) => { if (!value) setEditing(null); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader><DialogTitle>워크스페이스 설정</DialogTitle></DialogHeader>
        {editing && <WorkspaceEditor key={editing.id} workspace={editing} onSaved={async () => { await refresh(); window.dispatchEvent(new Event(AGENTS_CHANGED)); }} onDeleted={async () => {
          close(`/${encodeURIComponent(editing.id)}`);
          setEditing(null);
          const remaining = await refresh();
          window.dispatchEvent(new Event(AGENTS_CHANGED));
          const next = remaining.find((item) => item.id === project.id);
          if (next) visit(next);
        }} />}
      </DialogContent>
    </Dialog>
  </section>;
}
