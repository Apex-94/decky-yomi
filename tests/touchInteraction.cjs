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

// Word tap interaction matrix.
assert.equal(
  ti.resolveWordTapAction({ tappedIdx: -1, selectedIdx: 0, detailsOpen: false, isParticle: false }),
  "noop"
);
assert.equal(
  ti.resolveWordTapAction({ tappedIdx: 2, selectedIdx: 1, detailsOpen: false, isParticle: false }),
  "select"
);
assert.equal(
  ti.resolveWordTapAction({ tappedIdx: 1, selectedIdx: 1, detailsOpen: false, isParticle: false }),
  "open_details"
);
assert.equal(
  ti.resolveWordTapAction({ tappedIdx: 2, selectedIdx: 1, detailsOpen: true, isParticle: false }),
  "select"
);
assert.equal(
  ti.resolveWordTapAction({ tappedIdx: 1, selectedIdx: 1, detailsOpen: true, isParticle: false }),
  "select"
);
assert.equal(
  ti.resolveWordTapAction({ tappedIdx: 3, selectedIdx: 1, detailsOpen: false, isParticle: true }),
  "open_grammar"
);
assert.equal(
  ti.resolveWordTapAction({ tappedIdx: 3, selectedIdx: 1, detailsOpen: true, isParticle: true }),
  "open_grammar"
);

// Movement threshold cancels taps during scrolling.
assert.equal(ti.exceedsTapThreshold(10, 10, 15, 16), false);
assert.equal(ti.exceedsTapThreshold(10, 10, 22, 10), true);
assert.equal(ti.exceedsTapThreshold(10, 10, 10, 21), true);

// Horizontal swipe classification requires minimum distance and clear horizontal bias.
assert.equal(ti.classifySwipeGesture(-80, 10), "left");
assert.equal(ti.classifySwipeGesture(80, -15), "right");
assert.equal(ti.classifySwipeGesture(-40, 0), "none");
assert.equal(ti.classifySwipeGesture(70, 60), "none");

// Synthetic click deduplication after touch events.
assert.equal(ti.isDuplicateSyntheticClick(0, 1000), false);
assert.equal(ti.isDuplicateSyntheticClick(1000, 1200), true);
assert.equal(ti.isDuplicateSyntheticClick(1000, 1500), false);

// Input mode switches defer while a finger remains active on screen.
assert.deepEqual(ti.resolveInputModeTransition("controller", "touch", true), {
  next: "controller",
  pending: "touch",
});
assert.deepEqual(ti.resolveInputModeTransition("controller", "touch", false), {
  next: "touch",
  pending: null,
});
assert.deepEqual(ti.resolveInputModeTransition("touch", "touch", true), {
  next: "touch",
  pending: null,
});

console.log("Touch interaction tests passed.");
