import { useEffect, useRef, type MouseEvent, type PointerEvent as ReactPointerEvent } from "react";
import { shortcutManager } from "../utils/shortcutManager";
import { exceedsTapThreshold, shouldActivateOnPointerUp } from "../utils/touchInteraction";

type Press = {
  id: number;
  x: number;
  y: number;
  axis?: "x" | "y";
  button: HTMLButtonElement | null;
  scroll: HTMLElement | null;
  scrollTop: number;
};

// Keep activation on each button's normal click action. Steam can deliver a
// pointer release without a click, or follow it with a compatibility click.
export function useOverlayGestures(visible: boolean) {
  const cardRef = useRef<HTMLDivElement>(null);
  const press = useRef<Press | null>(null);
  const consumed = useRef(false);
  const fingers = useRef(new Set<number>());

  useEffect(() => {
    const win = cardRef.current?.ownerDocument.defaultView;
    if (!visible || !win) return;
    const active = fingers.current;
    const clear = () => {
      if (press.current) consumed.current = true;
      press.current = null;
      active.clear();
      shortcutManager.setTouchActive(false);
    };
    // A release outside the card or opening a Steam menu can interrupt a tap.
    const release = (e: PointerEvent) => {
      if (press.current?.id === e.pointerId) clear();
      else if (active.delete(e.pointerId) && !active.size) shortcutManager.setTouchActive(false);
    };
    win.addEventListener("blur", clear);
    win.addEventListener("pointerup", release);
    win.addEventListener("pointercancel", release);
    return () => {
      win.removeEventListener("blur", clear);
      win.removeEventListener("pointerup", release);
      win.removeEventListener("pointercancel", release);
      clear();
    };
  }, [visible]);

  function start(e: ReactPointerEvent) {
    if (e.button !== 0) return;
    if (e.pointerType === "touch") {
      fingers.current.add(e.pointerId);
      shortcutManager.setTouchActive(true);
    } else {
      shortcutManager.resetAutoDismiss();
    }
    press.current = null;
    consumed.current = !e.isPrimary || fingers.current.size > 1;
    if (consumed.current) return;
    const target = e.target as Element;
    const scroll = target.closest<HTMLElement>("[data-overlay-scroll]");
    press.current = {
      id: e.pointerId, x: e.clientX, y: e.clientY,
      button: target.closest("button"), scroll, scrollTop: scroll?.scrollTop ?? 0,
    };
    if (e.pointerType === "mouse" && e.isTrusted && target.isConnected) target.setPointerCapture(e.pointerId);
  }

  function move(e: ReactPointerEvent) {
    const p = press.current;
    if (!p || p.id !== e.pointerId) return;
    if (!p.axis && exceedsTapThreshold(p.x, p.y, e.clientX, e.clientY)) {
      p.axis = Math.abs(e.clientY - p.y) >= Math.abs(e.clientX - p.x) ? "y" : "x";
      consumed.current = true;
    }
    // Touch scrolls natively. Steam can also report a drag as a held mouse.
    if (p.axis === "y" && p.scroll && e.pointerType === "mouse") {
      p.scroll.scrollTop = p.scrollTop + p.y - e.clientY;
    }
  }

  function finish(e: ReactPointerEvent) {
    if (fingers.current.delete(e.pointerId) && !fingers.current.size) shortcutManager.setTouchActive(false);
    const p = press.current;
    if (!p || p.id !== e.pointerId) return;
    if (e.type === "pointercancel") {
      press.current = null;
      consumed.current = true;
      return;
    }
    move(e); // Some short flicks have no intermediate move event.
    press.current = null;
    if (!p.button) return;
    consumed.current = true;
    if (p.button === (e.target as Element).closest("button") &&
        shouldActivateOnPointerUp({ moved: !!p.axis, button: e.button, pointerType: e.pointerType })) {
      p.button.click();
    }
  }

  return {
    ref: cardRef,
    onPointerDownCapture: start,
    onPointerMoveCapture: move,
    onPointerUpCapture: finish,
    onPointerCancelCapture: finish,
    onClickCapture(e: MouseEvent) {
      shortcutManager.resetAutoDismiss();
      // A new press resets this guard immediately. Keyboard and programmatic
      // clicks have neither a click count nor a pointer type.
      if (consumed.current && (e.detail > 0 || (e.nativeEvent as PointerEvent).pointerType)) {
        e.preventDefault();
        e.stopPropagation();
      }
    },
  };
}
