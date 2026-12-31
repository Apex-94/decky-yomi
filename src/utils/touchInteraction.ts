// Pure, stateless touch tap helpers kept free of DOM, timers, and React.

export const TAP_MOVE_THRESHOLD_PX = 18;
export const SYNTHETIC_CLICK_WINDOW_MS = 450;

export function exceedsTapThreshold(
  startX: number,
  startY: number,
  endX: number,
  endY: number,
  maxMovePx: number = TAP_MOVE_THRESHOLD_PX
): boolean {
  return Math.hypot(endX - startX, endY - startY) > maxMovePx;
}

export function shouldActivateOnPointerUp(params: {
  moved: boolean;
  button?: number;
  pointerType?: string;
}): boolean {
  if (params.moved) return false;
  if (params.pointerType === "mouse" && params.button !== undefined && params.button !== 0) {
    return false;
  }
  return true;
}

export function isDuplicateTargetClick(
  last: { key: string; at: number } | null,
  key: string,
  now: number,
  windowMs: number = SYNTHETIC_CLICK_WINDOW_MS
): boolean {
  return Boolean(last && last.key === key && last.at > 0 && now >= last.at && now - last.at < windowMs);
}
