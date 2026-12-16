import type { GitCommit } from "./api";

/** Commit and parent IDs determine lanes; display text never affects topology. */
export function layoutGraph(commits: GitCommit[]) {
  let lanes: string[] = [];
  return commits.map((commit) => {
    if (!lanes.includes(commit.id)) lanes = [commit.id, ...lanes];
    const before = lanes;
    const column = before.indexOf(commit.id);
    const after = before.filter((id) => id !== commit.id);
    for (const [index, parent] of commit.parents.entries()) {
      if (!after.includes(parent)) after.splice(Math.min(column + index, after.length), 0, parent);
    }
    lanes = after;
    return { commit, before, after, column,
      connections: commit.parents.map((parent) => after.indexOf(parent)) };
  });
}
