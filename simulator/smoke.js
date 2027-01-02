// WebKit runs this body as an async function inside the simulator page.
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const host = id => document.getElementById(id);
const trace = () => host("trace").textContent;
function assertNoRuntimeErrors(stage) {
  const issue = host("issue")?.textContent?.trim();
  if (issue) throw new Error(`Simulator issue at ${stage}: ${issue}`);
  for (const marker of ["window.error", "window.unhandledrejection", "rpc.throw"]) {
    if (trace().includes(marker)) {
      throw new Error(`Unexpected ${marker} at ${stage}\n${trace()}`);
    }
  }
}
async function until(check, description) {
  const deadline = performance.now() + 20000;
  while (!check()) {
    if (performance.now() > deadline) {
      const msg = typeof description === "function" ? description() : description;
      throw new Error(msg + "\n" + trace());
    }
    await sleep(80);
  }
}
await until(() => trace().includes("mounted Decky Yomi") && trace().includes("Scene · Katawa"), "Plugin or sample failed to load");
const frame = host("screen").contentWindow;
const deck = frame.document;
const panel = deck.querySelector("#content");
const dialogText = () => deck.querySelector("dialog")?.innerText || "";
const dialogBaseText = () => {
  const dlg = deck.querySelector("dialog");
  if (!dlg) return "";
  const clone = dlg.cloneNode(true);
  clone.querySelectorAll("rt").forEach(rt => rt.remove());
  return clone.textContent || "";
};
const button = label => [...panel.querySelectorAll("button")].find(b => b.textContent.includes(label));
const dropdownTrigger = label => panel.querySelector(`.deck-dropdown-trigger[data-dropdown-label="${label}"]`);
async function tap(code) {
  frame.dispatchEvent(new frame.KeyboardEvent("keydown", { code }));
  await sleep(140);
  frame.dispatchEvent(new frame.KeyboardEvent("keyup", { code }));
  await sleep(220);
}
async function selectScene(index, expectedLabel) {
  host("scene").value = String(index);
  host("scene").dispatchEvent(new Event("change"));
  await until(() => trace().includes("Scene · " + expectedLabel), `Failed to switch to ${expectedLabel}`);
  await sleep(150);
}
function assertNoQamOverflow(stage) {
  const report = frame.session.auditLayout();
  if (!report.open) throw new Error(`QAM closed during layout audit (${stage})`);
  if (report.qamWidth !== 300) {
    throw new Error(`Expected default 300px QAM width at ${stage}, got ${report.qamWidth}px`);
  }
  if (report.scrollWidth > report.clientWidth + 1 || report.overflows.length > 0) {
    throw new Error(`Horizontal overflow in QAM (${stage}): ${JSON.stringify(report)}`);
  }
}
const regionDrawerButton = () => panel.querySelector('button[aria-label="Choose capture region"]');
const editDrawerButton = () => panel.querySelector('button[aria-label="Edit or enter text"]');
const previewButton = () => panel.querySelector('button[aria-label="Preview capture box"]');
async function openRegionDropdown() {
  if (!dropdownTrigger("Capture Region")) {
    const toggle = regionDrawerButton();
    if (!toggle) throw new Error("Missing Capture Region drawer toggle");
    toggle.click();
    await until(() => dropdownTrigger("Capture Region"), "Capture Region dropdown did not open from drawer");
  }
}
async function setDropdown(label, optionLabel) {
  if (label === "Capture Region") await openRegionDropdown();
  const trigger = dropdownTrigger(label);
  if (!trigger) throw new Error(`Missing dropdown trigger "${label}"`);
  const before = trace().split("update_settings ·").length;
  trigger.click();
  await until(() => deck.querySelector(".deck-dropdown-menu"), `Dropdown menu did not open for "${label}"`);
  const option = [...deck.querySelectorAll('[role="option"]')].find(o => o.textContent.includes(optionLabel));
  if (!option) throw new Error(`Missing option "${optionLabel}" in dropdown "${label}"`);
  option.click();
  await until(
    () =>
      !deck.querySelector(".deck-dropdown-menu") &&
      trace().split("update_settings ·").length > before &&
      (label === "Capture Region"
        ? regionDrawerButton()?.textContent.includes(
            optionLabel.includes("Screen Center")
              ? "Center"
              : optionLabel.includes("Full Screen")
              ? "Full"
              : "Bot 30%"
          )
        : dropdownTrigger(label)?.textContent.includes(optionLabel)),
    `Dropdown save failed for ${label} -> ${optionLabel}`
  );
}

host("qam").click();
deck.querySelector("#open-plugin").click();
await until(() => button("Capture") && !button("Capture").disabled, "OCR engines unavailable");
assertNoQamOverflow("Read");
previewButton().click();
await until(() => deck.querySelector("#decky-yomi-region-guide") && trace().includes("Composition · notification"), "Preview failed to request notification composition");

// Verify popup DropdownItem focus ownership, cancel-with-B restoration, and preset persistence.
await openRegionDropdown();
const regionTrigger = () => dropdownTrigger("Capture Region");
regionTrigger().click();
await until(() => deck.querySelector(".deck-dropdown-menu") && host("owner").textContent === "Input · Menu", "Dropdown did not take Menu focus");
await tap("KeyB");
await until(() => !deck.querySelector(".deck-dropdown-menu") && host("owner").textContent === "Input · Quick Access", "Back did not close dropdown menu");
if (deck.activeElement !== regionTrigger()) {
  throw new Error("Closing dropdown menu did not restore focus to trigger");
}
await setDropdown("Capture Region", "Screen Center");
await setDropdown("Capture Region", "Bottom 30%");

button("Capture").click();
await until(
  () => {
    const rtValues = [...panel.querySelectorAll("rt")].map(el => el.textContent);
    return panel.textContent.includes("そよ風") && rtValues.includes("かぜ") && !rtValues.includes("そよかぜ");
  },
  "Panel did not render okurigana-trimmed ruby for Katawa sample"
);
// Regression: clicking a grammar-bearing particle in QAM Read must show its note card.
await until(() => button("Capture") && !button("Capture").disabled, "Capture did not return to ready state");
const particleBtn = [...panel.querySelectorAll("button")].find(b => b.textContent.trim() === "が" || b.textContent.trim() === "の");
if (!particleBtn) throw new Error("Expected clickable particle button in Read sentence strip");
const particleText = particleBtn.textContent.trim();
const expectedParticleNote = particleText === "が" ? "subject marker" : "possessive";
particleBtn.click();
await until(
  () => {
    const text = panel.querySelector('[data-particle-card="true"]')?.textContent || "";
    return text.includes("particle") && text.includes(expectedParticleNote);
  },
  () => {
    const card = panel.querySelector('[data-particle-card="true"]');
    return `Clicking particle "${particleText}" did not display its grammar explanation (card=${card ? JSON.stringify(card.textContent) : "null"})`;
  }
);
panel.querySelector('button[aria-label="Close particle note"]')?.click();
await until(() => !panel.querySelector('[data-particle-card="true"]'), "Particle card did not close");
editDrawerButton().click();
await until(
  () => {
    const val = panel.querySelector('input[type="text"]')?.value || "";
    return val.includes("そよ風") && val.includes("木製");
  },
  "Edit drawer did not contain full Katawa sample text"
);
// Use a real manual lookup to exercise alternate readings inside a compound.
const editor = panel.querySelector('input[type="text"]');
const setValue = Object.getOwnPropertyDescriptor(frame.HTMLInputElement.prototype, "value").set;
setValue.call(editor, "生物学");
editor.dispatchEvent(new frame.Event("input", { bubbles: true }));
await sleep(0);
button("Go").click();
const compoundRow = () => panel.querySelector("#yomi-word-row-0");
await until(() => compoundRow()?.textContent.includes("生物学"), "Missing compound word row");
compoundRow().querySelector("button").click();
await until(() => compoundRow()?.textContent.includes("raw food"), "Missing alternate component sense");
const compoundText = compoundRow().textContent;
if (!compoundText.includes("生物(せいぶつ)") || !compoundText.includes("生物(なまもの)") || compoundText.includes("生物 → 生物")) {
  throw new Error("Incorrect component readings in Read: " + compoundText);
}
editDrawerButton().click();

// Verify Vocab tab fits within 300px QAM.
button("Vocab").click();
await sleep(200);
assertNoQamOverflow("Vocab");

// Verify Settings tab fits within 300px QAM and maps @decky/ui props 1-1.
button("Settings").click();
await until(() => dropdownTrigger("In-Game Shortcut Button"), "Shortcut dropdown missing");
await sleep(200);
assertNoQamOverflow("Settings");
if (!panel.querySelector('input[type="password"]')) {
  throw new Error("Settings TextField with bIsPassword did not render type=password");
}
if (!panel.querySelector(".deck-slider-notch-label")) {
  throw new Error("Settings SliderField did not render notchLabels");
}
const sliderValues = [...panel.querySelectorAll(".deck-slider-value")].map(el => el.textContent);
if (!sliderValues.some(v => /^\d+s$/.test(v))) {
  throw new Error(`Expected SliderField showValue + valueSuffix="s", got ${JSON.stringify(sliderValues)}`);
}

// Rebind in the running game. A Select press in Settings must not take focus.
await setDropdown("In-Game Shortcut Button", "R4");
await setDropdown("In-Game Shortcut Button", "Select");
await sleep(200); // Allow a neutral controller sample before pressing Select in Settings.
frame.dispatchEvent(new frame.KeyboardEvent("keydown", { code: "KeyR" }));
if (!trace().includes("Quick Access input · SELECT")) throw new Error("Select binding did not take effect");
await sleep(1150);
if (deck.querySelector("dialog") || host("owner").textContent !== "Input · Quick Access") {
  throw new Error("Shortcut stole Quick Access focus after R4 to Select");
}
frame.session.closeQam();
await sleep(1100);
if (deck.querySelector("dialog") || deck.querySelector("#decky-yomi-overlay-container").textContent.includes("Holding")) {
  throw new Error("Held Select carried over from Settings");
}
frame.dispatchEvent(new frame.KeyboardEvent("keyup", { code: "KeyR" }));
await sleep(200);

// Verify Router.MainRunningApp mock is wired cleanly.
frame.session.setRunningApp({ appid: 123456, display_name: "Sim VN" });
if (frame.session.stats().runningApp?.appid !== 123456) {
  throw new Error("Router.MainRunningApp mock did not retain running app");
}
frame.session.setRunningApp(null);

host("read").click();
await until(
  () => dialogBaseText().includes("そよ風") && dialogBaseText().includes("木製"),
  () => `Overlay did not recognize full Katawa sample text; dialogBaseText=${dialogBaseText()}`
);

await tap("ArrowRight");
await tap("BracketRight");
if (host("scene").value !== "0") throw new Error("Overlay navigation reached the game");
await tap("KeyX");
await until(() => dialogText().includes("Back"), "Details did not open");
if (dialogText().includes("PARTICLES IN SENTENCE") || dialogText().includes("Particles in Sentence")) {
  throw new Error("Unexpected Particles section in Details");
}
// Regression: a fast B tap (<80ms poll interval) inside Details must return to the
// word view without also dismissing the entire overlay on delayed hidraw polls.
frame.dispatchEvent(new frame.KeyboardEvent("keydown", { code: "KeyB" }));
await sleep(20);
frame.dispatchEvent(new frame.KeyboardEvent("keyup", { code: "KeyB" }));
await sleep(360);
if (!deck.querySelector("dialog")) {
  throw new Error("Fast B tap inside Details dismissed the entire overlay");
}
if (!dialogBaseText().includes("風") || dialogText().includes("Back")) {
  throw new Error("Fast B tap did not return cleanly to word view");
}
if (dialogText().includes("【") || dialogText().includes("】")) {
  throw new Error(`Unexpected duplicate bracketed reading in overlay: ${dialogText()}`);
}
await tap("KeyA");
await until(() => trace().includes("save_word"), "Save did not reach the backend");
if (host("scene").value !== "0") throw new Error("Save also advanced the game");
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss the overlay");

const afterHidraw = frame.session.stats();
if (afterHidraw.modalButtonDown < 1 || afterHidraw.modalButtonUp < 1) {
  throw new Error(`Expected Focusable GamepadButton dispatch in ModalRoot, got ${JSON.stringify(afterHidraw)}`);
}

// Verify evdev-fallback path drives OverlayModalHost solely through Focusable GamepadButton events.
frame.session.setEvdevFallback(true);
host("read").click();
await until(() => dialogText().includes("そよ風"), "evdevFallback overlay did not open");
await tap("ArrowRight");
await tap("KeyX");
await until(() => dialogText().includes("Back"), "evdevFallback Details did not open via Focusable.onButtonDown");
await tap("KeyB");
await until(() => dialogText().includes("風") && !dialogText().includes("Back"), "evdevFallback Back skipped word view");
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "evdevFallback Back did not dismiss overlay");
frame.session.setEvdevFallback(false);

await tap("ArrowRight");
await until(() => host("scene").value === "1", "Game did not regain focus");
host("read").click();
await until(() => dialogText().includes("No text detected"), "Expected an empty OCR result on a blank scene");
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss blank scene overlay");

// Deterministic synthetic VN fixtures (original character scenes + Pillow/Noto CJK overlays).
async function checkSceneTokens(index, label, tokens, forbidden = []) {
  await selectScene(index, label);
  let lastDialog = "";
  host("read").click();
  await until(
    () => {
      const t = dialogBaseText();
      if (t) lastDialog = t;
      return tokens.every(tok => t.includes(tok));
    },
    () => `${label} OCR mismatch (expected ${tokens.join(", ")}); dialogBaseText=${lastDialog || dialogBaseText()}`
  );
  const rendered = dialogBaseText();
  for (const bad of forbidden) {
    if (rendered.includes(bad)) {
      throw new Error(`Unexpected clutter "${bad}" in ${label}: ${rendered}`);
    }
  }
  await tap("KeyB");
  await until(() => !deck.querySelector("dialog"), `Back did not dismiss ${label} overlay`);
}

await checkSceneTokens(2, "Synthetic · Dialogue box", ["今日", "静か", "夜"]);
await checkSceneTokens(3, "Synthetic · Nameplate + HUD", ["雨", "音", "聞こえる"], ["SAVE", "LOAD"]);
await checkSceneTokens(4, "Synthetic · Dakuten & outline", ["風", "吹け", "花びら", "舞う"]);
await checkSceneTokens(5, "Synthetic · Multi-line wrap", ["明日", "放課後", "図書館", "勉強"], ["SAVE", "LOAD"]);
await checkSceneTokens(6, "Synthetic · Serif & gradient scrim", ["ぱっと", "灯り", "不思議", "夜"]);
await checkSceneTokens(7, "Synthetic · Inline speaker & scrollbar", ["古河", "だんご", "大好き", "毎日"]);
await checkSceneTokens(8, "Synthetic · Key hints & katakana", ["オレ", "シゴト", "古い", "駅", "見守る"]);
await checkSceneTokens(9, "Synthetic · Bilingual EN + JA", ["おはよう", "眠れ"]);
await checkSceneTokens(10, "Synthetic · Digits, kana & symbols", ["2", "覚え", "言葉", "当たり", "棒"]);
await checkSceneTokens(11, "Synthetic · 【Speaker】 brackets", ["レナ", "はい", "頑張り"], ["SAVE", "LOAD"]);

// Switch Capture Region preset to Full Screen for NVL backlog & vertical tategaki layouts.
host("qam").click();
await until(() => button("Read"), "Read tab button missing before NVL/vertical");
button("Read").click();
await until(regionDrawerButton, "Capture Region drawer missing before NVL/vertical");
await setDropdown("Capture Region", "Full Screen");
frame.session.closeQam();
await sleep(150);

await checkSceneTokens(12, "Synthetic · NVL faded backlog", ["青い", "鳥", "鳴き声", "表現"]);
await checkSceneTokens(13, "Synthetic · Vertical (tategaki)", ["一騎", "打", "敗北", "地獄"]);

// Restore default bottom_30 preset.
host("qam").click();
await until(regionDrawerButton, "Capture Region drawer missing after NVL/vertical");
await setDropdown("Capture Region", "Bottom 30%");
frame.session.closeQam();
await sleep(150);

assertNoRuntimeErrors("synthetic scenes");

const file = new File([await (await fetch("/sample.png")).blob()], "uploaded.png", { type: "image/png" });
const transfer = new DataTransfer();
transfer.items.add(file);
host("files").files = transfer.files;
host("files").dispatchEvent(new Event("change"));
await until(() => trace().includes("Scene · uploaded.png"), "Screenshot import failed");
host("reload").click();
await until(() => trace().split("Loader · mounted Decky Yomi").length === 3, "Expected dismount and second mount");
if (host("scene").selectedOptions[0].text !== "uploaded.png") throw new Error("Reload lost the selected screenshot");

assertNoRuntimeErrors("end of smoke test");
