"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { ChevronDownIcon, ChevronRightIcon, FolderIcon, GitBranchIcon, GitCommitHorizontalIcon, RefreshCwIcon } from "lucide-react";
import { GitGraph } from "@/components/git-graph";
import { WorkspaceAction } from "@/components/workbench-controls";
import { Button } from "@/components/ui/button";
import { devWrite, pullErrorMessage } from "@/lib/development";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { useTabs } from "@/components/tabs";
import { FileTypeIcon, FolderTypeIcon } from "@/components/file-type-icon";
import { fetchWorkspaceFiles, fetchWorkspaceGitHistory, type GitCommit, type WorkspaceFileEntry, type WorkspaceFileListing } from "@/lib/api";
import { fileHref } from "@/lib/workspace-routes";
import { cn } from "@/lib/utils";
import { listenForWorkspaceChanges, publishWorkspaceChange } from "@/lib/workspace-changes";
import { SlidingTabsIndicator, Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";

export type ExplorerView = "files" | "git";

function RemoteActions({ workspaceId }: { workspaceId: string }) {
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState(false);
  async function run(action: "push" | "pull" | "fetch") {
    setBusy(true); setMessage(""); setError(false);
    try {
      await devWrite(workspaceId, "/git", { action });
      setMessage(`${action === "fetch" ? "원격 정보 갱신" : action === "pull" ? "Pull" : "Push"} 완료`);
      publishWorkspaceChange({ files: "all" });
    } catch (cause) {
      setError(true);
      setMessage(action === "pull" ? pullErrorMessage(cause) : String(cause));
    }
    finally { setBusy(false); }
  }
  return <div className="space-y-2 border-b px-3 py-2">
    <div className="flex flex-wrap gap-1">
      <Button size="sm" variant="outline" disabled={busy} onClick={() => void run("fetch")}>Fetch</Button>
      <Button size="sm" variant="outline" disabled={busy} onClick={() => void run("pull")}>Pull</Button>
      <Button size="sm" variant="outline" disabled={busy} onClick={() => void run("push")}>Push</Button>
    </div>
    {message && <p role={error ? "alert" : "status"} className={cn("break-words text-xs", error && "text-destructive")}>{message}</p>}
  </div>;
}

const dockQuery = "(min-width: 1280px)";
function subscribeToDock(change: () => void) {
  const media = window.matchMedia(dockQuery);
  media.addEventListener("change", change);
  return () => media.removeEventListener("change", change);
}
export function useExplorerDocked() {
  return useSyncExternalStore(subscribeToDock, () => window.matchMedia(dockQuery).matches, () => false);
}

function gitLabel(status: string | null) {
  if (!status) return null;
  if (status === "!!") return null;
  if (status.includes("U") || status === "AA" || status === "DD") return { text: "U", title: "충돌", tone: "text-destructive" };
  if (status === "??" || status.includes("A")) return { text: "A", title: "새 파일", tone: "text-muted-foreground" };
  if (status.includes("D")) return { text: "D", title: "삭제", tone: "text-destructive" };
  if (status.includes("R")) return { text: "R", title: "이름 변경", tone: "text-muted-foreground" };
  if (status.includes("C")) return { text: "C", title: "복사", tone: "text-muted-foreground" };
  return { text: "M", title: status === "*" ? "변경 있음" : "수정", tone: "text-muted-foreground" };
}

function GitBadge({ entry }: { entry: WorkspaceFileEntry }) {
  const status = gitLabel(entry.git_status);
  if (!status) return null;
  return <span title={`Git 상태: ${status.title}`} className={cn("shrink-0 font-mono text-[11px] font-semibold", status.tone)}>{status.text}</span>;
}

function fileTitle(entry: WorkspaceFileEntry) {
  return entry.git_status === "!!"
    ? `${entry.path}\nGit에서 제외됨: ${entry.git_ignore_rule ?? "상위 폴더 규칙"}`
    : entry.path;
}

function GitHistory({ workspaceId, revision, git }: {
  workspaceId: string; revision: number; git: boolean | undefined;
}) {
  const [history, setHistory] = useState<GitCommit[] | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    if (!git) return;
    const controller = new AbortController();
    void fetchWorkspaceGitHistory(workspaceId, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setHistory(result.commits);
      setError(false);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [workspaceId, revision, git]);

  return <div className="min-h-0 flex-1 overflow-auto" aria-label="Git 이력">
    {git === false ? <p className="px-4 py-5 text-sm text-muted-foreground">이 폴더에 Git 저장소가 없습니다.</p>
      : error ? <p role="alert" className="px-4 py-5 text-sm text-destructive">Git 이력을 읽지 못했습니다.</p>
      : !history ? <p role="status" className="px-4 py-5 text-sm text-muted-foreground">이력을 불러오는 중…</p>
      : history.length === 0 ? <p className="px-4 py-5 text-sm text-muted-foreground">아직 커밋이 없습니다.</p>
      : <GitGraph commits={history} />}
  </div>;
}

function Folder({ workspaceId, listing, depth = 0, revision, onOpenFile, entry, expanded, toggleFolder }: {
  workspaceId: string;
  listing?: WorkspaceFileListing;
  depth?: number;
  revision: number;
  onOpenFile: () => void;
  entry?: WorkspaceFileEntry;
  expanded: ReadonlySet<string>;
  toggleFolder: (path: string) => void;
}) {
  const path = entry?.path;
  const open = !path || expanded.has(path);
  const [children, setChildren] = useState<WorkspaceFileListing | null>(null);
  const [error, setError] = useState(false);
  const { open: openTab, activeHref } = useTabs();
  useEffect(() => {
    if (!path || !open) return;
    const controller = new AbortController();
    void fetchWorkspaceFiles(workspaceId, path, controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setChildren(result);
      setError(false);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [workspaceId, path, open, revision]);

  const entries = (entry ? children : listing)?.entries;
  const ignored = entry?.git_status === "!!";
  const status = gitLabel(entry?.git_status ?? null);
  return <div className="min-w-0 overflow-hidden">
    {entry && <button type="button" onClick={() => toggleFolder(entry.path)} aria-expanded={open} title={fileTitle(entry)}
      className={cn("workbench-touch flex h-8 w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-md px-2 text-left text-[13px] hover:bg-accent", ignored && "text-muted-foreground/60")}
      style={{ paddingLeft: `${Math.min(depth, 10) * 14}px` }}>
      {open ? <ChevronDownIcon className="size-3 shrink-0" /> : <ChevronRightIcon className="size-3 shrink-0" />}
      <FolderTypeIcon name={entry.name} open={open} />
      <span className={cn("min-w-0 flex-1 truncate", status?.tone)}>{entry.name}</span>
      {entry && <GitBadge entry={entry} />}
    </button>}
    {open && <>
      {error && <p className="px-3 py-2 text-xs text-destructive">폴더를 읽지 못했습니다.</p>}
      {!entries && !error && <p role="status" className="px-4 py-2 text-xs text-muted-foreground">불러오는 중…</p>}
      {entries?.length === 0 && <p className="px-4 py-2 text-xs text-muted-foreground">빈 폴더</p>}
      {entries?.map((child) => {
        if (child.directory) return <Folder key={child.path} workspaceId={workspaceId} depth={depth + 1}
          revision={revision} onOpenFile={onOpenFile} entry={child} expanded={expanded} toggleFolder={toggleFolder} />;
        const status = gitLabel(child.git_status);
        return <button key={child.path} type="button"
          onClick={() => { openTab(fileHref(workspaceId, child.path), { title: child.name, detail: child.path }); onOpenFile(); }}
          title={fileTitle(child)}
          className={cn("workbench-touch flex h-8 w-full min-w-0 items-center gap-1.5 overflow-hidden rounded-md px-2 text-left text-[13px] hover:bg-accent",
            activeHref === fileHref(workspaceId, child.path) && "bg-accent",
            child.git_status === "!!" && "text-muted-foreground/60")}
          style={{ paddingLeft: `${Math.min(depth + 1, 11) * 14 + 12}px` }}>
          <FileTypeIcon name={child.name} className={child.git_status === "!!" ? "grayscale opacity-50" : undefined} />
          <span className={cn("min-w-0 flex-1 truncate", status?.tone)}>{child.name}</span>
          <GitBadge entry={child} />
        </button>;
      })}
    </>}
  </div>;
}

function Explorer({ workspaceId, view, onViewChange, onOpenFile, expanded, toggleFolder }: {
  workspaceId: string;
  view: ExplorerView;
  onViewChange: (view: ExplorerView) => void;
  onOpenFile: () => void;
  expanded: ReadonlySet<string>;
  toggleFolder: (path: string) => void;
}) {
  const [listing, setListing] = useState<WorkspaceFileListing>();
  const [error, setError] = useState(false);
  const [revision, setRevision] = useState(0);
  const lastRefresh = useRef(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);

  useEffect(() => {
    const controller = new AbortController();
    lastRefresh.current = Date.now();
    void fetchWorkspaceFiles(workspaceId, "", controller.signal).then((result) => {
      if (controller.signal.aborted) return;
      setListing(result);
      setError(false);
    }).catch(() => { if (!controller.signal.aborted) setError(true); });
    return () => controller.abort();
  }, [workspaceId, revision]);

  useEffect(() => {
    const refreshIfStale = () => {
      if (document.visibilityState === "visible" && Date.now() - lastRefresh.current >= 20_000) refresh();
    };
    const stop = listenForWorkspaceChanges(({ files }) => {
      if (files === "all" || files === workspaceId) refresh();
    });
    const timer = window.setInterval(refreshIfStale, 20_000);
    document.addEventListener("visibilitychange", refreshIfStale);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", refreshIfStale);
      stop();
    };
  }, [workspaceId, refresh]);

  const summary = listing?.summary;
  const changes = summary ? [
    summary.modified ? `수정 ${summary.modified}` : "",
    summary.staged ? `스테이징 ${summary.staged}` : "",
    summary.untracked ? `새 파일 ${summary.untracked}` : "",
    summary.conflicts ? `충돌 ${summary.conflicts}` : "",
  ].filter(Boolean).join(" · ") : "";

  return <Tabs value={view} onValueChange={onViewChange} className="min-h-0 flex-1 gap-0">
    <div className="workspace-header flex shrink-0 items-center justify-between border-b px-2.5">
      <TabsList variant="line" className="relative h-10! gap-1 bg-muted/70 p-1">
        <TabsTrigger value="files" className="workbench-touch z-10 gap-1.5 px-2.5 text-[13px] after:hidden"><FolderIcon />파일</TabsTrigger>
        <TabsTrigger value="git" className="workbench-touch z-10 gap-1.5 px-2.5 text-[13px] after:hidden"><GitCommitHorizontalIcon />Git 이력</TabsTrigger>
        <SlidingTabsIndicator className="pointer-events-none absolute top-[var(--active-tab-top)] left-0 h-[var(--active-tab-height)] w-[var(--active-tab-width)] translate-x-[var(--active-tab-left)] rounded-md border bg-card motion-safe:transition-[translate,width] motion-safe:duration-200" />
      </TabsList>
      <WorkspaceAction caption="탐색기 새로고침" variant="ghost" size="icon-sm" onClick={refresh}><RefreshCwIcon /></WorkspaceAction>
    </div>
    {listing?.git && <div className="flex shrink-0 flex-col gap-1 border-b bg-muted/25 px-3 py-2.5">
      <div className="flex min-w-0 items-center gap-2 text-xs">
        <GitBranchIcon className="size-3.5 shrink-0 text-primary" />
        <span className="truncate font-mono font-medium" title={listing.branch ?? "분리된 HEAD"}>{listing.branch ?? "분리된 HEAD"}</span>
      </div>
      <div className="text-[11px] text-muted-foreground">{changes || "변경 사항 없음"}</div>
    </div>}
    {error && <p role="alert" className="shrink-0 px-4 py-2 text-xs text-destructive">프로젝트 폴더를 읽지 못했습니다.</p>}
    <TabsContent value="files" className="min-h-0 overflow-auto">
      {view === "files" && (listing || !error) &&
        <div className="px-1.5 py-2"><Folder workspaceId={workspaceId} listing={listing} revision={revision}
          onOpenFile={onOpenFile} expanded={expanded} toggleFolder={toggleFolder} /></div>}
    </TabsContent>
    <TabsContent value="git" className="flex min-h-0 flex-col data-[hidden]:hidden">
      {view === "git" && listing?.git && <RemoteActions key={workspaceId} workspaceId={workspaceId} />}
      {view === "git" && (listing || !error) &&
        <GitHistory workspaceId={workspaceId} revision={revision} git={listing?.git} />}
    </TabsContent>
  </Tabs>;
}

const emptyFolders: ReadonlySet<string> = new Set();

export function WorkspaceFilesSidebar({ workspaceId, open, docked, view, onViewChange, onOpenChange }: {
  workspaceId: string | undefined;
  open: boolean;
  docked: boolean;
  view: ExplorerView;
  onViewChange: (view: ExplorerView) => void;
  onOpenChange: (open: boolean) => void;
}) {
  const [expandedByWorkspace, setExpandedByWorkspace] = useState<Record<string, ReadonlySet<string>>>({});
  if (!workspaceId || !open) return null;

  const toggleFolder = (path: string) => {
    setExpandedByWorkspace((current) => {
      const expanded = new Set(current[workspaceId]);
      if (expanded.has(path)) expanded.delete(path);
      else expanded.add(path);
      return { ...current, [workspaceId]: expanded };
    });
  };
  const explorer = <Explorer key={workspaceId} workspaceId={workspaceId} view={view}
    onViewChange={onViewChange} onOpenFile={() => { if (!docked) onOpenChange(false); }}
    expanded={expandedByWorkspace[workspaceId] ?? emptyFolders} toggleFolder={toggleFolder} />;

  return docked ? (
    <aside aria-label="프로젝트 탐색기" className="flex min-h-0 w-[clamp(17rem,22vw,21rem)] shrink-0 flex-col overflow-hidden border-l bg-sidebar">
      {explorer}
    </aside>
  ) : (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-[min(90vw,24rem)]! min-w-0 gap-0 overflow-hidden bg-sidebar p-0 text-sidebar-foreground">
        <SheetTitle className="border-b px-4 py-4">프로젝트 탐색기</SheetTitle>
        {explorer}
      </SheetContent>
    </Sheet>
  );
}
