import assert from "node:assert/strict";
import { test } from "node:test";
import { layoutGraph } from "../src/lib/git-graph.ts";
import type { GitCommit } from "../src/lib/api.ts";

const commit = (id: string, parents: string[], subject = "text | * / \\ refs"): GitCommit =>
  ({ id, parents, subject, refs: "HEAD -> main", author: "Test", date: "2026-12-16" });

test("lanes follow parent IDs through an octopus merge and crossing histories", () => {
  const rows = layoutGraph([
    commit("merge", ["main", "one", "two", "three"]),
    commit("three", ["base"]),
    commit("two", ["base"]),
    commit("one", ["base"]),
    commit("main", ["base"]),
    commit("base", []),
  ]);
  assert.equal(rows[0].connections.length, 4);
  assert.deepEqual(rows[0].connections, [0, 1, 2, 3]);
  assert.deepEqual(rows[4].after.map((lane) => lane.id), ["base"]);
  assert.equal(rows[0].after[0].color, rows[4].color);
  assert.equal(rows[4].after[0].color, rows[5].color);
  assert.equal(rows[5].commit.id, "base");
});

test("subjects that look like git graph text do not affect topology", () => {
  const rows = layoutGraph([commit("head", ["base"]), commit("base", [])]);
  assert.deepEqual(rows[0].connections, [0]);
});
