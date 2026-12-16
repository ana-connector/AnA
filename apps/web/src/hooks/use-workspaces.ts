"use client";

import { useSyncExternalStore } from "react";
import { fetchWorkspaces, type WorkspaceSummary } from "@/lib/api";
import { listenForWorkspaceChanges } from "@/lib/workspace-changes";

type Snapshot = { workspaces: WorkspaceSummary[] | null; loadError: boolean };
const initial: Snapshot = { workspaces: null, loadError: false };
let snapshot = initial;
let pending: Promise<WorkspaceSummary[] | null> | null = null;
const listeners = new Set<() => void>();

function update(next: Snapshot) {
  snapshot = next;
  for (const listener of listeners) listener();
}

export function refreshWorkspaces({ afterMutation = false } = {}) {
  if (pending && !afterMutation) return pending;
  const request = fetchWorkspaces().then(
    (workspaces) => {
      if (pending === request) update({ workspaces, loadError: false });
      return workspaces;
    },
    () => {
      if (pending === request) update({ ...snapshot, loadError: true });
      return null;
    }
  ).finally(() => {
    if (pending === request) pending = null;
  });
  pending = request;
  return request;
}

export function rememberWorkspace(workspace: WorkspaceSummary) {
  const workspaces = snapshot.workspaces;
  if (workspaces) {
    update({ ...snapshot, workspaces: [...workspaces.filter((item) => item.id !== workspace.id), workspace] });
  }
}

let stopListening: (() => void) | undefined;

function subscribe(listener: () => void) {
  if (listeners.size === 0) {
    stopListening = listenForWorkspaceChanges(({ list }) => {
      if (list) void refreshWorkspaces({ afterMutation: true });
    });
    if (!snapshot.workspaces) void refreshWorkspaces();
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) stopListening?.();
  };
}

export function useWorkspaces() {
  return useSyncExternalStore(subscribe, () => snapshot, () => initial);
}
