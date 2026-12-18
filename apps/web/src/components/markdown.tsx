"use client";

import { memo, useEffect, useState } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { SyntaxText } from "@/components/syntax-text";
import { useTabs } from "@/components/tabs";
import { browserHref, isLoopback, previewLabel } from "@/lib/preview";
import { fenceLanguage } from "@/lib/syntax";

function FenceText({ source, language }: { source: string; language: string | undefined }) {
  const [settled, setSettled] = useState(source);
  useEffect(() => {
    if (!language || settled === source) return;
    // Streaming text stays current; only recolor once the fence stops changing.
    const timer = setTimeout(() => setSettled(source), 140);
    return () => clearTimeout(timer);
  }, [language, settled, source]);
  return <SyntaxText source={source} language={settled === source ? language : undefined} />;
}

const CodeBlock: NonNullable<Components["pre"]> = ({ children, node }) => {
  const code = node?.children[0];
  const value = code?.type === "element" && code.tagName === "code" && code.children[0];
  const classes = code?.type === "element" ? code.properties.className : undefined;
  const label = Array.isArray(classes) ? classes.find((name) => typeof name === "string" && name.startsWith("language-")) : undefined;
  return (
    // Long lines scroll within the block, including with a keyboard.
    <pre tabIndex={0} className="overflow-x-auto rounded-lg border bg-muted/60 px-4 py-3 focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none">
      {value && value.type === "text" ? <code className="font-mono text-[13px]">
        <FenceText source={value.value} language={fenceLanguage(typeof label === "string" ? label.slice(9) : undefined)} />
      </code> : children}
    </pre>
  );
};

/** Agent replies are markdown — code fences, lists, tables — so they are
 *  rendered rather than shown as literal asterisks and backticks.
 *
 *  Styled per element instead of with a typography plugin: the project does not
 *  ship one, and the bubble already sets the surface colors, so these only need
 *  spacing and the few block treatments (code, tables, quotes).
 *
 *  Memoized on the text: parsing is the expensive part of a transcript render,
 *  and without this every streamed token re-parsed every earlier reply too. */
export const Markdown = memo(function Markdown({ children }: { children: string }) {
  const { open } = useTabs();
  return (
    <div className="flex min-w-0 flex-col gap-3 text-base leading-[1.7] wrap-anywhere">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          p: ({ children }) => <p className="whitespace-pre-wrap">{children}</p>,
          a: ({ children, href }) => (
            <a
              href={href}
              target="_blank"
              rel="noreferrer"
              className="underline underline-offset-4"
              onClick={(event) => {
                // A link to this machine is something the agent just started,
                // so it opens in a browser tab beside the conversation rather
                // than in a window that buries it. Anything else is somebody
                // else's site and still opens where the user expects.
                if (!href || !isLoopback(href)) return;
                if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
                event.preventDefault();
                open(browserHref(href), { title: previewLabel(href) });
              }}
            >
              {children}
            </a>
          ),
          ul: ({ children }) => (
            <ul className="flex list-disc flex-col gap-1 pl-5">{children}</ul>
          ),
          ol: ({ children }) => (
            <ol className="flex list-decimal flex-col gap-1 pl-5">{children}</ol>
          ),
          h1: ({ children }) => <h1 className="font-heading text-xl leading-snug font-semibold">{children}</h1>,
          h2: ({ children }) => <h2 className="font-heading text-lg leading-snug font-semibold">{children}</h2>,
          h3: ({ children }) => <h3 className="font-heading text-lg leading-snug font-semibold">{children}</h3>,
          blockquote: ({ children }) => (
            <blockquote className="border-l-2 border-border pl-3 text-muted-foreground">
              {children}
            </blockquote>
          ),
          code: ({ children }) => (
            <code className="rounded bg-foreground/10 px-1 py-0.5 font-mono text-[0.85em]">
              {children}
            </code>
          ),
          pre: CodeBlock,
          table: ({ children }) => (
            <div role="region" aria-label="표" tabIndex={0} className="max-w-full overflow-x-auto rounded-md focus-visible:outline-2 focus-visible:outline-ring">
              <table className="w-full border-collapse text-start">{children}</table>
            </div>
          ),
          thead: ({ children }) => <thead className="border-b border-border bg-muted">{children}</thead>,
          tbody: ({ children }) => <tbody className="divide-y divide-border">{children}</tbody>,
          th: ({ children, style }) => (
            <th scope="col" style={style} className="min-w-24 px-3 py-2 text-start font-semibold">{children}</th>
          ),
          td: ({ children, style }) => (
            <td style={style} className="px-3 py-2 align-top">{children}</td>
          ),
          hr: () => <hr className="border-border" />,
        }}
      >
        {children}
      </ReactMarkdown>
    </div>
  );
});
