// Checks src/diff.ts, which has no other tests (there is no frontend test
// suite yet). Run with `npm run test:diff`; CI runs it too.
//
// 1. Correct: for thousands of random text pairs, the diff rebuilds both texts
//    exactly and keeps as many tokens unchanged as an exact LCS would.
// 2. Fast: a 60,000-word scene with a few edits diffs in well under a second.
//    The LCS table it replaced needed 3.6 billion cells for that.
// 3. Bounded: two unrelated 60,000-word texts stop at the deadline with a
//    coarse but correct result instead of hanging the tab.
import { build } from "esbuild";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const dir = mkdtempSync(join(tmpdir(), "tc-diff-"));
const out = join(dir, "diff.mjs");
await build({ entryPoints: [join(here, "../src/diff.ts")], outfile: out, format: "esm", logLevel: "warning" });
const { diffText, diffRanges, diffStats } = await import(pathToFileURL(out).href);
rmSync(dir, { recursive: true, force: true });

const TOKEN = /\s+|[\p{L}\p{N}\p{M}]+(?:['\u2019-][\p{L}\p{N}\p{M}]+)*|[^\s]/gu;
const toks = (s) => s.match(TOKEN) || [];
function lcsLen(a, b) {
  const dp = Array.from({ length: a.length + 1 }, () => new Array(b.length + 1).fill(0));
  for (let i = 1; i <= a.length; i++)
    for (let j = 1; j <= b.length; j++)
      dp[i][j] = a[i - 1] === b[j - 1] ? dp[i - 1][j - 1] + 1 : Math.max(dp[i - 1][j], dp[i][j - 1]);
  return dp[a.length][b.length];
}
let seed = 12345;
const rand = (n) => ((seed = (seed * 1103515245 + 12345) & 0x7fffffff), seed % n);
const vocab = [".", ",", "don't", "x-ray", "é", "a", "b", "the", "door", " ", "  ", "\n", "\n\n", "🦊", "Straße", "\r\n"];
const gen = (n) => Array.from({ length: n }, () => vocab[rand(vocab.length)]).join("");

let failures = 0;
const fail = (msg) => { failures++; if (failures < 5) console.error("FAIL:", msg); };
for (let t = 0; t < 3000; t++) {
  const a = gen(rand(40));
  const b = rand(3) === 0 ? gen(rand(40)) : [...a].map((c) => (rand(8) === 0 ? vocab[rand(vocab.length)] : c)).join("");
  const segs = diffText(a, b);
  const left = segs.filter((s) => s.op !== "insert").map((s) => s.text).join("");
  const right = segs.filter((s) => s.op !== "delete").map((s) => s.text).join("");
  const kept = segs.filter((s) => s.op === "equal").reduce((n, s) => n + toks(s.text).length, 0);
  if (left !== a || right !== b) fail(`does not rebuild ${JSON.stringify([a, b])}`);
  else if (kept !== lcsLen(toks(a), toks(b))) fail(`not minimal for ${JSON.stringify([a, b])}`);
  for (const { from, to } of diffRanges(a, b)) if (from < 0 || to > b.length || from >= to) fail("bad range");
}

const words = Array.from({ length: 60000 }, (_, i) => "w" + (i % 997) + (i % 7 === 0 ? ".\n\n" : " ")).join("");
let edited = words.replace("w5 ", "changed ").replace("w900 w901", "inserted text here w900 w901");
edited = edited.slice(0, 200000) + " middle insertion " + edited.slice(200000);
let t0 = Date.now();
const stats = diffStats(diffText(words, edited));
const fast = Date.now() - t0;
if (fast > 1000) fail(`60,000 words with 3 edits took ${fast} ms`);
if (stats.added !== 6 || stats.removed !== 1) fail(`unexpected stats ${JSON.stringify(stats)}`);

const other = Array.from({ length: 60000 }, (_, i) => "x" + (i % 991) + " ").join("");
t0 = Date.now();
const coarse = diffText(words, other, 1000);
const bounded = Date.now() - t0;
if (bounded > 3000) fail(`unrelated texts took ${bounded} ms despite a 1000 ms deadline`);
if (coarse.filter((s) => s.op !== "insert").map((s) => s.text).join("") !== words) fail("coarse diff lost text");

console.log(`diff: 3000 random cases, 60k words in ${fast} ms, unrelated texts stopped at ${bounded} ms`);
if (failures) {
  console.error(`${failures} failure(s)`);
  process.exit(1);
}
