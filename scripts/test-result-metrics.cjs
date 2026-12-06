const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');
const source = fs.readFileSync(path.join(__dirname, '../apps/desktop/src/result-metrics.ts'), 'utf8');
const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
const mod = { exports: {} };
new Function('module', 'exports', code)(mod, mod.exports);
const { metricTone } = mod.exports;
// Equal values must stay green; rounding the displayed percentages must not affect the verdict.
for (const [error, threshold, expected] of [
  [.13,.12,'above'], [.12,.12,'within'], [.11,.12,'within'],
  [.12000001,.12,'above'], [0,0,'within'], [1,1,'within'], [1,0,'above'],
]) assert.equal(metricTone({ error_rate: error, cp99_p0: threshold }), expected);
// Incomplete/invalid results must never be shown as a green success.
for (const metrics of [null, undefined, {}, {error_rate:0}, {cp99_p0:.12},
  {error_rate:NaN,cp99_p0:.12}, {error_rate:0,cp99_p0:Infinity},
  {error_rate:-.1,cp99_p0:.12}, {error_rate:1.1,cp99_p0:.12}]) {
  assert.equal(metricTone(metrics), 'neutral');
}
console.log('PASS: error-rate threshold colours, equality, full precision and missing results');
