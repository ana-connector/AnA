import { refractor } from "refractor/core";
import bash from "refractor/bash";
import c from "refractor/c";
import cpp from "refractor/cpp";
import csharp from "refractor/csharp";
import css from "refractor/css";
import diff from "refractor/diff";
import docker from "refractor/docker";
import go from "refractor/go";
import ini from "refractor/ini";
import java from "refractor/java";
import json from "refractor/json";
import makefile from "refractor/makefile";
import markdown from "refractor/markdown";
import python from "refractor/python";
import ruby from "refractor/ruby";
import rust from "refractor/rust";
import sql from "refractor/sql";
import toml from "refractor/toml";
import tsx from "refractor/tsx";
import yaml from "refractor/yaml";

// TSX and Markdown register their dependencies (JS/JSX/TS and HTML) too.
for (const grammar of [bash, c, cpp, csharp, css, diff, docker, go, ini, java,
  json, makefile, markdown, python, ruby, rust, sql, toml, tsx, yaml]) {
  refractor.register(grammar);
}

const aliases = new Map([
  ["zsh", "bash"], ["shell", "bash"], ["c++", "cpp"], ["c#", "csharp"],
  ["mjs", "javascript"], ["cjs", "javascript"], ["mts", "typescript"], ["cts", "typescript"],
  ["h", "c"], ["hpp", "cpp"], ["cc", "cpp"], ["cxx", "cpp"],
  ["mdx", "markdown"], ["patch", "diff"], ["pyw", "python"],
]);

export function fenceLanguage(label: string | undefined): string | undefined {
  const name = label?.toLowerCase();
  const language = name && (aliases.get(name) ?? name);
  return language && refractor.registered(language) ? language : undefined;
}

export function fileLanguage(path: string): string | undefined {
  const name = path.slice(path.lastIndexOf("/") + 1).toLowerCase();
  if (/^(?:dockerfile|containerfile)(?:\.|$)/.test(name)) return "docker";
  if (/^(?:gnumakefile|makefile)$/.test(name) || name.endsWith(".mk")) return "makefile";
  if (/^\.(?:bashrc|bash_profile|zshrc|zprofile|profile)$/.test(name)) return "bash";
  if (name === ".gitconfig") return "ini";
  const dot = name.lastIndexOf(".");
  return dot < 0 ? undefined : fenceLanguage(name.slice(dot + 1));
}

const tones = new Map([
  ["comment", "comment"], ["prolog", "comment"], ["doctype", "comment"],
  ["keyword", "keyword"], ["selector", "keyword"], ["atrule", "keyword"], ["tag", "keyword"],
  ["string", "string"], ["char", "string"], ["attr-value", "string"], ["regex", "string"],
  ["number", "literal"], ["boolean", "literal"], ["constant", "literal"], ["symbol", "literal"],
  ["function", "name"], ["class-name", "name"], ["builtin", "name"],
  ["property", "name"], ["attr-name", "name"], ["variable", "name"],
]);

export type SyntaxRun = { text: string; tone?: string };
type SyntaxTree = ReturnType<typeof refractor.highlight>;

// Bound both regex work and render cost; long/minified sources stay readable.
export function canHighlight(source: string, language: string | undefined): language is string {
  return Boolean(language) && source.length <= 40_000 && !/[^\r\n]{1500}/.test(source);
}

export function tokenize(source: string, language: string | undefined): SyntaxRun[] | undefined {
  if (!canHighlight(source, language)) return;
  try {
    const runs: SyntaxRun[] = [];
    function visit(nodes: SyntaxTree["children"], inherited?: string) {
      for (const node of nodes) {
        if (node.type === "text") {
          const last = runs.at(-1);
          if (last && last.tone === inherited) last.text += node.value;
          else runs.push({ text: node.value, tone: inherited });
        } else if (node.type === "element") {
          const classes = node.properties.className;
          const tone = Array.isArray(classes) ? classes.map((name) => tones.get(String(name))).find(Boolean) : undefined;
          visit(node.children, tone ?? inherited);
        }
      }
    }
    visit(refractor.highlight(source, language).children);
    // Don't let any grammar or future library update rewrite selectable text.
    if (runs.length <= 8_000 && runs.some((run) => run.tone) && runs.map((run) => run.text).join("") === source) return runs;
  } catch {
    // A grammar failure must never prevent reading or editing the raw source.
  }
}
