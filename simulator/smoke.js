// WebKit runs this body as an async function inside the simulator page.
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const host = id => document.getElementById(id);
const trace = () => host("trace").textContent;
async function until(check, description) {
  const deadline = performance.now() + 20000;
  while (!check()) {
    if (performance.now() > deadline) throw new Error(description + "\n" + trace());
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

host("qam").click();
deck.querySelector("#open-plugin").click();
await until(() => button("Capture & Analyze") && !button("Capture & Analyze").disabled, "OCR engines unavailable");
button("Preview Capture Box").click();
await until(() => deck.querySelector("#decky-yomi-region-guide") && trace().includes("Composition · notification"), "Preview failed to request notification composition");
button("Capture & Analyze").click();
await until(() => panel.querySelector("input")?.value.includes("風"), "Panel did not recognize the sample");
host("read").click();
await until(() => dialogText().includes("風"), "Overlay did not recognize the sample");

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

const file = new File([await (await fetch("/sample.png")).blob()], "uploaded.png", { type: "image/png" });
const transfer = new DataTransfer();
transfer.items.add(file);
host("files").files = transfer.files;
host("files").dispatchEvent(new Event("change"));
await until(() => trace().includes("Scene · uploaded.png"), "Screenshot import failed");
host("reload").click();
await until(() => trace().split("Loader · mounted Decky Yomi").length === 3, "Expected dismount and second mount");
if (host("scene").selectedOptions[0].text !== "uploaded.png") throw new Error("Reload lost the selected screenshot");
