/** Fail the build when what a browser downloads grows past its budget. */
import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { keysOf } from "../src/lib/utils/records";

const ASSETS = fileURLToPath(new URL("../../src/overture/frontend/assets", import.meta.url));

/** Compressed kilobytes; raise one only for a change that earns the weight. */
const BUDGETS = { entry: 105, javascript: 225, css: 20 };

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

const names = keysOf(BUDGETS);
for (const name of names) {
  console.warn(`${name}: ${measured[name].toFixed(1)} of ${BUDGETS[name]} KB`);
}
const over = names.filter((name) => measured[name] > BUDGETS[name]);
if (over.length > 0) {
  console.error(`Over budget: ${over.join(", ")}`);
  process.exitCode = 1;
}
