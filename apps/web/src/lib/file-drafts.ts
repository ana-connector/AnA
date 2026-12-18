"use client";

import { useCallback, useSyncExternalStore } from "react";
import { ApiError, readWorkspaceFile, saveWorkspaceFile } from "@/lib/api";
import { publishWorkspaceChange } from "@/lib/workspace-changes";

type FileVersion = Awaited<ReturnType<typeof readWorkspaceFile>>;
type Draft = FileVersion & { base: string | null };

type FileState = {
  disk: FileVersion | null;
  draft: Draft | null;
  saving: boolean;
  conflict: boolean;
  error: string;
};

const empty: FileState = { disk: null, draft: null, saving: false, conflict: false, error: "" };

const storageKey = (href: string) => `ana:file-draft-v2:${href}`;

// Read the older format once when recovering drafts from existing installs.
function legacyKey(href: string) {
  const [, , workspace, ...path] = href.split("/");
  return `ana:file-draft:${decodeURIComponent(workspace)}:${path.map(decodeURIComponent).join("/")}`;
}

function loadDraft(href: string): Draft | null {
  try {
    const raw = sessionStorage.getItem(storageKey(href)) ?? sessionStorage.getItem(legacyKey(href));
    const draft = raw ? JSON.parse(raw) as Partial<Draft> : null;
    if (typeof draft?.content === "string" && typeof draft.revision === "string") {
      return { content: draft.content, revision: draft.revision, base: draft.base ?? null };
    }
  } catch { /* In-memory drafts also work when storage is unavailable. */ }
  return null;
}

function createStore() {
  const files = new Map<string, FileState>();
  const listeners = new Map<string, Set<() => void>>();

  const get = (href: string) => {
    let state = files.get(href);
    if (!state) {
      const draft = loadDraft(href);
      state = draft ? { ...empty, draft } : empty;
      files.set(href, state);
    }
    return state;
  };

  const set = (href: string, patch: Partial<FileState>) => {
    const previous = get(href);
    const next = { ...previous, ...patch };
    files.set(href, next);
    if (previous.draft !== next.draft) {
      try {
        const key = storageKey(href);
        if (next.draft) sessionStorage.setItem(key, JSON.stringify(next.draft));
        else sessionStorage.removeItem(key);
        sessionStorage.removeItem(legacyKey(href));
      } catch { /* The current browser tab still has the draft in memory. */ }
    }
    for (const notify of listeners.get(href) ?? []) notify();
  };

  return {
    get,
    subscribe(href: string, notify: () => void) {
      const group = listeners.get(href) ?? new Set();
      listeners.set(href, group);
      group.add(notify);
      return () => {
        group.delete(notify);
        if (group.size) return;
        listeners.delete(href);
        const state = files.get(href);
        if (!state?.draft && !state?.saving) files.delete(href);
      };
    },
    async load(href: string, workspaceId: string, path: string, discard = false) {
      const { disk: previous, draft: before } = get(href);
      const disk = await readWorkspaceFile(workspaceId, path);
      const state = get(href);
      // A save or a newer read may have completed while this read was pending.
      if (state.saving || state.disk !== previous || (discard && state.draft !== before)) return false;
      let draft = discard ? null : state.draft;
      if (draft && draft.base === null && draft.revision === disk.revision) {
        draft = { ...draft, base: disk.content };
      }
      set(href, { disk, draft, conflict: !!draft && draft.revision !== disk.revision, error: "" });
      return true;
    },
    edit(href: string, content: string, reviewBase?: FileVersion) {
      const { disk, draft, saving, conflict } = get(href);
      if (reviewBase && (saving || reviewBase !== disk)) return false;
      const version = reviewBase ?? draft ?? disk;
      if (!version) return false;
      const { revision } = version;
      const base = reviewBase ? reviewBase.content : draft ? draft.base : disk?.content ?? null;
      // Even an edit back to the old base must survive until the pending
      // request settles, since that request may have just written a new base.
      set(href, {
        draft: content === base && !saving ? null : { content, revision, base },
        conflict: !reviewBase && conflict && (content !== base || saving),
        error: "",
      });
      return true;
    },
    async save(href: string, workspaceId: string, path: string) {
      const { draft, saving, conflict } = get(href);
      if (!draft || saving || conflict) return false;
      set(href, { saving: true, error: "" });
      try {
        const { revision } = await saveWorkspaceFile(workspaceId, path, draft.content, draft.revision);
        const disk = { content: draft.content, revision };
        const current = get(href).draft;
        set(href, {
          disk,
          draft: current && current.content !== disk.content ? { ...current, revision, base: disk.content } : null,
          saving: false,
        });
        publishWorkspaceChange({ files: workspaceId });
      } catch (cause) {
        const stale = cause instanceof ApiError && cause.status === 409;
        set(href, {
          saving: false,
          conflict: stale,
          error: stale ? "" : cause instanceof ApiError ? cause.detail ?? cause.message : "저장하지 못했습니다.",
        });
        return stale;
      }
      return false;
    },
  };
}

type StoreWindow = Window & { anaFileDrafts?: ReturnType<typeof createStore> };

export function fileDrafts() {
  // Split panes are same-origin iframes. Their edits and save promises share
  // the shell's store, which outlives the iframe when its active tab changes.
  let host = window as StoreWindow;
  try {
    if (window.parent.location.origin === window.location.origin) host = window.parent as StoreWindow;
  } catch { /* An externally embedded window uses its own store. */ }
  return host.anaFileDrafts ??= createStore();
}

export function useFileState(href: string) {
  return useSyncExternalStore(
    useCallback((notify) => fileDrafts().subscribe(href, notify), [href]),
    () => fileDrafts().get(href),
    () => empty,
  );
}

export function useFileDirty(href: string) {
  const file = href.startsWith("/files/");
  return useSyncExternalStore(
    useCallback((notify) => file ? fileDrafts().subscribe(href, notify) : () => {}, [href, file]),
    () => file && !!fileDrafts().get(href).draft,
    () => false,
  );
}
