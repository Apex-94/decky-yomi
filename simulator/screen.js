import { installLoader } from "/decky.js";
import { chooseNextFocusIndex } from "/ui-model.js";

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

let menu = false, active = false, instance, trigger = "L4", evdevFallback = false;
const title = ReactDOM.createRoot($("title"));
const panel = ReactDOM.createRoot($("content"));
const listing = ReactDOM.createRoot($("open-plugin"));
const held = new Map();
const taps = new Set();
let previousOwner = "";
const owner = () =>
  loader.modalOpen()
    ? "Overlay"
    : loader.menuOpen()
    ? "Menu"
    : loader.routeOpen()
    ? "Route"
    : menu
    ? "Quick Access"
    : "Game";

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
  // Mirror Decky Loader's PluginView: keep mounted when QAM hides only if alwaysRender is set
  // and this plugin remains active; leaving to the plugin list always unmounts content.
  const content = active && instance && (menu || instance.alwaysRender) ? instance.content : null;
  panel.render(React.createElement(loader.QuickAccessProvider, { value: menu }, content));
  ownerChanged();
}

function toggleQam() {
  if (loader.modalOpen()) return;
  if (loader.menuOpen()) loader.closeMenu(true);
  menu = !menu;
  renderMenu();
  if (menu) (active ? $("back") : $("open-plugin")).focus();
}

function closeQam() {
  if (loader.menuOpen()) loader.closeMenu(true);
  if (!menu) return;
  menu = false;
  renderMenu();
}

function back() {
  if (loader.menuOpen()) { loader.closeMenu(true); return; }
  if (loader.routeOpen()) { loader.closeRoute(); return; }
  if (active) { active = false; renderMenu(); $("open-plugin").focus(); }
  else toggleQam();
}
$("back").onclick = back;
$("open-plugin").onclick = () => {
  if (!instance) return;
  active = true; renderMenu(); $("back").focus();
};

function setQamWidth(width) {
  const value = Math.max(260, Math.min(520, Number(width) || 300));
  $("qam-panel").dataset.qamWidth = String(value);
  document.body.style.setProperty("--qam-width", `${value}px`);
  trace(`QAM width · ${value}px`);
}

function setEvdevFallback(enabled) {
  evdevFallback = Boolean(enabled);
  trace(`Controller mode · ${evdevFallback ? "evdev-fallback" : "hidraw"}`);
}

function auditLayout() {
  const scroll = $("qam-scroll");
  if (!scroll || $("qam-panel").hidden) {
    return { open: false, scrollWidth: 0, clientWidth: 0, overflows: [] };
  }
  const bounds = scroll.getBoundingClientRect();
  const overflows = [];
  const controls = scroll.querySelectorAll("button,input,select,.deck-field,.deck-dropdown-trigger,.deck-slider");
  for (const el of controls) {
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 || rect.height === 0) continue;
    if (rect.right > bounds.right + 1.5 || rect.left < bounds.left - 1.5) {
      overflows.push({
        tag: el.tagName.toLowerCase(),
        text: (el.textContent || el.getAttribute("aria-label") || el.className || "").trim().slice(0, 48),
        left: Math.round(rect.left - bounds.left),
        right: Math.round(rect.right - bounds.right),
        width: Math.round(rect.width),
      });
    }
  }
  return {
    open: true,
    qamWidth: Math.round($("qam-body").getBoundingClientRect().width),
    scrollWidth: Math.round(scroll.scrollWidth),
    clientWidth: Math.round(scroll.clientWidth),
    overflows,
  };
}

async function call(method, ...args) {
  if (method === "get_hidraw_button_state") {
    const buttons = Array.from(new Set([...held.values(), ...taps]));
    taps.clear();
    return { success: true, buttons, evdev_fallback: evdevFallback };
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

function collectFocusableItems(container) {
  const elements = Array.from(
    container.querySelectorAll('button:not(:disabled),select:not(:disabled),input:not(:disabled),[tabindex="0"]')
  ).filter(el => el.getClientRects().length > 0 && !el.closest("[hidden]"));

  const groupIds = new WeakMap();
  let nextGroupId = 1;
  return elements.map((el, index) => {
    const row = el.closest("[data-flow-children]");
    let flow = "vertical";
    let groupId = null;
    if (row && container.contains(row)) {
      flow = row.getAttribute("data-flow-children") || "vertical";
      if (!groupIds.has(row)) groupIds.set(row, nextGroupId++);
      groupId = groupIds.get(row);
    }
    return {
      index,
      el,
      rect: el.getBoundingClientRect(),
      flow,
      groupId,
    };
  });
}

function handleMenuNavigation(button) {
  const menuEl = loader.menuElement();
  if (!menuEl) return false;
  if (button === "B") { loader.closeMenu(true); return true; }
  if (button === "A") { document.activeElement?.click(); return true; }
  const options = Array.from(menuEl.querySelectorAll('[role="option"]:not(:disabled)'));
  if (!options.length) return true;
  const idx = options.indexOf(document.activeElement);
  if (button === "DPAD_UP" || button === "DPAD_LEFT") {
    options[Math.max(0, (idx === -1 ? 0 : idx) - 1)]?.focus();
    return true;
  }
  if (button === "DPAD_DOWN" || button === "DPAD_RIGHT") {
    options[Math.min(options.length - 1, (idx === -1 ? -1 : idx) + 1)]?.focus();
    return true;
  }
  return true;
}

function routeButton(source, button, down) {
  if (!down) {
    if (!held.has(source)) return;
    held.delete(source);
    if (owner() === "Overlay") {
      // If ModalRoot consumes a fast B tap before the 80 ms hidraw poll samples it,
      // drop the unconsumed tap so a delayed poll cannot treat it as a second press.
      if (button === "B" && !Array.from(held.values()).includes("B")) {
        taps.delete("B");
      }
      loader.dispatchModalButton(button, false);
    }
    return;
  }
  if (held.has(source)) return;
  held.set(source, button);
  if (button === "QAM") { toggleQam(); return; }
  const target = owner();
  trace(target + " input · " + button);
  if (target === "Overlay") {
    taps.add(button);
    loader.dispatchModalButton(button, true);
    return;
  }
  if (button === trigger || ["L4", "L5", "R4", "R5"].includes(button)) {
    // Preserve short taps until the plugin's next 80 ms controller poll.
    taps.add(button);
    return;
  }
  if (target === "Menu") {
    handleMenuNavigation(button);
    return;
  }
  if (target === "Game") {
    if (["A", "DPAD_RIGHT", "DPAD_LEFT"].includes(button)) parent.stepScene(button === "DPAD_LEFT" ? -1 : 1);
    return;
  }
  if (button === "B") { back(); return; }
  if (target === "Route") return;
  if (button === "A") { document.activeElement?.click(); return; }
  if (["DPAD_LEFT", "DPAD_RIGHT", "DPAD_UP", "DPAD_DOWN"].includes(button)) {
    const delta = button === "DPAD_LEFT" || button === "DPAD_UP" ? -1 : 1;
    const field = document.activeElement;
    if ((button === "DPAD_LEFT" || button === "DPAD_RIGHT") && field?.matches?.("input[type=range]")) {
      if (delta > 0) field.stepUp();
      else field.stepDown();
      field.dispatchEvent(new Event("input", { bubbles: true }));
      field.dispatchEvent(new Event("change", { bubbles: true }));
      return;
    }
    const items = collectFocusableItems($("qam-panel"));
    const curIdx = items.findIndex(item => item.el === document.activeElement);
    const nextIdx = chooseNextFocusIndex(items, curIdx, button);
    items[nextIdx]?.el?.focus();
  }
}

const keyMap = {
  KeyQ: "QAM", Escape: "B", KeyB: "B", KeyA: "A", KeyX: "X", KeyY: "Y",
  BracketLeft: "L1", BracketRight: "R1", ArrowUp: "DPAD_UP", ArrowDown: "DPAD_DOWN",
  ArrowLeft: "DPAD_LEFT", ArrowRight: "DPAD_RIGHT",
};
function key(event, down) {
  if (!down) {
    const activeButton = held.get(event.code);
    if (!activeButton) return false;
    routeButton(event.code, activeButton, false);
    return true;
  }
  const editing = event.target.matches?.("input,select,textarea");
  if (editing && event.code !== "Escape" || event.altKey || event.ctrlKey || event.metaKey) return false;
  const button = event.code === "KeyR" ? trigger : keyMap[event.code];
  if (!button || button === "NONE") return false;
  routeButton(event.code, button, true);
  return true;
}
for (const [event, down] of [["keydown", true], ["keyup", false]]) {
  window.addEventListener(event, e => { if (key(e, down)) { e.preventDefault(); e.stopPropagation(); } }, true);
}
window.addEventListener("blur", () => {
  for (const [source, button] of Array.from(held.entries())) {
    routeButton(source, button, false);
  }
  held.clear();
  taps.clear();
});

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
window.session = {
  setScene,
  toggleQam,
  closeQam,
  read,
  triggerButton,
  key,
  reload,
  setQamWidth,
  setEvdevFallback,
  setRunningApp: app => loader.setRunningApp(app),
  auditLayout,
  stats: () => ({ ...loader.stats(), evdevFallback }),
};
parent.simReady?.();
renderMenu();
void reload();
setInterval(() => void reload(false), 1000);
requestAnimationFrame(sampleGamepad);
window.addEventListener("pagehide", () => instance?.onDismount?.());
