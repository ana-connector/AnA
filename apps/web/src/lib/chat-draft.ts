const key = (sessionId: string) => `ana:chat-draft:${sessionId}`;

export function readChatDraft(sessionId: string): string {
  try {
    if (typeof localStorage !== "undefined") {
      const persistent = localStorage.getItem(key(sessionId));
      if (persistent !== null) return persistent;
    }
    return sessionStorage.getItem(key(sessionId)) ?? "";
  } catch { return ""; }
}

export function writeChatDraft(sessionId: string, value: string): void {
  try {
    const storage = typeof localStorage === "undefined" ? sessionStorage : localStorage;
    if (value) storage.setItem(key(sessionId), value);
    else {
      storage.removeItem(key(sessionId));
      sessionStorage.removeItem(key(sessionId));
    }
  } catch { /* Storage may be unavailable. */ }
}

export function clearSentChatDraft(sessionId: string, sent: string): void {
  try {
    if (readChatDraft(sessionId) === sent) writeChatDraft(sessionId, "");
  } catch { /* Storage may be unavailable. */ }
}

const STAGED_DRAFT = "ana:staged-chat-draft";

function chatDraftWindow() {
  try {
    if (window.parent.location.origin === window.location.origin) return window.parent;
  } catch { /* An external parent cannot access chat drafts. */ }
  return window;
}

export function stageChatDraft(sessionId: string, prompt: string) {
  const draft = [readChatDraft(sessionId), prompt].filter(Boolean).join("\n\n");
  writeChatDraft(sessionId, draft);
  if (readChatDraft(sessionId) !== draft) return false;
  chatDraftWindow().dispatchEvent(new CustomEvent(STAGED_DRAFT, { detail: sessionId }));
  return true;
}

export function subscribeStagedChatDraft(sessionId: string, notify: (draft: string) => void) {
  const host = chatDraftWindow();
  const update = (event: Event) => {
    if ((event as CustomEvent).detail === sessionId) notify(readChatDraft(sessionId));
  };
  host.addEventListener(STAGED_DRAFT, update);
  return () => host.removeEventListener(STAGED_DRAFT, update);
}
