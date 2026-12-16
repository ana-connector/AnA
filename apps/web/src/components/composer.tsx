"use client";

import {
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type Ref,
} from "react";
import { CheckIcon, FileIcon, PaperclipIcon, SendIcon, SquareIcon } from "lucide-react";
import { Command, CommandDialog, CommandEmpty, CommandInput, CommandItem, CommandList } from "@/components/ui/command";
import { WorkspaceAction } from "@/components/workbench-controls";
import { useWorkspacePaths } from "@/hooks/use-workspace-paths";
import { clearSentChatDraft, readChatDraft, writeChatDraft } from "@/lib/chat-draft";
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupTextarea,
} from "@/components/ui/input-group";

const MAX_ROWS = 3;

/** The message box: a textarea that grows to three lines, with the send button
 *  inside it.
 *
 *  No plan/direct switch: the lead has no tools of its own, so whether a
 *  request needs sub-agents is a judgement about the request, not a setting —
 *  and offering it meant the user could pick the mode that cannot do the job.
 *  It decides per turn now (see packages/orchestrator/planner.py).
 *
 *  Enter sends and Shift+Enter makes a newline — the usual chat contract, which
 *  a plain textarea does not give you.
 *
 *  The draft lives here, not in the page. Held by the chat page, every
 *  keystroke re-rendered the whole transcript — every reply's markdown, the
 *  plan graph — and typing lagged more the longer the conversation got. The
 *  page only hears about the text when it is sent, and fills it through
 *  `ref` (the starter suggestions). */
export type ComposerHandle = {
  fill: (text: string) => void;
  appendQuote: (text: string) => void;
};

export function Composer({
  ref,
  sessionId,
  onSubmit,
  onCancel,
  streaming,
  connected,
  placeholder,
}: {
  ref?: Ref<ComposerHandle>;
  sessionId: string;
  /** Resolves after the server confirms receipt; the box is cleared only then. */
  onSubmit: (text: string) => Promise<boolean>;
  onCancel: () => void;
  streaming: boolean;
  connected: boolean;
  placeholder: string;
}) {
  // ChatPage keys this component by sessionId, so each session mounts with
  // its own saved draft instead of resetting state in an effect.
  const [value, setValue] = useState(() => readChatDraft(sessionId));
  const [submitting, setSubmitting] = useState(false);
  const [sentFlash, setSentFlash] = useState(false);
  const [sendFailed, setSendFailed] = useState(false);
  const [pickingFile, setPickingFile] = useState(false);
  const [fileQuery, setFileQuery] = useState("");
  const files = useWorkspacePaths(sessionId, fileQuery, pickingFile);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const hintId = `composer-hint-${sessionId}`;

  useImperativeHandle(ref, () => ({
    fill: (text: string) => {
      setValue(text);
      writeChatDraft(sessionId, text);
      textareaRef.current?.focus();
    },
    appendQuote: (text: string) => {
      const quote = text.trim().split("\n").map((line) => `> ${line}`).join("\n");
      if (!quote) return;
      setValue((current) => {
        const next = `${current}${current ? "\n\n" : ""}${quote}\n\n`;
        writeChatDraft(sessionId, next);
        return next;
      });
      const textarea = textareaRef.current;
      textarea?.focus();
      requestAnimationFrame(() => {
        if (!textarea) return;
        textarea.setSelectionRange(textarea.value.length, textarea.value.length);
      });
    },
  }), [sessionId]);

  // Grow with the text up to MAX_ROWS, then scroll — measured from the element
  // rather than counted in characters, which wrapping makes meaningless.
  useEffect(() => {
    const element = textareaRef.current;
    if (!element) return;
    element.style.height = "auto";
    const lineHeight = parseFloat(getComputedStyle(element).lineHeight || "20");
    const padding = element.offsetHeight - element.clientHeight;
    element.style.height = `${Math.min(element.scrollHeight, lineHeight * MAX_ROWS + padding) }px`;
  }, [value]);

  useEffect(() => {
    if (!sentFlash) return;
    const timer = setTimeout(() => setSentFlash(false), 650);
    return () => clearTimeout(timer);
  }, [sentFlash]);

  const insertFile = (path: string) => {
    const field = textareaRef.current;
    const start = field?.selectionStart ?? value.length;
    const end = field?.selectionEnd ?? start;
    const mention = `@${/\s/.test(path) ? JSON.stringify(path) : path} `;
    const next = `${value.slice(0, start)}${mention}${value.slice(end)}`;
    setValue(next);
    writeChatDraft(sessionId, next);
    setPickingFile(false);
    requestAnimationFrame(() => {
      field?.focus();
      field?.setSelectionRange(start + mention.length, start + mention.length);
    });
  };

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!value.trim() || !connected || submitting) return;
    const sent = value;
    setSubmitting(true);
    setSendFailed(false);
    setSentFlash(false);
    try {
      if (await onSubmit(sent)) {
        clearSentChatDraft(sessionId, sent);
        setValue((current) => current === sent ? "" : current);
        setSentFlash(true);
      } else {
        setSendFailed(true);
      }
    } catch {
      setSendFailed(true);
    } finally {
      setSubmitting(false);
    }
  };

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    // Some IMEs report isComposing=false on the Enter that confirms the final
    // syllable. keyCode 229 still marks that key as part of composition.
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing
      && event.nativeEvent.keyCode !== 229) {
      event.preventDefault();
      void submit();
    }
  };

  // The same column as the transcript: a wider box under a narrower reading
  // line reads as two different pages.
  return (
    <form onSubmit={submit} className="conversation-column shrink-0 pb-[max(0.875rem,env(safe-area-inset-bottom))] pt-3">
      <InputGroup className="rounded-xl border-border bg-card shadow-sm focus-within:border-ring/70">
        <InputGroupTextarea
          ref={textareaRef}
          rows={1}
          value={value}
          onChange={(e) => { setValue(e.target.value); setSendFailed(false); writeChatDraft(sessionId, e.target.value); }}
          onKeyDown={onKeyDown}
          aria-label="메시지 입력"
          aria-describedby={hintId}
          placeholder={placeholder}
          className="max-h-36 resize-none px-3 py-3 text-base leading-[1.6] md:text-base sm:px-4"
        />
        <InputGroupAddon align="block-end" className="gap-2 px-2 pt-0.5 pb-2 sm:px-3">
          <WorkspaceAction caption="파일 경로 삽입" variant="ghost" size="icon" type="button"
            onClick={() => { setFileQuery(""); setPickingFile(true); }}>
            <PaperclipIcon />
          </WorkspaceAction>
          <span id={hintId} className="min-w-0 flex-1 text-xs font-normal text-muted-foreground" role="status">
            {!connected ? "연결 중 · 초안 저장됨" : submitting ? "보내는 중…" : sendFailed ? "전송 실패 · 다시 보내기" : sentFlash ? "전송됨" : streaming ? "현재 작업이 끝나면 이어서 보냅니다" : <span className="hidden sm:inline">Enter로 보내기 · Shift+Enter로 줄바꿈</span>}
          </span>
          {streaming && <InputGroupButton type="button" size="icon-sm" variant="destructive" className="workbench-touch size-9"
            onClick={onCancel} aria-label="응답 중단" title="이 턴 중단"><SquareIcon /></InputGroupButton>}
          <InputGroupButton type="submit" size="icon-sm" variant="default" className="workbench-send workbench-touch size-9"
            data-motion={sentFlash ? "sent" : undefined}
            disabled={!connected || !value.trim() || submitting} aria-label="메시지 보내기" title="보내기 (Enter)">
            {sentFlash ? <CheckIcon /> : <SendIcon />}
          </InputGroupButton>
        </InputGroupAddon>
      </InputGroup>
      {pickingFile && <CommandDialog open onOpenChange={setPickingFile} title="파일 경로 삽입"
        description="작업 공간에서 파일을 찾아 메시지에 경로를 추가합니다.">
        <Command shouldFilter={false} label="메시지에 파일 경로 삽입" className="workbench-command">
          <CommandInput value={fileQuery} onValueChange={setFileQuery} placeholder="삽입할 파일 검색" />
          <CommandList>
            <CommandEmpty>{files.loading ? "검색 중…" : files.error ? "파일을 검색하지 못했습니다." : fileQuery.trim() ? "검색 결과가 없습니다." : "파일 이름이나 경로를 입력하세요."}</CommandEmpty>
            {files.paths.map((path) => <CommandItem key={path} value={path} className="workbench-touch" onSelect={() => insertFile(path)}>
              <FileIcon /><span className="min-w-0 truncate font-mono text-xs">{path}</span>
            </CommandItem>)}
          </CommandList>
        </Command>
      </CommandDialog>}
    </form>
  );
}
