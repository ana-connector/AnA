"use client";

import { useEffect, useState, type ReactNode } from "react";
import { BellIcon, FileDiffIcon, GitBranchIcon, GitBranchPlusIcon, MessagesSquareIcon, PanelRightCloseIcon, PanelRightOpenIcon, SearchIcon } from "lucide-react";
import { WorkspaceCommandMenu } from "@/components/workspace-command-menu";
import { WorkspaceConversations } from "@/components/workspace-conversation";
import { PendingList } from "@/components/workspace-task-status";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { developmentHref, pendingRequests, type PendingRequest } from "@/lib/development";
import { CreateBranchDialog } from "@/components/git-branches";
import { PaneHost } from "@/components/pane-host";
import { SessionSidebar } from "@/components/session-sidebar";
import { useTabs } from "@/components/tabs";
import { WorkspaceFilesSidebar, useExplorerDocked, type ExplorerView } from "@/components/workspace-files-sidebar";
import { WorkspaceIcon } from "@/components/workspace-icon";
import { useShellMeta } from "@/components/shell-meta";
import { UsageBar } from "@/components/usage-bar";
import { WorkspaceAction } from "@/components/workbench-controls";
import { SidebarInset, SidebarProvider, SidebarTrigger } from "@/components/ui/sidebar";
import { usePaneMode } from "@/hooks/use-pane-mode";
import { useWorkspaces } from "@/hooks/use-workspaces";
import { shortPath } from "@/lib/format";

function WorkspaceWindow({ children }: { children: ReactNode }) {
  const meta = useShellMeta();
  const { activeHref, workspaceId, open, describeWorkspaces } = useTabs();
  const { workspaces } = useWorkspaces();
  const docked = useExplorerDocked();
  const [desktopOpen, setDesktopOpen] = useState<{ chat?: boolean; tools?: boolean }>({});
  const [mobileOpen, setMobileOpen] = useState(false);
  const [view, setView] = useState<ExplorerView>("files");
  const [createFor, setCreateFor] = useState<string | null>(null);
  const selection = workspaces?.find((item) => item.id === workspaceId);
  const workspace = selection?.conversation_of
    ? workspaces?.find((item) => item.id === selection.conversation_of)
    : selection;
  const [searchOpen, setSearchOpen] = useState(false);
  const [conversations, setConversations] = useState(false);
  const [pendingOpen, setPendingOpen] = useState(false);
  const [pending, setPending] = useState<PendingRequest[]>([]);

  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLowerCase() !== "k") return;
      event.preventDefault();
      setSearchOpen((open) => !open);
    };
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const refresh = () => {
      if (document.visibilityState === "visible") {
        void pendingRequests(controller.signal).then(({ requests }) => setPending(requests)).catch(() => {});
      }
    };
    refresh();
    const timer = window.setInterval(refresh, 6500);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, []);

  const project = workspace?.parent_id ? workspaces?.find((item) => item.id === workspace.parent_id) : workspace;
  const createProject = workspaces?.find((item) => item.id === createFor);
  const explorerContext = activeHref.startsWith("/development/") ? "tools" : "chat";
  const explorerOpen = docked ? desktopOpen[explorerContext] ?? explorerContext === "chat" : mobileOpen;
  const setExplorerOpen = (value: boolean) => {
    if (docked) setDesktopOpen((current) => ({ ...current, [explorerContext]: value }));
    else setMobileOpen(value);
  };
  const explorerLabel = explorerOpen ? "프로젝트 탐색기 닫기" : "프로젝트 탐색기 열기";

  useEffect(() => {
    if (!workspaces) return;
    const byId = new Map(workspaces.map((item) => [item.id, item]));
    const baseBranches = new Map(workspaces.filter((item) => item.parent_id && item.base_branch)
      .map((item) => [item.parent_id, item.base_branch]));
    describeWorkspaces(workspaces.map((item) => {
      const checkout = item.conversation_of ? byId.get(item.conversation_of) : item;
      const root = checkout?.parent_id ? byId.get(checkout.parent_id) : checkout;
      return { id: item.id, scopeId: checkout?.id, name: item.conversation_of ? item.name : root?.name ?? item.name,
        icon: root?.icon ?? item.icon,
        detail: checkout?.branch || baseBranches.get(item.id) || shortPath(item.path) };
    }));
  }, [workspaces, describeWorkspaces]);

  return <SidebarProvider className="h-svh overflow-hidden">
    <SessionSidebar />
    <SidebarInset className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      <header className="workspace-header flex shrink-0 items-center gap-1.5 border-b bg-background px-1.5 sm:gap-2 sm:px-3">
        <SidebarTrigger aria-label="프로젝트 목록 열기 또는 닫기" className="workbench-touch size-9 shrink-0" />
        {workspace && project ? <>
          <button type="button" onClick={() => open(`/${encodeURIComponent(selection?.id ?? workspace.id)}`)}
            className="workspace-action flex min-h-10 min-w-0 items-center gap-1.5 rounded-md px-1.5 text-sm font-semibold hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
            title={`${workspace.name} 대화 열기`}>
            <WorkspaceIcon icon={project.icon} className="hidden size-4 shrink-0 sm:inline-flex" />
            <span className="truncate">{project.name}</span>
          </button>
          {workspace.branch && <span title={workspace.branch}
            className="hidden min-w-0 items-center gap-1 rounded-md border bg-muted/40 px-1.5 py-1 font-mono text-xs text-muted-foreground sm:flex">
            <GitBranchIcon aria-hidden className="size-3 shrink-0" /><span className="truncate">{workspace.branch}</span>
          </span>}
          <div className="ml-auto flex shrink-0 items-center gap-0.5 sm:gap-1" role="group" aria-label="워크스페이스 바로가기">
            <WorkspaceAction caption="빠른 이동" shortcut="Ctrl/⌘ K" variant="ghost" size="icon" onClick={() => setSearchOpen(true)}>
              <SearchIcon />
            </WorkspaceAction>
            <WorkspaceAction caption="작업 공간 대화" variant="ghost" size="icon" onClick={() => setConversations(true)}>
              <MessagesSquareIcon />
            </WorkspaceAction>
            <WorkspaceAction caption="작업 공간 도구" variant={activeHref.startsWith("/development/") ? "secondary" : "outline"}
              size="sm" className="size-9 xl:h-9 xl:w-auto xl:px-2.5"
              onClick={() => open(developmentHref(workspace.id, "changes"), { title: "변경 검토" })}>
              <FileDiffIcon /><span className="hidden xl:inline">작업 도구</span>
            </WorkspaceAction>
            {pending.length > 0 && <WorkspaceAction caption={`입력 대기 ${pending.length}건`} variant="secondary" size="icon"
              onClick={() => setPendingOpen(true)}><BellIcon className="motion-safe:origin-top motion-safe:animate-[workbench-enter_160ms_ease-out]" /></WorkspaceAction>}
            {!project.archived && <WorkspaceAction caption="브랜치 추가" variant="ghost" size="icon"
              onClick={() => setCreateFor(project.id)}><GitBranchPlusIcon /></WorkspaceAction>}
            <div aria-hidden className="mx-0.5 hidden h-4 w-px bg-border sm:block" />
            <WorkspaceAction caption={explorerLabel} variant={explorerOpen ? "secondary" : "ghost"} size="icon"
              aria-expanded={explorerOpen} onClick={() => setExplorerOpen(!explorerOpen)}>
              {explorerOpen ? <PanelRightCloseIcon /> : <PanelRightOpenIcon />}
            </WorkspaceAction>
          </div>
        </> : <>
          <span className="text-sm font-medium">AnA</span>
          <WorkspaceAction caption="빠른 이동" shortcut="Ctrl/⌘ K" variant="ghost" size="icon" className="ml-auto"
            onClick={() => setSearchOpen(true)}><SearchIcon /></WorkspaceAction>
          {pending.length > 0 && <WorkspaceAction caption={`입력 대기 ${pending.length}건`} variant="secondary" size="icon"
            onClick={() => setPendingOpen(true)}><BellIcon /></WorkspaceAction>}
        </>}
      </header>
      <PaneHost actions={meta.barActions}>{children}</PaneHost>
      <UsageBar
        refreshKey={meta.usage?.refreshKey ?? 0}
        totalCostUsd={meta.usage?.totalCostUsd ?? 0}
        totalTokens={meta.usage?.totalTokens ?? 0}
        failingAgents={meta.usage?.failingAgents}
      />
    </SidebarInset>
    <WorkspaceFilesSidebar workspaceId={workspace?.id} open={explorerOpen} docked={docked}
      view={view} onViewChange={setView} onOpenChange={setExplorerOpen} />
    {searchOpen && <WorkspaceCommandMenu workspaceId={workspace?.id} visible onOpenChange={setSearchOpen} />}
    {conversations && workspace && <WorkspaceConversations workspace={workspace} onClose={() => setConversations(false)} />}
    {pendingOpen && <Dialog open onOpenChange={setPendingOpen}>
      <DialogContent>
        <DialogHeader><DialogTitle>내 입력 필요</DialogTitle></DialogHeader>
        <PendingList requests={pending} onOpen={(id) => { setPendingOpen(false); open(`/${encodeURIComponent(id)}`); }} />
      </DialogContent>
    </Dialog>}
    {createProject && <CreateBranchDialog key={createProject.id} project={createProject} onClose={() => setCreateFor(null)} />}
  </SidebarProvider>;
}

export function AppShell({ children }: { children: ReactNode }) {
  const pane = usePaneMode();
  return pane ? <>{children}</> : <WorkspaceWindow>{children}</WorkspaceWindow>;
}
