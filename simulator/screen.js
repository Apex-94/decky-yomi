import { installLoader } from "/decky.js";

const $ = id => document.getElementById(id);
const trace = text => parent.simTrace?.(text);
const canvas = $("game");
const ctx = canvas.getContext("2d", { alpha: false });
window.addEventListener("dragover", e => e.preventDefault());
window.addEventListener("drop", e => { e.preventDefault(); parent.loadDroppedFiles(e.dataTransfer.files); });

let sceneRequest = 0;
function pushFrame() {
  const frame = canvas.toDataURL("image/png").split(",")[1];
  return fetch("/frame", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ frame }),
  }).catch(() => {});
}

async function setScene(scene) {
  const seq = ++sceneRequest;
  const image = new Image();
  if (scene.url) {
    image.src = scene.url;
    try { await image.decode(); } catch { throw new Error("Could not decode " + scene.name); }
  }
  if (seq !== sceneRequest) return;
  ctx.fillStyle = "#080c10";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  if (scene.url) {
    // Support bundled dialogue strips (bottom 40% of 1920x1080) as well as full screenshots.
    const fullHeight = scene.strip ? 1080 : image.height;
    const scale = Math.min(canvas.width / image.width, canvas.height / fullHeight);
    const x = (canvas.width - image.width * scale) / 2;
    const y = (canvas.height - fullHeight * scale) / 2 + (fullHeight - image.height) * scale;
    ctx.drawImage(image, x, y, image.width * scale, image.height * scale);
  }
  await pushFrame();
}

let menu = false, active = false, instance, trigger = "L4";
const title = ReactDOM.createRoot($("title"));
const panel = ReactDOM.createRoot($("content"));
const listing = ReactDOM.createRoot($("open-plugin"));
const held = new Map();
const taps = new Set();
let previousOwner = "";
const owner = () => loader.modalOpen() ? "Overlay" : loader.routeOpen() ? "Route" : menu ? "Quick Access" : "Game";

function ownerChanged() {
  const next = owner();
  if (next !== previousOwner) { trace("Focus · " + next); previousOwner = next; }
  parent.simOwner?.(next);
}

function renderMenu() {
  $("qam-panel").hidden = !menu;
  $("content").hidden = !active;
  $("plugin-list").hidden = active;
  title.render(active && instance ? instance.titleView : "Decky");
  listing.render(instance ? [React.createElement("span", { key: "icon" }, instance.icon), " " + instance.name] : "Loading plugin…");
  const content = active && instance && (menu || instance.alwaysRender) ? instance.content : null;
  panel.render(React.createElement(loader.QuickAccessProvider, { value: menu }, content));
  ownerChanged();
}

function toggleQam() {
  if (loader.modalOpen()) return;
  menu = !menu;
  renderMenu();
  if (menu) (active ? $("back") : $("open-plugin")).focus();
}

function closeQam() {
  if (!menu) return;
  menu = false;
  renderMenu();
}

function back() {
  if (loader.routeOpen()) { loader.closeRoute(); return; }
  if (active) { active = false; renderMenu(); $("open-plugin").focus(); }
  else toggleQam();
}
$("back").onclick = back;
$("open-plugin").onclick = () => {
  if (!instance) return;
  active = true; renderMenu(); $("back").focus();
};

async function call(method, ...args) {
  if (method === "get_hidraw_button_state") {
    const buttons = Array.from(new Set([...held.values(), ...taps]));
    taps.clear();
    return { success: true, buttons };
  }
  if (method === "log_frontend") {
    for (const line of args[0]) {
      const { event, detail } = JSON.parse(line);
      if (/error|throw|rejection/.test(event)) trace(event + " · " + detail);
    }
    return;
  }
  const payload = { method, args };
  if (method === "capture_and_analyze" || method === "detect_dialogue_region") {
    payload.frame = canvas.toDataURL("image/png").split(",")[1];
  }
  const start = performance.now();
  const response = await fetch("/rpc", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  const { result, error } = await response.json();
  trace(method + " · " + Math.round(performance.now() - start) + " ms" + (error || result?.error ? " · " + (error || result.error) : ""));
  if (!response.ok || error) throw new Error(error || response.statusText);
  if (method === "get_settings" || method === "update_settings") trigger = (result.hotkey_trigger || "L4").toUpperCase();
  if (method === "capture_and_analyze") parent.simCrop?.();
  return result;
}
const loader = installLoader({ call, ownerChanged, trace });

function routeButton(source, button, down) {
  if (!down) { held.delete(source); return; }
  if (held.has(source)) return;
  held.set(source, button);
  if (button === "QAM") { toggleQam(); return; }
  const target = owner();
  trace(target + " input · " + button);
  if (target === "Overlay" || button === trigger || ["L4", "L5", "R4", "R5"].includes(button)) {
    // Preserve short taps until the plugin's next 80 ms controller poll.
    taps.add(button);
    if (target !== "Overlay") return;
    return;
  }
  if (target === "Game") {
    if (["A", "DPAD_RIGHT", "DPAD_LEFT"].includes(button)) parent.stepScene(button === "DPAD_LEFT" ? -1 : 1);
    return;
  }
  if (button === "B") { back(); return; }
  if (target === "Route") return;
  if (button === "A") { document.activeElement?.click(); return; }
  const delta = { DPAD_LEFT: -1, DPAD_UP: -1, DPAD_RIGHT: 1, DPAD_DOWN: 1 }[button];
  if (delta) {
    const field = document.activeElement;
    if (["DPAD_LEFT", "DPAD_RIGHT"].includes(button) && field?.matches?.("select,input[type=range]")) {
      if (field.tagName === "SELECT") {
        field.selectedIndex = Math.max(0, Math.min(field.options.length - 1, field.selectedIndex + delta));
        field.dispatchEvent(new Event("change", { bubbles: true }));
      } else {
        if (delta > 0) field.stepUp();
        else field.stepDown();
        field.dispatchEvent(new Event("input", { bubbles: true }));
      }
      return;
    }
    const controls = Array.from($("qam-panel").querySelectorAll("button:not(:disabled),select,input")).filter(el => el.getClientRects().length);
    const index = controls.indexOf(document.activeElement);
    controls[Math.max(0, Math.min(controls.length - 1, index + delta))]?.focus();
  }
}

const keyMap = {
  KeyQ: "QAM", Escape: "B", KeyB: "B", KeyA: "A", KeyX: "X", KeyY: "Y",
  BracketLeft: "L1", BracketRight: "R1", ArrowUp: "DPAD_UP", ArrowDown: "DPAD_DOWN",
  ArrowLeft: "DPAD_LEFT", ArrowRight: "DPAD_RIGHT",
};
function key(event, down) {
  if (!down && held.has(event.code)) { held.delete(event.code); return true; }
  const editing = event.target.matches?.("input,select,textarea");
  if (editing && event.code !== "Escape" || event.altKey || event.ctrlKey || event.metaKey) return false;
  const button = event.code === "KeyR" ? trigger : keyMap[event.code];
  if (!button || button === "NONE") return false;
  routeButton(event.code, button, down);
  return true;
}
for (const [event, down] of [["keydown", true], ["keyup", false]]) {
  window.addEventListener(event, e => { if (key(e, down)) { e.preventDefault(); e.stopPropagation(); } }, true);
}
window.addEventListener("blur", () => { held.clear(); taps.clear(); });

const padButtons = ["A", "B", "X", "Y", "L1", "R1", null, null, "SELECT", "QAM", null, null, "DPAD_UP", "DPAD_DOWN", "DPAD_LEFT", "DPAD_RIGHT"];
// Standard browser pads expose Select but usually omit the Deck's rear paddles.
function sampleGamepad() {
  const pad = Array.from(navigator.getGamepads?.() || []).find(p => p?.mapping === "standard");
  padButtons.forEach((button, i) => {
    if (button) routeButton("pad" + i, button, !!pad?.buttons[i]?.pressed && document.hasFocus());
  });
  requestAnimationFrame(sampleGamepad);
}

function triggerButton(button, durationMs = 620) {
  if (menu && !loader.modalOpen()) toggleQam();
  routeButton("toolbar", button, true);
  setTimeout(() => routeButton("toolbar", button, false), durationMs);
}

function read() {
  if (trigger === "NONE") { parent.simError("Enable an in-game shortcut in Settings to use Trigger."); return; }
  triggerButton(trigger, 620);
}

let revision, checking = false;
async function reload(force = true) {
  if (checking) return;
  checking = true;
  try {
    const response = await fetch("/version");
    if (!response.ok) throw new Error(response.statusText);
    const next = await response.json();
    if (!force && next === revision) return;
    if (instance) { instance.onDismount?.(); trace("Loader · dismounted " + instance.name); }
    instance = undefined;
    ReactDOM.flushSync(() => { loader.clear(); renderMenu(); });
    held.clear(); taps.clear();
    const module = await import("/plugin.js?t=" + encodeURIComponent(next) + "-" + performance.now());
    instance = module.default();
    revision = next;
    renderMenu();
    trace("Loader · mounted " + instance.name);
    parent.simError?.("");
  } catch (error) {
    parent.simError?.("Plugin reload failed · " + error.message);
    revision = undefined;
  } finally { checking = false; }
}
window.session = { setScene, toggleQam, closeQam, read, triggerButton, key, reload };
parent.simReady?.();
renderMenu();
void reload();
setInterval(() => void reload(false), 1000);
requestAnimationFrame(sampleGamepad);
window.addEventListener("pagehide", () => instance?.onDismount?.());
