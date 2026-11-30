// Exercise v0.2.0 ShortcutManager overlay, Details, and B-release focus safety.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(require.resolve("../src/utils/shortcutManager.ts"), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});

let pressed = [];
async function call(route) {
  if (route === "get_settings") return { hotkey_trigger: "L4" };
  if (route === "get_hidraw_button_state") return { success: true, buttons: pressed };
  return {};
}

const api = {};
vm.runInNewContext(outputText, {
  exports: api,
  require: name => {
    assert.equal(name, "@decky/api");
    return { call };
  },
  setInterval,
  clearInterval,
  setTimeout,
  clearTimeout,
  Date,
});

async function main() {
  const sm = api.shortcutManager;
  const actions = [];
  const unsub = sm.onAction(a => actions.push(a));

  // Bring overlay up with sample result
  sm.updateState({
    visible: true,
    loading: false,
    result: { raw_text: "学校に行った。", words: [], image_path: "", timestamp: "t" },
    error: null,
  });

  // Prime hidraw poll with no buttons pressed
  pressed = [];
  await sm.pollButtons();

  // A saves, X toggles Details (must not save)
  pressed = ["A"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["save_word"]);

  pressed = ["X"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, true);
  assert.deepEqual(actions.splice(0), ["toggle_details"]);

  // Inside Details, Up/Down browse senses while Left/Right stay disabled
  pressed = ["DPAD_DOWN"];
  await sm.pollButtons();
  pressed = ["DPAD_RIGHT"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["next_entry"]);

  // B press-down holds until release; release returns from Details without dismissing overlay
  pressed = ["B"];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, true);
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  assert.equal(sm.shouldIgnoreModalCancel(), true);
  assert.deepEqual(actions.splice(0), ["back"]);

  // B press-down on main overlay stays open while B is held, then dismisses on release
  pressed = ["B"];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, true);
  await sm.requestDismissAfterRelease();
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, false);

  unsub();
  sm.stop();
  console.log("ShortcutManager v0.2.0 controller tests passed.");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
