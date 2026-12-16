/**
 * The feature folders of a layer import each other in one direction, as the
 * backend's packages do (`tests/test_architecture/test_layers.py`): a folder
 * that both serves and uses another mixes two levels, and what they share
 * moves to the top of the layer. `.dependency-cruiser.mjs` holds the other
 * import rules, but its folder rules see `router/` as one folder, routes and
 * lazily loaded pages alike, so this reads the imports itself.
 */
import { expect, it } from "vitest";

/** Every module of the library, by its path from `src/`, read as written. */
const SOURCES: Record<string, string> = Object.fromEntries(
  Object.entries(
    import.meta.glob<string>("../../lib/**/*.{svelte,ts}", {
      query: "?raw",
      import: "default",
      eager: true,
    }),
  ).map(([path, source]) => [path.replace(/^\.\.\/\.\.\//, ""), source]),
);

/** A static import or re-export of a relative path; type-only ones count too. */
const IMPORT = /(?<=\bfrom\s*["'])\.{1,2}\/[^"']+/g;

/** The feature folder a path lies in, such as `features/collections`. */
function featureFolder(path: string): string | undefined {
  return /^lib\/((?:components|features|utils)\/[^/]+)\//.exec(path)?.[1];
}

/** The feature folders each one imports, within its own layer. */
function folderImports(): Map<string, Set<string>> {
  const graph = new Map<string, Set<string>>();
  for (const [path, source] of Object.entries(SOURCES)) {
    const from = featureFolder(path);
    if (from === undefined) continue;
    for (const [specifier] of source.matchAll(IMPORT)) {
      const target = new URL(specifier, `file:///${path}`).pathname.slice(1);
      const to = featureFolder(target);
      if (to !== undefined && to !== from && to.split("/", 1)[0] === from.split("/", 1)[0]) {
        graph.set(from, (graph.get(from) ?? new Set()).add(to));
      }
    }
  }
  return graph;
}

/** One cycle through *graph*, as the folders it passes, or none. */
function findCycle(graph: Map<string, Set<string>>): string[] | undefined {
  const done = new Set<string>();
  const visit = (node: string, path: string[]): string[] | undefined => {
    if (path.includes(node)) return [...path.slice(path.indexOf(node)), node];
    if (done.has(node)) return undefined;
    const targets = graph.get(node) ?? new Set<string>();
    for (const next of targets) {
      const cycle = visit(next, [...path, node]);
      if (cycle) return cycle;
    }
    done.add(node);
    return undefined;
  };
  for (const node of graph.keys()) {
    const cycle = visit(node, []);
    if (cycle) return cycle;
  }
  return undefined;
}

it("reads the imports between feature folders", () => {
  expect(folderImports().get("components/collections")).toContain("components/ui");
});

it("keeps the feature folders of each layer in one direction", () => {
  expect(findCycle(folderImports())).toBeUndefined();
});
