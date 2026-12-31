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
const button = label => [...panel.querySelectorAll("button")].find(b => b.textContent.includes(label));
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

host("qam").click();
deck.querySelector("#open-plugin").click();
await until(() => button("Capture & Analyze") && !button("Capture & Analyze").disabled, "OCR engines unavailable");
button("Preview Capture Box").click();
await until(() => deck.querySelector("#decky-yomi-region-guide") && trace().includes("Composition · notification"), "Preview failed to request notification composition");

// Verify Capture Region preset switching persists through update_settings.
const regionSelect = () => [...panel.querySelectorAll("select")].find(s => s.textContent.includes("Screen Center"));
await until(regionSelect, "Capture Region preset picker missing");
async function setRegionPreset(value, label) {
  const picker = regionSelect();
  const option = [...picker.options].find(o => o.textContent.includes(label));
  if (!option) throw new Error("Missing region preset " + label);
  const before = trace().split("update_settings ·").length;
  picker.selectedIndex = option.index;
  picker.dispatchEvent(new frame.Event("change", { bubbles: true }));
  await until(
    () => trace().split("update_settings ·").length > before &&
      regionSelect()?.selectedOptions[0]?.textContent.includes(label),
    `Region preset save failed for ${value}`
  );
}
await setRegionPreset("center", "Screen Center");
await setRegionPreset("bottom_30", "Bottom 30%");

button("Capture & Analyze").click();
await until(
  () => {
    const val = panel.querySelector("input")?.value || "";
    return val.includes("そよ風") && val.includes("木製");
  },
  "Panel did not recognize full Katawa sample text"
);

// Rebind in the running game. A Select press in Settings must not take focus.
button("Settings").click();
const shortcut = () => [...panel.querySelectorAll("select")].find(s => s.textContent.includes("Select / View"));
await until(shortcut, "Shortcut picker missing");
async function bindShortcut(label) {
  const picker = shortcut();
  const option = [...picker.options].find(o => o.text.startsWith(label));
  if (!option) throw new Error("Missing shortcut " + label);
  const before = trace().split("update_settings ·").length;
  picker.selectedIndex = option.index;
  picker.dispatchEvent(new frame.Event("change", { bubbles: true }));
  await until(() => trace().split("update_settings ·").length > before &&
    shortcut()?.selectedOptions[0]?.text.startsWith(label), "Shortcut save failed for " + label);
}
await bindShortcut("R4");
await bindShortcut("Select");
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
host("read").click();
await until(
  () => dialogText().includes("そよ風") && dialogText().includes("木製"),
  "Overlay did not recognize full Katawa sample text"
);

// Controller and touch must share one layout. Reproduce the pointer sequence before
// the compatibility click, including a drag that must never activate Save.
const overlayButton = label => [...deck.querySelectorAll("dialog button")].find(b => b.textContent.includes(label));
async function touchButton(el, { distance = 0, cancel = false, click = true, blur = false } = {}) {
  if (!el) throw new Error("Missing overlay touch target");
  const { x, y } = el.getBoundingClientRect();
  const events = ["pointerdown", "pointermove", cancel ? "pointercancel" : "pointerup"];
  if (click) events.push("click");
  for (const type of events) {
    el.dispatchEvent(new frame.PointerEvent(type, {
      bubbles: true, cancelable: true, pointerType: "touch", pointerId: 12,
      isPrimary: true, detail: type === "click" ? 1 : 0,
      clientX: x + 5, clientY: y + 5 + (type === "pointerdown" ? 0 : distance),
    }));
    if (blur && type === "pointerdown") frame.dispatchEvent(new frame.Event("blur"));
    await sleep(25);
  }
}
// The OCR tokenizer and first dictionary match can vary across runtimes.
// Establish the exact starting token before checking controller navigation.
const sentenceButtons = () => [...deck.querySelector("dialog [data-overlay-scroll]").querySelectorAll("button")];
const sentence = sentenceButtons();
const repeated = sentence.filter(el => el.textContent.trim() === "の");
const beforeParticle = sentence[sentence.indexOf(repeated[0]) - 1];
if (repeated.length < 2 || !beforeParticle) throw new Error("Missing repeated particles in " + dialogText());
await touchButton(beforeParticle);
await until(() => beforeParticle.getAttribute("aria-pressed") === "true", "Starting word was not selected");
await tap("ArrowRight");
await until(() => repeated[0].getAttribute("aria-pressed") === "true",
  () => "D-pad skipped particle grammar after " + beforeParticle.textContent + "\n" + dialogText());
await tap("BracketRight");
await until(() => overlayButton("Save"), "R1 failed to select a dictionary match");
if (host("scene").value !== "0") throw new Error("Overlay navigation reached the game");
await tap("KeyX");
await until(() => dialogText().includes("Back"), "Details did not open");
if (/particles in sentence/i.test(dialogText())) throw new Error("Duplicate particle picker");
const selectedBefore = sentenceButtons().find(el => el.getAttribute("aria-pressed") === "true");

for (const particle of sentenceButtons().filter(el => el.textContent.trim() === "の").slice(0, 2)) {
  await touchButton(particle);
  if (particle.getAttribute("aria-pressed") !== "true" || !dialogText().includes("の — particle") ||
      /dictionary senses|Ⓐ Save/i.test(dialogText())) {
    throw new Error("Particle must open grammar without dictionary controls");
  }
}
await touchButton(selectedBefore);
const save = overlayButton("Save");
const saveRect = save.getBoundingClientRect();
for (const options of [{ distance: 24 }, { cancel: true }, { blur: true }]) {
  await touchButton(save, options);
  if (trace().includes("save_word")) throw new Error("Interrupted press activated Save " + JSON.stringify(options));
}
if (save !== overlayButton("Save") || save.getBoundingClientRect().top !== saveRect.top ||
    !dialogText().includes("Ⓑ Back")) throw new Error("Touch changed the controller layout");
const back = overlayButton("Back");
await touchButton(back, { distance: 32 });
if (!back.isConnected) throw new Error("Drag across Back closed Details");
await touchButton(back, { click: false });
await until(() => !dialogText().includes("Back"), "Pointer-only Back tap was lost");
// A word stays mounted through its click, so the follow-up click can reach
// the same element. Details itself is removed as soon as its action runs.
const chip = deck.querySelector('dialog button[aria-pressed="true"]');
let activations = 0;
const countTap = () => activations++;
chip.addEventListener("click", countTap);
await touchButton(chip);
await touchButton(chip);
chip.removeEventListener("click", countTap);
if (!chip.isConnected || activations !== 2) throw new Error("Two word taps gave " + activations + " activations");
await touchButton(overlayButton("Details"));
await until(() => dialogText().includes("Back"), "Touch did not reopen Details");
await tap("KeyB");
await until(() => dialogText().includes("風") && !dialogText().includes("Back"), "Back skipped the word view");
await tap("KeyA");
await until(() => trace().includes("save_word"), "Save did not reach the backend");
if (host("scene").value !== "0") throw new Error("Save also advanced the game");
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss the overlay");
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
      const t = dialogText();
      if (t) lastDialog = t;
      return tokens.every(tok => t.includes(tok));
    },
    () => `${label} OCR mismatch (expected ${tokens.join(", ")}); dialogText=${lastDialog || dialogText()}`
  );
  const rendered = dialogText();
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
await until(regionSelect, "Capture Region preset picker missing before NVL/vertical");
await setRegionPreset("fullscreen", "Full Screen");
frame.session.closeQam();
await sleep(150);

await checkSceneTokens(12, "Synthetic · NVL faded backlog", ["青い", "鳥", "鳴き声", "表現"]);
await checkSceneTokens(13, "Synthetic · Vertical (tategaki)", ["一騎", "打", "敗北", "地獄"]);

// Restore default bottom_30 preset.
host("qam").click();
await until(regionSelect, "Capture Region preset picker missing after NVL/vertical");
await setRegionPreset("bottom_30", "Bottom 30%");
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
