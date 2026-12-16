import type { GitCommit } from "./api";

type Lane = { id: string; color: number };

/** An existing lane keeps its color when it crosses rows or follows a first parent. */
export function layoutGraph(commits: GitCommit[]) {
  let lanes: Lane[] = [];
  let nextColor = 0;
  return commits.map((commit) => {
    const entering = !lanes.some((lane) => lane.id === commit.id);
    const before = entering ? [...lanes, { id: commit.id, color: nextColor++ }] : lanes;
    const column = before.findIndex((lane) => lane.id === commit.id);
    const color = before[column].color;
    const after = before.filter((lane) => lane.id !== commit.id);
    for (const [index, parent] of commit.parents.entries()) {
      if (!after.some((lane) => lane.id === parent)) {
        after.splice(Math.min(column + index, after.length), 0, {
          id: parent,
          color: index === 0 ? color : nextColor++,
        });
      }
    }
    lanes = after;
    return {
      commit, before, after, column, entering, color,
      connections: commit.parents.map((parent) => after.findIndex((lane) => lane.id === parent)),
    };
  });
}
