const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(require.resolve("../src/utils/ocrHints.ts"), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});
const api = {};
async function call(method, text, path, chars, correct) {
  assert.equal(method, "analyze_text");
  assert.equal(correct, false);
  return { raw_text: text, image_path: path };
}
vm.runInNewContext(outputText, { exports: api, require: () => ({ call }) });

(async () => {
  const hint = { start: 2, end: 3, original: "か", replacement: "が" };
  const result = { raw_text: "🌸花か咲いた", ocr_speaker: "春", soft_hints: [hint] };
  const changed = await api.flipOcrHint(result, hint);
  assert.equal(changed.raw_text, "🌸花が咲いた");
  assert.equal(changed.ocr_speaker, result.ocr_speaker);
  assert.equal(await api.flipOcrHint(changed, hint), undefined);
  const undone = await api.flipOcrHint(changed, changed.soft_hints[0]);
  assert.equal(undone.raw_text, result.raw_text);
  console.log("OCR hint tests passed.");
})().catch(error => { console.error(error); process.exitCode = 1; });
