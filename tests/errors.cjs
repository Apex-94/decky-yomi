// Verify failure classification for overlay and QAM recovery actions.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(require.resolve("../src/utils/errors.ts"), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});
const api = {};
vm.runInNewContext(outputText, { exports: api });

assert.equal(api.classifyAnalysisError("No text detected. Try a smaller region or enter text manually."), "empty_text");
assert.equal(api.classifyAnalysisError("ERROR: OCR engine not loaded"), "missing_engine");
assert.equal(api.classifyAnalysisError("Dictionary not loaded"), "missing_engine");
assert.equal(
  api.classifyAnalysisError("Engine worker stopped; see diagnostics for details", { ocr: false, segmentation: false, dictionary: false }),
  "ocr_failed"
);
assert.equal(
  api.classifyAnalysisError("ERROR: OCR failed: model corrupted", { ocr: true, segmentation: true, dictionary: true }),
  "ocr_failed"
);
assert.equal(
  api.classifyAnalysisError("ERROR: Capture failed: No working screenshot tool found.", { ocr: true, segmentation: true, dictionary: true }),
  "capture_failed"
);
console.log("Error recovery classification tests passed.");
