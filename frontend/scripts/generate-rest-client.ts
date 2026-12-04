import { readdir, readFile, rm } from "node:fs/promises";
import path from "node:path";

import { createClient } from "@hey-api/openapi-ts";

import config, { output } from "../openapi-ts.config";

const frontendRoot = path.resolve(import.meta.dirname, "..");
const outputPath = path.resolve(frontendRoot, "src/generated/rest");
const checkOutputPath = path.resolve(frontendRoot, "src/generated/rest.check");
const check = process.argv.includes("--check");

async function filesIn(root: string, current = root): Promise<string[]> {
  const entries = await readdir(current, { withFileTypes: true }).catch(() => []);
  const files = await Promise.all(
    entries.map(async (entry) => {
      const entryPath = path.resolve(current, entry.name);
      return entry.isDirectory() ? filesIn(root, entryPath) : [path.relative(root, entryPath)];
    }),
  );
  return files.flat().toSorted();
}

async function generatedOutputMatches(expected: string, actual: string): Promise<boolean> {
  const expectedFiles = await filesIn(expected);
  const actualFiles = await filesIn(actual);
  if (expectedFiles.join("\n") !== actualFiles.join("\n")) return false;

  for (const file of expectedFiles) {
    const [expectedContent, actualContent] = await Promise.all([
      readFile(path.resolve(expected, file)),
      readFile(path.resolve(actual, file)),
    ]);
    if (!expectedContent.equals(actualContent)) return false;
  }
  return true;
}

async function generate(target: string): Promise<void> {
  const resolvedConfig = await config;
  await createClient({
    ...resolvedConfig,
    logs: "silent",
    output: {
      ...output,
      clean: true,
      path: target,
    },
  });
}

if (check) {
  await rm(checkOutputPath, { force: true, recursive: true });
  try {
    await generate(checkOutputPath);
    if (!(await generatedOutputMatches(outputPath, checkOutputPath))) {
      console.error(`stale generated REST client: ${outputPath}`);
      process.exitCode = 1;
    }
  } finally {
    await rm(checkOutputPath, { force: true, recursive: true });
  }
} else {
  await generate(outputPath);
}
