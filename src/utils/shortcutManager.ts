import { Router } from "@decky/ui";
import { call } from "@decky/api";
import type { AnalysisResult, Settings } from "./types";

export interface RegionPreview {
  visible: boolean;
  x: number;
  y: number;
  w: number;
  h: number;
  pinned?: boolean;
}

export interface OverlayState {
  visible: boolean;
  loading: boolean;
  loadingMessage: string;
  result: AnalysisResult | null;
  error: string | null;
  holding: boolean;
  triggerButton: string;
  detailsOpen: boolean;
  regionPreview: RegionPreview;
}

export function resolveRegionBox(
  settings: Partial<
    Pick<
      Settings,
      "ocr_mode" | "custom_region_x" | "custom_region_y" | "custom_region_w" | "custom_region_h"
    >
  >
): { x: number; y: number; w: number; h: number } {
  const mode = settings.ocr_mode || "bottom_30";
  switch (mode) {
    case "fullscreen":
      return { x: 0, y: 0, w: 100, h: 100 };
    case "bottom_40":
      return { x: 0, y: 60, w: 100, h: 40 };
    case "center":
      return { x: 15, y: 25, w: 70, h: 50 };
    case "custom":
      return {
        x: settings.custom_region_x ?? 0,
        y: settings.custom_region_y ?? 70,
        w: settings.custom_region_w ?? 100,
        h: settings.custom_region_h ?? 30,
      };
    case "auto":
      return { x: 0, y: 0, w: 100, h: 100 };
    case "bottom_30":
    case "region":
    default:
      return { x: 0, y: 70, w: 100, h: 30 };
  }
}

export type OverlayAction =
  | "prev_word"
  | "next_word"
  | "prev_defined"
  | "next_defined"
  | "prev_entry"
  | "next_entry"
  | "save_word"
  | "toggle_details"
  | "back"
  | "recapture"
  | "dismiss";

type StateListener = (state: OverlayState) => void;
type ActionListener = (action: OverlayAction) => void;

const STEAM_INPUT_BUTTON_MAP: Record<number, string> = {
  0: "A",
  1: "B",
  2: "X",
  3: "Y",
  4: "DPAD_UP",
  5: "DPAD_RIGHT",
  6: "DPAD_DOWN",
  7: "DPAD_LEFT",
  8: "START",
  9: "SELECT",
  28: "L2",
  29: "R2",
  30: "L1",
  31: "R1",
  32: "L5",
  33: "R5",
  34: "STEAM",
  35: "SELECT",
  36: "START",
  44: "L4",
  45: "R4",
};

class ShortcutManager {
  private static readonly AUTO_DISMISS_MS = 30000;
  private static readonly DETAILS_AUTO_DISMISS_MS = 120000;
  private static readonly INTERACTION_THROTTLE_MS = 500;

  private pollTimer: ReturnType<typeof setInterval> | null = null;
  private holdStartTime: number | null = null;
  private isTriggered = false;
  private listeners: Set<StateListener> = new Set();
  private actionListeners: Set<ActionListener> = new Set();
  private autoDismissTimer: ReturnType<typeof setTimeout> | null = null;
  private autoDismissPaused = false;
  private lastInteractionResetAt = 0;
  private previewTimer: ReturnType<typeof setTimeout> | null = null;
  private prevButtons: Set<string> = new Set();
  private navRepeatState: { button: string; nextAt: number } | null = null;
  private pendingBRelease = false;
  private ignoreCancelUntil = 0;
  private hidrawActive = false;
  private releaseFallbackTimer: ReturnType<typeof setTimeout> | null = null;
  private steamInputButtons: Set<string> = new Set();
  private steamInputReg: { unregister?: () => void } | null = null;

  private state: OverlayState = {
    visible: false,
    loading: false,
    loadingMessage: "",
    result: null,
    error: null,
    holding: false,
    triggerButton: "L4",
    detailsOpen: false,
    regionPreview: { visible: false, x: 0, y: 70, w: 100, h: 30, pinned: false },
  };

  private currentTrigger: string = "L4";
  private isRunning = false;

  public updateResult(result: AnalysisResult): void {
    this.updateState({ result, error: null });
    this.resetAutoDismiss(30000);
  }

  constructor() {
    this.refreshSettings();
  }

  public async refreshSettings(): Promise<void> {
    try {
      const settings = await call<[], Settings>("get_settings");
      if (settings && settings.hotkey_trigger) {
        this.currentTrigger = settings.hotkey_trigger;
      }
    } catch {
      this.currentTrigger = "L4";
    }
  }

  public getState(): OverlayState {
    return { ...this.state };
  }

  public subscribe(listener: StateListener): () => void {
    this.listeners.add(listener);
    listener(this.getState());
    return () => {
      this.listeners.delete(listener);
    };
  }

  public onAction(listener: ActionListener): () => void {
    this.actionListeners.add(listener);
    return () => {
      this.actionListeners.delete(listener);
    };
  }

  private emitAction(action: OverlayAction): void {
    this.resetAutoDismiss();
    this.actionListeners.forEach((fn) => fn(action));
  }

  public resetAutoDismiss(ms?: number): void {
    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }
    this.lastInteractionResetAt = Date.now();
    if (this.state.visible && !this.state.loading && !this.autoDismissPaused) {
      const timeoutMs =
        ms ??
        (this.state.detailsOpen
          ? ShortcutManager.DETAILS_AUTO_DISMISS_MS
          : ShortcutManager.AUTO_DISMISS_MS);
      this.autoDismissTimer = setTimeout(() => {
        this.dismiss();
      }, timeoutMs);
    }
  }

  public notifyInteraction(): void {
    const now = Date.now();
    if (now - this.lastInteractionResetAt < ShortcutManager.INTERACTION_THROTTLE_MS) {
      return;
    }
    this.resetAutoDismiss();
  }

  public setAutoDismissPaused(paused: boolean): void {
    if (this.autoDismissPaused === paused) return;
    this.autoDismissPaused = paused;
    if (paused) {
      if (this.autoDismissTimer) {
        clearTimeout(this.autoDismissTimer);
        this.autoDismissTimer = null;
      }
    } else {
      this.resetAutoDismiss();
    }
  }

  private updateState(partial: Partial<OverlayState>): void {
    this.state = { ...this.state, ...partial };
    const current = this.getState();
    this.listeners.forEach((fn) => fn(current));
  }

  public start(): void {
    if (this.isRunning) return;
    this.isRunning = true;
    this.refreshSettings();

    this.subscribeSteamInput();

    this.pollTimer = setInterval(async () => {
      await this.pollButtons();
    }, 80);
  }

  private subscribeSteamInput(): void {
    if (this.steamInputReg) return;
    try {
      const regFn = (window as any)?.SteamClient?.Input?.RegisterForControllerInputMessages;
      if (typeof regFn === "function") {
        this.steamInputReg = regFn((_controllerIndex: number, buttonCode: number, pressed: boolean) => {
          const name = STEAM_INPUT_BUTTON_MAP[buttonCode];
          if (!name) return;
          if (pressed) {
            this.steamInputButtons.add(name);
          } else {
            this.steamInputButtons.delete(name);
          }
        });
      }
    } catch {
      // Ignore if SteamClient.Input is unavailable or changed
    }
  }

  public stop(): void {
    this.isRunning = false;
    if (this.steamInputReg) {
      try {
        this.steamInputReg.unregister?.();
      } catch {
        // Ignore cleanup errors
      }
      this.steamInputReg = null;
    }
    this.steamInputButtons.clear();
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
    }
    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }
    if (this.previewTimer) {
      clearTimeout(this.previewTimer);
      this.previewTimer = null;
    }
  }

  public showRegionPreview(
    box: { x: number; y: number; w: number; h: number },
    pinned = false
  ): void {
    if (this.previewTimer) {
      clearTimeout(this.previewTimer);
      this.previewTimer = null;
    }
    const clampedX = Math.max(0, Math.min(95, box.x));
    const clampedY = Math.max(0, Math.min(95, box.y));
    const clampedW = Math.max(5, Math.min(100 - clampedX, box.w));
    const clampedH = Math.max(5, Math.min(100 - clampedY, box.h));

    this.updateState({
      regionPreview: {
        visible: true,
        x: clampedX,
        y: clampedY,
        w: clampedW,
        h: clampedH,
        pinned,
      },
    });

    if (!pinned) {
      this.previewTimer = setTimeout(() => {
        this.hideRegionPreview();
      }, 4500);
    }
  }

  public hideRegionPreview(): void {
    if (this.previewTimer) {
      clearTimeout(this.previewTimer);
      this.previewTimer = null;
    }
    if (this.state.regionPreview.visible) {
      this.updateState({
        regionPreview: { ...this.state.regionPreview, visible: false, pinned: false },
      });
    }
  }

  public setDetailsOpen(open: boolean): void {
    if (!open) {
      this.autoDismissPaused = false;
    }
    if (this.state.detailsOpen !== open) {
      this.updateState({ detailsOpen: open });
    }
    this.resetAutoDismiss();
  }

  public closeDetails(): void {
    if (this.state.detailsOpen) {
      this.ignoreCancelUntil = Date.now() + 300;
      this.setDetailsOpen(false);
      this.emitAction("back");
    }
  }

  public shouldIgnoreModalCancel(): boolean {
    return Date.now() < this.ignoreCancelUntil;
  }

  public isHidrawButtonPressed(button: string): boolean {
    return this.prevButtons.has(button);
  }

  public async requestDismissAfterRelease(): Promise<void> {
    if (this.shouldIgnoreModalCancel()) return;
    if (this.state.detailsOpen) {
      this.closeDetails();
      return;
    }
    if (!this.hidrawActive) {
      this.dismiss();
      return;
    }
    try {
      const res = await call<[], { success: boolean; buttons: string[] }>("get_hidraw_button_state");
      if (res?.success && Array.isArray(res.buttons) && res.buttons.includes("B")) {
        this.pendingBRelease = true;
        if (this.releaseFallbackTimer) clearTimeout(this.releaseFallbackTimer);
        this.releaseFallbackTimer = setTimeout(() => {
          this.releaseFallbackTimer = null;
          if (this.pendingBRelease) {
            this.pendingBRelease = false;
            if (this.state.detailsOpen) {
              this.closeDetails();
            } else {
              this.dismiss();
            }
          }
        }, 350);
        return;
      }
    } catch {
      // Fallback to immediate dismiss if hidraw query fails
    }
    this.dismiss();
  }

  public dismiss(): void {
    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }
    if (this.releaseFallbackTimer) {
      clearTimeout(this.releaseFallbackTimer);
      this.releaseFallbackTimer = null;
    }
    this.autoDismissPaused = false;
    this.pendingBRelease = false;
    this.updateState({
      visible: false,
      loading: false,
      error: null,
      detailsOpen: false,
    });
  }

  public async triggerCapture(region?: any): Promise<void> {
    if (this.state.loading) return;

    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }
    this.autoDismissPaused = false;

    // Ensure holding badge & region guide are hidden before taking screenshot
    this.hideRegionPreview();
    this.pendingBRelease = false;
    this.updateState({
      visible: false,
      holding: false,
      loading: true,
      loadingMessage: "Capturing screen...",
      error: null,
      result: null,
      detailsOpen: false,
    });

    // Give Gamescope/CEF a frame (~90ms) to paint without any overlay before PipeWire captures
    await new Promise((r) => setTimeout(r, 90));

    // Show the loading indicator only after capture_screen (~230ms) has grabbed the clean frame
    const loadingRevealTimer = setTimeout(() => {
      if (this.state.loading) {
        this.updateState({
          visible: true,
          loadingMessage: "Reading Japanese dialogue...",
        });
      }
    }, 450);

    try {
      const result = await call<[region: any, appId?: string], AnalysisResult>(
        "capture_and_analyze",
        region ?? null,
        String((Router as any)?.MainRunningApp?.appid ?? "")
      );
      clearTimeout(loadingRevealTimer);

      if (result.error) {
        this.updateState({
          visible: true,
          loading: false,
          error: result.error,
          result: null,
        });
      } else {
        this.updateState({
          visible: true,
          loading: false,
          result,
          error: null,
        });

        // Auto-dismiss after 30s of inactivity
        this.resetAutoDismiss(30000);
      }
    } catch (e) {
      clearTimeout(loadingRevealTimer);
      this.updateState({
        visible: true,
        loading: false,
        error: String(e),
        result: null,
      });
    }
  }

  private handleOverlayNavigation(buttons: Set<string>): void {
    const now = Date.now();
    const newlyPressed = new Set<string>();
    buttons.forEach((b) => {
      if (!this.prevButtons.has(b)) newlyPressed.add(b);
    });

    if (newlyPressed.has("B")) {
      this.pendingBRelease = true;
      return;
    }
    if (this.pendingBRelease) {
      if (buttons.has("B")) {
        return;
      }
      this.pendingBRelease = false;
      if (this.releaseFallbackTimer) {
        clearTimeout(this.releaseFallbackTimer);
        this.releaseFallbackTimer = null;
      }
      if (this.state.detailsOpen) {
        this.closeDetails();
      } else {
        this.dismiss();
      }
      return;
    }
    if (this.state.error || !this.state.result) {
      if (newlyPressed.has("Y")) {
        this.emitAction("recapture");
      } else if (newlyPressed.size > 0) {
        this.resetAutoDismiss();
      }
      return;
    }

    // Any non-dismiss controller button press counts as user interaction
    if (newlyPressed.size > 0) {
      this.resetAutoDismiss();
    }

    // Single-press actions
    if (newlyPressed.has("A")) {
      this.emitAction("save_word");
    } else if (newlyPressed.has("X")) {
      this.setDetailsOpen(!this.state.detailsOpen);
      this.emitAction("toggle_details");
    } else if (newlyPressed.has("Y")) {
      this.emitAction("recapture");
    } else if (!this.state.detailsOpen && newlyPressed.has("L1")) {
      this.emitAction("prev_defined");
    } else if (!this.state.detailsOpen && newlyPressed.has("R1")) {
      this.emitAction("next_defined");
    } else if (newlyPressed.has("DPAD_UP")) {
      this.emitAction("prev_entry");
    } else if (newlyPressed.has("DPAD_DOWN")) {
      this.emitAction("next_entry");
    }

    if (this.state.detailsOpen) {
      this.navRepeatState = null;
      return;
    }

    // D-pad Left/Right with hold-to-repeat
    const dirBtn = buttons.has("DPAD_LEFT")
      ? "DPAD_LEFT"
      : buttons.has("DPAD_RIGHT")
      ? "DPAD_RIGHT"
      : null;

    if (dirBtn) {
      if (newlyPressed.has(dirBtn)) {
        this.emitAction(dirBtn === "DPAD_LEFT" ? "prev_word" : "next_word");
        this.navRepeatState = { button: dirBtn, nextAt: now + 340 };
      } else if (this.navRepeatState && this.navRepeatState.button === dirBtn && now >= this.navRepeatState.nextAt) {
        this.emitAction(dirBtn === "DPAD_LEFT" ? "prev_word" : "next_word");
        this.navRepeatState = { button: dirBtn, nextAt: now + 120 };
      }
    } else {
      this.navRepeatState = null;
    }
  }

  private async pollButtons(): Promise<void> {
    if (this.currentTrigger === "none" && !this.state.visible) return;

    try {
      const res = await call<[], { success: boolean; buttons: string[] }>(
        "get_hidraw_button_state"
      );
      const hidrawOk = Boolean(res && res.success);
      this.hidrawActive = hidrawOk;

      const buttons = new Set<string>(hidrawOk ? (res.buttons || []) : []);
      this.steamInputButtons.forEach((b) => buttons.add(b));
      if (!hidrawOk && !this.steamInputReg) {
        return;
      }

      if (this.state.visible && !this.state.loading) {
        this.handleOverlayNavigation(buttons);
      } else {
        this.navRepeatState = null;
      }

      const isTargetPressed = this.currentTrigger !== "none" && this.isTriggerActive(buttons);

      if (isTargetPressed) {
        const now = Date.now();
        if (this.holdStartTime === null) {
          this.holdStartTime = now;
          this.isTriggered = false;
          if (!this.state.visible) {
            this.updateState({ holding: true, triggerButton: this.currentTrigger });
          }
        } else if (!this.isTriggered && now - this.holdStartTime >= 380) {
          // Held for >= 380ms
          this.isTriggered = true;
          this.updateState({ holding: false });
          this.handleShortcutFired();
        }
      } else {
        if (this.holdStartTime !== null) {
          this.updateState({ holding: false });
        }
        this.holdStartTime = null;
        this.isTriggered = false;
      }

      this.prevButtons = buttons;
    } catch {
      // Ignore polling errors
    }
  }

  private isTriggerActive(buttons: Set<string>): boolean {
    switch (this.currentTrigger) {
      case "L4":
        return buttons.has("L4");
      case "R4":
        return buttons.has("R4");
      case "L5":
        return buttons.has("L5");
      case "R5":
        return buttons.has("R5");
      case "select":
        return buttons.has("SELECT");
      default:
        return buttons.has("L4");
    }
  }

  private handleShortcutFired(): void {
    if (this.state.visible) {
      // If overlay is already up, pressing the shortcut dismisses it
      this.dismiss();
    } else {
      // Trigger new capture
      this.triggerCapture();
    }
  }
}

export const shortcutManager = new ShortcutManager();
