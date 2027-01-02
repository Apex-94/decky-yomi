// Unit tests for pure Gaming Mode UI/focus/composition models in simulator/ui-model.js.
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");

async function main() {
  const model = await import(pathToFileURL(path.resolve(__dirname, "../simulator/ui-model.js")).href);
  const deckyUi = await import(
    pathToFileURL(path.resolve(__dirname, "../node_modules/@decky/ui/dist/components/FooterLegend.js")).href
  );

  // 1. GamepadButton enum parity with installed @decky/ui package
  for (const [name, value] of Object.entries(model.GAMEPAD_BUTTON)) {
    assert.equal(
      deckyUi.GamepadButton[name],
      value,
      `GAMEPAD_BUTTON.${name} drifted from @decky/ui (${value} !== ${deckyUi.GamepadButton[name]})`
    );
  }
  for (const [name, value] of Object.entries(model.EFOCUS_SOURCE)) {
    assert.equal(deckyUi.EFocusSource[name], value, `EFOCUS_SOURCE.${name} drifted from @decky/ui`);
  }
  for (const [name, value] of Object.entries(model.NAV_ENTRY_POSITION)) {
    assert.equal(
      deckyUi.NavEntryPositionPreferences[name],
      value,
      `NAV_ENTRY_POSITION.${name} drifted from @decky/ui`
    );
  }

  // 2. Gamescope UIComposition tier mapping
  assert.deepEqual(model.compositionEffect(0), { level: 0, name: "hidden", visible: false, blocksGameInput: false });
  assert.deepEqual(model.compositionEffect(1), { level: 1, name: "notification", visible: true, blocksGameInput: false });
  assert.deepEqual(model.compositionEffect(2), { level: 2, name: "overlay", visible: true, blocksGameInput: true });
  assert.deepEqual(model.compositionEffect(3), { level: 3, name: "opaque", visible: true, blocksGameInput: true });
  assert.deepEqual(model.compositionEffect(4), { level: 4, name: "keyboard", visible: true, blocksGameInput: true });

  // 3. Dropdown option flattening & selection (flat + grouped MultiDropdownOption)
  const opts = [
    { label: "Auto", data: "auto" },
    { label: "Presets", options: [{ label: "Bottom 30%", data: "bottom_30" }, { label: "Full Screen", data: "fullscreen" }] },
  ];
  assert.equal(model.flattenDropdownOptions(opts).length, 3);
  assert.equal(model.findDropdownOption(opts, "fullscreen")?.label, "Full Screen");
  assert.equal(model.findDropdownOption(opts, "missing"), null);

  // 4. Slider notches (mirrors Toast Duration & Max Results in SettingsPanel.tsx)
  const toast = model.resolveSliderNotches({
    min: 2,
    max: 8,
    value: 5,
    notchCount: 7,
    notchLabels: [
      { notchIndex: 0, label: "2s" },
      { notchIndex: 2, label: "4s" },
      { notchIndex: 6, label: "8s" },
    ],
  });
  assert.equal(toast.pct, 50);
  assert.equal(toast.notches.length, 7);
  assert.equal(toast.notches[0].label, "2s");
  assert.equal(toast.notches[2].label, "4s");
  assert.equal(toast.notches[6].label, "8s");
  assert.equal(toast.notches[3].label, null);

  // 5. Spatial / flow-children focus navigation
  const items = [
    { index: 0, flow: "vertical", groupId: null, rect: { left: 10, top: 10, right: 290, bottom: 44 } },
    // Horizontal tab bar (3 buttons in group 1)
    { index: 1, flow: "horizontal", groupId: 1, rect: { left: 10, top: 60, right: 98, bottom: 96 } },
    { index: 2, flow: "horizontal", groupId: 1, rect: { left: 104, top: 60, right: 192, bottom: 96 } },
    { index: 3, flow: "horizontal", groupId: 1, rect: { left: 198, top: 60, right: 286, bottom: 96 } },
    // Full-width action row below tabs
    { index: 4, flow: "vertical", groupId: null, rect: { left: 10, top: 112, right: 290, bottom: 148 } },
    // Horizontal dict priority row (group 2)
    { index: 5, flow: "horizontal", groupId: 2, rect: { left: 180, top: 164, right: 214, bottom: 196 } },
    { index: 6, flow: "horizontal", groupId: 2, rect: { left: 220, top: 164, right: 254, bottom: 196 } },
  ];
  // Left/Right inside vertical item stays put.
  assert.equal(model.chooseNextFocusIndex(items, 0, "DPAD_RIGHT"), 0);
  // Left/Right inside horizontal row stays clamped to that row's siblings.
  assert.equal(model.chooseNextFocusIndex(items, 1, "DPAD_RIGHT"), 2);
  assert.equal(model.chooseNextFocusIndex(items, 3, "DPAD_RIGHT"), 3);
  assert.equal(model.chooseNextFocusIndex(items, 5, "DPAD_LEFT"), 5);
  assert.equal(model.chooseNextFocusIndex(items, 5, "DPAD_RIGHT"), 6);
  // Down from a tab skips siblings in the same row and lands on row below.
  assert.equal(model.chooseNextFocusIndex(items, 2, "DPAD_DOWN"), 4);
  // Up from tab lands on header above.
  assert.equal(model.chooseNextFocusIndex(items, 2, "DPAD_UP"), 0);
  // Up from bottom row aligns horizontally with the closest tab (index 3 is rightmost).
  assert.equal(model.chooseNextFocusIndex(items, 4, "DPAD_UP"), 2);
  // Degenerate zero rects fall back cleanly to DOM order.
  const degenerate = [
    { index: 0, flow: "vertical", groupId: null, rect: { left: 0, top: 0, right: 0, bottom: 0 } },
    { index: 1, flow: "vertical", groupId: null, rect: { left: 0, top: 0, right: 0, bottom: 0 } },
  ];
  assert.equal(model.chooseNextFocusIndex(degenerate, 0, "DPAD_DOWN"), 1);

  console.log("Simulator UI model tests passed.");
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
