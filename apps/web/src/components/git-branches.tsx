"use client";

import { useEffect, useState, type FormEvent } from "react";
import { GitBranchPlusIcon } from "lucide-react";
import { createBranch, fetchBranchCapability, type WorkspaceSummary } from "@/lib/api";
import { rememberWorkspace } from "@/hooks/use-workspaces";
import { currentWorkspaceAccessKey, dev, devWrite, type CheckoutOptions } from "@/lib/development";
import { publishWorkspaceChange } from "@/lib/workspace-changes";
import { useTabs } from "@/components/tabs";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";

export function CreateBranchDialog({ project, onClose }: {
  project: WorkspaceSummary;
  onClose: () => void;
}) {
  const { open } = useTabs();
  const [capability, setCapability] = useState<{ can_branch: boolean; reason: string } | null>(null);
  const [name, setName] = useState("");
  const [ref, setRef] = useState("");
  const [startRef, setStartRef] = useState("");
  const [source, setSource] = useState("");
  const [mode, setMode] = useState<"new" | "branch" | "worktree" | "pull">("new");
  const [options, setOptions] = useState<CheckoutOptions>();

  const [adding, setAdding] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    void fetchBranchCapability(project.id).then((result) => {
      if (active) setCapability(result);
    }).catch(() => {
      if (active) setCapability({ can_branch: false, reason: "브랜치를 만들 수 있는지 확인하지 못했습니다." });
    });
    void dev<CheckoutOptions>(project.id, "/refs").then((result) => { if (active) setOptions(result); }).catch(() => {});
    return () => { active = false; };
  }, [project.id]);

  const allowed = mode === "new"
    ? Boolean(name.trim() && (capability?.can_branch || (startRef.trim() && options?.branch)))
    : Boolean(source.trim());
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!allowed || adding) return;
    setAdding(true);
    setError("");
    try {
      const branch = mode === "new"
        ? await createBranch(project.id, name.trim(), ref, startRef)
        : await devWrite<WorkspaceSummary>(project.id, "/import", { mode, source: source.trim(), name: name.trim() }, "POST", currentWorkspaceAccessKey());
      rememberWorkspace({ ...project, ...branch });
      publishWorkspaceChange({ list: true, files: "all" });
      onClose();
      open(`/${encodeURIComponent(branch.id)}`, { title: project.name, icon: project.icon, detail: branch.branch });
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      setAdding(false);
    }
  };

  return <Dialog open onOpenChange={(open) => { if (!open && !adding) onClose(); }}>
    <DialogContent>
      <DialogHeader>
        <DialogTitle>브랜치 추가</DialogTitle>
        <DialogDescription>{project.name}에서 새 작업 브랜치를 만들거나 기존 체크아웃을 엽니다. 커밋하지 않은 변경은 새 브랜치를 만들기 전에 자동으로 커밋됩니다.</DialogDescription>
      </DialogHeader>
      <form onSubmit={submit} className="space-y-5">
        <FieldGroup>
          <Field>
            <FieldLabel htmlFor="branch-source-mode">작업 시작점</FieldLabel>
            <select id="branch-source-mode" className="rounded-md border bg-background px-2 py-2 text-sm" value={mode}
              onChange={(event) => { setMode(event.target.value as typeof mode); setSource(""); setError(""); }}>
              <option value="new">새 브랜치</option>
              <option value="branch">기존 브랜치</option>
              <option value="worktree">기존 worktree</option>
              <option value="pull">GitHub PR</option>
            </select>
          </Field>
          <Field>
            <FieldLabel htmlFor="new-branch-name">작업 이름</FieldLabel>
            <Input id="new-branch-name" value={name} placeholder="예) 로그인 화면 개선" required={mode === "new"}
              onChange={(event) => setName(event.target.value)} disabled={adding} />
          </Field>
          {mode === "new" && <Field>
            <FieldLabel htmlFor="new-branch-ref">Git 브랜치명 <span className="text-muted-foreground">(선택)</span></FieldLabel>
            <Input id="new-branch-ref" value={ref} placeholder="예) feat/login" className="font-mono"
              onChange={(event) => setRef(event.target.value)} disabled={adding} spellCheck={false} />
          </Field>}
          {mode === "new" && <Field>
            <FieldLabel htmlFor="new-branch-base">기준 브랜치 또는 커밋</FieldLabel>
            <Input id="new-branch-base" list="new-branch-bases" value={startRef} onChange={(event) => setStartRef(event.target.value)}
              placeholder="현재 HEAD" className="font-mono" />
            <datalist id="new-branch-bases">
              {options?.refs.map((item) => <option key={item.ref} value={item.name} />)}
            </datalist>
          </Field>}
          {(mode === "branch" || mode === "worktree") && <Field>
            <FieldLabel htmlFor="import-checkout">기존 체크아웃</FieldLabel>
            <select id="import-checkout" className="rounded-md border bg-background px-2 py-2 text-sm"
              value={source} onChange={(event) => setSource(event.target.value)} required>
              <option value="">선택하세요</option>
              {mode === "branch" ? options?.refs.filter((item) => item.ref.startsWith("refs/heads/"))
                .map((item) => <option key={item.ref} value={item.ref}>{item.name}</option>)
                : options?.worktrees.map((item) => <option key={item.path} value={item.path}>{item.branch || item.commit.slice(0, 7)} · {item.path}</option>)}
            </select>
          </Field>}
          {mode === "pull" && <Field>
            <FieldLabel htmlFor="import-pr">GitHub PR 번호</FieldLabel>
            <Input id="import-pr" type="number" min={1} value={source} onChange={(event) => setSource(event.target.value)} required />
          </Field>}
        </FieldGroup>
        {mode === "new" && !capability && <p role="status" className="text-sm text-muted-foreground">저장소 확인 중…</p>}
        {mode === "new" && capability && !capability.can_branch && !allowed && <p role="status" className="text-sm text-muted-foreground">{capability.reason || "브랜치를 만들 수 없습니다."}</p>}
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        <DialogFooter>
          <Button type="button" variant="outline" onClick={onClose} disabled={adding}>취소</Button>
          <Button type="submit" disabled={!allowed || adding}>
            <GitBranchPlusIcon />{adding ? "여는 중…" : mode === "new" ? "만들고 열기" : "가져와서 열기"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>;
}
