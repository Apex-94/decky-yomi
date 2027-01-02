const byId = id => document.getElementById(id);
const screen = byId("screen");
const session = () => screen.contentWindow.session;
const scenes = [
  { name: "Katawa Shoujo · dialogue", url: "/sample.png", strip: true },
  { name: "Blank frame", url: null },
  { name: "Synthetic · Dialogue box", url: "/fixtures/dialogue-box.png" },
  { name: "Synthetic · Nameplate + HUD", url: "/fixtures/nameplate-hud.png" },
  { name: "Synthetic · Dakuten & outline", url: "/fixtures/dakuten-outline.png" },
  { name: "Synthetic · Multi-line wrap", url: "/fixtures/multiline-wrap.png" },
  { name: "Synthetic · Serif & gradient scrim", url: "/fixtures/serif-scrim.png" },
  { name: "Synthetic · Inline speaker & scrollbar", url: "/fixtures/bracket-speaker.png" },
  { name: "Synthetic · Key hints & katakana", url: "/fixtures/keyhints-katakana.png" },
  { name: "Synthetic · Bilingual EN + JA", url: "/fixtures/bilingual-sub.png" },
  { name: "Synthetic · Digits, kana & symbols", url: "/fixtures/digits-symbol.png" },
  { name: "Synthetic · 【Speaker】 brackets", url: "/fixtures/lenticular-speaker.png" },
  { name: "Synthetic · NVL faded backlog", url: "/fixtures/nvl-backlog.png" },
  { name: "Synthetic · Vertical (tategaki)", url: "/fixtures/vertical-tategaki.png" },
];
let selected = 0;
const lines = [];
window.simTrace = message => {
  lines.push(new Date().toLocaleTimeString() + "  " + message);
  if (lines.length > 1000) lines.shift();
  byId("trace").textContent = lines.join("\n");
  byId("trace").scrollTop = byId("trace").scrollHeight;
};
window.simOwner = owner => { byId("owner").textContent = "Input · " + owner; };
window.simCrop = () => { byId("crop").hidden = false; };
window.simError = message => { byId("issue").textContent = message; };

fetch("/meta").then(r => r.json()).then(meta => {
  if (!meta?.name) return;
  document.title = meta.name + " · Gaming Mode simulator";
  byId("plugin-name").innerHTML = "";
  byId("plugin-name").append(meta.name + " ", Object.assign(document.createElement("span"), { textContent: "/ Gaming Mode simulator" }));
  if (!meta.hasSample && scenes[0].url === "/sample.png") {
    scenes.shift();
    choices();
    void choose(0);
  }
}).catch(() => {});

function choices() {
  byId("scene").replaceChildren(...scenes.map((scene, index) => new Option(scene.name, index)));
}
let request = 0;
async function choose(index) {
  const seq = ++request;
  const target = (index + scenes.length) % scenes.length;
  try {
    await session().setScene(scenes[target]);
    if (seq !== request) return;
    selected = target;
    byId("scene").value = String(target);
    window.simError("");
    window.simTrace("Scene · " + scenes[target].name);
  } catch (error) {
    if (seq !== request) return;
    byId("scene").value = String(selected);
    window.simError(String(error));
  }
}
window.stepScene = delta => choose(selected + delta);
window.simReady = () => choose(selected);
choices();
if (session()) window.simReady();
new ResizeObserver(() => {
  screen.style.transform = "scale(" + byId("viewport").clientWidth / 1280 + ")";
}).observe(byId("viewport"));
function loadFiles(files) {
  if (!files.length) return;
  const first = scenes.length;
  scenes.push(...files.map(file => ({ name: file.name, url: URL.createObjectURL(file) })));
  choices();
  void choose(first).then(() => screen.focus());
}
byId("files").onchange = event => {
  loadFiles(Array.from(event.target.files));
  event.target.value = "";
};
window.loadDroppedFiles = files => loadFiles(Array.from(files));
window.addEventListener("dragover", e => e.preventDefault());
window.addEventListener("drop", e => { e.preventDefault(); window.loadDroppedFiles(e.dataTransfer.files); });
byId("scene").onchange = event => void choose(Number(event.target.value));
byId("qam-width").onchange = event => session()?.setQamWidth(event.target.value);
byId("prev").onclick = () => window.stepScene(-1);
byId("next").onclick = () => window.stepScene(1);
for (const [button, method] of [["qam", "toggleQam"], ["read", "read"], ["reload", "reload"]]) {
  byId(button).onclick = () => { screen.focus(); session()?.[method](); };
}
for (const btn of document.querySelectorAll("[data-paddle]")) {
  btn.onclick = () => { screen.focus(); session()?.triggerButton(btn.dataset.paddle); };
}
window.addEventListener("keydown", event => {
  if (event.ctrlKey || event.metaKey || event.altKey || event.target.matches("select,input")) return;
  if (session()?.key(event, true)) { event.preventDefault(); screen.focus(); }
});
window.addEventListener("keyup", event => session()?.key(event, false));
