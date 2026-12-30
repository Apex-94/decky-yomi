// Pure, stateless touch-interaction and gesture classification helpers.
// Kept free of DOM, timers, and React so every rule is unit-testable.

export type InputMode = "controller" | "touch";
export type WordTapAction = "select" | "open_details" | "open_grammar" | "noop";
export type SwipeDirection = "left" | "right" | "none";

export const TAP_MOVE_THRESHOLD_PX = 10;
export const SWIPE_MIN_DISTANCE_PX = 56;
export const SWIPE_AXIS_RATIO = 1.5;
export const SYNTHETIC_CLICK_WINDOW_MS = 450;
export const LONG_PRESS_DURATION_MS = 500;

/**
 * Decide what tapping a Japanese word or particle should do:
 * - Particle anywhere -> select it and open Grammar & AI.
 * - Already-selected word in Compact -> open Details.
 * - Another word in Compact or expanded Details -> select it in place.
 */
export function resolveWordTapAction(params: {
  tappedIdx: number;
  selectedIdx: number;
  detailsOpen: boolean;
  isParticle: boolean;
}): WordTapAction {
  if (params.tappedIdx < 0) return "noop";
  if (params.isParticle) return "open_grammar";
  if (!params.detailsOpen && params.tappedIdx === params.selectedIdx) {
    return "open_details";
  }
  return "select";
}

export function exceedsTapThreshold(
  startX: number,
  startY: number,
  endX: number,
  endY: number,
  maxMovePx: number = TAP_MOVE_THRESHOLD_PX
): boolean {
  const dx = endX - startX;
  const dy = endY - startY;
  return Math.hypot(dx, dy) > maxMovePx;
}

export function classifySwipeGesture(
  dx: number,
  dy: number,
  minDistance: number = SWIPE_MIN_DISTANCE_PX,
  axisRatio: number = SWIPE_AXIS_RATIO
): SwipeDirection {
  const absX = Math.abs(dx);
  const absY = Math.abs(dy);
  if (absX < minDistance || absX < absY * axisRatio) return "none";
  return dx < 0 ? "left" : "right";
}

export function isDuplicateSyntheticClick(
  lastTouchAt: number,
  now: number,
  windowMs: number = SYNTHETIC_CLICK_WINDOW_MS
): boolean {
  return lastTouchAt > 0 && now >= lastTouchAt && now - lastTouchAt < windowMs;
}

export function resolveInputModeTransition(
  current: InputMode,
  requested: InputMode,
  touchActive: boolean
): { next: InputMode; pending: InputMode | null } {
  if (requested === current) {
    return { next: current, pending: null };
  }
  if (touchActive) {
    // Never resize controls underneath an active finger.
    return { next: current, pending: requested };
  }
  return { next: requested, pending: null };
}
