import { memo, useMemo } from "react";
import { tokenize, type SyntaxRun } from "@/lib/syntax";

export function renderSyntax(runs: SyntaxRun[] | undefined, source: string) {
  return runs?.map(({ text, tone }, index) => tone ? <span key={index} data-syntax={tone}>{text}</span> : text) ?? source;
}

export const SyntaxText = memo(function SyntaxText({ source, language }: { source: string; language: string | undefined }) {
  const runs = useMemo(() => tokenize(source, language), [source, language]);
  return renderSyntax(runs, source);
});
