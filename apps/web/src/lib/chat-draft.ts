const key = (sessionId: string) => `ana:chat-draft:${sessionId}`;

export function readChatDraft(sessionId: string): string {
  try { return sessionStorage.getItem(key(sessionId)) ?? ""; } catch { return ""; }
}

export function writeChatDraft(sessionId: string, value: string): void {
  try {
    if (value) sessionStorage.setItem(key(sessionId), value);
    else sessionStorage.removeItem(key(sessionId));
  } catch { /* Storage may be unavailable. */ }
}

export function clearSentChatDraft(sessionId: string, sent: string): void {
  try {
    if (sessionStorage.getItem(key(sessionId)) === sent) sessionStorage.removeItem(key(sessionId));
  } catch { /* Storage may be unavailable. */ }
}
