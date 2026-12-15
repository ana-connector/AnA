export type ToolSummary = { icon: "terminal" | "edit" | "read" | "search" | "tool"; label: string };

export function toolSummary(toolName: string, input: Record<string, unknown> | null | undefined): ToolSummary {
  const name = toolName.toLowerCase().replace(/[_-]/g, "");
  const text = (...keys: string[]) => keys.map((key) => input?.[key]).find((value): value is string => typeof value === "string" && value.length > 0);
  const command = text("command");
  const path = text("file_path", "filePath", "path");
  const target = path ?? text("pattern", "query", "url", "target", "task_name");
  if (command) return { icon: "terminal", label: `${command.replace(/\s+/g, " ").trim()} 실행` };
  if (/edit|write|patch/.test(name)) return { icon: "edit", label: `${target ?? "파일"} 편집` };
  if (/read/.test(name)) return { icon: "read", label: `${target ?? "파일"} 읽기` };
  if (/grep|glob|search|find/.test(name)) return { icon: "search", label: `${target ?? "내용"} 검색` };
  if (/fetch/.test(name)) return { icon: "read", label: `${target ?? "페이지"} 가져오기` };
  return { icon: "tool", label: `${toolName}${target ? ` · ${target}` : ""}` };
}

export function toolDisplay(toolName: string, input: Record<string, unknown> | null | undefined): string {
  return toolSummary(toolName, input).label;
}

export function formatDuration(milliseconds: number): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return [hours ? `${hours}시간` : "", minutes ? `${minutes}분` : "", `${seconds % 60}초`].filter(Boolean).join(" ");
}
