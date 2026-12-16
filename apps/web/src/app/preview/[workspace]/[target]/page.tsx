"use client";

import { use, useState } from "react";
import { BrowserView } from "@/components/browser-view";
import { PageShell } from "@/components/page-shell";
import { useTabs } from "@/components/tabs";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { devWrite } from "@/lib/development";
import { readChatDraft, writeChatDraft } from "@/lib/chat-draft";
import { previewHref, previewLabel, previewTarget } from "@/lib/preview";

export default function PreviewPage({ params }: { params: Promise<{ workspace: string; target: string }> }) {
  const { workspace, target } = use(params);
  const url = previewTarget(target);
  const { openHere, open, conversationFor } = useTabs();
  const [title, setTitle] = useState<string>();
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const rename = (name: string) => setTitle(name);

  const saveNote = async () => {
    if (!note.trim()) return;
    const text = `미리보기 검토 · ${url}\n\n${note.trim()}`;
    try {
      await devWrite(workspace, "/notes", { text });
      const conversation = conversationFor(workspace);
      const previous = readChatDraft(conversation);
      writeChatDraft(conversation, previous ? `${previous}\n\n${text}` : text);
      setNote("");
      open(`/${encodeURIComponent(conversation)}`);
    } catch (cause) { setError(String(cause)); }
  };

  return <PageShell fill title={title ?? previewLabel(url)}>
    <BrowserView key={url} target={url} onDocumentTitle={rename} onNavigate={(target) => {
      void devWrite(workspace, "", { preview: target }, "PATCH")
        .then(() => { setTitle(undefined); openHere(previewHref(workspace, target)); })
        .catch((cause: Error) => setError(cause.message));
    }} />
    <form className="flex gap-2 border-t p-2" onSubmit={(event) => { event.preventDefault(); void saveNote(); }}>
      <Input aria-label="미리보기 검토 메모" placeholder="미리보기에서 확인한 내용" value={note} onChange={(event) => setNote(event.target.value)} />
      <Button size="sm" type="submit" disabled={!note.trim()}>대화에 첨부</Button>
    </form>
    {error && <p role="alert" className="px-3 pb-2 text-sm text-destructive">{error}</p>}
  </PageShell>;
}
