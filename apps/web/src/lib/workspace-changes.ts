const EVENT = "ana:workspace-changed";

type WorkspaceChange = { list?: boolean; files?: string | "all" };

export function publishWorkspaceChange(change: WorkspaceChange) {
  window.dispatchEvent(new CustomEvent(EVENT, { detail: change }));
  if (window.frameElement?.getAttribute("data-slot") === "pane-frame") {
    window.parent.dispatchEvent(new CustomEvent(EVENT, { detail: change }));
  }
}

export function listenForWorkspaceChanges(listener: (change: WorkspaceChange) => void) {
  const handle = (event: Event) => listener((event as CustomEvent<WorkspaceChange>).detail);
  window.addEventListener(EVENT, handle);
  return () => window.removeEventListener(EVENT, handle);
}
