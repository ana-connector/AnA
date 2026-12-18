"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { FileDiffIcon, GitCommitHorizontalIcon, GitMergeIcon, RefreshCwIcon, UploadIcon, WrapTextIcon } from "lucide-react";
import { SelectionRail, WorkspaceAction } from "@/components/workbench-controls";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { renderSyntax } from "@/components/syntax-text";
import { dev, devWrite, pullErrorMessage, type ChangeMode, type GitChange } from "@/lib/development";
import { fileLanguage, tokenize, type SyntaxRun } from "@/lib/syntax";
import { publishWorkspaceChange } from "@/lib/workspace-changes";
import { cn } from "@/lib/utils";

function patchLines(patch: string) {
  let old = 0;
  let next = 0;
  let inHunk = false;
  const lines = patch.split("\n");
  const firstHunk = lines.findIndex((line) => /^@@ /.test(line));
  return (firstHunk === -1 ? lines : lines.slice(firstHunk)).map((text) => {
    const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(text);
    if (header) {
      old = Number(header[1]);
      next = Number(header[2]);
      inHunk = true;
      return { text };
    }
    if (!inHunk) return { text };
    if (text.startsWith("+")) return { text, line: next++, side: "new" as const };
    if (text.startsWith("-")) return { text, line: old++, side: "old" as const };
    if (text.startsWith(" ")) {
      old++;
      return { text, line: next++, side: "new" as const };
    }
    return { text };
  });
}

type PatchRow = ReturnType<typeof patchLines>[number] & { syntax?: SyntaxRun[] };

function highlightPatch(patch: string, language: string | undefined): PatchRow[] {
  const rows: PatchRow[] = patchLines(patch);
  if (!language || patch.length > 40_000) return rows;

  function colorSide(side: PatchRow[], show: (row: PatchRow) => boolean) {
    // Reconstruct each side of this hunk so multiline constructs can continue
    // over context rows. Never feed Git's prefixes or metadata to the grammar.
    const runs = tokenize(side.map((row) => row.text.slice(1)).join("\n"), language);
    if (!runs) return;
    let line = 0;
    for (const { text, tone } of runs) {
      for (const [index, part] of text.split("\n").entries()) {
        if (index) line++;
        const row = side[line];
        if (row && part && show(row)) (row.syntax ??= [{ text: row.text[0] }]).push({ text: part, tone });
      }
    }
  }

  let old: PatchRow[] = [];
  let next: PatchRow[] = [];
  for (const row of rows) {
    if (row.text.startsWith("@@ ")) {
      colorSide(old, (row) => row.side === "old");
      colorSide(next, () => true);
      old = [];
      next = [];
    }
    if (row.side === "old" || (row.side === "new" && row.text.startsWith(" "))) old.push(row);
    if (row.side === "new") next.push(row);
  }
  colorSide(old, (row) => row.side === "old");
  colorSide(next, () => true);
  return rows;
}

type DiffAnchor = { line: number; side: "old" | "new" };

export function DevelopmentChanges({ workspaceId, isBranch, onActivity, onAsk }: {
  workspaceId: string; isBranch: boolean; onActivity: () => void;
  onAsk: (text: string) => void;
}) {
  const [mode, setMode] = useState<Exclude<ChangeMode, "staged">>("working");
  const [ref, setRef] = useState("");
  const [compare, setCompare] = useState("");
  const [files, setFiles] = useState<GitChange[]>([]);
  const [selected, setSelected] = useState("");
  const [staged, setStaged] = useState(false);
  const [wrap, setWrap] = useState(true);
  const [loadedPatch, setPatch] = useState<{ path: string; text: string } | null>(null);
  const [revision, setRevision] = useState(0);
  const [message, setMessage] = useState("");
  const [anchor, setAnchor] = useState<DiffAnchor>();
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [pullError, setPullError] = useState("");
  const [result, setResult] = useState("");
  const [busy, setBusy] = useState(false);
  const [remote, setRemote] = useState<{ url: string; upstream: string; ahead: number | null; behind: number | null } | null>(null);
  const [remoteUrl, setRemoteUrl] = useState("");
  const displayedFiles = staged && mode === "working"
    ? files.filter((file) => file.index !== " " && file.index !== "?")
    : files;
  const path = displayedFiles.some((item) => item.path === selected) ? selected : displayedFiles[0]?.path ?? "";
  const patch = loadedPatch?.path === path ? loadedPatch.text : null;
  const rows = useMemo(() => patch ? highlightPatch(patch, fileLanguage(path)) : [], [patch, path]);

  useEffect(() => {
    const controller = new AbortController();
    void dev<{ url: string; upstream: string; ahead: number | null; behind: number | null }>(workspaceId, "/remote", { signal: controller.signal })
      .then(setRemote).catch((cause: Error) => { if (!controller.signal.aborted) setError(cause.message); });
    return () => controller.abort();
  }, [workspaceId, revision]);

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ mode, ref: compare });
    void dev<{ files: GitChange[] }>(workspaceId, `/changes?${query}`, { signal: controller.signal })
      .then(({ files }) => { if (!controller.signal.aborted) setFiles(files); })
      .catch((cause: Error) => { if (!controller.signal.aborted) { setError(cause.message); setFiles([]); } });
    return () => controller.abort();
  }, [workspaceId, mode, compare, revision]);

  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    const query = new URLSearchParams({ mode: staged && mode === "working" ? "staged" : mode, ref: compare, path });
    void dev<{ patch: string }>(workspaceId, `/diff?${query}`, { signal: controller.signal })
      .then(({ patch }) => { if (!controller.signal.aborted) setPatch({ path, text: patch }); })
      .catch((cause: Error) => { if (!controller.signal.aborted) { setPatch({ path, text: "" }); setError(cause.message); } });
    return () => controller.abort();
  }, [workspaceId, mode, compare, path, staged, revision]);

  const act = async (action: string, path?: string) => {
    setBusy(true);
    setError("");
    setPullError("");
    setResult("");
    try {
      const data = await devWrite<{ detail?: string; status?: string; commit?: string; branch?: string }>(workspaceId, "/git", { action, path, message });
      setResult(data.detail || data.status || data.commit?.slice(0, 12) || data.branch || "완료");
      if (action === "commit") setMessage("");
      setRevision((n) => n + 1);
      onActivity();
      publishWorkspaceChange({ files: "all" });
    } catch (cause) {
      if (action === "pull") setPullError(pullErrorMessage(cause));
      else setError(String(cause));
    } finally {
      setBusy(false);
    }
  };

  const saveReview = async (event: FormEvent, send: boolean) => {
    event.preventDefault();
    if (!note.trim() || !path) return;
    try {
      const text = note.trim();
      await devWrite(workspaceId, "/notes", { path, line: anchor?.line, side: anchor?.side, ref: compare, text });
      setNote("");
      setAnchor(undefined);
      onActivity();
      if (send) onAsk(`코드 검토 메모\n${path}${anchor ? `:${anchor.line} (${anchor.side === "new" ? "변경 후" : "변경 전"})` : ""}\n\n${text}`);
    } catch (cause) {
      setError(String(cause));
    }
  };

  const activeFile = files.find((item) => item.path === path);
  const stage = activeFile && (activeFile.working !== " " || activeFile.index === "?");
  const unstage = activeFile && activeFile.index !== " " && activeFile.index !== "?";
  const chooseFile = (next: string) => {
    if (next === path) return;
    setSelected(next);
    setAnchor(undefined);
    setNote("");
    setPatch(null);
  };
  const pickMode = (next: ChangeMode) => {
    if (next === (mode === "base" ? "base" : staged ? "staged" : "working")) return;
    setMode(next === "base" ? "base" : "working");
    setStaged(next === "staged");
    setPatch(null);
    setAnchor(undefined);
    setError("");
  };

  return <div className="workbench-review flex min-w-0 flex-col gap-4">
    <section className="flex flex-col gap-2 rounded-lg border bg-card p-3" aria-label="GitHub 원격 저장소">
      <h2 className="text-sm font-semibold">GitHub 원격 저장소</h2>
      {remote?.url ? <>
        <p className="break-all text-xs text-muted-foreground">{remote.url}</p>
        <p className="text-xs text-muted-foreground">{remote.upstream ? `${remote.upstream} · 로컬 ${remote.ahead}개 앞섬 · 원격 ${remote.behind}개 앞섬` : "추적 브랜치가 없습니다. 첫 Push 후 비교할 수 있습니다."}</p>
      </> : remote && <form className="flex flex-wrap gap-2" onSubmit={(event) => {
        event.preventDefault();
        setBusy(true); setError("");
        void devWrite(workspaceId, "/remote", { url: remoteUrl }).then(() => { setRemoteUrl(""); setRevision((n) => n + 1); }).catch((cause) => setError(String(cause))).finally(() => setBusy(false));
      }}>
        <label className="min-w-40 flex-1 text-sm">저장소 주소<Input value={remoteUrl} onChange={(event) => setRemoteUrl(event.target.value)} placeholder="https://github.com/owner/repo.git" /></label>
        <Button type="submit" variant="outline" size="sm" disabled={busy || !remoteUrl.trim()}>원격 추가</Button>
      </form>}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={busy || !remote?.url} onClick={() => void act("fetch")}>원격 정보 갱신</Button>
        <Button size="sm" variant="outline" disabled={busy || !remote?.url} onClick={() => void act("pull")}>Pull</Button>
        <Button size="sm" variant="outline" disabled={busy || !remote?.url} onClick={() => void act("push")}>Push</Button>
      </div>
      <p className="text-xs text-muted-foreground">비교는 마지막으로 가져온 원격 기준입니다. Pull은 미커밋 변경 없이 fast-forward만 허용합니다.</p>
      {pullError && <p role="alert" className="break-words text-sm text-destructive">{pullError}</p>}
    </section>
    <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
      <SelectionRail label="비교 범위" selected={mode === "base" ? "base" : staged ? "staged" : "working"}>
        {([["working", "미커밋 변경"], ["staged", "스테이징 diff"], ["base", "기준 브랜치 대비"]] as const).map(([key, label]) => (
          <Button key={key} data-rail-value={key} variant="ghost" size="sm"
            aria-pressed={key === (mode === "base" ? "base" : staged ? "staged" : "working")}
            className="workspace-action workbench-touch relative shrink-0 px-2.5 text-[13px] aria-pressed:font-semibold"
            onClick={() => pickMode(key)}>{label}</Button>
        ))}
      </SelectionRail>
      <WorkspaceAction caption="다시 읽기" variant="outline" size="icon" onClick={() => { setError(""); setRevision((value) => value + 1); }}>
        <RefreshCwIcon />
      </WorkspaceAction>
    </div>
    {mode === "base" && <form className="flex items-end gap-2" onSubmit={(event) => { event.preventDefault(); setCompare(ref.trim()); setRevision((n) => n + 1); setError(""); }}>
      <label className="flex min-w-0 flex-1 flex-col gap-1.5 text-sm font-medium">
        비교 기준
        <Input value={ref} onChange={(event) => setRef(event.target.value)} placeholder="기준 브랜치 또는 커밋" />
      </label>
      <Button size="sm" type="submit" variant="outline" className="workbench-touch">비교</Button>
    </form>}
    {displayedFiles.length === 0 ? <p className="rounded-lg border border-dashed px-4 py-6 text-sm text-muted-foreground">표시할 변경 사항이 없습니다.</p> :
      <div className="review-grid gap-3">
        <div className="review-picker min-w-0 rounded-lg border bg-card px-3 py-2.5">
          <label htmlFor="review-file-picker" className="mb-1.5 block text-sm font-medium">변경된 파일 <span className="text-muted-foreground">{displayedFiles.length}</span></label>
          <div className="flex min-w-0 items-center gap-1.5">
            <select id="review-file-picker" value={path} onChange={(event) => chooseFile(event.target.value)}
              className="workbench-touch h-10 min-w-0 flex-1 truncate rounded-md border bg-background px-2 font-mono text-[13px] focus-visible:outline-2 focus-visible:outline-ring">
              {displayedFiles.map((item) => <option key={item.path} value={item.path}>{item.path}</option>)}
            </select>
            {mode === "working" && path && stage && <WorkspaceAction variant="outline" size="icon" disabled={busy}
              caption={`${path} 스테이징`} onClick={() => void act("stage", path)}>+</WorkspaceAction>}
            {mode === "working" && path && unstage && <WorkspaceAction variant="outline" size="icon" disabled={busy}
              caption={`${path} 스테이징 취소`} onClick={() => void act("unstage", path)}>−</WorkspaceAction>}
          </div>
        </div>
        <section className="review-files min-w-0 overflow-hidden rounded-lg border bg-card" aria-label="변경된 파일">
          <div className="flex justify-between border-b px-3 py-2.5 text-[13px] font-semibold">
            변경된 파일 <span className="tabular-nums text-muted-foreground">{displayedFiles.length}</span>
          </div>
          <div className="max-h-[min(55vh,36rem)] overflow-auto p-1.5">
            {displayedFiles.map((item) => {
              const slash = item.path.lastIndexOf("/");
              const fileName = item.path.slice(slash + 1);
              return <div key={item.path} className={cn("flex min-w-0 items-center gap-0.5 rounded-md", path === item.path && "bg-accent")}>
                <button type="button" title={item.path} aria-label={item.path} aria-current={path === item.path}
                  className="workbench-touch workspace-action min-w-0 flex-1 rounded-md px-2 py-2 text-left hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring"
                  onClick={() => chooseFile(item.path)}>
                  <span className="block truncate font-mono text-[13px] font-medium">{fileName}</span>
                  {slash >= 0 && <span className="block truncate font-mono text-xs text-muted-foreground">{item.path.slice(0, slash)}</span>}
                </button>
                {mode === "working" && <>
                  {(item.working !== " " || item.index === "?") && <WorkspaceAction variant="ghost" size="icon-sm" disabled={busy}
                    caption={`${item.path} 스테이징`} onClick={() => void act("stage", item.path)}>+</WorkspaceAction>}
                  {item.index !== " " && item.index !== "?" && <WorkspaceAction variant="ghost" size="icon-sm" disabled={busy}
                    caption={`${item.path} 스테이징 취소`} onClick={() => void act("unstage", item.path)}>−</WorkspaceAction>}
                </>}
              </div>;
            })}
          </div>
        </section>
        {path && <section className="min-w-0 overflow-hidden rounded-lg border bg-card" aria-label="파일 변경 내용">
          <div className="flex min-w-0 items-center gap-2 border-b bg-muted/35 px-3 py-2">
            <FileDiffIcon aria-hidden className="size-4 shrink-0 text-primary" />
            <span className="min-w-0 flex-1 truncate font-mono text-[13px] font-medium" title={path}>{path}</span>
            <WorkspaceAction caption={wrap ? "줄바꿈 끄기" : "줄바꿈 켜기"} aria-pressed={wrap} variant={wrap ? "secondary" : "ghost"}
              size="icon-sm" onClick={() => setWrap(!wrap)}><WrapTextIcon /></WorkspaceAction>
          </div>
          <div className="max-h-[min(58vh,37rem)] min-w-0 overflow-auto py-1 font-mono text-[13px] leading-relaxed"
            aria-label="코드 diff" tabIndex={0}>
            {patch ? rows.map((row, index) => <div key={index} data-wrap={wrap}
              className={cn("review-diff-row", row.side === "new" && row.text.startsWith("+") && "bg-emerald-500/10",
                row.side === "old" && "bg-rose-500/10", row.text.startsWith("@@") && "bg-muted/70 text-muted-foreground")}>
              {row.line && row.side ? <button type="button"
                aria-label={`${row.side === "old" ? "변경 전" : "변경 후"} ${row.line}줄에 메모`}
                aria-pressed={anchor?.line === row.line && anchor.side === row.side}
                className="border-r px-1.5 text-right tabular-nums text-muted-foreground hover:bg-accent aria-pressed:bg-primary/15 aria-pressed:text-primary focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring"
                onClick={() => { if (row.line && row.side) setAnchor({ line: row.line, side: row.side }); }}>{row.line}</button>
                : <span className="border-r border-transparent" />}
              <code className="min-w-0 px-2 py-0.5 whitespace-pre-wrap wrap-anywhere">{renderSyntax(row.syntax, row.text)}</code>
            </div>) : <p role="status" className="p-3 text-muted-foreground">{patch === null ? "diff 불러오는 중…" : "텍스트 diff가 없습니다."}</p>}
          </div>
          <form className="space-y-2.5 border-t p-3 sm:p-4" onSubmit={(event) => void saveReview(event, false)}>
            <label htmlFor="review-note" className="block text-sm font-medium">{anchor ? `검토 메모 · ${anchor.line}줄` : "검토 메모"}</label>
            <Textarea id="review-note" aria-label="검토 메모" placeholder="변경 내용과 관련된 의견을 남기세요."
              value={note} onChange={(event) => setNote(event.target.value)} />
            <div className="flex flex-wrap justify-end gap-2">
              {anchor && <Button size="sm" variant="ghost" className="workbench-touch" onClick={() => setAnchor(undefined)}>줄 선택 해제</Button>}
              <Button size="sm" type="submit" variant="outline" className="workbench-touch" disabled={!note.trim()}>메모 저장</Button>
              <Button size="sm" type="button" className="workbench-touch" disabled={!note.trim()} onClick={(event) => void saveReview(event, true)}>대화에 첨부</Button>
            </div>
          </form>
        </section>}
      </div>}
    <section className="flex flex-col gap-2.5 rounded-lg border bg-card p-3 sm:p-4" aria-label="Git 작업">
      <label htmlFor="review-commit-message" className="text-sm font-medium">커밋 메시지</label>
      <div className="flex flex-wrap items-center gap-2">
        <Input id="review-commit-message" className="min-w-40 flex-1" placeholder="이번 커밋의 변경 내용을 입력하세요" value={message} onChange={(event) => setMessage(event.target.value)} />
        <Button size="sm" className="workbench-touch" disabled={busy || !message.trim()} onClick={() => void act("commit")}><GitCommitHorizontalIcon />커밋</Button>
        <Button size="sm" className="workbench-touch" variant="outline" disabled={busy} onClick={() => void act("push")}><UploadIcon />푸시</Button>
        {isBranch && <Button size="sm" className="workbench-touch" variant="outline" disabled={busy} onClick={() => void act("merge")}><GitMergeIcon />기본 브랜치에 병합</Button>}
      </div>
    </section>
    {result && <p role="status" className="text-sm">{result}</p>}
    {error && <p role="alert" className="whitespace-pre-wrap text-sm text-destructive">{error}</p>}
  </div>;
}
