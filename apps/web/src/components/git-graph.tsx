"use client";

import type { GitCommit } from "@/lib/api";
import { layoutGraph } from "@/lib/git-graph";

const x = (column: number) => column * 12 + 8;

/** Draw each edge from commit-parent IDs, including octopus merges. */
export function GitGraph({ commits }: { commits: GitCommit[] }) {
  return <div role="list" aria-label="최근 커밋" className="min-w-0">
    {layoutGraph(commits).map(({ commit, before, after, column, connections }) => {
      const width = Math.max(24, Math.max(before.length, after.length) * 12 + 8);
      return <div key={commit.id} role="listitem" className="flex h-9 min-w-0 items-center">
        <svg aria-hidden="true" width={width} height="36" viewBox={`0 0 ${width} 36`} className="shrink-0 text-primary/65" fill="none" stroke="currentColor" strokeWidth="1.5">
          {before.map((id, index) => id !== commit.id && after.includes(id)
            ? <path key={id} d={`M${x(index)} 0L${x(after.indexOf(id))} 36`} /> : null)}
          {connections.map((target, index) => target >= 0
            ? <path key={`${commit.parents[index]}-${index}`} d={`M${x(column)} 18L${x(target)} 36`} /> : null)}
          <circle cx={x(column)} cy="18" r="3.5" className="fill-primary stroke-background" strokeWidth="1.5" />
        </svg>
        <div className="min-w-0 flex-1 truncate pl-1 text-xs" title={`${commit.id} ${commit.refs} ${commit.subject} (${commit.author}, ${commit.date})`}>
          <span className="font-mono text-muted-foreground">{commit.id.slice(0, 7)}</span>
          {commit.refs && <span className="text-primary"> {commit.refs}</span>}
          <span> {commit.subject} ({commit.author}, {commit.date})</span>
        </div>
      </div>;
    })}
  </div>;
}
