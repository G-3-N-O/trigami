// Runs every JavaScript test in tests/js. Node 22 and newer refuse `node --test <folder>/`, so this lists the files itself.
// Usage (any OS): node tools/run_js_tests.mjs
import { readdirSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { join, dirname } from "node:path";

const dir = join(dirname(fileURLToPath(import.meta.url)), "..", "tests", "js");
const files = readdirSync(dir).filter((f) => /\.test\.(js|mjs)$/.test(f)).sort().map((f) => join(dir, f));
const r = spawnSync(process.execPath, ["--test", ...files], { stdio: "inherit" });
process.exit(r.status === null ? 1 : r.status);
