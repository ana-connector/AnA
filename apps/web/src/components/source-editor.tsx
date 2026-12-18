"use client";

import { useLayoutEffect, useRef } from "react";
import { defaultKeymap, history, historyKeymap, invertedEffects } from "@codemirror/commands";
import { EditorState, StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, keymap, lineNumbers, ViewPlugin } from "@codemirror/view";
import { tokenize } from "@/lib/syntax";

const normalize = (source: string) => source.replace(/\r\n?/g, "\n");
// Store one character per line break, with an empty value for LF-only files.
const crlf = "\0";
const restoreEndings = StateEffect.define<string>();

function readEndings(source: string) {
  if (!source.includes("\r")) return "";
  return source.match(/\r\n|\r|\n/g)!.map((ending) => ending === "\r\n" ? crlf : ending).join("");
}

const lineEndings = StateField.define<string>({
  create: () => "",
  update(endings, tr) {
    // Grouped undo applies effects from newest to oldest. The last one is
    // the snapshot from before the first edit that changed the endings.
    const restored = tr.effects.findLast((effect) => effect.is(restoreEndings));
    if (restored) return restored.value;
    if (!endings || !tr.docChanged || tr.isUserEvent("undo") || tr.isUserEvent("redo")) return endings;

    const doc = tr.startState.doc;
    const pieces = [];
    let previous = 0;
    tr.changes.iterChanges((from, to, _fromNew, _toNew, insert) => {
      const start = doc.lineAt(from).number - 1;
      const end = doc.lineAt(to).number - 1;
      const added = insert.lines - 1;
      if (start === end && !added) return;
      const nearby = endings[start] ?? endings[start - 1] ?? "\n";
      const reused = endings.slice(start, Math.min(end, start + added));
      pieces.push(endings.slice(previous, start), reused, nearby.repeat(added - reused.length));
      previous = end;
    });
    if (!pieces.length) return endings;
    pieces.push(endings.slice(previous));
    const next = pieces.join("");
    return /[\r\0]/.test(next) ? next : "";
  },
});

const lineEndingHistory = invertedEffects.of((tr) => {
  const before = tr.startState.field(lineEndings);
  return before === tr.state.field(lineEndings) ? [] : [restoreEndings.of(before)];
});

function readSource(state: EditorState) {
  const doc = state.doc.toString();
  const endings = state.field(lineEndings);
  let line = 0;
  return endings ? doc.replace(/\n/g, () => {
    const ending = endings[line++];
    return ending === crlf ? "\r\n" : ending;
  }) : doc;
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
  const editor = useRef<{ view: EditorView; createState: (source: string) => EditorState } | null>(null);
  const current = useRef({ source, onChange });

  useLayoutEffect(() => {
    const changed = source !== current.current.source;
    current.current = { source, onChange };
    // A replacement from disk or another pane starts a fresh local history.
    if (changed && editor.current) editor.current.view.setState(editor.current.createState(source));
  }, [source, onChange]);

  useLayoutEffect(() => {
    const tokens = ViewPlugin.define((view) => ({
      decorations: highlight(view, language),
      update(update) {
        if (update.docChanged) this.decorations = highlight(update.view, language);
      },
    }), { decorations: (plugin) => plugin.decorations });

    const createState = (source: string) => EditorState.create({
      doc: normalize(source),
      extensions: [
        theme, lineNumbers(), history(), lineEndings.init(() => readEndings(source)), lineEndingHistory,
        keymap.of([...historyKeymap, ...defaultKeymap]), tokens,
        EditorView.contentAttributes.of({ "aria-label": `${name} 편집`, spellcheck: "false" }),
        EditorView.updateListener.of((update) => {
          if (!update.docChanged && update.state.field(lineEndings) === update.startState.field(lineEndings)) return;
          const previous = current.current;
          const source = readSource(update.state);
          if (source === previous.source) return;
          current.current = { ...previous, source };
          previous.onChange(source);
        }),
      ],
    });
    const view = new EditorView({ parent: host.current!, state: createState(current.current.source) });
    editor.current = { view, createState };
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
