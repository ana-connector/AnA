"use client";

/** Git supplies the topology; SVG makes its lanes legible at sidebar scale. */
export function GitGraph({ lines }: { lines: string[] }) {
  return <div role="list" aria-label="최근 커밋" className="min-w-0">
    {lines.map((line, index) => {
      const match = /^([|/*\\_ .-]*?)([0-9a-f]{7,40})(.*)$/.exec(line);
      const graph = match ? match[1] : line;
      const height = match ? 32 : 14;
      const width = Math.max(16, graph.length * 8 + 8);
      const paths = [...graph].map((char, column) => {
        const x = column * 8 + 4;
        if (char === "|" || char === "*") return <path key={column} d={`M${x} 0V${height}`} />;
        if (char === "/") return <path key={column} d={`M${x + 8} 0L${x} ${height}`} />;
        if (char === "\\") return <path key={column} d={`M${x} 0L${x + 8} ${height}`} />;
        if (char === "_" || char === "-") return <path key={column} d={`M${x - 4} ${height / 2}H${x + 4}`} />;
        return null;
      });
      return <div key={index} role={match ? "listitem" : "presentation"} className="flex min-w-0 items-center" style={{ height }}>
        <svg aria-hidden="true" width={width} height={height} viewBox={`0 0 ${width} ${height}`} className="shrink-0 text-primary/65" fill="none" stroke="currentColor" strokeWidth="1.5">
          {paths}
          {[...graph].map((char, column) => char === "*" ? <circle key={column} cx={column * 8 + 4} cy={height / 2} r="3.5" className="fill-primary stroke-background" strokeWidth="1.5" /> : null)}
        </svg>
        {match && <div className="min-w-0 flex-1 truncate pl-1 text-xs" title={line}>
          <span className="font-mono text-muted-foreground">{match[2]}</span>{match[3]}
        </div>}
      </div>;
    })}
  </div>;
}
