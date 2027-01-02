// Pure, DOM-free Gaming Mode / @decky/ui model helpers shared by the simulator and Node tests.

export const GAMEPAD_BUTTON = Object.freeze({
  INVALID: 0,
  OK: 1,
  CANCEL: 2,
  SECONDARY: 3,
  OPTIONS: 4,
  BUMPER_LEFT: 5,
  BUMPER_RIGHT: 6,
  TRIGGER_LEFT: 7,
  TRIGGER_RIGHT: 8,
  DIR_UP: 9,
  DIR_DOWN: 10,
  DIR_LEFT: 11,
  DIR_RIGHT: 12,
  SELECT: 13,
  START: 14,
  LSTICK_CLICK: 15,
  RSTICK_CLICK: 16,
  LSTICK_TOUCH: 17,
  RSTICK_TOUCH: 18,
  LPAD_TOUCH: 19,
  LPAD_CLICK: 20,
  RPAD_TOUCH: 21,
  RPAD_CLICK: 22,
  REAR_LEFT_UPPER: 23,
  REAR_LEFT_LOWER: 24,
  REAR_RIGHT_UPPER: 25,
  REAR_RIGHT_LOWER: 26,
  STEAM_GUIDE: 27,
  STEAM_QUICK_MENU: 28,
});

export const EFOCUS_SOURCE = Object.freeze({
  GAMEPAD: 0,
  KEYBOARD: 1,
  APPLICATION: 2,
  BROWSER: 3,
});

export const NAV_ENTRY_POSITION = Object.freeze({
  FIRST: 0,
  LAST: 1,
  MAINTAIN_X: 2,
  MAINTAIN_Y: 3,
  PREFERRED_CHILD: 4,
});

export const BUTTON_TO_GAMEPAD = Object.freeze({
  A: GAMEPAD_BUTTON.OK,
  B: GAMEPAD_BUTTON.CANCEL,
  X: GAMEPAD_BUTTON.SECONDARY,
  Y: GAMEPAD_BUTTON.OPTIONS,
  L1: GAMEPAD_BUTTON.BUMPER_LEFT,
  R1: GAMEPAD_BUTTON.BUMPER_RIGHT,
  L2: GAMEPAD_BUTTON.TRIGGER_LEFT,
  R2: GAMEPAD_BUTTON.TRIGGER_RIGHT,
  DPAD_UP: GAMEPAD_BUTTON.DIR_UP,
  DPAD_DOWN: GAMEPAD_BUTTON.DIR_DOWN,
  DPAD_LEFT: GAMEPAD_BUTTON.DIR_LEFT,
  DPAD_RIGHT: GAMEPAD_BUTTON.DIR_RIGHT,
  SELECT: GAMEPAD_BUTTON.SELECT,
  START: GAMEPAD_BUTTON.START,
  L4: GAMEPAD_BUTTON.REAR_LEFT_UPPER,
  L5: GAMEPAD_BUTTON.REAR_LEFT_LOWER,
  R4: GAMEPAD_BUTTON.REAR_RIGHT_UPPER,
  R5: GAMEPAD_BUTTON.REAR_RIGHT_LOWER,
  STEAM: GAMEPAD_BUTTON.STEAM_GUIDE,
  QAM: GAMEPAD_BUTTON.STEAM_QUICK_MENU,
});

// Mirrors Gamescope composition tiers surfaced via Steam's UIComposition requests.
export const COMPOSITION_NAMES = Object.freeze([
  "hidden",
  "notification",
  "overlay",
  "opaque",
  "keyboard",
]);

export function compositionEffect(level) {
  const numeric = Number.isFinite(level) ? Math.max(0, Math.floor(level)) : 0;
  return {
    level: numeric,
    name: COMPOSITION_NAMES[numeric] ?? String(numeric),
    visible: numeric > 0,
    blocksGameInput: numeric >= 2,
  };
}

export function flattenDropdownOptions(rgOptions = []) {
  const flat = [];
  for (const option of rgOptions) {
    if (!option) continue;
    if (Array.isArray(option.options)) {
      flat.push(...flattenDropdownOptions(option.options));
    } else {
      flat.push(option);
    }
  }
  return flat;
}

export function findDropdownOption(rgOptions = [], selectedOption) {
  return flattenDropdownOptions(rgOptions).find(option => option.data === selectedOption) ?? null;
}

export function resolveSliderNotches({ min = 0, max = 100, value = 0, notchCount = 0, notchLabels = [] }) {
  const span = max - min;
  const pct = span > 0 ? Math.max(0, Math.min(100, ((value - min) / span) * 100)) : 0;
  const count = Number.isInteger(notchCount) && notchCount >= 2 ? notchCount : 0;
  const labelMap = new Map();
  for (const entry of notchLabels || []) {
    if (entry && Number.isInteger(entry.notchIndex)) {
      labelMap.set(entry.notchIndex, String(entry.label));
    }
  }
  const notches = [];
  for (let i = 0; i < count; i++) {
    notches.push({
      index: i,
      pct: (i / (count - 1)) * 100,
      label: labelMap.get(i) ?? null,
    });
  }
  return { pct, notches };
}

function centerOf(rect) {
  return {
    x: (rect.left + rect.right) / 2,
    y: (rect.top + rect.bottom) / 2,
  };
}

function hasGeometry(rect) {
  return rect && (rect.right > rect.left || rect.bottom > rect.top);
}

/**
 * Resolve the next focused index for a D-pad direction.
 * - Left/Right stay within a `flow-children="horizontal"` container (e.g., tabs or action rows).
 * - Up/Down pick the nearest row vertically and prefer closest horizontal alignment (MAINTAIN_X).
 * - Falls back to linear DOM order when elements lack geometry.
 */
export function chooseNextFocusIndex(items, currentIndex, direction) {
  if (!Array.isArray(items) || items.length === 0) return -1;
  if (currentIndex < 0 || currentIndex >= items.length) {
    return direction === "DPAD_UP" || direction === "DPAD_LEFT" ? items.length - 1 : 0;
  }

  const current = items[currentIndex];
  const isHorizontal = direction === "DPAD_LEFT" || direction === "DPAD_RIGHT";
  const step = direction === "DPAD_LEFT" || direction === "DPAD_UP" ? -1 : 1;

  if (isHorizontal) {
    if (current.flow !== "horizontal") return currentIndex;
    const siblings = items.filter(item => item.groupId === current.groupId && item.groupId !== null);
    const pos = siblings.indexOf(current);
    if (pos === -1) return currentIndex;
    const nextPos = Math.max(0, Math.min(siblings.length - 1, pos + step));
    return siblings[nextPos].index;
  }

  if (!items.every(item => hasGeometry(item.rect))) {
    return Math.max(0, Math.min(items.length - 1, currentIndex + step));
  }

  const cur = centerOf(current.rect);
  const candidates = items.filter(item => {
    if (item.index === current.index) return false;
    // Skip siblings on the same horizontal row when stepping Up/Down.
    if (current.flow === "horizontal" && current.groupId !== null && item.groupId === current.groupId) {
      return false;
    }
    const c = centerOf(item.rect);
    const dy = c.y - cur.y;
    return step < 0 ? dy < -2 : dy > 2;
  });
  if (candidates.length === 0) return currentIndex;

  let best = candidates[0];
  let bestScore = Infinity;
  for (const cand of candidates) {
    const c = centerOf(cand.rect);
    const dy = Math.abs(c.y - cur.y);
    const dx = Math.abs(c.x - cur.x);
    // Heavily favor the nearest row vertically, then align horizontally within that row.
    const score = dy * 10 + dx;
    if (score < bestScore) {
      bestScore = score;
      best = cand;
    }
  }
  return best.index;
}
