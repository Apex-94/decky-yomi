import { Router } from "@decky/ui";
import { call as deckyCall } from "@decky/api";
import type { BackendRPC, BackendRoute } from "./rpc";

const call = <K extends BackendRoute>(
  route: K,
  ...args: BackendRPC[K]["args"]
): Promise<BackendRPC[K]["returns"]> =>
  deckyCall<BackendRPC[K]["args"], BackendRPC[K]["returns"]>(route, ...args);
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
  const mode = settings.ocr_mode || "auto";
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
  private lastSampleMs: number | undefined;
  private navigationReady = false;
  private prevButtons: Set<string> = new Set();
  private navRepeatState: { button: string; nextAt: number } | null = null;
  // A modal release can arrive before the poll that sampled the same press.
  private backState: "idle" | "held" | "consumed" = "idle";
  private pendingYRelease = false;
  private ignoreCancelUntil = 0;
  private hidrawActive = false;
  private releaseFallbackTimer: ReturnType<typeof setTimeout> | null = null;
  private settingsLoaded = false;
  private settingsVisible = false;
  private inputRevision = 0;
  private waitForTriggerRelease = false;
  private evdevFallback = false;
  private modalMounted = false;
  private captureId = 0;
  private closeOnRelease = false;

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

  public setTrigger(trigger: Settings["hotkey_trigger"]): void {
    if (trigger === this.currentTrigger) return;
    this.currentTrigger = trigger;
    this.resetTriggerHold();
  }

  public setSettingsVisible(visible: boolean): void {
    if (this.settingsVisible === visible) return;
    this.settingsVisible = visible;
    if (visible) {
      this.resetTriggerHold();
      // A capture started just before the menu opened must not take focus later.
      if (this.state.loading) this.dismiss();
    }
  }

  private resetTriggerHold(): void {
    this.inputRevision++;
    this.lastSampleMs = undefined;
    this.navigationReady = false;
    this.waitForTriggerRelease = true;
    this.closeOnRelease = false;
    this.holdStartTime = null;
    this.isTriggered = false;
    this.updateState({ holding: false, triggerButton: this.currentTrigger });
  }

  public async refreshSettings(): Promise<void> {
    const revision = this.inputRevision;
    try {
      const settings = await call("get_settings");
      if (revision !== this.inputRevision) return;
      if (settings && settings.hotkey_trigger) {
        this.setTrigger(settings.hotkey_trigger);
      }
      this.settingsLoaded = true;
    } catch {
      if (revision === this.inputRevision) this.settingsLoaded = false;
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

    this.pollTimer = setInterval(async () => {
      await this.pollButtons();
    }, 80);
  }

  public stop(): void {
    this.isRunning = false;
    this.dismiss();
    if (this.pollTimer) {
      clearInterval(this.pollTimer);
      this.pollTimer = null;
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

  public closeDetails(source: "modal" | "direct" = "direct"): void {
    if (this.state.detailsOpen) {
      this.ignoreCancelUntil = Date.now() + 300;
      this.backState = source === "modal" ? "consumed" : "idle";
      if (this.releaseFallbackTimer) {
        clearTimeout(this.releaseFallbackTimer);
        this.releaseFallbackTimer = null;
      }
      this.setDetailsOpen(false);
      this.emitAction("back");
    }
  }

  public beginModalCancel(): void {
    // A new down edge distinguishes a second tap even between two polls.
    this.ignoreCancelUntil = 0;
    if (this.backState === "consumed") this.backState = "idle";
  }

  public shouldIgnoreModalCancel(): boolean {
    return Date.now() < this.ignoreCancelUntil;
  }

  public isHidrawButtonPressed(button: string): boolean {
    return this.prevButtons.has(button);
  }

  public handleModalClosed(): void {
    // A previous result modal can finish closing during a re-read.
    if (!this.state.loading) this.dismiss();
  }

  public async requestDismissAfterRelease(explicitBack = false): Promise<void> {
    if (this.state.loading && !explicitBack && this.backState !== "held") return;
    if (!this.state.visible || this.shouldIgnoreModalCancel()) return;
    const captureId = this.captureId;
    if (this.state.detailsOpen) {
      this.closeDetails("modal");
      return;
    }
    if (!this.hidrawActive) {
      this.dismiss();
      return;
    }
    try {
      const res = await call("get_hidraw_button_state");
      if (captureId !== this.captureId) return;
      if (res?.success && Array.isArray(res.buttons) && res.buttons.includes("B")) {
        this.backState = "held";
        if (this.releaseFallbackTimer) clearTimeout(this.releaseFallbackTimer);
        this.releaseFallbackTimer = setTimeout(() => {
          this.releaseFallbackTimer = null;
          if (this.backState === "held") void this.requestDismissAfterRelease();
        }, 350);
        return;
      }
    } catch {
      // Fallback to immediate dismiss if hidraw query fails
    }
    if (captureId === this.captureId) this.dismiss();
  }

  public dismiss(): void {
    this.captureId++;
    this.closeOnRelease = false;
    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }
    if (this.releaseFallbackTimer) {
      clearTimeout(this.releaseFallbackTimer);
      this.releaseFallbackTimer = null;
    }
    this.autoDismissPaused = false;
    this.backState = "idle";
    this.ignoreCancelUntil = 0;
    this.pendingYRelease = false;
    this.updateState({
      visible: false,
      loading: false,
      error: null,
      detailsOpen: false,
    });
  }

  public async triggerCapture(region?: any): Promise<void> {
    if (this.state.loading) return;
    const captureId = ++this.captureId;
    this.navigationReady = false;

    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }
    this.autoDismissPaused = false;

    // Ensure holding badge & region guide are hidden before taking screenshot
    this.hideRegionPreview();
    this.backState = "idle";
    this.ignoreCancelUntil = 0;
    this.pendingYRelease = false;
    this.updateState({
      visible: false,
      holding: false,
      loading: true,
      loadingMessage: "",
      error: null,
      result: null,
      detailsOpen: false,
    });

    // Give Gamescope/CEF a frame (~90ms) to paint without any overlay before PipeWire captures
    await new Promise((r) => setTimeout(r, 90));
    if (captureId !== this.captureId) return;

    // Slow captures get a passive badge. Only a result or error opens a
    // Steam modal, so the game keeps focus throughout capture and OCR.
    const loadingRevealTimer = setTimeout(() => {
      if (captureId === this.captureId && this.state.loading) {
        this.updateState({ loadingMessage: "Reading Japanese dialogue…" });
      }
    }, 1500);

    try {
      const result = await call(
        "capture_and_analyze",
        region ?? null,
        String((Router as any)?.MainRunningApp?.appid ?? "")
      );
      clearTimeout(loadingRevealTimer);
      if (captureId !== this.captureId) return;

      if (result.error !== undefined) {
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
      }
      this.resetAutoDismiss();
    } catch (e) {
      clearTimeout(loadingRevealTimer);
      if (captureId !== this.captureId) return;
      this.updateState({
        visible: true,
        loading: false,
        error: String(e),
        result: null,
      });
      this.resetAutoDismiss();
    }
  }

  public setModalMounted(mounted: boolean): void {
    this.modalMounted = mounted;
    if (!mounted) this.navigationReady = false;
  }

  public handleModalButton(button: string, repeat = false): void {
    if (!this.modalMounted || !this.evdevFallback || !this.state.visible || this.state.loading) return;
    if (this.backState === "held" || (repeat && !button.startsWith("DPAD_"))) return;
    if (button === "Y") {
      this.emitAction("recapture");
      return;
    }
    this.handleOverlayNavigation(new Set([button]), new Set());
  }

  private handleOverlayNavigation(buttons: Set<string>, previous = this.prevButtons): void {
    const now = Date.now();
    const newlyPressed = new Set<string>();
    buttons.forEach((b) => {
      if (!previous.has(b)) newlyPressed.add(b);
    });

    if (newlyPressed.has("B") && this.backState !== "consumed") {
      this.backState = "held";
      return;
    }
    if (this.backState === "held") {
      if (buttons.has("B")) {
        return;
      }
      this.backState = "idle";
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
    if (newlyPressed.size > 0) this.resetAutoDismiss();
    // Re-capture hides the modal to get a clean frame. Wait for Y to be up first.
    if (newlyPressed.has("Y")) this.pendingYRelease = true;
    if (this.pendingYRelease && !buttons.has("Y")) {
      this.pendingYRelease = false;
      this.emitAction("recapture");
      return;
    }
    if (this.state.error || !this.state.result) return;

    // Single-press actions
    if (newlyPressed.has("A")) {
      this.emitAction("save_word");
    } else if (newlyPressed.has("X")) {
      this.setDetailsOpen(!this.state.detailsOpen);
      this.emitAction("toggle_details");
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
    if (this.settingsVisible) return;
    if (!this.settingsLoaded) return this.refreshSettings();
    if (this.currentTrigger === "none" && !this.state.visible) return;

    try {
      const revision = this.inputRevision;
      const res = await call(
        "get_hidraw_button_state"
      );
      // Discard samples taken before opening Settings or changing the shortcut.
      if (revision !== this.inputRevision) return;
      if (!res || !res.success) {
        this.hidrawActive = false;
        return;
      }
      this.hidrawActive = true;
      this.evdevFallback = !!res.evdev_fallback;

      const previous = this.lastSampleMs;
      const now = res.sample_ms ?? Date.now();
      if (previous !== undefined && now <= previous) return;
      this.lastSampleMs = res.sample_ms;
      const ready = this.modalMounted && this.state.visible && !this.state.loading;
      // Replay ordered transitions, including a complete press and release
      // between two polls. Do not carry game inputs into a newly opened modal.
      if (previous !== undefined && now - previous > 250) {
        // A stalled poll cannot prove that a trigger was held through the gap.
        this.holdStartTime = null;
      }
      if (previous !== undefined && now - previous <= 250 && (!ready || this.navigationReady)) {
        for (const change of res.changes ?? []) {
          if (change.at > previous && change.at <= now) {
            this.applyButtons(new Set(change.buttons), change.at, ready);
          }
        }
      }
      this.navigationReady = ready;
      this.applyButtons(new Set(res.buttons || []), now, ready);
    } catch {
      // Ignore polling errors
    }
  }

  private applyButtons(buttons: Set<string>, now: number, navigate: boolean): void {
    if (navigate && this.state.visible && !this.state.loading) {
      // Only a real controller sample can confirm release. Synthetic evdev
      // navigation events omit B even when the physical button is held.
      if (this.backState === "consumed" && !buttons.has("B")) this.backState = "idle";
      // Steam may stop sending game-facing events while its modal owns focus.
      // Keep polling the shortcut and B release, but dispatch each action only once.
      if (this.evdevFallback) {
        this.handleOverlayNavigation(buttons.has("B") ? new Set(["B"]) : new Set());
      } else {
        this.handleOverlayNavigation(buttons);
      }
    } else {
      this.navRepeatState = null;
    }

    const pressed = this.currentTrigger !== "none" && this.isTriggerActive(buttons);
    if (this.waitForTriggerRelease) {
      this.waitForTriggerRelease = pressed;
    } else {
      if (pressed && this.holdStartTime === null) {
        this.holdStartTime = now;
        if (!this.state.visible && !this.state.loading) {
          this.updateState({ holding: true, triggerButton: this.currentTrigger });
        }
      }
      // With timestamped reports the release itself can cross the threshold.
      if ((pressed || this.lastSampleMs !== undefined) && this.holdStartTime !== null &&
          !this.isTriggered && now - this.holdStartTime >= 380) {
        this.isTriggered = true;
        this.updateState({ holding: false });
        if (this.state.visible) this.closeOnRelease = true;
        else void this.triggerCapture();
      }
      if (!pressed) {
        if (this.holdStartTime !== null) this.updateState({ holding: false });
        this.holdStartTime = null;
        this.isTriggered = false;
        if (this.closeOnRelease) this.dismiss();
      }
    }
    this.prevButtons = buttons;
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
}

export const shortcutManager = new ShortcutManager();
