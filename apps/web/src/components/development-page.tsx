"use client";

import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import dynamic from "next/dynamic";
import { ExternalLinkIcon, EyeIcon, EyeOffIcon, FileDiffIcon, GitPullRequestIcon, ListChecksIcon, PlayIcon, TerminalIcon } from "lucide-react";
import { TaskRecord, PendingList, taskStatus } from "@/components/workspace-task-status";
import { SelectionRail, WorkspaceAction } from "@/components/workbench-controls";
import { DevelopmentChanges } from "@/components/development-changes";
import { PageShell } from "@/components/page-shell";
import { useTabs } from "@/components/tabs";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useWorkspaces } from "@/hooks/use-workspaces";
import { readChatDraft, writeChatDraft } from "@/lib/chat-draft";
import {
  currentWorkspaceAccessKey, rememberWorkspaceAccessKey,
  dev, devWrite, developmentHref, pendingRequests, serviceAddress, type Activity, type Command,
  type Development, type DevPanel, type GitHubView, type PendingRequest, type ProcessView,
} from "@/lib/development";
import { publishWorkspaceChange } from "@/lib/workspace-changes";
import { previewHref } from "@/lib/preview";
import { cn } from "@/lib/utils";

const Terminal = dynamic(() => import("@/components/workspace-terminal").then((module) => module.WorkspaceTerminal), { ssr: false });

const PANELS = [
  { id: "changes", label: "변경 검토", icon: FileDiffIcon },
  { id: "run", label: "실행", icon: PlayIcon },
  { id: "terminal", label: "터미널", icon: TerminalIcon },
  { id: "links", label: "GitHub", icon: GitPullRequestIcon },
  { id: "activity", label: "작업 기록", icon: ListChecksIcon },
] as const;

const activityNames: Record<string, string> = {
  commit: "커밋", stage: "스테이징", unstage: "스테이징 취소", push: "푸시", merge: "병합",
  review: "검토 메모", pr_create: "PR 생성", pr_merge: "PR 병합", command: "명령 종료",
};

function ActivityLog({ entries }: { entries: Activity[] }) {
  if (!entries.length) return <p className="text-sm text-muted-foreground">아직 작업 기록이 없습니다.</p>;
  return <ol className="space-y-2">
    {entries.map(({ id, kind, data, created_at }) => <li key={id} className="space-y-1 rounded-md border px-3 py-2">
      <div className="flex flex-wrap gap-2 text-sm">
        <span className="font-medium">{activityNames[kind] ?? kind}</span>
        {data.status && <span>{taskStatus[data.status] ?? data.status}</span>}
        {data.exit_code !== undefined && <span>종료 코드 {data.exit_code}</span>}
        <time className="ml-auto text-xs text-muted-foreground" dateTime={created_at}>{new Date(created_at).toLocaleString("ko-KR")}</time>
      </div>
      {(data.path || data.commit || data.branch) && <p className="break-all font-mono text-xs text-muted-foreground">
        {data.path}{data.line ? `:${data.line}` : ""} {data.commit?.slice(0, 12)} {data.branch}
      </p>}
      <p className="whitespace-pre-wrap break-words text-xs">{data.message || data.text || data.detail || data.name || data.command}</p>
    </li>)}
  </ol>;
}

function RunPanel({ workspaceId, data, accessKey, refresh, onPreview, onAsk }: {
  workspaceId: string; data: Development; accessKey: string; refresh: () => void;
  onPreview: (url: string) => void; onAsk: (text: string) => void;
}) {
  const [name, setName] = useState("");
  const [command, setCommand] = useState("");
  const [port, setPort] = useState("");
  const [log, setLog] = useState<ProcessView | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const commands = data.settings.commands ?? [];

  const save = async (commands: Command[]) => {
    setBusy(true);
    setError("");
    try {
      await devWrite(workspaceId, "", { commands }, "PATCH", accessKey);
      refresh();
    } catch (cause) {
      setError(String(cause));
    } finally {
      setBusy(false);
    }
  };

  const add = (event: FormEvent) => {
    event.preventDefault();
    if (!name.trim() || !command.trim()) return;
    const next = { name: name.trim(), command: command.trim(), port: port ? Number(port) : null };
    void save([...commands.filter((item) => item.name !== next.name), next]);
    setName("");
    setCommand("");
    setPort("");
  };

  const requestProcess = useCallback(async (name: string, action: "start" | "stop" | "logs") => {
    try {
      const next = await devWrite<ProcessView>(workspaceId, "/process", { name, action }, "POST", accessKey);
      setLog(next);
      setError("");
      if (action !== "logs") {
        refresh();
        publishWorkspaceChange({ files: workspaceId });
      }
    } catch (cause) {
      setError(String(cause));
    }
  }, [workspaceId, accessKey, refresh]);

  const activeLog = log?.running ? log.name : "";
  useEffect(() => {
    if (!activeLog || !accessKey) return;
    const timer = window.setInterval(() => { void requestProcess(activeLog, "logs"); }, 2200);
    return () => window.clearInterval(timer);
  }, [activeLog, accessKey, requestProcess]);

  return <div className="flex flex-col gap-4">
    <form onSubmit={add} className="grid gap-2 rounded-lg border p-3 sm:grid-cols-[1fr_2fr_7rem_auto]">
      <Input aria-label="명령 이름" placeholder="예) 테스트" value={name} onChange={(event) => setName(event.target.value)} />
      <Input aria-label="실행 명령" placeholder="예) npm test" value={command} onChange={(event) => setCommand(event.target.value)} className="font-mono" />
      <Input aria-label="미리보기 포트" placeholder="포트 (선택)" type="number" min={8300} max={8319} value={port} onChange={(event) => setPort(event.target.value)} />
      <Button type="submit" size="sm" disabled={!accessKey || busy || !name.trim() || !command.trim()}>명령 저장</Button>
    </form>
    {commands.map((item) => {
      const process = data.processes.find((entry) => entry.name === item.name);
      return <article key={item.name} className="flex flex-wrap items-center gap-2 rounded-md border p-3">
        <div className="min-w-40 flex-1">
          <div className="text-sm font-medium">{item.name} {process?.running ? "· 실행 중" : process ? `· 종료 ${process.exit_code}` : ""}</div>
          <code className="break-all text-xs text-muted-foreground">{item.command}</code>
        </div>
        <Button size="sm" disabled={!accessKey} onClick={() => void requestProcess(item.name, process?.running ? "stop" : "start")}>{process?.running ? "정지" : "시작"}</Button>
        <Button size="sm" variant="outline" disabled={!accessKey} onClick={() => void requestProcess(item.name, "logs")}>로그</Button>
        {process?.ready && process.port && <Button size="sm" variant="outline" onClick={() => onPreview(serviceAddress(process.port!))}>미리보기</Button>}
        <Button size="sm" variant="ghost" disabled={!accessKey || busy || process?.running} onClick={() => { setName(item.name); setCommand(item.command); setPort(item.port?.toString() ?? ""); }}>편집</Button>
        <Button size="sm" variant="ghost" disabled={!accessKey || busy || process?.running} onClick={() => void save(commands.filter((other) => other.name !== item.name))}>삭제</Button>
      </article>;
    })}
    {log && <section className="space-y-2 rounded-lg border p-3">
      <div className="flex items-center justify-between gap-3 text-sm">
        <span>{log.name} {log.running ? "· 실행 중" : `· 종료 ${log.exit_code}`}</span>
        {log.log && <Button size="sm" variant="outline" onClick={() => onAsk(`${log.name} 실행 결과 (종료 코드 ${log.exit_code ?? "실행 중"})\n\n${log.log?.slice(-4000)}`)}>대화에 첨부</Button>}
      </div>
      <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded bg-muted p-3 text-xs">{log.log || "출력 대기 중"}</pre>
    </section>}
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </div>;
}

function GitHubPanel({ workspaceId, settings, accessKey, refresh }: { workspaceId: string; settings: Development["settings"]; accessKey: string; refresh: () => void }) {
  const [issue, setIssue] = useState(settings.issue?.toString() ?? "");
  const [pull, setPull] = useState(settings.pull?.toString() ?? "");
  const [data, setData] = useState<GitHubView>();
  const [name, setName] = useState("");
  const [base, setBase] = useState("");
  const [body, setBody] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirmSha, setConfirmSha] = useState("");
  const [status, setStatus] = useState("");

  const reload = useCallback(async () => {
    try {
      setData(await dev<GitHubView>(workspaceId, "/github", {
        headers: accessKey ? { "x-ana-workspace-key": accessKey } : {},
      }));
      setConfirmSha("");
      setError("");
    } catch (cause) { setError(String(cause)); }
  }, [workspaceId, accessKey]);

  useEffect(() => { void Promise.resolve().then(reload); }, [reload]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    try {
      await devWrite(workspaceId, "", { issue: issue ? Number(issue) : null, pull: pull ? Number(pull) : null }, "PATCH");
      setData(undefined);
      await reload();
      refresh();
    } catch (cause) {
      setError(String(cause));
    } finally { setBusy(false); }
  };

  const act = async (action: "create" | "merge") => {
    setBusy(true);
    setStatus("");
    try {
      const result = await devWrite<{ number: number; status?: string; detail?: string }>(
        workspaceId, "/github", { action, name, base, body, sha: confirmSha, pull: data?.pull?.number }, "POST", accessKey);
      setPull(String(result.number));
      setStatus(result.detail || (action === "create" ? `PR #${result.number} 생성됨` : "병합 완료"));
      await reload();
      refresh();
    } catch (cause) {
      setError(String(cause));
    } finally { setBusy(false); }
  };

  return <div className="flex flex-col gap-4">
    <form className="flex flex-wrap items-center gap-2" onSubmit={(event) => void submit(event)}>
      <Input type="number" min={1} className="w-40" aria-label="GitHub 이슈 번호" placeholder="이슈 번호" value={issue} onChange={(event) => setIssue(event.target.value)} />
      <Input type="number" min={1} className="w-40" aria-label="GitHub PR 번호" placeholder="PR 번호" value={pull} onChange={(event) => setPull(event.target.value)} />
      <Button type="submit" size="sm" disabled={busy}>연결</Button>
      <Button type="button" size="sm" variant="outline" onClick={() => void reload()}>다시 읽기</Button>
    </form>
    {data && <>
      <div className="text-xs text-muted-foreground">{data.repo}</div>
      {[data.issue, data.pull].flatMap((item) => item ? [<section key={item.url} className="space-y-2 rounded-lg border p-3">
        <a href={item.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-2 text-sm font-medium underline">
          #{item.number} {item.title} <ExternalLinkIcon className="size-3" />
        </a>
        <p className="text-xs text-muted-foreground">{item.state}</p>
        <p className="max-h-40 overflow-auto whitespace-pre-wrap text-sm">{item.body}</p>
      </section>] : [])}
      {data.pull && <section className="space-y-2 rounded-lg border p-3">
        <h2 className="text-sm font-medium">CI와 리뷰</h2>
        {data.partial && <p className="text-xs text-muted-foreground">일부 상태를 읽지 못했습니다.</p>}
        {data.checks.map((check, index) => <div key={index} className="flex justify-between gap-2 text-xs">
          <span>{check.name}</span><span>{check.status}</span>
        </div>)}
        {data.comments.map((comment, index) => <article className="border-t py-2 text-xs" key={index}>
          <p className="font-medium">{comment.author} {comment.path ? `· ${comment.path}:${comment.line ?? ""}` : ""}</p>
          <p className="whitespace-pre-wrap">{comment.body}</p>
        </article>)}
        {data.pull.state === "open" && (confirmSha
          ? <Button size="sm" onClick={() => void act("merge")} disabled={busy}>PR #{data.pull.number} 병합 확인</Button>
          : <Button size="sm" variant="outline" disabled={!accessKey} onClick={() => setConfirmSha(data.pull!.head)}>GitHub에서 병합</Button>)}
      </section>}
      <section className="space-y-2 rounded-md border p-3">
        <h2 className="text-sm font-medium">현재 브랜치에서 PR 만들기</h2>
        <Input aria-label="PR 제목" placeholder="PR 제목" value={name} onChange={(event) => setName(event.target.value)} />
        <Input aria-label="PR 대상 브랜치" placeholder="대상 브랜치 (예: main)" value={base} onChange={(event) => setBase(event.target.value)} />
        <Textarea aria-label="PR 본문" placeholder="변경 내용" value={body} onChange={(event) => setBody(event.target.value)} />
        <Button size="sm" disabled={!accessKey || busy || !base.trim() || !name.trim()} onClick={() => void act("create")}>PR 생성</Button>
      </section>
    </>}
    {status && <p role="status" className="text-sm">{status}</p>}
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </div>;
}

export function DevelopmentPage({ workspaceId, panel }: { workspaceId: string; panel: string }) {
  const { open, openHere, conversationFor } = useTabs();
  const { workspaces } = useWorkspaces();
  const workspace = workspaces?.find((item) => item.id === workspaceId);
  const [data, setData] = useState<Development>();
  const [error, setError] = useState("");
  const [keyDraft, setKeyDraft] = useState(currentWorkspaceAccessKey);
  const [showKey, setShowKey] = useState(false);
  const [accessKey, setAccessKey] = useState(currentWorkspaceAccessKey);
  const [preview, setPreview] = useState("");
  const [requests, setRequests] = useState<PendingRequest[]>([]);
  const current = PANELS.find((item) => item.id === panel) ?? PANELS[0];

  const refresh = useCallback(() => {
    void dev<Development>(workspaceId).then((next) => { setData(next); setError(""); })
      .catch((cause: Error) => setError(cause.message));
  }, [workspaceId]);

  useEffect(() => {
    refresh();
    const poll = window.setInterval(() => { if (document.visibilityState === "visible") refresh(); }, 5000);
    return () => clearInterval(poll);
  }, [refresh]);

  useEffect(() => {
    if (panel !== "activity") return;
    const controller = new AbortController();
    const fetchRequests = () => { void pendingRequests(controller.signal).then(({ requests }) => setRequests(requests)).catch(() => {}); };
    fetchRequests();
    const timer = window.setInterval(fetchRequests, 3000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [panel]);

  const ask = (text: string) => {
    const conversation = conversationFor(workspaceId);
    const draft = readChatDraft(conversation);
    writeChatDraft(conversation, draft ? `${draft}\n\n${text}` : text);
    open(`/${encodeURIComponent(conversation)}`);
  };
  const openPreview = (address: string) => {
    const url = address.trim();
    if (!url) return;
    void devWrite(workspaceId, "", { preview: url }, "PATCH")
      .then(() => open(previewHref(workspaceId, url), { title: "미리보기" }))
      .catch((cause: Error) => setError(cause.message));
  };

  let content: ReactNode;
  if (panel === "changes") {
    content = <DevelopmentChanges workspaceId={workspaceId} isBranch={Boolean(workspace?.parent_id)}
      onActivity={refresh} onAsk={ask} />;
  } else if (!data) {
    content = <p role="status" className="text-sm text-muted-foreground">{error ? "작업 공간을 열지 못했습니다." : "작업 공간 불러오는 중…"}</p>;
  } else if (panel === "terminal") {
    content = accessKey ? <Terminal workspaceId={workspaceId} accessKey={accessKey} />
      : <p className="text-sm text-muted-foreground">실행 키를 입력하면 터미널을 연결합니다.</p>;
  } else if (panel === "run") {
    content = <>
      <RunPanel workspaceId={workspaceId} data={data} accessKey={accessKey} refresh={refresh} onPreview={openPreview} onAsk={ask} />
      <form className="flex gap-2" onSubmit={(event) => { event.preventDefault(); openPreview(preview || data.settings.preview || ""); }}>
        <Input aria-label="미리보기 주소" placeholder={data.settings.preview || "http://localhost:8300"} value={preview}
          onChange={(event) => setPreview(event.target.value)} type="url" />
        <Button type="submit" variant="outline" size="sm">미리보기 열기</Button>
      </form>
    </>;
  } else if (panel === "links") {
    content = <GitHubPanel workspaceId={workspaceId} settings={data.settings} accessKey={accessKey} refresh={refresh} />;
  } else {
    content = <>
      <h2 className="text-sm font-medium">내 입력 필요</h2>
      <PendingList requests={requests} onOpen={(id) => openHere(`/${encodeURIComponent(id)}`)} />
      {data.tasks.length > 0 && <section className="space-y-2">
        <h2 className="text-sm font-medium">하위 작업</h2>
        {data.tasks.map((task) => <TaskRecord key={`${task.thread_id}-${task.client_id}-${task.id}`} task={task} />)}
      </section>}
      <ActivityLog entries={data.activity} />
    </>;
  }

  return <PageShell title={current.label} fill={panel === "terminal"} wide>
    <div className={cn("workspace-tool-page flex min-h-0 flex-col gap-4", panel === "terminal" && "flex-1 p-4")}>
      <nav aria-label="작업 공간 도구" className="shrink-0">
        <SelectionRail label="도구 화면" selected={current.id}>
          {PANELS.map(({ id, label, icon: Icon }) => <Button key={id} data-rail-value={id} variant="ghost" size="sm"
            aria-current={current.id === id ? "page" : undefined}
            className="workspace-action workbench-touch relative shrink-0 gap-1.5 px-2.5 text-[13px] aria-[current=page]:font-semibold"
            onClick={() => openHere(developmentHref(workspaceId, id as DevPanel), { title: label })}>
            <Icon aria-hidden className="workspace-tool-icon" />{label}
          </Button>)}
        </SelectionRail>
      </nav>
      {(panel === "run" || panel === "terminal" || panel === "links") && data && <div className="shrink-0">
        {data.terminal_enabled ? <form className="space-y-1.5" onSubmit={(event) => { event.preventDefault(); setAccessKey(keyDraft); rememberWorkspaceAccessKey(keyDraft); setShowKey(false); }}>
          <label htmlFor="workspace-access-key" className="block text-sm font-medium">작업 공간 실행 키</label>
          <div className="flex items-center gap-2">
            <Input id="workspace-access-key" type={showKey ? "text" : "password"} autoComplete="off" spellCheck={false}
              className="min-w-0 flex-1 font-mono" value={keyDraft} onChange={(event) => setKeyDraft(event.target.value)} />
            <WorkspaceAction caption={showKey ? "실행 키 숨기기" : "실행 키 표시"} aria-pressed={showKey}
              type="button" variant="ghost" size="icon" onClick={() => setShowKey(!showKey)}>
              {showKey ? <EyeOffIcon /> : <EyeIcon />}
            </WorkspaceAction>
            <Button type="submit" size="sm" className="workbench-touch" variant="outline" disabled={!keyDraft}>연결</Button>
          </div>
        </form> : <p className="text-xs text-muted-foreground">서버의 ANA_WORKSPACE_TERMINAL_TOKEN 설정이 필요합니다.</p>}
      </div>}
      {content}
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    </div>
  </PageShell>;
}
