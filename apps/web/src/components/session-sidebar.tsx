"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useTheme } from "next-themes";
import {
  ArchiveIcon,
  ChevronDownIcon,
  ClockIcon,
  GitBranchIcon,
  LockIcon,
  MoonIcon,
  PlusIcon,
  SearchIcon,
  SettingsIcon,
  Settings2Icon,
  SunIcon,
  TerminalIcon,
} from "lucide-react";
import {
  fetchWorkspaceCapabilities,
  type WorkspaceSummary,
} from "@/lib/api";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { Skeleton } from "@/components/ui/skeleton";
import { Logo } from "@/components/logo";
import { useTabs } from "@/components/tabs";
import { WorkspaceIcon } from "@/components/workspace-icon";
import { WorkspaceCreateForm } from "@/components/workspace-create-form";
import { WorkspaceEditor } from "@/components/workspace-editor";
import { refreshWorkspaces, useWorkspaces } from "@/hooks/use-workspaces";
import { publishWorkspaceChange } from "@/lib/workspace-changes";
import { cn } from "@/lib/utils";
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupAction,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarMenu,
  SidebarMenuAction,
  SidebarMenuButton,
  SidebarMenuItem,
  useSidebar,
} from "@/components/ui/sidebar";

/** Filtering only appears once the list is long enough to need it: a search box
 *  above three rows is furniture. */
const FILTER_THRESHOLD = 7;

/** Workspaces are what the user manages: one folder, one lead agent, one
 *  ongoing conversation. Selecting one opens its conversation — the workspace
 *  id *is* the thread id, so its CLI sessions, history and directory all line
 *  up behind the same name.
 *
 *  A project can hold feature branches, which are workspaces with a parent:
 *  their own checkout, their own lead agent, their own conversation. They are
 *  selected beneath their project. The project row opens its conversation. */
export function SessionSidebar() {
  const { activeHref, workspaceId, switchWorkspace, open: openTab, close: closeTab } = useTabs();
  const { setOpenMobile } = useSidebar();
  const { workspaces, loadError } = useWorkspaces();
  const { resolvedTheme, setTheme } = useTheme();
  const [selfWorkspaceId, setSelfWorkspaceId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [filter, setFilter] = useState("");
  const [archiveToggle, setArchiveToggle] = useState<{ projectId: string | undefined; open: boolean } | null>(null);
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});

  const editing = workspaces?.find((item) => item.id === editingId);
  const selected = workspaces?.find((item) => item.id === workspaceId);
  const current = selected?.conversation_of
    ? workspaces?.find((item) => item.id === selected.conversation_of)
    : selected;
  const projectId = current?.parent_id ?? current?.id;
  const href = (id: string) => `/${encodeURIComponent(id)}`;
  const onOpenWorkspace = (workspace: WorkspaceSummary | null) => {
    setOpenMobile(false);
    if (!workspace) return openTab("/");
    const project = workspaces?.find((item) => item.id === workspace.parent_id) ?? workspace;
    switchWorkspace(workspace.id, { title: project.name, icon: project.icon, detail: workspace.branch });
  };

  useEffect(() => {
    let active = true;
    void fetchWorkspaceCapabilities().then((caps) => {
      if (active) setSelfWorkspaceId(caps.self_workspace);
    });
    return () => { active = false; };
  }, []);

  const visible = (() => {
    const items = (workspaces ?? []).filter((item) => !item.conversation_of);
    const needle = filter.trim().toLowerCase();
    if (!needle) return items;
    const hit = (item: WorkspaceSummary) =>
      item.name.toLowerCase().includes(needle) ||
      item.id.toLowerCase().includes(needle) ||
      item.path.toLowerCase().includes(needle) ||
      item.branch.toLowerCase().includes(needle);
    const matched = items.filter(hit);
    // A branch is only findable under its project, so a project whose branch
    // matched comes along even when its own name did not.
    const parents = new Set(matched.map((item) => item.parent_id).filter(Boolean));
    return items.filter((item) => hit(item) || parents.has(item.id));
  })();

  const projects = visible.filter((item) => item.parent_id === null);
  const active = projects.filter((item) => !item.archived);
  const archived = projects.filter((item) => item.archived);
  const archiveExpanded = archiveToggle && archiveToggle.projectId === projectId
    ? archiveToggle.open
    : archived.some((item) => item.id === projectId);

  const openAddedWorkspace = (workspace: Pick<WorkspaceSummary, "id" | "name" | "path" | "icon">) => {
    setAdding(false);
    setOpenMobile(false);
    openTab(href(workspace.id), { title: workspace.name, icon: workspace.icon });
  };

  const afterDelete = async (deletedId: string) => {
    setEditingId(null);
    const remaining = (await refreshWorkspaces({ afterMutation: true }) ?? workspaces ?? [])
      .filter((item) => item.id !== deletedId);
    closeTab(href(deletedId));
    if (deletedId === workspaceId) {
      onOpenWorkspace(remaining.find((item) => item.id === projectId)
        ?? remaining.find((item) => !item.parent_id && !item.archived)
        ?? remaining[0] ?? null);
    }
  };

  const projectRows = (project: WorkspaceSummary) => {
    const branches = visible.filter((item) => item.parent_id === project.id);
    const showBranches = Boolean(filter.trim()) || (expanded[project.id] ?? project.id === projectId);
    return <SidebarMenu key={project.id}>
      <SidebarMenuItem className="flex items-center">
        <div data-project-target data-active={!project.archived && current?.id === project.id}
          className="group/project flex min-w-0 flex-1 items-center rounded-md hover:bg-sidebar-accent data-[active=true]:bg-sidebar-accent">
        <button type="button" aria-label={`${project.name} 브랜치`} aria-expanded={showBranches}
          className="group/disclosure workbench-touch relative grid size-7 shrink-0 place-items-center rounded text-muted-foreground hover:bg-sidebar-accent focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => setExpanded((value) => ({ ...value, [project.id]: !showBranches }))}>
          <span data-project-icon aria-hidden="true" className="grid size-4 place-items-center group-hover/project:opacity-0 group-focus-visible/disclosure:opacity-0">
            <WorkspaceIcon icon={project.icon} />
          </span>
          <ChevronDownIcon aria-hidden="true" className={cn("absolute size-3.5 opacity-0 group-hover/project:opacity-100 group-focus-visible/disclosure:opacity-100 motion-safe:transition-transform", !showBranches && "-rotate-90")} />
        </button>
        <SidebarMenuButton
          isActive={!project.archived && current?.id === project.id}
          aria-current={!project.archived && current?.id === project.id ? "page" : undefined}
          onClick={() => {
            setExpanded((value) => ({ ...value, [project.id]: true }));
            onOpenWorkspace(project);
          }}
          title={project.path}
        >
          <span className="truncate">{project.name}</span>
        </SidebarMenuButton>
        </div>
        <SidebarMenuAction showOnHover aria-label={`${project.name} 설정`} title="프로젝트 설정" onClick={() => setEditingId(project.id)}>
          <SettingsIcon strokeWidth={1.5} />
        </SidebarMenuAction>
      </SidebarMenuItem>
      {showBranches && branches.map((branch) => <SidebarMenuItem key={branch.id} className="ml-5 border-l border-sidebar-border pl-2 motion-safe:animate-[workbench-enter_150ms_ease-out]">
        <SidebarMenuButton isActive={current?.id === branch.id} aria-current={current?.id === branch.id ? "page" : undefined}
          onClick={() => onOpenWorkspace(branch)} title={`${branch.name} · ${branch.branch}`}>
          <GitBranchIcon strokeWidth={1.5} className="text-muted-foreground" />
          <span className="truncate">{branch.name}</span>
        </SidebarMenuButton>
        <SidebarMenuAction showOnHover aria-label={`${branch.name} 설정`} title={`${branch.name} 설정`} onClick={() => setEditingId(branch.id)}>
          <SettingsIcon strokeWidth={1.5} />
        </SidebarMenuAction>
      </SidebarMenuItem>)}
    </SidebarMenu>;
  };

  return (
    <>
    {/* The plain variant: one border between the sidebar and the content and
        nothing else. The inset variant floated the content as a rounded panel
        on a second background, which cost a margin on all four sides and drew
        two edges where the eye only needs one. */}
    <Sidebar>
      <SidebarHeader>
        <SidebarMenu>
          <SidebarMenuItem>
            {/* The product mark opens the start page. */}
            <SidebarMenuButton
              size="lg"
              isActive={activeHref === "/"}
              render={<Link href="/" />}
            >
              <div className="flex aspect-square size-10 items-center justify-center rounded-lg bg-sidebar-primary text-sidebar-primary-foreground">
                {/* size-6! because the menu button sizes every descendant svg
                    to 16px, and that descendant rule outranks a plain class. */}
                <Logo className="size-6!" />
              </div>
              <div className="grid flex-1 text-left leading-tight">
                <span className="truncate font-heading text-base font-semibold">AnA</span>

              </div>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarHeader>

      <SidebarContent>
        {/* Above the workspaces because it is not one of them: a schedule
            belongs to the installation and picks its workspace per job. */}
        <SidebarGroup>
          <SidebarGroupContent>
            {loadError && (
              <div role="alert" className="mx-2 mb-2 rounded-md border border-border p-2 text-xs">
                <p>워크스페이스를 불러오지 못했습니다. 연결을 확인해 주세요.</p>
                <button type="button" className="mt-1 underline underline-offset-2 focus-visible:outline-2" onClick={() => void refreshWorkspaces()}>다시 시도</button>
              </div>
            )}
            <SidebarMenu>
              <SidebarMenuItem>
                <SidebarMenuButton
                  isActive={activeHref === "/automation"}
                  render={<Link href="/automation" />}
                >
                  <ClockIcon strokeWidth={1.5} />
                  자동화
                </SidebarMenuButton>
              </SidebarMenuItem>
            </SidebarMenu>
          </SidebarGroupContent>
        </SidebarGroup>

        <SidebarGroup>
          <SidebarGroupLabel>프로젝트</SidebarGroupLabel>
          <SidebarGroupAction title="워크스페이스 추가" onClick={() => setAdding(true)}>
            <PlusIcon strokeWidth={1.5} />
          </SidebarGroupAction>
          <SidebarGroupContent>
            {(workspaces?.length ?? 0) >= FILTER_THRESHOLD && (
              <div className="px-2 pb-1.5">
                <InputGroup>
                  <InputGroupAddon>
                    <SearchIcon />
                  </InputGroupAddon>
                  <InputGroupInput
                    value={filter}
                    onChange={(event) => setFilter(event.target.value)}
                    placeholder="이름 또는 경로"
                    aria-label="워크스페이스 검색"
                  />
                </InputGroup>
              </div>
            )}

            {workspaces === null && loadError ? null : workspaces === null ? (
              <div className="flex flex-col gap-2 px-2">
                <Skeleton className="h-8 w-full" />
                <Skeleton className="h-8 w-full" />
              </div>
            ) : workspaces.length === 0 ? (
              <Empty className="py-6">
                <EmptyHeader>
                  <EmptyTitle>워크스페이스 없음</EmptyTitle>
                  <EmptyDescription>폴더를 하나 등록하면 대장 에이전트가 거기서 일합니다.</EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : visible.length === 0 ? (
              <p className="px-2 py-3 text-xs text-muted-foreground">
                「{filter}」와 맞는 워크스페이스 없음
              </p>
            ) : active.length === 0 ? (
              // Everything left is archived, so the list is not empty — it is
              // just all under the heading below.
              <p className="px-2 py-3 text-xs text-muted-foreground">
                모두 보관함에 있음
              </p>
            ) : (
              <div className="flex flex-col gap-1">
                {active.map(projectRows)}
              </div>
            )}

          </SidebarGroupContent>
        </SidebarGroup>

        {/* Open automatically for an archived selection until the user toggles
            it. A manual close takes precedence for that project. */}
        {archived.length > 0 && (
          <SidebarGroup className="mt-auto">
            <SidebarGroupContent>
              <button
                type="button"
                onClick={() => setArchiveToggle({ projectId, open: !archiveExpanded })}
                aria-expanded={archiveExpanded}
                className="flex w-full items-center gap-1.5 rounded-md px-2 py-1.5 text-xs font-medium text-sidebar-foreground/70 hover:bg-sidebar-accent hover:text-sidebar-accent-foreground"
              >
                <ChevronDownIcon
                  className={cn(
                    "size-3.5 shrink-0 transition-transform",
                    !archiveExpanded && "-rotate-90"
                  )}
                />
                <ArchiveIcon strokeWidth={1.5} className="size-3.5 shrink-0" />
                <span>보관함</span>
                <span className="ml-auto tabular-nums opacity-70">{archived.length}</span>
              </button>

              {archiveExpanded && (
                <div className="flex flex-col gap-1 pt-1">
                  {archived.map(projectRows)}
                </div>
              )}
            </SidebarGroupContent>
          </SidebarGroup>
        )}
      </SidebarContent>

      <SidebarFooter>
        <SidebarMenu>
          <SidebarMenuItem>
            <SidebarMenuButton isActive={activeHref === "/settings"} render={<Link href="/settings" />}>
              <Settings2Icon strokeWidth={1.5} />
              설정
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton isActive={activeHref === "/tools"} render={<Link href="/tools" />}>
              <TerminalIcon strokeWidth={1.5} />
              도구 로그
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            <SidebarMenuButton isActive={activeHref === "/secrets"} render={<Link href="/secrets" />}>
              <LockIcon strokeWidth={1.5} />
              시크릿
            </SidebarMenuButton>
          </SidebarMenuItem>
          <SidebarMenuItem>
            {/* Both icons render and CSS picks one, so the row does not change
                between the server and the client render. */}
            <SidebarMenuButton
              onClick={() => setTheme(resolvedTheme === "dark" ? "light" : "dark")}
            >
              <SunIcon strokeWidth={1.5} className="dark:hidden" />
              <MoonIcon strokeWidth={1.5} className="hidden dark:block" />
              <span className="dark:hidden">라이트</span>
              <span className="hidden dark:inline">다크</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
        </SidebarMenu>
      </SidebarFooter>
    </Sidebar>

    <Dialog open={adding} onOpenChange={setAdding}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
        <DialogHeader><DialogTitle>워크스페이스 추가</DialogTitle></DialogHeader>
        <WorkspaceCreateForm
          idPrefix="ws"
          onOpen={openAddedWorkspace}
          onCreated={(workspace) => {
            publishWorkspaceChange({ list: true });
            openAddedWorkspace(workspace);
          }}
        />
      </DialogContent>
    </Dialog>

    <Dialog open={Boolean(editing)} onOpenChange={(open) => { if (!open) setEditingId(null); }}>
      <DialogContent className="max-h-[90vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>워크스페이스 설정</DialogTitle>
        </DialogHeader>
        {editing && (
          <>
            <WorkspaceEditor
              key={editing.id}
              workspace={editing}
              isSelf={editing.id === selfWorkspaceId}
              onSaved={async () => {
                await refreshWorkspaces({ afterMutation: true });
              }}
              onDeleted={() => afterDelete(editing.id)}
            />
            <Link
              href={`/workspaces/${encodeURIComponent(editing.id)}`}
              onClick={() => { setEditingId(null); setOpenMobile(false); }}
              className="text-xs text-muted-foreground underline underline-offset-2 hover:text-foreground"
            >
              전체 페이지에서 열기
            </Link>
          </>
        )}
      </DialogContent>
    </Dialog>
    </>
  );
}
