const assert = require("node:assert/strict");
const fs = require("node:fs");
const ts = require("typescript");

function loadTs(relPath) {
  const source = fs.readFileSync(require.resolve(relPath), "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  });
  const mod = {};
  new Function("exports", "require", outputText)(mod, require);
  return mod;
}

const ti = loadTs("../src/utils/touchInteraction.ts");

assert.equal(ti.exceedsTapThreshold(10, 10, 22, 10), false);
assert.equal(ti.exceedsTapThreshold(10, 10, 29, 10), true);
assert.equal(ti.exceedsTapThreshold(10, 10, 10, 29), true);

assert.equal(ti.shouldActivateOnPointerUp({ moved: false, pointerType: "touch" }), true);
assert.equal(ti.shouldActivateOnPointerUp({ moved: false, pointerType: "pen" }), true);
assert.equal(ti.shouldActivateOnPointerUp({ moved: false, pointerType: "" }), true);
assert.equal(ti.shouldActivateOnPointerUp({ moved: false, pointerType: "mouse", button: 0 }), true);
assert.equal(ti.shouldActivateOnPointerUp({ moved: false, pointerType: "mouse", button: 2 }), false);
assert.equal(ti.shouldActivateOnPointerUp({ moved: true, pointerType: "touch" }), false);

assert.equal(ti.isDuplicateTargetClick(null, "word:1", 1000), false);
assert.equal(ti.isDuplicateTargetClick({ key: "word:1", at: 1000 }, "word:1", 1100), true);
assert.equal(ti.isDuplicateTargetClick({ key: "word:1", at: 1000 }, "word:2", 1100), false);
assert.equal(ti.isDuplicateTargetClick({ key: "word:1", at: 1000 }, "word:1", 1500), false);

console.log("Touch interaction tests passed.");
