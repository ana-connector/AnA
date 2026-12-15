import assert from "node:assert/strict";
import { test } from "node:test";
import { clearSentChatDraft, readChatDraft, writeChatDraft } from "../src/lib/chat-draft.ts";

test("drafts are isolated by session and only the confirmed text is cleared", () => {
  const data = new Map<string, string>();
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => data.set(key, value),
    removeItem: (key: string) => data.delete(key),
  } });
  writeChatDraft("one", "first");
  writeChatDraft("two", "second");
  assert.equal(readChatDraft("one"), "first");
  assert.equal(readChatDraft("two"), "second");
  writeChatDraft("one", "edited while sending");
  clearSentChatDraft("one", "first");
  assert.equal(readChatDraft("one"), "edited while sending");
  clearSentChatDraft("one", "edited while sending");
  assert.equal(readChatDraft("one"), "");
  assert.equal(readChatDraft("two"), "second");
});

test("unavailable storage does not throw", () => {
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, get() { throw new Error("blocked"); } });
  assert.equal(readChatDraft("one"), "");
  assert.doesNotThrow(() => writeChatDraft("one", "text"));
  assert.doesNotThrow(() => clearSentChatDraft("one", "text"));
});
