// Exercise ShortcutManager focus, button releases and shortcut changes.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const ts = require("typescript");

const source = fs.readFileSync(require.resolve("../src/utils/shortcutManager.ts"), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});

let pressed = [];
let evdevFallback = false;
let hidrawSuccess = true;
const Router = {};
const capturedApps = [];
let captureOverride = null;
let hidrawOverride = null;
async function call(route, region, appId) {
  if (route === "capture_and_analyze") {
    capturedApps.push(appId);
    if (captureOverride) return captureOverride();
    return {
      raw_text: "漢",
      words: [
        {
          word: { surface: "漢", reading: "かん", lemma: "漢", pos: "noun" },
          lookup: {
            query: "漢",
            entries: [
              {
                kanji: ["漢"],
                kana: ["かん"],
                senses: [{ glosses: ["a"], pos: [] }, { glosses: ["b"], pos: [] }, { glosses: ["c"], pos: [] }],
                id: 1,
              },
            ],
            kanji: [{ character: "漢", meanings: ["China"], on_readings: ["カン"], kun_readings: [] }],
          },
          skipped: false,
        },
      ],
      image_path: "",
      timestamp: `t-${capturedApps.length}`,
    };
  }
  if (route === "get_settings") return { hotkey_trigger: "L4" };
  if (route === "get_hidraw_button_state") {
    if (hidrawOverride) return hidrawOverride();
    return hidrawSuccess
      ? { success: true, buttons: pressed, evdev_fallback: evdevFallback }
      : { success: false, buttons: [] };
  }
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
const moduleCache = new Map();
function loadRelativeTs(name) {
  if (moduleCache.has(name)) return moduleCache.get(name);
  const src = fs.readFileSync(require.resolve(`../src/utils/${name}.ts`), "utf8");
  const { outputText: modText } = ts.transpileModule(src, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
  });
  const mod = {};
  moduleCache.set(name, mod);
  new Function("exports", "require", modText)(mod, require);
  return mod;
}
new Function("exports", "require", "setInterval", "clearInterval", "setTimeout", "clearTimeout", "Date", outputText)(
  api,
  name => {
    if (name === "@decky/ui") return { Router };
    if (name === "./overlayNav") return loadRelativeTs("overlayNav");
    if (name === "./touchInteraction") return loadRelativeTs("touchInteraction");
    assert.equal(name, "@decky/api");
    return { call };
  },
  setInterval,
  clearInterval,
  fakeSetTimeout,
  fakeClearTimeout,
  Date
);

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

  // Inside Details, Up/Down browse entries, Left/Right switch tabs, and L1/R1 step defined words.
  pressed = ["DPAD_DOWN"];
  await sm.pollButtons();
  pressed = ["DPAD_RIGHT"];
  await sm.pollButtons();
  pressed = ["DPAD_LEFT"];
  await sm.pollButtons();
  pressed = ["R1"];
  await sm.pollButtons();
  pressed = ["L1"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["next_entry", "next_tab", "prev_tab", "next_defined", "prev_defined"]);

  // setDetailsTab persists across Compact <-> Details round-trips and keeps per-tab scroll positions.
  sm.recordScrollTop("details", 150, "senses");
  sm.setDetailsTab("kanji");
  assert.equal(sm.getState().session.detailsTab, "kanji");
  assert.equal(sm.getState().session.detailsScrollByTab.senses, 150);
  assert.equal(sm.getState().session.detailsScrollByTab.kanji, 0);
  sm.setDetailsOpen(false);
  sm.setDetailsOpen(true);
  assert.equal(sm.getState().session.detailsTab, "kanji");

  // Regression: DPAD_LEFT/RIGHT repeat must NOT rapidly flip tabs in evdevFallback or hidraw inside Details.
  evdevFallback = true;
  pressed = [];
  await sm.pollButtons();
  sm.handleModalButton("DPAD_RIGHT", false);
  sm.handleModalButton("DPAD_RIGHT", true);
  sm.handleModalButton("DPAD_LEFT", true);
  assert.deepEqual(actions.splice(0), ["next_tab"]);
  evdevFallback = false;
  await sm.pollButtons();
  const realNowTab = Date.now;
  let fakeNowTab = 5000;
  Date.now = () => fakeNowTab;
  pressed = ["DPAD_RIGHT"];
  await sm.pollButtons();
  fakeNowTab += 500;
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  Date.now = realNowTab;
  assert.deepEqual(actions.splice(0), ["next_tab"]);

  // B press-down holds until release; release returns from Details without dismissing overlay
  pressed = ["B"];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, true);
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  assert.deepEqual(actions.splice(0), ["back"]);

  // Regression: B press started in Details that is closed via hidraw BEFORE
  // Steam delivers onButtonUp(CANCEL) must NOT dismiss the overlay.
  sm.setDetailsOpen(true);
  sm.handleModalCancelDown();
  pressed = ["B"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  sm.handleModalCancelUp();
  assert.equal(sm.getState().visible, true);
  assert.deepEqual(actions.splice(0), ["back"]);

  // Regression: clicking Back while physically holding B marks the hold consumed
  // so lifting B cannot dismiss the compact overlay.
  sm.setDetailsOpen(true);
  pressed = ["B"];
  await sm.pollButtons();
  sm.closeDetails();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, true);
  assert.deepEqual(actions.splice(0), ["back"]);

  // Regression: immediate second B tap after exiting Details closes the overlay
  // with no artificial 300 ms lockout window, while a bare duplicate ModalRoot
  // onCancel from the first B release does not dismiss Compact.
  sm.setDetailsOpen(true);
  pressed = ["B"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  pressed = ["B"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, false);
  actions.splice(0);

  // Regression: hidraw dropping while B is held must not wedge controller input.
  sm.updateState({
    visible: true,
    loading: false,
    detailsOpen: true,
    result: { raw_text: "学校に行った。", words: [], image_path: "", timestamp: "t" },
    error: null,
  });
  pressed = ["B"];
  await sm.pollButtons();
  hidrawSuccess = false;
  await sm.pollButtons();
  hidrawSuccess = true;
  evdevFallback = true;
  pressed = [];
  await sm.pollButtons();
  sm.handleModalButton("DPAD_DOWN");
  evdevFallback = false;
  await sm.requestDismissAfterRelease();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  assert.deepEqual(actions.splice(0), ["next_entry", "back"]);

  // Regression: stale sessionId/resultRev writes are rejected (no cross-capture leak).
  const activeSession = sm.getState().session;
  assert.equal(sm.markSaved(activeSession.id - 1, 0, "0/-1/0/0"), false);
  assert.equal(sm.markSaved(activeSession.id, activeSession.resultRev + 1, "0/-1/0/0"), false);
  assert.equal(sm.cacheExplanation(activeSession.id, activeSession.resultRev + 1, 0, "word", { explained: true, text: "x", source: "slm" }), false);
  assert.deepEqual(sm.getState().session.savedKeys, []);
  assert.deepEqual(sm.getState().session.explanations, {});
  assert.equal(sm.markSaved(activeSession.id, activeSession.resultRev, "0/-1/0/0"), true);
  assert.deepEqual(sm.getState().session.savedKeys, ["0/-1/0/0"]);

  // Regression: DPAD_DOWN holds repeat inside Details for long sense lists.
  const realNow = Date.now;
  let fakeNow = 10000;
  Date.now = () => fakeNow;
  sm.updateState({
    visible: true,
    loading: false,
    detailsOpen: true,
    result: { raw_text: "学校に行った。", words: [], image_path: "", timestamp: "t" },
    error: null,
  });
  pressed = ["DPAD_DOWN"];
  await sm.pollButtons();
  fakeNow += 350;
  await sm.pollButtons();
  fakeNow += 130;
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  Date.now = realNow;
  assert.deepEqual(actions.splice(0), ["next_entry", "next_entry", "next_entry"]);

  // Regression: hidraw B cancels while capture is still loading.
  sm.updateState({ visible: true, loading: true, detailsOpen: false });
  pressed = ["B"];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, true);
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, false);
  assert.equal(sm.getState().loading, false);

  // Bring overlay back to verify dismiss-after-release on compact overlay.
  sm.updateState({
    visible: true,
    loading: false,
    detailsOpen: false,
    result: { raw_text: "学校に行った。", words: [], image_path: "", timestamp: "t" },
    error: null,
  });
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

  // Capture history ring: L2/R2 step across captures, preserving per-capture state,
  // updateResult replaces in place, failed capture preserves prior history, and game switch clears.
  actions.splice(0);
  Router.MainRunningApp = { appid: 500 };
  const cap1 = sm.triggerCapture();
  runCaptureDelay();
  await cap1;
  const s1Id = sm.getState().session.id;
  sm.selectSense(0, 2);
  sm.markSaved(s1Id, 0, "0/-1/0/2");
  sm.setDetailsTab("kanji");

  const cap2 = sm.triggerCapture();
  runCaptureDelay();
  await cap2;
  assert.equal(sm.getState().historyCount, 2);
  assert.equal(sm.getState().historyIndex, 1);
  const s2Id = sm.getState().session.id;

  // In-place OCR hint flip updates active slot without duplicating history.
  sm.updateResult({ raw_text: "flipped", words: [], image_path: "", timestamp: "t-flip" });
  assert.equal(sm.getState().historyCount, 2);
  assert.equal(sm.getState().session.id, s2Id);
  assert.equal(sm.getState().session.resultRev, 1);

  // Failed capture preserves prior history; L2 restores latest valid session even if user was viewing index 0.
  sm.stepHistory(-1);
  assert.equal(sm.getState().historyIndex, 0);
  captureOverride = () => ({ error: "No text detected" });
  const failedCap = sm.triggerCapture();
  runCaptureDelay();
  await failedCap;
  captureOverride = null;
  assert.equal(sm.getState().error, "No text detected");
  assert.equal(sm.getState().historyCount, 2);
  pressed = [];
  await sm.pollButtons();
  // R2 is ignored on error cards; L2 restores latest valid capture (s2Id).
  pressed = ["R2"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  pressed = ["L2"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["prev_capture"]);
  sm.stepHistory(-1);
  assert.equal(sm.getState().error, null);
  assert.equal(sm.getState().session.id, s2Id);
  assert.equal(sm.getState().historyIndex, 1);

  // R2 at tail is suppressed (does not swallow simultaneous input); L2 -> R2 via pollButtons works.
  pressed = [];
  await sm.pollButtons();
  pressed = ["R2"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), []);
  pressed = [];
  await sm.pollButtons();
  pressed = ["L2"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["prev_capture"]);
  sm.stepHistory(-1);
  assert.equal(sm.getState().session.id, s1Id);
  assert.equal(sm.getState().session.senseByWord[0], 2);
  assert.deepEqual(sm.getState().session.savedKeys, ["0/-1/0/2"]);
  assert.equal(sm.getState().session.detailsTab, "kanji");

  // Clamping at oldest entry does not wrap; L2 at index 0 is suppressed; R2 via pollButtons returns forward.
  pressed = ["L2"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), []);
  pressed = [];
  await sm.pollButtons();
  pressed = ["R2"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["next_capture"]);
  sm.stepHistory(1);
  assert.equal(sm.getState().session.id, s2Id);

  // evdevFallback suppresses L2/R2 repeats while allowing single presses.
  evdevFallback = true;
  pressed = [];
  await sm.pollButtons();
  sm.handleModalButton("L2", false);
  sm.handleModalButton("L2", true);
  assert.deepEqual(actions.splice(0), ["prev_capture"]);
  evdevFallback = false;
  await sm.pollButtons();

  // B stays sacred (never steps history — dismisses directly from compact).
  pressed = [];
  await sm.pollButtons();
  pressed = ["B"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().visible, false);
  assert.equal(sm.getState().historyCount, 2);

  // Delayed synthetic ModalRoot onCancel right after B closes Details must NOT dismiss Compact.
  const capGuard = sm.triggerCapture();
  runCaptureDelay();
  await capGuard;
  sm.setDetailsOpen(true);
  pressed = [];
  await sm.pollButtons();
  pressed = ["B"];
  await sm.pollButtons();
  pressed = [];
  await sm.pollButtons();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  await sm.requestDismissAfterRelease();
  assert.equal(sm.getState().visible, true, "delayed onCancel after Details close must not dismiss Compact");

  // A fresh deliberate B press immediately after closing Details must still dismiss Compact.
  sm.handleModalCancelDown();
  sm.handleModalCancelUp();
  assert.equal(sm.getState().visible, false);

  // Quick Access Menu open must pause overlay hidraw navigation and resync buttons on close.
  const capQam = sm.triggerCapture();
  runCaptureDelay();
  await capQam;
  actions.splice(0);
  pressed = [];
  await sm.pollButtons();
  sm.setQuickAccessVisible(true);
  pressed = ["A", "DPAD_UP"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), []);
  assert.equal(sm.getState().visible, true);
  sm.setQuickAccessVisible(false);
  // First poll after closing QAM seeds prevButtons without firing held A/DPAD_UP.
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), []);
  pressed = [];
  await sm.pollButtons();
  pressed = ["DPAD_RIGHT"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), ["next_word"]);
  sm.dismiss();

  // Touch mode defers layout change while a finger is active, pauses auto-dismiss
  // independently of explain busy state, preserves session state, and switches back on controller input.
  captureOverride = () => ({
    raw_text: "学校の",
    words: [
      { word: { surface: "学校", reading: "がっこう", lemma: "学校", pos: "noun" }, lookup: { query: "学校", entries: [{ kanji: ["学校"], kana: ["がっこう"], senses: [{ glosses: ["school"], pos: [] }], id: 1 }], kanji: [] }, skipped: false },
      { word: { surface: "の", reading: "の", lemma: "の", pos: "particle" }, lookup: null, skipped: true, grammar: { summary: "の — particle", steps: [], notes: [] } },
    ],
    image_path: "",
    timestamp: "t-touch",
  });
  const capTouch = sm.triggerCapture();
  runCaptureDelay();
  await capTouch;
  captureOverride = null;
  actions.splice(0);
  assert.equal(sm.getState().inputMode, "controller");
  sm.openWordDetailsTab(1, "grammar");
  assert.equal(sm.getState().detailsOpen, true);
  assert.equal(sm.getState().session.wordIdx, 1);
  assert.equal(sm.getState().session.detailsTab, "grammar");
  sm.setTouchActive(true);
  sm.setInputMode("touch");
  assert.equal(sm.getState().inputMode, "controller");
  sm.setTouchActive(false);
  assert.equal(sm.getState().inputMode, "touch");
  assert.equal(sm.getState().session.wordIdx, 1);
  assert.equal(sm.getState().session.detailsTab, "grammar");
  sm.setAutoDismissPaused(true);
  sm.setTouchActive(true);
  sm.setAutoDismissPaused(false);
  assert.equal(sm.autoDismissTimer, null, "auto-dismiss must stay paused while a finger remains down");
  sm.setTouchActive(false);
  pressed = [];
  await sm.pollButtons();
  pressed = ["DPAD_RIGHT"];
  await sm.pollButtons();
  assert.equal(sm.getState().inputMode, "controller");
  assert.equal(sm.getState().session.wordIdx, 1);
  assert.equal(sm.getState().session.detailsTab, "grammar");
  sm.dismiss();

  // F1 regression: SteamUIStore MenuStore side-menu visibility blocks polling,
  // modal cancel, and requestDismissAfterRelease even when quickAccessVisible prop is false.
  const capMenu = sm.triggerCapture();
  runCaptureDelay();
  await capMenu;
  sm.setDetailsOpen(true);
  actions.splice(0);
  pressed = [];
  await sm.pollButtons();
  globalThis.SteamUIStore = {
    ActiveWindowInstance: { MenuStore: { IsAnySideMenuVisible: () => true } },
  };
  pressed = ["A", "DPAD_RIGHT", "B"];
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), []);
  await sm.requestDismissAfterRelease();
  assert.equal(sm.getState().detailsOpen, true, "side menu must block requestDismissAfterRelease");
  assert.equal(sm.getState().visible, true);
  sm.handleModalCancelDown();
  sm.handleModalCancelUp();
  assert.equal(sm.getState().detailsOpen, true);
  delete globalThis.SteamUIStore;
  // First poll after side menu closes resyncs buttons without leaking held presses.
  await sm.pollButtons();
  assert.deepEqual(actions.splice(0), []);
  sm.dismiss();

  // F2 regression: pending async requestDismissAfterRelease started during a B press
  // must be invalidated when handleModalCancelUp already consumed that B press.
  const capRace = sm.triggerCapture();
  runCaptureDelay();
  await capRace;
  sm.setDetailsOpen(true);
  pressed = [];
  await sm.pollButtons();
  let resolveHeldRead;
  hidrawOverride = () => {
    if (resolveHeldRead === undefined) {
      return new Promise((resolve) => { resolveHeldRead = resolve; });
    }
    return { success: hidrawSuccess, buttons: pressed, evdev_fallback: evdevFallback };
  };
  sm.handleModalCancelDown();
  const pendingCancel = sm.requestDismissAfterRelease();
  sm.handleModalCancelUp();
  assert.equal(sm.getState().detailsOpen, false);
  assert.equal(sm.getState().visible, true);
  resolveHeldRead({ success: true, buttons: [] });
  await pendingCancel;
  hidrawOverride = null;
  assert.equal(sm.getState().visible, true, "stale pending cancel read must not close Compact");
  // Deliberate immediate second B still dismisses right away.
  sm.handleModalCancelDown();
  sm.handleModalCancelUp();
  assert.equal(sm.getState().visible, false);

  // Switching games clears prior game's history immediately even when the new capture fails.
  Router.MainRunningApp = { appid: 600 };
  captureOverride = () => { throw new Error("boom"); };
  const capOtherFail = sm.triggerCapture();
  assert.equal(sm.getState().historyCount, 0);
  runCaptureDelay();
  await capOtherFail;
  captureOverride = null;
  assert.equal(sm.getState().historyCount, 0);
  assert.equal(sm.getState().error, "Error: boom");

  const capOtherGame = sm.triggerCapture();
  runCaptureDelay();
  await capOtherGame;
  assert.equal(sm.getState().historyCount, 1);

  // A new capture must expose its prior dialogue before any navigation.
  const previousLine = sm.getState().session.result.raw_text;
  captureOverride = () => ({ raw_text: "次の行", words: [], image_path: "", timestamp: "next" });
  const nextCapture = sm.triggerCapture();
  runCaptureDelay();
  await nextCapture;
  captureOverride = null;
  assert.deepEqual(sm.getState().session.priorDialogue, [previousLine]);
  sm.stepHistory(-1);
  assert.deepEqual(sm.getState().session.priorDialogue, []);
  sm.stepHistory(1);
  assert.deepEqual(sm.getState().session.priorDialogue, [previousLine]);

  unsub();
  sm.stop();
  console.log("ShortcutManager controller tests passed.");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
