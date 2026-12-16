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
