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

await tap("ArrowRight");
await tap("BracketRight");
if (host("scene").value !== "0") throw new Error("Overlay navigation reached the game");
await tap("KeyX");
await until(() => dialogText().includes("Back"), "Details did not open");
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

// Deterministic synthetic VN fixtures (generated server-side with Pillow + Noto CJK).
await selectScene(2, "Synthetic · Dialogue box");
host("read").click();
await until(
  () => {
    const t = dialogText();
    return t.includes("今日") && t.includes("静か") && t.includes("夜");
  },
  () => "Synthetic dialogue-box OCR mismatch; dialogText=" + dialogText()
);
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss dialogue-box overlay");

await selectScene(3, "Synthetic · Nameplate + HUD");
host("read").click();
await until(
  () => {
    const t = dialogText();
    return t.includes("雨") && t.includes("音") && t.includes("聞こえる");
  },
  () => "Synthetic nameplate-hud OCR mismatch; dialogText=" + dialogText()
);
if (dialogText().includes("SAVE") || dialogText().includes("LOAD")) {
  throw new Error("HUD clutter leaked into dialogue OCR: " + dialogText());
}
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss nameplate-hud overlay");

await selectScene(4, "Synthetic · Dakuten & outline");
host("read").click();
await until(
  () => {
    const t = dialogText();
    return t.includes("風") && t.includes("吹け") && t.includes("花びら") && t.includes("舞う");
  },
  () => "Synthetic dakuten-outline OCR mismatch; dialogText=" + dialogText()
);
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss dakuten-outline overlay");

await selectScene(5, "Synthetic · Multi-line wrap");
host("read").click();
await until(
  () => {
    const t = dialogText();
    return t.includes("明日") && t.includes("放課後") && t.includes("図書館") && t.includes("勉強");
  },
  () => "Synthetic multiline-wrap OCR mismatch; dialogText=" + dialogText()
);
if (dialogText().includes("SAVE") || dialogText().includes("LOAD")) {
  throw new Error("HUD clutter leaked into multiline-wrap OCR: " + dialogText());
}
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss multiline-wrap overlay");

await selectScene(6, "Synthetic · Serif & gradient scrim");
host("read").click();
await until(
  () => {
    const t = dialogText();
    return t.includes("ぱっと") && t.includes("灯り") && t.includes("不思議") && t.includes("夜");
  },
  () => "Synthetic serif-scrim OCR mismatch; dialogText=" + dialogText()
);
await tap("KeyB");
await until(() => !deck.querySelector("dialog"), "Back did not dismiss serif-scrim overlay");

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
