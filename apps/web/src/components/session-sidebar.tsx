"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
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
  createWorkspace,
  fetchWorkspaceCapabilities,
  fetchWorkspaces,
  type WorkspaceSummary,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { InputGroup, InputGroupAddon, InputGroupInput } from "@/components/ui/input-group";
import { Skeleton } from "@/components/ui/skeleton";
import { Logo } from "@/components/logo";
import { useTabs } from "@/components/tabs";
import { WorkspaceIcon } from "@/components/workspace-icon";
import { WorkspaceEditor } from "@/components/workspace-editor";
import { GitBranches } from "@/components/git-branches";
import { AGENTS_CHANGED } from "@/lib/agent-live";
import { workspaceFromHref } from "@/lib/workspace-routes";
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
export function SessionSidebar({
  reloadKey,
}: {
  /** Changes when a turn finishes, so activity shows up without a refresh. */
  reloadKey: number;
}) {
  // Every row here marks itself against the tab you are reading, so "where am
  // I" is answered the same way in both places. Opening a workspace from the
  // sidebar opens a tab beside the others rather than taking over the one you
  // are in — the sidebar is how you keep two things open at once.
  const { activeHref, open: openTab, close: closeTab, describeWorkspaces } = useTabs();
  const href = (id: string) => `/${encodeURIComponent(id)}`;
  const workspaceId = workspaceFromHref(activeHref);
  /** A tab is titled by its project and detailed by its branch — never by its
   *  path, which is the same folder for every branch of a project. */
  const onOpenWorkspace = (workspace: WorkspaceSummary | null) => {
    if (!workspace) return openTab("/", { title: "시작" });
    const project = workspace.parent_id
      ? (workspaces ?? []).find((item) => item.id === workspace.parent_id)
      : workspace;
    const branchLabel = workspace.parent_id
      ? workspace.branch
      : (workspaces ?? []).find(
          (item) => item.parent_id === workspace.id && item.base_branch
        )?.base_branch ?? "main";
    return openTab(href(workspace.id), {
      title: project?.name ?? workspace.name,
      icon: project?.icon ?? workspace.icon,
      detail: branchLabel,
    });
  };
  const { resolvedTheme, setTheme } = useTheme();
  const [workspaces, setWorkspaces] = useState<WorkspaceSummary[] | null>(null);
  const [loadError, setLoadError] = useState(false);
  // The id of the workspace whose folder is ANA's own source tree, when the
  // repository is mounted. Work there changes ANA, so that row says so.
  const [selfWorkspaceId, setSelfWorkspaceId] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<WorkspaceSummary | null>(null);
  const [filter, setFilter] = useState("");
  // Archived projects are collapsed by default: the point of archiving one
  // is that you are not working on it now.
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [error, setError] = useState<string | null>(null);
  const loadState = useRef({ mounted: false, request: 0 });

  const refresh = useCallback((): Promise<WorkspaceSummary[]> => {
    const request = ++loadState.current.request;
    return fetchWorkspaces().then(
      (items) => {
        if (loadState.current.mounted && loadState.current.request === request) {
          setWorkspaces(items);
          setLoadError(false);
          // The sidebar is on every page, so this is also the one place that
          // reliably knows what each workspace is called and what it looks
          // like. The tabs take their name and icon from here rather than
          // waiting for the conversation to connect.
          // A tab says which project and which branch, and nothing else. The
          // path was what it used to carry, and a row of truncated
          // `~/projects/…` tells you nothing about which conversation a tab
          // is. A branch's title is its *project's* name, because that is the
          // thing you are working on; the branch is the second line.
          const projectName = new Map(
            items.filter((item) => !item.parent_id).map((item) => [item.id, item.name])
          );
          const baseBranch = new Map<string, string>();
          for (const item of items) {
            if (item.parent_id && item.base_branch && !baseBranch.has(item.parent_id)) {
              baseBranch.set(item.parent_id, item.base_branch);
            }
          }
          describeWorkspaces(
            items.map((item) => ({
              id: item.id,
              name: item.parent_id
                ? projectName.get(item.parent_id) ?? item.name
                : item.name,
              icon: item.icon,
              detail: item.parent_id
                ? item.branch
                : baseBranch.get(item.id) ?? "main",
            }))
          );
        }
        return items;
      },
      () => {
        if (loadState.current.mounted && loadState.current.request === request) setLoadError(true);
        return [];
      },
    );
  }, [describeWorkspaces]);

  useEffect(() => {
    const state = loadState.current;
    state.mounted = true;
    void refresh();
    return () => {
      state.mounted = false;
      state.request++;
    };
  }, [refresh, reloadKey]);

  useEffect(() => {
    const onChange = () => { void refresh(); };
    window.addEventListener(AGENTS_CHANGED, onChange);
    const channel = typeof BroadcastChannel === "undefined" ? null : new BroadcastChannel(AGENTS_CHANGED);
    if (channel) channel.onmessage = onChange;
    return () => { window.removeEventListener(AGENTS_CHANGED, onChange); channel?.close(); };
  }, [refresh]);

  useEffect(() => {
    let active = true;
    void fetchWorkspaceCapabilities().then((caps) => {
      if (active) setSelfWorkspaceId(caps.self_workspace);
    });
    return () => { active = false; };
  }, []);

  const visible = (() => {
    const items = workspaces ?? [];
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
  const archiveExpanded = archiveOpen || archived.some((item) =>
    item.id === workspaceId || workspaces?.find((workspace) => workspace.id === workspaceId)?.parent_id === item.id
  );

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim()) return;
    try {
      const created = await createWorkspace(name, path);
      setName("");
      setPath("");
      setAdding(false);
      setError(null);
      const items = await refresh();
      onOpenWorkspace(items.find((item) => item.id === created.id) ?? null);
    } catch (e) {
      setError(String(e));
    }
  };

  /** Where to look once a workspace is gone. Deleting the open one used to hand
   *  the chat a null id, which makes the server mint a fresh conversation — so
   *  removing a workspace silently created a new, uuid-named one. Another
   *  existing workspace is the honest destination; a blank chat only when there
   *  is none left. */
  const afterDelete = async (deletedId: string) => {
    setEditing(null);
    const remaining = await refresh();
    if (deletedId !== workspaceId) return;
    // Prefer somewhere you are actually working: landing in the archive after
    // a delete says the wrong thing about where you are.
    const next = remaining.find((item) => !item.archived) ?? remaining[0];
    // The tab goes with the workspace: leaving it open would offer a way back
    // into something that no longer exists.
    closeTab(href(deletedId));
    onOpenWorkspace(next ?? null);
  };

  const projectRows = (project: WorkspaceSummary, selectable = true) => (
    <SidebarMenu key={project.id}>
      <SidebarMenuItem>
        <SidebarMenuButton
          isActive={selectable && (workspaceId === project.id || workspaces?.find((item) => item.id === workspaceId)?.parent_id === project.id)}
          onClick={() => onOpenWorkspace(project)}
          title={`${project.id}\n${project.path}`}
        >
          <WorkspaceIcon icon={project.icon} className="size-4 shrink-0" />
          <span className="truncate">{project.name}</span>
        </SidebarMenuButton>
        <SidebarMenuAction showOnHover title="프로젝트 설정" onClick={() => setEditing(project)}>
          <SettingsIcon strokeWidth={1.5} />
        </SidebarMenuAction>
      </SidebarMenuItem>
      {visible.filter((item) => item.parent_id === project.id).map((branch) => <SidebarMenuItem key={branch.id} className="pl-5">
          <SidebarMenuButton isActive={workspaceId === branch.id} onClick={() => onOpenWorkspace(branch)} title={`${branch.name} · ${branch.branch}`}>
            <GitBranchIcon strokeWidth={1.5} />
            <span className="truncate font-mono">{branch.branch}</span>
          </SidebarMenuButton>
          <SidebarMenuAction showOnHover title={`${branch.name} 설정`} onClick={() => setEditing(branch)}>
            <SettingsIcon strokeWidth={1.5} />
          </SidebarMenuAction>
        </SidebarMenuItem>)}
      {selectable && (workspaceId === project.id || visible.some((item) => item.parent_id === project.id && item.id === workspaceId)) &&
        <GitBranches workspaceId={workspaceId ?? project.id} revision={reloadKey} showProject={false} showBranches={false} />}
    </SidebarMenu>
  );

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
                <span className="truncate text-xs text-muted-foreground">AnA is Not Agent</span>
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
                <button type="button" className="mt-1 underline underline-offset-2 focus-visible:outline-2" onClick={() => void refresh()}>다시 시도</button>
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
          <SidebarGroupLabel>모든 워크스페이스</SidebarGroupLabel>
          {/* Adding is what people come to this header for; the list
              refetches itself whenever a turn finishes. */}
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
                {active.map((item) => projectRows(item))}
              </div>
            )}

          </SidebarGroupContent>
        </SidebarGroup>

        {/* The archive sits at the bottom and stays shut unless the workspace
            you are in is inside it: these are workspaces you put away, so they
            should cost a click to see and no space otherwise. Hidden entirely
            when nothing is archived — an empty heading is furniture. */}
        {archived.length > 0 && (
          <SidebarGroup className="mt-auto">
            <SidebarGroupContent>
              <button
                type="button"
                onClick={() => setArchiveOpen((previous) => !previous)}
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
                  {archived.map((item) => projectRows(item, false))}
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
      <DialogContent>
        <DialogHeader><DialogTitle>워크스페이스 추가</DialogTitle></DialogHeader>
        <form onSubmit={submit}>
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor="ws-name">이름</FieldLabel>
              <Input
                id="ws-name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="내 프로젝트"
                autoFocus
              />
            </Field>
            <Field>
              <FieldLabel htmlFor="ws-path">폴더 (선택)</FieldLabel>
              <Input
                id="ws-path"
                value={path}
                onChange={(e) => setPath(e.target.value)}
                placeholder="/home/hello/projects/foo"
              />
              <FieldDescription>
                비우면 워크스페이스 루트 아래에 새로 만듭니다. 기존 폴더를 적으면 그대로 사용합니다.
              </FieldDescription>
            </Field>
            {error && <FieldDescription className="text-destructive">{error}</FieldDescription>}
            <Field orientation="horizontal">
              <Button type="submit" size="sm">
                만들기
              </Button>
              <Button type="button" size="sm" variant="ghost" onClick={() => setAdding(false)}>
                취소
              </Button>
            </Field>
          </FieldGroup>
        </form>
      </DialogContent>
    </Dialog>

    <Dialog open={editing !== null} onOpenChange={(open) => { if (!open) setEditing(null); }}>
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
                // The edited row comes back from the list rather than being
                // patched locally, so the dialog shows what the server stored.
                const items = await refresh();
                setEditing((previous) =>
                  previous ? items.find((item) => item.id === previous.id) ?? null : null
                );
              }}
              onDeleted={() => afterDelete(editing.id)}
            />
            <Link
              href={`/workspaces/${encodeURIComponent(editing.id)}`}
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
