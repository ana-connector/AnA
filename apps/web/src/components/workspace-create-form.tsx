"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { GitBranchIcon, LoaderCircleIcon, RefreshCwIcon } from "lucide-react";
import {
  createWorkspace, fetchGitHubRepositories, fetchGitHubRepository, saveSecret,
  type GitHubRepository, type GitHubRepositoryDetails, type WorkspaceSummary,
} from "@/lib/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";

type Workspace = Pick<WorkspaceSummary, "id" | "name" | "path" | "icon">;

export function WorkspaceCreateForm({ onCreated, onOpen, idPrefix = "start" }: {
  idPrefix?: string;
  onCreated: (workspace: Workspace) => void;
  onOpen: (workspace: Workspace) => void;
}) {
  const [mode, setMode] = useState("local");
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [repositories, setRepositories] = useState<GitHubRepository[]>([]);
  const [connected, setConnected] = useState<boolean | null>(null);
  const [loadingRepos, setLoadingRepos] = useState(false);
  const [nextPage, setNextPage] = useState<number | null>(null);
  const [repoError, setRepoError] = useState<string | null>(null);
  const [details, setDetails] = useState<GitHubRepositoryDetails | null>(null);
  const [checking, setChecking] = useState(false);
  const [detailsError, setDetailsError] = useState<string | null>(null);
  const [token, setToken] = useState("");
  const [connecting, setConnecting] = useState(false);
  const [repositoryVersion, setRepositoryVersion] = useState(0);
  const suggestedName = useRef("");

  const suggest = (value: string) => {
    const previous = suggestedName.current;
    setName((current) => !current || current === previous ? value : current);
    suggestedName.current = value;
  };

  const loadRepositories = async (page = 1) => {
    setLoadingRepos(true);
    setRepoError(null);
    try {
      const result = await fetchGitHubRepositories(page);
      setConnected(result.connected);
      setRepositories((current) => page === 1 ? result.repositories : [
        ...current, ...result.repositories.filter((repo) => !current.some((item) => item.full_name === repo.full_name)),
      ]);
      setNextPage(result.next_page);
    } catch (cause) {
      setRepoError(String(cause));
    } finally {
      setLoadingRepos(false);
    }
  };

  useEffect(() => {
    if (mode !== "github") return;
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setDetails(null);
      setBranch("");
      setDetailsError(null);
      if (!url.trim()) { setChecking(false); return; }
      setChecking(true);
      try {
        const result = await fetchGitHubRepository(url.trim(), controller.signal);
        if (controller.signal.aborted) return;
        setDetails(result);
        setBranch(result.empty ? "" : result.default_branch);
        const previous = suggestedName.current;
        setName((current) => !current || current === previous ? result.name : current);
        suggestedName.current = result.name;
      } catch (cause) {
        if (!controller.signal.aborted) setDetailsError(String(cause));
      } finally {
        if (!controller.signal.aborted) setChecking(false);
      }
    }, 400);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [url, mode, repositoryVersion]);

  const selectRepository = (repo: GitHubRepository) => {
    setUrl(repo.clone_url);
    setDetails(null);
    setBranch("");
    suggest(repo.name);
  };

  const connect = async () => {
    if (!token.trim() || connecting) return;
    setConnecting(true);
    setRepoError(null);
    try {
      await saveSecret({ scope: "global", name: "GITHUB_PERSONAL_ACCESS_TOKEN", value: token.trim() });
      setToken("");
      setRepositoryVersion((value) => value + 1);
      await loadRepositories();
    } catch (cause) {
      setRepoError(String(cause));
    } finally {
      setConnecting(false);
    }
  };

  const existing = details?.existing.find((workspace) => !branch || workspace.branch === branch);
  const reuse = mode === "github" && existing && !path.trim();
  const branches = Array.from(new Set([details?.default_branch, ...(details?.branches ?? [])].filter((value): value is string => Boolean(value))));

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (creating || (mode === "github" ? !url.trim() : !name.trim())) return;
    if (reuse) { onOpen(existing); return; }
    setCreating(true);
    setError(null);
    try {
      const workspace = await createWorkspace(name.trim(), path, mode === "github" ? url : "", {
        branch: mode === "github" ? branch : "", reuseExisting: mode === "github" && !path.trim(),
      });
      onCreated(workspace);
    } catch (cause) {
      setError(String(cause));
    } finally {
      setCreating(false);
    }
  };

  const moreBranches = async () => {
    if (!details?.next_page || checking) return;
    setChecking(true);
    setDetailsError(null);
    try {
      const result = await fetchGitHubRepository(url, undefined, details.next_page);
      setDetails((current) => current?.full_name === result.full_name
        ? { ...current, next_page: result.next_page, branches: Array.from(new Set([...current.branches, ...result.branches])) } : current);
    } catch (cause) { setDetailsError(String(cause)); }
    finally { setChecking(false); }
  };

  return (
    <form onSubmit={submit} aria-busy={creating}>
      <FieldGroup>
        <Tabs value={mode} onValueChange={(value) => {
          setMode(value); setChecking(false);
          if (value === "github" && connected === null && !loadingRepos) void loadRepositories();
        }}>
          <TabsList aria-label="워크스페이스 소스">
            <TabsTrigger value="local" disabled={creating}>로컬 폴더</TabsTrigger>
            <TabsTrigger value="github" disabled={creating}><GitBranchIcon data-icon="inline-start" />GitHub 저장소</TabsTrigger>
          </TabsList>
        </Tabs>
        {mode === "github" && <>
          <Field>
            <FieldLabel htmlFor={`${idPrefix}-clone`}>GitHub 저장소 주소</FieldLabel>
            <Input id={`${idPrefix}-clone`} value={url} disabled={creating} onChange={(event) => {
              setUrl(event.target.value);
              setChecking(false);
              setDetails(null);
              setBranch("");
              const repository = event.target.value.trim().replace(/\/$/, "").replace(/\.git$/, "").split(/[/:]/).at(-1);
              if (repository) suggest(repository);
            }} placeholder="https://github.com/owner/repo" autoComplete="off" />
            {checking && <FieldDescription role="status">저장소 확인 중…</FieldDescription>}
            {detailsError && <FieldDescription role="alert">{detailsError} 주소를 확인하거나 브랜치를 직접 입력해 복제할 수 있습니다.</FieldDescription>}
          </Field>
          <Field>
            <div className="flex items-center justify-between gap-2">
              <FieldLabel>내 저장소</FieldLabel>
              <Button type="button" variant="ghost" size="sm" disabled={loadingRepos || creating} onClick={() => void loadRepositories()} aria-label="GitHub 저장소 새로고침"><RefreshCwIcon /></Button>
            </div>
            {loadingRepos && <FieldDescription role="status">저장소 목록을 불러오는 중…</FieldDescription>}
            {repoError && <FieldDescription role="alert" className="text-destructive">{repoError}</FieldDescription>}
            {connected === false && <FieldDescription>GitHub 토큰을 연결하면 내 저장소와 접근 가능한 비공개 저장소를 선택할 수 있습니다. 공개 저장소는 주소로 바로 가져올 수 있습니다.</FieldDescription>}
            {(connected === false || repoError) && <div className="flex min-w-0 items-center gap-2">
              <Input type="password" aria-label="GitHub 개인 액세스 토큰" placeholder="GitHub 개인 액세스 토큰" autoComplete="new-password" value={token} onChange={(event) => setToken(event.target.value)} disabled={connecting || creating} />
              <Button type="button" size="sm" disabled={!token.trim() || connecting || creating} onClick={() => void connect()}>{connecting ? "연결 중…" : "연결"}</Button>
            </div>}
            {connected && <Command className="rounded-lg border" aria-label="GitHub 저장소 선택">
              <CommandInput placeholder="저장소 검색" aria-label="GitHub 저장소 검색" />
              <CommandList className="max-h-48">
                <CommandEmpty>저장소가 없습니다.</CommandEmpty>
                <CommandGroup>
                  {repositories.map((repo) => <CommandItem key={repo.full_name} value={repo.full_name} disabled={creating} onSelect={() => selectRepository(repo)}>
                    <GitBranchIcon /><span className="min-w-0 flex-1 truncate">{repo.full_name}</span>
                    {repo.private && <span className="shrink-0 text-xs text-muted-foreground">비공개</span>}
                  </CommandItem>)}
                </CommandGroup>
              </CommandList>
            </Command>}
            {nextPage && <Button type="button" variant="outline" size="sm" disabled={loadingRepos || creating} onClick={() => void loadRepositories(nextPage)}>저장소 더 보기</Button>}
          </Field>
          <Field>
            <FieldLabel htmlFor={`${idPrefix}-branch`}>브랜치</FieldLabel>
            {details && !details.empty ? <Select value={branch} onValueChange={(value) => setBranch(value ?? "")} disabled={creating}>
              <SelectTrigger id={`${idPrefix}-branch`} className="w-full"><SelectValue /></SelectTrigger>
              <SelectContent><SelectGroup>{branches.map((value) => <SelectItem key={value} value={value}>{value}{value === details.default_branch ? " (기본)" : ""}</SelectItem>)}</SelectGroup></SelectContent>
            </Select> : <Input id={`${idPrefix}-branch`} value={branch} disabled={creating || details?.empty} onChange={(event) => setBranch(event.target.value)} placeholder={details?.empty ? "빈 저장소" : "기본 브랜치 사용"} />}
            {details?.next_page && <Button type="button" variant="outline" size="sm" disabled={checking || creating} onClick={() => void moreBranches()}>브랜치 더 보기</Button>}
            {details?.existing.map((workspace) => <div key={workspace.id} className="flex min-w-0 items-center gap-2 text-sm">
              <span className="min-w-0 flex-1 wrap-anywhere">이미 등록됨 · {workspace.name}{workspace.branch ? ` · ${workspace.branch}` : ""}</span>
              <Button type="button" variant="outline" size="sm" disabled={creating} onClick={() => onOpen(workspace)}>열기</Button>
            </div>)}
          </Field>
        </>}
        <Field>
          <FieldLabel htmlFor={`${idPrefix}-name`}>이름</FieldLabel>
          <Input id={`${idPrefix}-name`} value={name} disabled={creating} onChange={(event) => setName(event.target.value)} placeholder="내 프로젝트" />
        </Field>
        <Field>
          <FieldLabel htmlFor={`${idPrefix}-path`}>폴더 (선택)</FieldLabel>
          <Input id={`${idPrefix}-path`} value={path} disabled={creating} onChange={(event) => setPath(event.target.value)} placeholder="/home/hello/projects/foo" />
          <FieldDescription>{mode === "github" ? "비우면 저장소 이름으로 새 폴더를 만듭니다. 다른 복제본이 필요하면 새 폴더의 절대 경로를 입력하세요." : "비우면 워크스페이스 루트에 만듭니다. 기존 폴더를 입력하면 그대로 사용합니다."}</FieldDescription>
        </Field>
        {error && <FieldDescription role="alert" className="text-destructive">{error}</FieldDescription>}
        <Field orientation="horizontal">
          <Button type="submit" size="sm" disabled={creating || (mode === "github" ? !url.trim() : !name.trim())}>
            {creating && <LoaderCircleIcon data-icon="inline-start" className="animate-spin" />}
            {creating ? mode === "github" ? "복제하고 여는 중…" : "만드는 중…" : reuse ? "기존 워크스페이스 열기" : "만들고 열기"}
          </Button>
        </Field>
      </FieldGroup>
    </form>
  );
}
