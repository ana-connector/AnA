"use client";

import { useLayoutEffect, useRef } from "react";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { Annotation, EditorState, Transaction, type ChangeSet } from "@codemirror/state";
import { Decoration, EditorView, keymap, lineNumbers, ViewPlugin } from "@codemirror/view";
import { tokenize } from "@/lib/syntax";

const normalize = (source: string) => source.replace(/\r\n?/g, "\n");
const fromSource = Annotation.define<boolean>();

// CodeMirror uses one display character per line break. Map edits back to
// the original bytes, including mixed endings outside each changed range.
function applyChanges(source: string, changes: ChangeSet) {
  const endings = [...source.matchAll(/\r\n|\r|\n/g)];
  let ending = 0;
  let extra = 0;
  const rawOffset = (position: number) => {
    while (ending < endings.length && endings[ending].index < position + extra) {
      extra += endings[ending++][0].length - 1;
    }
    return position + extra;
  };

  const pieces = [];
  let previous = 0;
  changes.iterChanges((from, to, _fromNew, _toNew, insert) => {
    const start = rawOffset(from);
    let nextEnding = ending;
    const nearby = endings[ending]?.[0] ?? endings[ending - 1]?.[0] ?? "\n";
    const end = rawOffset(to);
    const replacement = insert.toString().replace(/\n/g, () => nextEnding < ending ? endings[nextEnding++][0] : nearby);
    pieces.push(source.slice(previous, start) + replacement);
    previous = end;
  });
  pieces.push(source.slice(previous));
  return pieces.join("");
}

function highlight(view: EditorView, language: string | undefined) {
  const source = view.state.doc.toString();
  const ranges = [];
  let offset = 0;
  for (const { text, tone } of tokenize(source, language) ?? []) {
    if (tone) ranges.push(Decoration.mark({ attributes: { "data-syntax": tone } }).range(offset, offset + text.length));
    offset += text.length;
  }
  return Decoration.set(ranges);
}

const theme = EditorView.theme({
  "&": { height: "100%" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.5rem" },
  ".cm-content": { padding: "0.75rem 0", caretColor: "var(--foreground)" },
  ".cm-line": { padding: "0 0.75rem" },
  ".cm-gutters": { backgroundColor: "var(--muted)", color: "var(--muted-foreground)", border: "none" },
  "&.cm-focused": { outline: "1px solid var(--ring)", outlineOffset: "-1px" },
});

export function SourceEditor({ name, source, language, onChange, onSave }: {
  name: string;
  source: string;
  language: string | undefined;
  onChange: (source: string) => void;
  onSave?: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const editor = useRef<EditorView | null>(null);
  const current = useRef({ source, onChange });

  useLayoutEffect(() => {
    current.current = { source, onChange };
    const view = editor.current;
    const doc = normalize(source);
    if (view && view.state.doc.toString() !== doc) {
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: doc },
        annotations: [fromSource.of(true), Transaction.addToHistory.of(false)],
      });
    }
  }, [source, onChange]);

  useLayoutEffect(() => {
    const tokens = ViewPlugin.define((view) => ({
      decorations: highlight(view, language),
      update(update) {
        if (update.docChanged) this.decorations = highlight(update.view, language);
      },
    }), { decorations: (plugin) => plugin.decorations });

    const view = new EditorView({
      parent: host.current!,
      state: EditorState.create({
        doc: normalize(current.current.source),
        extensions: [
          theme, lineNumbers(), history(), keymap.of([...historyKeymap, ...defaultKeymap]), tokens,
          EditorView.contentAttributes.of({ "aria-label": `${name} 편집`, spellcheck: "false" }),
          EditorView.updateListener.of((update) => {
            if (!update.docChanged || update.transactions.some((tr) => tr.annotation(fromSource))) return;
            const previous = current.current;
            const source = previous.source.includes("\r")
              ? applyChanges(previous.source, update.changes)
              : update.state.doc.toString();
            current.current = { ...previous, source };
            previous.onChange(source);
          }),
        ],
      }),
    });
    editor.current = view;
    return () => {
      editor.current = null;
      view.destroy();
    };
  }, [language, name]);

  return <div ref={host} className="source-editor min-h-0 min-w-0 flex-1 bg-background text-sm" onKeyDown={(event) => {
    if (!onSave || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey || event.key.toLowerCase() !== "s") return;
    event.preventDefault();
    onSave();
  }} />;
}
