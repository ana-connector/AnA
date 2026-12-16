"use client";

import { useMemo } from "react";
import { GitBranchIcon, TagIcon } from "lucide-react";
import type { GitCommit } from "@/lib/api";
import { layoutGraph } from "@/lib/git-graph";
import { cn } from "@/lib/utils";

const x = (column: number) => column * 13 + 11;
const colors = ["#6b8eff", "#30aa8a", "#c58235", "#a87adc", "#dc668d", "#69a8bd"];
const stroke = (color: number) => colors[color % colors.length];

function CommitRefs({ refs }: { refs: string }) {
  if (!refs) return null;
  return <div className="flex flex-wrap gap-1">
    {refs.split(", ").map((ref) => {
      const current = ref === "HEAD" || ref.startsWith("HEAD -> ");
      const isTag = ref.startsWith("tag: ");
      const name = ref.replace(/^(HEAD -> |tag: )/, "");
      const Icon = isTag ? TagIcon : GitBranchIcon;
      return <span key={ref} title={ref}
        className={cn("inline-flex min-w-0 max-w-full items-center gap-1 rounded border px-1.5 py-0.5 font-mono text-[10px] leading-tight",
          current ? "border-primary/20 bg-primary/10 text-primary" : "border-border bg-muted/60 text-muted-foreground")}>
        <Icon className="size-3 shrink-0" aria-hidden="true" />
        <span className="truncate">{name}</span>
      </span>;
    })}
  </div>;
}

export function GitGraph({ commits }: { commits: GitCommit[] }) {
  const rows = useMemo(() => layoutGraph(commits), [commits]);
  const width = Math.max(26, ...rows.map(({ before, after }) => x(Math.max(before.length, after.length))));
  return <div role="list" aria-label="최근 커밋" className="divide-y divide-border/40" style={{ minWidth: width + 178 }}>
    {rows.map(({ commit, before, after, column, entering, color, connections }) => (
      <div key={commit.id} role="listitem" className="relative min-h-14 hover:bg-accent/40" style={{ paddingLeft: width }}>
        <svg aria-hidden="true" viewBox={`0 0 ${width} 100`} preserveAspectRatio="none"
          className="absolute inset-y-0 left-0 h-full" width={width} fill="none" strokeWidth="1.5">
          {before.map((lane, index) => {
            if (index === column) return entering ? null : (
              <path key={lane.id} d={`M${x(index)} 0V50`} stroke={stroke(lane.color)} vectorEffect="non-scaling-stroke" />
            );
            const target = after.findIndex((next) => next.id === lane.id);
            return <path key={lane.id} d={`M${x(index)} 0 C${x(index)} 50 ${x(target)} 50 ${x(target)} 100`}
              stroke={stroke(lane.color)} vectorEffect="non-scaling-stroke" />;
          })}
          {connections.map((target) => (
            <path key={after[target].id} d={`M${x(column)} 50 C${x(column)} 75 ${x(target)} 65 ${x(target)} 100`}
              stroke={stroke(after[target].color)} vectorEffect="non-scaling-stroke" />
          ))}
        </svg>
        <span aria-hidden="true" className="absolute top-1/2 size-2 -translate-y-1/2 rounded-full ring-2 ring-sidebar"
          style={{ left: x(column) - 4, backgroundColor: stroke(color) }} />
        <div className="flex min-w-0 flex-col gap-1 py-2 pr-3">
          <span className="truncate text-xs font-medium" title={commit.subject}>{commit.subject || "(메시지 없음)"}</span>
          <CommitRefs refs={commit.refs} />
          <div className="flex min-w-0 items-center gap-2 text-[11px] text-muted-foreground">
            <span className="shrink-0 font-mono" title={commit.id}>{commit.id.slice(0, 7)}</span>
            <span className="min-w-0 flex-1 truncate" title={commit.author}>{commit.author}</span>
            <time dateTime={commit.date} className="shrink-0 tabular-nums">{commit.date}</time>
          </div>
        </div>
      </div>
    ))}
  </div>;
}
