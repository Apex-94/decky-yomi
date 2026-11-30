// Verify surface readings for kanji vs redundant kana-only words.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(require.resolve("../src/utils/readings.ts"), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});
const api = {};
vm.runInNewContext(outputText, { exports: api });

assert.equal(api.surfaceReading({ surface: "行った", reading: "イッタ", lemma: "行く", pos: "動詞" }), "いった");
assert.equal(api.surfaceReading({ surface: "学校", reading: "ガッコウ", lemma: "学校", pos: "名詞" }), "がっこう");
assert.equal(api.surfaceReading({ surface: "それ", reading: "ソレ", lemma: "それ", pos: "代名詞" }), "");
console.log("Surface readings tests passed.");
