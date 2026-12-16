"use client";

import { useState } from "react";
import { FileIcon, FolderIcon, PanelTopIcon } from "lucide-react";
import { useTabs } from "@/components/tabs";
import { Command, CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { useWorkspaces } from "@/hooks/use-workspaces";
import { useWorkspacePaths } from "@/hooks/use-workspace-paths";
import { fileHref } from "@/lib/workspace-routes";

export function WorkspaceCommandMenu({ workspaceId, visible, onOpenChange }: {
  workspaceId?: string; visible: boolean; onOpenChange: (open: boolean) => void;
}) {
  const { tabs, open, switchWorkspace } = useTabs();
  const { workspaces } = useWorkspaces();
  const [query, setQuery] = useState("");
  const input = query.trim();
  const { paths, loading, error } = useWorkspacePaths(workspaceId, query, visible);

  const hit = (text: string) => text.toLocaleLowerCase().includes(input.toLocaleLowerCase());
  const select = (fn: () => void) => {
    onOpenChange(false);
    fn();
  };

  return <CommandDialog open={visible} onOpenChange={onOpenChange} title="빠른 이동" description="작업 공간, 탭 또는 파일 열기">
    <Command shouldFilter={false} label="빠른 이동" className="workbench-command">
      <CommandInput placeholder="작업 공간, 탭 또는 파일" value={query} onValueChange={setQuery} />
      <CommandList>
        <CommandEmpty>검색 결과가 없습니다.</CommandEmpty>
        <CommandGroup heading="열린 탭">
          {tabs.filter((tab) => hit(`${tab.title} ${tab.detail ?? ""} ${tab.href}`)).slice(0, 8).map((tab) =>
            <CommandItem className="workbench-touch" key={tab.href} value={`tab:${tab.href}`} onSelect={() => select(() => open(tab.href))}><PanelTopIcon />{tab.title}</CommandItem>)}
        </CommandGroup>
        <CommandGroup heading="프로젝트와 대화">
          {(workspaces ?? []).filter((item) => !item.archived && hit(`${item.name} ${item.branch} ${item.path}`)).slice(0, 12)
            .map((item) => <CommandItem className="workbench-touch" key={item.id} value={`workspace:${item.id}`}
              onSelect={() => select(() => item.conversation_of ? open(`/${encodeURIComponent(item.id)}`) : switchWorkspace(item.id))}>
              <FolderIcon /><span className="min-w-0 truncate">{item.name}</span>
              {item.branch && <span className="ml-auto truncate font-mono text-xs text-muted-foreground">{item.branch}</span>}
            </CommandItem>)}
        </CommandGroup>
        {workspaceId && input && (paths.length > 0 || loading || error) && <CommandGroup heading="현재 작업 공간의 파일">
          {loading && <p role="status" className="px-3 py-1.5 text-xs text-muted-foreground">파일 검색 중…</p>}
          {error && <p role="status" className="px-3 py-1.5 text-xs text-muted-foreground">파일을 검색하지 못했습니다.</p>}
          {paths.map((path) => <CommandItem className="workbench-touch" key={path} value={`file:${path}`} onSelect={() => select(() => {
            open(fileHref(workspaceId, path), { title: path.split("/").at(-1), detail: path });
          })}><FileIcon /><span className="min-w-0 truncate font-mono text-xs">{path}</span></CommandItem>)}
        </CommandGroup>}
      </CommandList>
    </Command>
  </CommandDialog>;
}
