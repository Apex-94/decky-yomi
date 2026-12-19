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
let evdevFallback = false;
const Router = {};
const capturedApps = [];
async function call(route, region, appId) {
  if (route === "capture_and_analyze") capturedApps.push(appId);
  if (route === "get_settings") return { hotkey_trigger: "L4" };
  if (route === "get_hidraw_button_state") return { success: true, buttons: pressed, evdev_fallback: evdevFallback };
  return {};
}

let nextTimerId = 1;
const scheduledTimers = new Map();
function fakeSetTimeout(fn, ms) {
  const id = nextTimerId++;
  scheduledTimers.set(id, { fn, ms });
  return id;
}
function fakeClearTimeout(id) {
  scheduledTimers.delete(id);
}

const api = {};
vm.runInNewContext(outputText, {
  exports: api,
  require: name => {
    if (name === "@decky/ui") return { Router };
    assert.equal(name, "@decky/api");
    return { call };
  },
  setInterval,
  clearInterval,
  setTimeout: fakeSetTimeout,
  clearTimeout: fakeClearTimeout,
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

  pressed = ["A"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), [], "No controller action before Steam mounts the modal");
  pressed = [];

  // Steam can stop feeding the game-facing pad once a native modal owns input.
  sm.setModalMounted(true);
  evdevFallback = true;
  await sm.pollButtons();
  sm.handleModalButton("DPAD_RIGHT");
  sm.handleModalButton("L1");
  pressed = ["L1"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["next_word", "prev_defined"]);
  evdevFallback = false;
  pressed = ["R1"];
  await sm.pollButtons();
  sm.handleModalButton("R1");
  assert.deepEqual(actions.splice(0), ["next_defined"]);
  pressed = [];
  await sm.pollButtons();

  // Re-reading removes the overlay for a screenshot only after Y is up.
  pressed = ["Y"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), []);
  pressed = [];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["recapture"]);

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

  // Auto-dismiss timer behavior: compact (30s), Details (120s), pause/resume, and interaction reset
  scheduledTimers.clear();
  sm.updateState({
    visible: true,
    loading: false,
    detailsOpen: false,
    result: { raw_text: "学校に行った。", words: [], image_path: "", timestamp: "t" },
    error: null,
  });
  sm.resetAutoDismiss();
  assert.equal(scheduledTimers.size, 1);
  let [timerEntry] = [...scheduledTimers.values()];
  assert.equal(timerEntry.ms, 30000);

  // Opening Details switches auto-dismiss timeout to 120s
  sm.setDetailsOpen(true);
  assert.equal(scheduledTimers.size, 1);
  [timerEntry] = [...scheduledTimers.values()];
  assert.equal(timerEntry.ms, 120000);

  // Non-action controller button inside Details still resets auto-dismiss timer
  const prevTimerId = [...scheduledTimers.keys()][0];
  pressed = ["DPAD_RIGHT"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(scheduledTimers.size, 1);
  assert.notEqual([...scheduledTimers.keys()][0], prevTimerId);

  // Pausing auto-dismiss (e.g. AI explain in progress) clears timer, resuming restarts 120s timer
  sm.setAutoDismissPaused(true);
  assert.equal(scheduledTimers.size, 0);
  sm.setAutoDismissPaused(false);
  assert.equal(scheduledTimers.size, 1);
  [timerEntry] = [...scheduledTimers.values()];
  assert.equal(timerEntry.ms, 120000);

  // Closing Details reverts timeout back to 30s
  sm.setDetailsOpen(false);
  assert.equal(scheduledTimers.size, 1);
  [timerEntry] = [...scheduledTimers.values()];
  assert.equal(timerEntry.ms, 30000);

  // Firing the scheduled auto-dismiss timer dismisses the overlay
  timerEntry.fn();
  assert.equal(sm.getState().visible, false);

  // An overlay can stay mounted across game switches and returning to Steam.
  for (const appid of [42, 73, undefined]) {
    Router.MainRunningApp = appid ? { appid } : undefined;
    const capture = sm.triggerCapture();
    const [id, delay] = [...scheduledTimers].find(([, timer]) => timer.ms === 90);
    scheduledTimers.delete(id);
    delay.fn();
    await capture;
  }
  assert.deepEqual(capturedApps, ["42", "73", ""]);

  // Hold-to-close must retain focus through release, including after a binding change.
  sm.setTrigger("select");
  pressed = ["SELECT"];
  await sm.pollButtons();
  sm.holdStartTime -= 500;
  sm.setTrigger("R4");
  pressed = ["R4"];
  await sm.pollButtons();
  assert.equal(sm.isTriggered, false);
  sm.holdStartTime -= 500;
  await sm.pollButtons();
  assert.equal(sm.isTriggered, true);
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, false);

  // A late OCR result cannot reopen a closed modal.
  const capture = sm.triggerCapture();
  const delay = [...scheduledTimers.values()].find(timer => timer.ms === 90);
  delay.fn();
  await Promise.resolve();
  sm.dismiss();
  await capture;
  assert.equal(sm.getState().visible, false);

  unsub();
  sm.stop();
  console.log("ShortcutManager v0.2.0 controller tests passed.");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
