// Exercise ShortcutManager focus, button releases and shortcut changes.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");

const source = fs.readFileSync(require.resolve("../src/utils/shortcutManager.ts"), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});

let pressed = [];
let sample = {};
let evdevFallback = false;
const Router = {};
const capturedApps = [];
async function call(route, region, appId) {
  if (route === "capture_and_analyze") capturedApps.push(appId);
  if (route === "get_settings") return { hotkey_trigger: "L4" };
  if (route === "get_hidraw_button_state") return { success: true, buttons: pressed, ...sample, evdev_fallback: evdevFallback };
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

function runCaptureDelay() {
  const entry = [...scheduledTimers].find(([, timer]) => timer.ms === 90);
  assert.ok(entry, "Expected a pending screen capture");
  const [id, timer] = entry;
  scheduledTimers.delete(id);
  timer.fn();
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

  // Regression: if hidraw sees B down before ModalRoot onButtonUp closes Details,
  // the subsequent B release must not dismiss the whole overlay.
  pressed = ["X"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, true);
  sm.beginModalCancel();
  actions.splice(0);
  pressed = ["B"];
  await sm.pollButtons(); // tracks the held button
  await sm.requestDismissAfterRelease(); // ModalRoot onButtonUp closes Details
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons(); // stale B release must be ignored
  assert.equal(sm.getState().visible, true, "Closing Details via ModalRoot must not let a stale release dismiss overlay");
  actions.splice(0);

  // Regression: fast B tap (<80ms) while Details is open closes Details via ModalRoot
  // before pollButtons() samples the tap. The delayed poll seeing ["B"] then [] must
  // not dismiss the entire overlay.
  pressed = ["X"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, true);
  sm.beginModalCancel();
  await sm.requestDismissAfterRelease(); // fast B up closes Details before poll sees B
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  pressed = ["B"];
  await sm.pollButtons(); // delayed poll receives the already-consumed B tap
  pressed = [];
  await sm.pollButtons(); // subsequent empty poll must NOT dismiss the overlay
  assert.equal(sm.getState().visible, true, "Fast B tap already consumed by ModalRoot must not dismiss overlay on delayed poll");
  actions.splice(0);

  // B press-down on main overlay stays open while B is held, then dismisses on release
  // The preceding neutral sample separates this fresh press from the consumed tap.
  pressed = ["B"];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, true);
  await sm.requestDismissAfterRelease();
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, false, "A fresh B after a neutral poll must dismiss immediately");

  // Two distinct modal presses can both fit between controller samples.
  sm.updateState({ visible: true, detailsOpen: true });
  sm.beginModalCancel();
  await sm.requestDismissAfterRelease();
  assert.equal(sm.getState().detailsOpen, false);
  await sm.requestDismissAfterRelease(); // duplicate cancel callback with no new down
  assert.equal(sm.getState().visible, true);
  sm.beginModalCancel();
  await sm.requestDismissAfterRelease();
  assert.equal(sm.getState().visible, false, "A new modal down must re-arm Back before the next poll");

  // Two polled press/release cycles also work without any ModalRoot callbacks.
  sm.updateState({ visible: true, detailsOpen: true });
  for (const expectedVisible of [true, false]) {
    pressed = ["B"];
    await sm.pollButtons();
    assert.equal(sm.getState().visible, true);
    pressed = [];
    await sm.pollButtons();
    assert.equal(sm.getState().visible, expectedVisible);
  }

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
    runCaptureDelay();
    await capture;
  }
  assert.deepEqual(capturedApps, ["42", "73", ""]);

  // Hold-to-close must retain focus through release, including after a binding change.
  sm.setTrigger("select");
  await sm.pollButtons(); // Select is up before a new hold.
  pressed = ["SELECT"];
  await sm.pollButtons();
  sm.holdStartTime -= 500;
  sm.setTrigger("R4");
  assert.equal(sm.holdStartTime, null);
  pressed = [];
  await sm.pollButtons();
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

  // Issue #14: neither an old R4 hold nor a Select press in Settings can
  // open the overlay when returning to the game.
  pressed = ["R4"];
  await sm.pollButtons();
  assert.equal(sm.getState().holding, true);
  pressed = [];
  const staleRelease = sm.pollButtons();
  const staleSettings = sm.refreshSettings();
  sm.setSettingsVisible(true);
  assert.equal(sm.getState().holding, false);
  sm.setTrigger("select");
  await sm.pollButtons(); // A release inside Settings must not arm the shortcut.
  pressed = ["SELECT"];
  await sm.pollButtons();
  assert.equal(sm.getState().holding, false);
  sm.setSettingsVisible(false);
  await Promise.all([staleRelease, staleSettings]);
  assert.equal(sm.getState().triggerButton, "select");
  await sm.pollButtons();
  assert.equal(sm.getState().holding, false, "Held Select must be released after returning to the game");
  pressed = ["R4"];
  await sm.pollButtons();
  assert.equal(sm.getState().holding, false);
  pressed = ["SELECT"];
  await sm.pollButtons();
  assert.equal(sm.getState().holding, true, "Fresh Select press must work");
  pressed = [];
  await sm.pollButtons();

  // Entering Settings while a capture is pending must preserve menu focus.
  scheduledTimers.clear();
  const pending = sm.triggerCapture();
  sm.setSettingsVisible(true);
  runCaptureDelay();
  await pending;
  assert.equal(sm.getState().visible, false);
  assert.equal(sm.getState().loading, false);
  sm.setSettingsVisible(false);

  // A late OCR result cannot reopen a closed modal.
  const capture = sm.triggerCapture();
  runCaptureDelay();
  await Promise.resolve();
  sm.dismiss();
  await capture;
  assert.equal(sm.getState().visible, false);

  sm.setSettingsVisible(false);
  sm.setModalMounted(true);
  scheduledTimers.clear();
  const slowCapture = sm.triggerCapture();
  runCaptureDelay();
  await Promise.resolve();
  const badge = [...scheduledTimers.values()].find(timer => timer.ms === 1500);
  assert.ok(badge);
  badge.fn();
  assert.equal(sm.getState().visible, false, "Loading must not open a Steam modal");
  assert.ok(sm.getState().loadingMessage);
  sm.handleModalClosed();
  assert.equal(sm.getState().loading, true, "A closing modal cannot abort a re-read");
  await slowCapture;
  assert.equal(sm.getState().visible, true, "Show the finished result");
  assert.equal(sm.getState().loading, false);

  sm.setTrigger("L4");
  pressed = [];
  sm.updateState({ visible: true, loading: false, result: { words: [] } });
  actions.length = 0;
  sample = { sample_ms: 1000, changes: [] };
  await sm.pollButtons();
  sample = { sample_ms: 1080, changes: [
    { at: 1010, buttons: ["DPAD_RIGHT"] }, { at: 1030, buttons: [] },
    { at: 1040, buttons: ["DPAD_RIGHT"] }, { at: 1060, buttons: [] },
  ] };
  await sm.pollButtons();
  sample.sample_ms = 1160;
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["next_word", "next_word"], "Each short tap fires once");
  sm.dismiss();
  sample = { sample_ms: 1240, changes: [{at: 1180, buttons: ["L4"]}] };
  pressed = ["L4"];
  await sm.pollButtons();
  sample = { sample_ms: 1440, changes: [] };
  await sm.pollButtons();
  sample = { sample_ms: 1640, changes: [{at: 1570, buttons: []}] };
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().loading, true, "390 ms hold between polls must trigger");
  sm.dismiss();
  unsub();
  sm.stop();
  console.log("ShortcutManager controller tests passed.");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
