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
import { SendIcon, SquareIcon } from "lucide-react";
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

  const submit = async (event?: FormEvent) => {
    event?.preventDefault();
    if (!value.trim() || !connected || submitting) return;
    const sent = value;
    setSubmitting(true);
    try {
      if (await onSubmit(sent)) {
        clearSentChatDraft(sessionId, sent);
        setValue((current) => current === sent ? "" : current);
      }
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
    <form onSubmit={submit} className="mx-auto w-full max-w-[68ch] shrink-0 px-4 pb-[max(0.75rem,env(safe-area-inset-bottom))] pt-3">
      <InputGroup className="bg-card shadow-sm">
        <InputGroupTextarea
          ref={textareaRef}
          rows={1}
          value={value}
          onChange={(e) => { setValue(e.target.value); writeChatDraft(sessionId, e.target.value); }}
          onKeyDown={onKeyDown}
          aria-label="메시지 입력"
          aria-describedby={hintId}
          placeholder={placeholder}
          className="max-h-32 resize-none px-4 pt-3"
        />
        <InputGroupAddon align="block-end">
          <span id={hintId} className="min-w-0 flex-1 text-xs font-normal text-muted-foreground" role="status">
            {!connected ? "연결 중입니다. 작성한 내용은 보관됩니다." : submitting ? "메시지를 보내는 중…" : streaming ? "보낸 메시지는 현재 작업이 끝나면 실행됩니다." : "Enter로 보내기 · Shift+Enter로 줄바꿈"}
          </span>
          {streaming ? (
            <InputGroupButton
              type="button"
              size="icon-sm"
              variant="destructive"
              className="ml-auto"
              onClick={onCancel}
              aria-label="응답 중단"
              title="이 턴 중단"
            >
              <SquareIcon />
            </InputGroupButton>
          ) : null}
            <InputGroupButton
              type="submit"
              size="icon-sm"
              variant="default"
              className={streaming ? "" : "ml-auto"}
              disabled={!connected || !value.trim() || submitting}
              aria-label="메시지 보내기"
              title="보내기 (Enter)"
            >
              <SendIcon />
            </InputGroupButton>
        </InputGroupAddon>
      </InputGroup>
    </form>
  );
}
