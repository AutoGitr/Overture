/**
 * Fail the build when what a browser downloads grows past its budget.
 * `--json` prints the measured kilobytes instead, for the benchmarks to compare.
 */
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { keysOf } from "../src/lib/utils/records";

const ASSETS = fileURLToPath(new URL("../../src/overture/frontend/assets", import.meta.url));

/**
 * Compressed kilobytes; raise one only for a change that earns the weight.
 * JavaScript holds Svelte 5.60's runtime, whose fixes took 3 KB.
 */
const BUDGETS = { entry: 125, javascript: 237, css: 22 };

const compressed = (name: string) =>
  gzipSync(readFileSync(path.join(ASSETS, name)), { level: 9 }).length / 1024;
const total = (names: string[]) => names.reduce((sum, name) => sum + compressed(name), 0);

const files = readdirSync(ASSETS);
const scripts = files.filter((name) => name.endsWith(".js"));
const measured: Record<keyof typeof BUDGETS, number> = {
  entry: total(scripts.filter((name) => name.startsWith("index-"))),
  javascript: total(scripts),
  css: total(files.filter((name) => name.endsWith(".css"))),
};

if (process.argv.includes("--json")) {
  process.stdout.write(`${JSON.stringify(measured)}\n`);
} else {
  const names = keysOf(BUDGETS);
  for (const name of names) {
    console.warn(`${name}: ${measured[name].toFixed(1)} of ${BUDGETS[name]} KB`);
  }
  const over = names.filter((name) => measured[name] > BUDGETS[name]);
  if (over.length > 0) {
    console.error(`Over budget: ${over.join(", ")}`);
    process.exitCode = 1;
  }
}
