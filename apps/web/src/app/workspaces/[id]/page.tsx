"use client";

import { useEffect, useState, use } from "react";
import Link from "next/link";
import {
  fetchWorkspaceCapabilities,
} from "@/lib/api";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { WorkspaceEditor } from "@/components/workspace-editor";
import { PageShell } from "@/components/page-shell";
import { useTabs } from "@/components/tabs";
import { refreshWorkspaces, useWorkspaces } from "@/hooks/use-workspaces";
import { publishWorkspaceChange } from "@/lib/workspace-changes";
import { notify } from "@/lib/notify";

/** One workspace's own page: what it is called, where it works, and whether it
 *  runs in its own container. Reached by hovering the workspace in the sidebar,
 *  which keeps the list itself to one line per project. */
export default function WorkspacePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { close, openHere } = useTabs();
  const { workspaces, loadError } = useWorkspaces();
  const workspace = workspaces?.find((item) => item.id === id);
  const [selfWorkspaceId, setSelfWorkspaceId] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    void fetchWorkspaceCapabilities().then((caps) => {
      if (active) setSelfWorkspaceId(caps.self_workspace);
    });
    return () => { active = false; };
  }, []);

  if (loadError && !workspaces) {
    return <PageShell title="워크스페이스">
      <p role="alert" className="text-sm text-destructive">워크스페이스를 불러오지 못했습니다.</p>
      <Button variant="outline" className="w-fit" onClick={() => void refreshWorkspaces()}>다시 시도</Button>
    </PageShell>;
  }

  if (!workspaces) {
    return (
      <PageShell title="워크스페이스">
        <Skeleton className="h-8 w-40" />
        <Skeleton className="h-32 w-full" />
      </PageShell>
    );
  }

  if (!workspace) {
    return (
      <PageShell title="워크스페이스">
        <Alert variant="destructive">
          <AlertTitle>없는 워크스페이스</AlertTitle>
          <AlertDescription>
            <span className="font-mono">{id}</span> 는 등록돼 있지 않습니다. 콘솔로 돌아가
            다른 워크스페이스를 고르거나 새로 만드세요.
          </AlertDescription>
        </Alert>
        <Button size="sm" variant="outline" render={<Link href="/" />} className="w-fit">
          시작 페이지로 돌아가기
        </Button>
      </PageShell>
    );
  }

  return (
    <PageShell
      // The chat for this workspace is a tab too, so this one says which of
      // the two it is rather than repeating the name on its own.
      title={`${workspace.name} 설정`}
      description={
        <>
          이 워크스페이스의 대화와 폴더 설정입니다. 지금까지 {workspace.turn_count}턴을
          진행했습니다.
        </>
      }
    >
      <WorkspaceEditor
        key={workspace.id}
        workspace={workspace}
        isSelf={workspace.id === selfWorkspaceId}
        onSaved={async () => {
          notify.success("워크스페이스 저장됨", "변경 사항은 다음 턴부터 적용됩니다.");
          publishWorkspaceChange({ list: true });
        }}
        onDeleted={() => {
          // The stored conversation is gone, so a chat that reopened this id
          // would make the server mint a brand-new workspace under it.
          if (window.localStorage.getItem("ana_thread_id") === workspace.id) {
            window.localStorage.removeItem("ana_thread_id");
          }
          publishWorkspaceChange({ list: true });
          close(`/${encodeURIComponent(id)}`);
          openHere("/");
        }}
      />
    </PageShell>
  );
}
