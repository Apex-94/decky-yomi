import { Router } from "@decky/ui";
import { call as deckyCall } from "@decky/api";
import type { BackendRPC, BackendRoute } from "./rpc";

const call = <K extends BackendRoute>(
  route: K,
  ...args: BackendRPC[K]["args"]
): Promise<BackendRPC[K]["returns"]> =>
  deckyCall<BackendRPC[K]["args"], BackendRPC[K]["returns"]>(route, ...args);
import type { AnalysisResult, Settings } from "./types";
import type { ExplainResponse } from "./rpc";
import {
  activeCaptureSession,
  addSessionSavedKey,
  clearHistoryIfDifferentApp,
  createCaptureSession,
  emptyCaptureHistory,
  isRepeatableOverlayButton,
  pushCaptureSession,
  replaceSessionResult,
  resolveBPressTarget,
  setSessionDetailsTab,
  setSessionExplanation,
  setSessionScrollTop,
  setSessionSense,
  setSessionWord,
  stepCaptureHistory,
  updateActiveHistorySession,
  type BPressTarget,
  type CaptureHistoryState,
  type CaptureSession,
  type DetailsTab,
  type ExplainMode,
  type OverlayView,
} from "./overlayNav";

import {
  resolveInputModeTransition,
  type InputMode,
} from "./touchInteraction";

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
  session: CaptureSession | null;
  historyCount: number;
  historyIndex: number;
  inputMode: InputMode;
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
  | "prev_tab"
  | "next_tab"
  | "prev_capture"
  | "next_capture"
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
  private static readonly DETAILS_CANCEL_GUARD_MS = 400;
  private static readonly INTERACTION_THROTTLE_MS = 500;

  private pollTimer: ReturnType<typeof setInterval> | null = null;
  private holdStartTime: number | null = null;
  private isTriggered = false;
  private listeners: Set<StateListener> = new Set();
  private actionListeners: Set<ActionListener> = new Set();
  private autoDismissTimer: ReturnType<typeof setTimeout> | null = null;
  private explainBusy = false;
  private touchActive = false;
  private pendingInputMode: InputMode | null = null;
  private lastInteractionResetAt = 0;
  private previewTimer: ReturnType<typeof setTimeout> | null = null;
  private prevButtons: Set<string> = new Set();
  private navRepeatState: { button: string; nextAt: number } | null = null;
  private bPressTarget: BPressTarget = null;
  private bPressSeq = 0;
  private activeBPressSeq: number | null = null;
  private detailsClosedAt = 0;
  private pendingYRelease = false;
  private hidrawActive = false;
  private releaseFallbackTimer: ReturnType<typeof setTimeout> | null = null;
  private settingsLoaded = false;
  private settingsVisible = false;
  private quickAccessVisible = false;
  private sideMenuWasBlocking = false;
  private resyncButtonsAfterMenu = false;
  private inputRevision = 0;
  private waitForTriggerRelease = false;
  private evdevFallback = false;
  private modalMounted = false;
  private captureId = 0;
  private closeOnRelease = false;
  private history: CaptureHistoryState = emptyCaptureHistory();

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
    session: null,
    historyCount: 0,
    historyIndex: -1,
    inputMode: "controller",
  };

  private currentTrigger: string = "L4";
  private isRunning = false;

  public updateResult(result: AnalysisResult): void {
    const active = activeCaptureSession(this.history);
    if (this.state.session && active) {
      const nextHistory = updateActiveHistorySession(this.history, (s) =>
        replaceSessionResult(s, result)
      );
      this.history = nextHistory;
      this.updateState({ error: null, session: activeCaptureSession(nextHistory) });
    } else {
      const appId = String((Router as { MainRunningApp?: { appid?: unknown } })?.MainRunningApp?.appid ?? "");
      const session = createCaptureSession(++this.captureId, appId, result);
      this.history = pushCaptureSession(this.history, session);
      this.updateState({ error: null, session: activeCaptureSession(this.history) });
    }
    this.resetAutoDismiss(30000);
  }

  public stepHistory(dir: 1 | -1): void {
    if (this.history.sessions.length === 0) return;
    // From an error card, L2 always restores the latest valid capture before walking further back.
    if (this.state.error && dir === -1) {
      const latestIdx = this.history.sessions.length - 1;
      this.history = { sessions: this.history.sessions, index: latestIdx };
      const restored = activeCaptureSession(this.history);
      if (restored) {
        this.updateState({ error: null, session: restored, detailsOpen: false });
        this.resetAutoDismiss();
      }
      return;
    }
    if (this.state.error) return;
    const nextHistory = stepCaptureHistory(this.history, dir);
    if (nextHistory === this.history) return;
    this.history = nextHistory;
    const session = activeCaptureSession(nextHistory);
    this.updateState({ error: null, session });
    this.resetAutoDismiss();
  }

  public selectWord(wordIdx: number): void {
    const nextHistory = updateActiveHistorySession(this.history, (s) => setSessionWord(s, wordIdx));
    if (nextHistory === this.history) return;
    this.history = nextHistory;
    this.updateState({ session: activeCaptureSession(nextHistory) });
  }

  public selectSense(wordIdx: number, senseIdx: number): void {
    const nextHistory = updateActiveHistorySession(this.history, (s) =>
      setSessionSense(s, wordIdx, senseIdx)
    );
    if (nextHistory === this.history) return;
    this.history = nextHistory;
    this.updateState({ session: activeCaptureSession(nextHistory) });
  }

  public markSaved(sessionId: number, resultRev: number, key: string): boolean {
    const active = activeCaptureSession(this.history);
    if (!active || active.id !== sessionId || active.resultRev !== resultRev) return false;
    const nextHistory = updateActiveHistorySession(this.history, (cur) =>
      cur.id === sessionId && cur.resultRev === resultRev ? addSessionSavedKey(cur, key) : cur
    );
    if (nextHistory !== this.history) {
      this.history = nextHistory;
      this.updateState({ session: activeCaptureSession(nextHistory) });
    }
    return true;
  }

  public cacheExplanation(
    sessionId: number,
    resultRev: number,
    wordIdx: number,
    mode: ExplainMode,
    response: ExplainResponse,
    senseKey?: string
  ): boolean {
    const active = activeCaptureSession(this.history);
    if (!active || active.id !== sessionId || active.resultRev !== resultRev) return false;
    const nextHistory = updateActiveHistorySession(this.history, (cur) =>
      cur.id === sessionId && cur.resultRev === resultRev
        ? setSessionExplanation(cur, wordIdx, mode, response, senseKey)
        : cur
    );
    if (nextHistory === this.history) return false;
    this.history = nextHistory;
    this.updateState({ session: activeCaptureSession(nextHistory) });
    return true;
  }

  /** Record scroll offset quietly without triggering a React re-render per frame. */
  public recordScrollTop(view: OverlayView, scrollTop: number, tab?: DetailsTab): void {
    const nextHistory = updateActiveHistorySession(this.history, (cur) =>
      setSessionScrollTop(cur, view, scrollTop, tab)
    );
    if (nextHistory === this.history) return;
    this.history = nextHistory;
    this.state = {
      ...this.state,
      session: activeCaptureSession(nextHistory),
      historyCount: nextHistory.sessions.length,
      historyIndex: nextHistory.index,
    };
  }

  public setDetailsTab(tab: DetailsTab): void {
    const nextHistory = updateActiveHistorySession(this.history, (cur) =>
      setSessionDetailsTab(cur, tab)
    );
    if (nextHistory === this.history) return;
    this.history = nextHistory;
    this.updateState({ session: activeCaptureSession(nextHistory) });
    this.resetAutoDismiss();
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

  private isSteamSideMenuOpen(): boolean {
    try {
      const uiStore = (
        globalThis as {
          SteamUIStore?: {
            ActiveWindowInstance?: { MenuStore?: { IsAnySideMenuVisible?: () => boolean } };
            GetFocusedWindowInstance?: () => { MenuStore?: { IsAnySideMenuVisible?: () => boolean } };
          };
        }
      ).SteamUIStore;
      const menuStore =
        uiStore?.ActiveWindowInstance?.MenuStore ??
        uiStore?.GetFocusedWindowInstance?.()?.MenuStore;
      return Boolean(menuStore?.IsAnySideMenuVisible?.());
    } catch {
      return false;
    }
  }

  private isMenuBlockingInput(): boolean {
    const blocking = this.quickAccessVisible || this.isSteamSideMenuOpen();
    if (blocking && !this.sideMenuWasBlocking) {
      this.sideMenuWasBlocking = true;
      this.invalidatePendingBPress();
      this.navRepeatState = null;
      this.pendingYRelease = false;
      this.resetTriggerHold();
    } else if (!blocking && this.sideMenuWasBlocking) {
      this.sideMenuWasBlocking = false;
      // Seed prevButtons on the next poll so held menu presses cannot leak back in.
      this.resyncButtonsAfterMenu = true;
    }
    return blocking;
  }

  private invalidatePendingBPress(nextTarget: BPressTarget = null): void {
    this.bPressSeq++;
    this.activeBPressSeq = null;
    this.bPressTarget = nextTarget;
    if (this.releaseFallbackTimer) {
      clearTimeout(this.releaseFallbackTimer);
      this.releaseFallbackTimer = null;
    }
  }

  public setQuickAccessVisible(visible: boolean): void {
    if (this.quickAccessVisible === visible) return;
    this.quickAccessVisible = visible;
    this.isMenuBlockingInput();
  }

  private resetTriggerHold(): void {
    this.inputRevision++;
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

  private isAutoDismissPaused(): boolean {
    return this.explainBusy || this.touchActive;
  }

  public setInputMode(mode: InputMode): void {
    const { next, pending } = resolveInputModeTransition(
      this.state.inputMode,
      mode,
      this.touchActive
    );
    this.pendingInputMode = pending;
    if (next !== this.state.inputMode) {
      this.updateState({ inputMode: next });
    }
  }

  public setTouchActive(active: boolean): void {
    if (this.touchActive === active) return;
    const wasPaused = this.isAutoDismissPaused();
    this.touchActive = active;
    if (!active && this.pendingInputMode && this.pendingInputMode !== this.state.inputMode) {
      const next = this.pendingInputMode;
      this.pendingInputMode = null;
      this.updateState({ inputMode: next });
    }
    const nowPaused = this.isAutoDismissPaused();
    if (nowPaused && !wasPaused) {
      if (this.autoDismissTimer) {
        clearTimeout(this.autoDismissTimer);
        this.autoDismissTimer = null;
      }
    } else if (!nowPaused && wasPaused) {
      this.resetAutoDismiss();
    }
  }

  public openWordDetailsTab(wordIdx: number, tab: DetailsTab): void {
    let nextHistory = updateActiveHistorySession(this.history, (cur) =>
      setSessionWord(cur, wordIdx)
    );
    nextHistory = updateActiveHistorySession(nextHistory, (cur) =>
      setSessionDetailsTab(cur, tab)
    );
    this.history = nextHistory;
    this.updateState({
      detailsOpen: true,
      session: activeCaptureSession(nextHistory),
    });
    this.resetAutoDismiss();
  }

  public resetAutoDismiss(ms?: number): void {
    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }
    this.lastInteractionResetAt = Date.now();
    if (this.state.visible && !this.state.loading && !this.isAutoDismissPaused()) {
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
    if (this.explainBusy === paused) return;
    const wasPaused = this.isAutoDismissPaused();
    this.explainBusy = paused;
    const nowPaused = this.isAutoDismissPaused();
    if (nowPaused && !wasPaused) {
      if (this.autoDismissTimer) {
        clearTimeout(this.autoDismissTimer);
        this.autoDismissTimer = null;
      }
    } else if (!nowPaused && wasPaused) {
      this.resetAutoDismiss();
    }
  }

  private updateState(partial: Partial<OverlayState>): void {
    let next: OverlayState = { ...this.state, ...partial };
    // Keep session, result, and history metadata aligned as a single source of truth.
    if (partial.session !== undefined) {
      next.result = partial.session ? partial.session.result : null;
    } else if (partial.result !== undefined) {
      if (partial.result) {
        const appId = String((Router as { MainRunningApp?: { appid?: unknown } })?.MainRunningApp?.appid ?? "");
        const session = createCaptureSession(++this.captureId, appId, partial.result);
        this.history = pushCaptureSession(this.history, session);
        next.session = activeCaptureSession(this.history);
      } else {
        next.session = null;
      }
    }
    next.historyCount = this.history.sessions.length;
    next.historyIndex = this.history.index;
    if (next.detailsOpen && !next.session) {
      next = { ...next, detailsOpen: false };
    }
    this.state = next;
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
      this.explainBusy = false;
    } else {
      this.detailsClosedAt = 0;
    }
    if (this.state.detailsOpen !== open) {
      this.updateState({ detailsOpen: open });
    }
    this.resetAutoDismiss();
  }

  public closeDetails(bStillHeld = this.prevButtons.has("B")): void {
    // If B is physically still held when Details closes (e.g. clicking Back),
    // mark this hold consumed so releasing B cannot dismiss the compact overlay.
    this.invalidatePendingBPress(bStillHeld ? "consumed" : null);
    if (this.state.detailsOpen) {
      // Guard against a delayed synthetic ModalRoot onCancel from the same B tap.
      this.detailsClosedAt = Date.now();
      this.setDetailsOpen(false);
      this.emitAction("back");
    }
  }

  public isHidrawButtonPressed(button: string): boolean {
    return this.prevButtons.has(button);
  }

  public handleModalCancelDown(): void {
    if (!this.state.visible || this.isMenuBlockingInput()) return;
    this.setInputMode("controller");
    if (this.bPressTarget === null) {
      this.detailsClosedAt = 0;
      this.activeBPressSeq = ++this.bPressSeq;
      this.bPressTarget = resolveBPressTarget(this.state.detailsOpen, this.state.session !== null);
    }
  }

  public handleModalCancelUp(): void {
    if (!this.state.visible || this.isMenuBlockingInput()) {
      this.invalidatePendingBPress();
      return;
    }
    const target = this.bPressTarget;
    this.invalidatePendingBPress();
    // Only act on a press that this unified state machine still owns.
    if (target === "details") {
      if (this.state.detailsOpen) this.closeDetails(false);
    } else if (target === "overlay") {
      this.dismiss();
    }
  }

  private isBConsumed(): boolean {
    return this.bPressTarget === "consumed";
  }

  public async requestDismissAfterRelease(): Promise<void> {
    if (!this.state.visible || this.isBConsumed() || this.isMenuBlockingInput()) return;
    if (
      this.hidrawActive &&
      this.bPressTarget === null &&
      this.activeBPressSeq === null &&
      !this.state.detailsOpen &&
      this.detailsClosedAt > 0 &&
      Date.now() - this.detailsClosedAt < ShortcutManager.DETAILS_CANCEL_GUARD_MS
    ) {
      return;
    }
    const captureId = this.captureId;
    const reqPressSeq = this.activeBPressSeq ?? this.bPressSeq;
    if (!this.hidrawActive) {
      const target = this.bPressTarget;
      this.invalidatePendingBPress();
      if (target === "details" || (target === null && this.state.detailsOpen)) this.closeDetails(false);
      else this.dismiss();
      return;
    }
    try {
      const res = await call("get_hidraw_button_state");
      if (
        captureId !== this.captureId ||
        reqPressSeq !== this.bPressSeq ||
        this.isBConsumed() ||
        this.isMenuBlockingInput()
      ) {
        return;
      }
      if (res?.success && Array.isArray(res.buttons) && res.buttons.includes("B")) {
        if (this.bPressTarget === null) {
          this.activeBPressSeq = reqPressSeq;
          this.bPressTarget = resolveBPressTarget(this.state.detailsOpen, this.state.session !== null);
        }
        if (this.releaseFallbackTimer) clearTimeout(this.releaseFallbackTimer);
        this.releaseFallbackTimer = setTimeout(() => {
          this.releaseFallbackTimer = null;
          if (
            this.bPressTarget !== null &&
            reqPressSeq === this.bPressSeq &&
            !this.isBConsumed() &&
            !this.isMenuBlockingInput()
          ) {
            void this.requestDismissAfterRelease();
          }
        }, 350);
        return;
      }
    } catch {
      // Fallback to immediate action if hidraw query fails
    }
    if (
      captureId !== this.captureId ||
      reqPressSeq !== this.bPressSeq ||
      this.isBConsumed() ||
      this.isMenuBlockingInput()
    ) {
      return;
    }
    const target = this.bPressTarget;
    this.invalidatePendingBPress();
    if (target === "details" || (target === null && this.state.detailsOpen)) this.closeDetails(false);
    else this.dismiss();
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
    this.explainBusy = false;
    this.touchActive = false;
    this.pendingInputMode = null;
    this.invalidatePendingBPress();
    this.detailsClosedAt = 0;
    this.pendingYRelease = false;
    this.navRepeatState = null;
    this.updateState({
      visible: false,
      loading: false,
      error: null,
      detailsOpen: false,
      session: null,
      result: null,
    });
  }

  public async triggerCapture(region?: any): Promise<void> {
    if (this.state.loading) return;
    const captureId = ++this.captureId;

    if (this.autoDismissTimer) {
      clearTimeout(this.autoDismissTimer);
      this.autoDismissTimer = null;
    }

    // Ensure holding badge & region guide are hidden before taking screenshot
    this.hideRegionPreview();
    this.explainBusy = false;
    this.touchActive = false;
    this.pendingInputMode = null;
    this.invalidatePendingBPress();
    this.detailsClosedAt = 0;
    this.pendingYRelease = false;
    this.navRepeatState = null;
    const appId = String((Router as { MainRunningApp?: { appid?: unknown } })?.MainRunningApp?.appid ?? "");
    // Clear history immediately on game switch so an error card never links to the prior game.
    this.history = clearHistoryIfDifferentApp(this.history, appId);
    this.updateState({
      visible: false,
      holding: false,
      loading: true,
      loadingMessage: "Capturing screen...",
      error: null,
      result: null,
      detailsOpen: false,
      session: null,
    });

    // Give Gamescope/CEF a frame (~90ms) to paint without any overlay before PipeWire captures
    await new Promise((r) => setTimeout(r, 90));
    if (captureId !== this.captureId) return;

    // Show the loading indicator only after capture_screen (~230ms) has grabbed the clean frame
    const loadingRevealTimer = setTimeout(() => {
      if (captureId === this.captureId && this.state.loading) {
        this.updateState({
          visible: true,
          loadingMessage: "Reading Japanese dialogue...",
        });
      }
    }, 450);

    try {
      const result = await call(
        "capture_and_analyze",
        region ?? null,
        appId
      );
      clearTimeout(loadingRevealTimer);
      if (captureId !== this.captureId) return;

      if (result.error !== undefined) {
        this.updateState({
          visible: true,
          loading: false,
          error: result.error,
          result: null,
          session: null,
        });
      } else {
        const session = createCaptureSession(captureId, appId, result);
        this.history = pushCaptureSession(this.history, session);
        this.updateState({
          visible: true,
          loading: false,
          result,
          error: null,
          session: activeCaptureSession(this.history),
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
        session: null,
      });
      this.resetAutoDismiss();
    }
  }

  public setModalMounted(mounted: boolean): void {
    this.modalMounted = mounted;
  }

  public handleModalButton(button: string, repeat = false): void {
    if (!this.modalMounted || !this.evdevFallback || !this.state.visible || this.state.loading || this.isMenuBlockingInput()) return;
    this.setInputMode("controller");
    if (this.bPressTarget !== null || (repeat && !isRepeatableOverlayButton(button, this.state.detailsOpen))) return;
    if (button === "Y") {
      this.emitAction("recapture");
      return;
    }
    this.handleOverlayNavigation(new Set([button]), new Set());
  }

  private handleBButton(buttons: Set<string>, previous: Set<string>): boolean {
    if (!previous.has("B") && buttons.has("B")) {
      this.navRepeatState = null;
      if (this.bPressTarget === null) {
        this.detailsClosedAt = 0;
        this.activeBPressSeq = ++this.bPressSeq;
        this.bPressTarget = resolveBPressTarget(this.state.detailsOpen, this.state.session !== null);
      }
      return true;
    }
    if (this.bPressTarget !== null) {
      if (buttons.has("B")) {
        this.navRepeatState = null;
        return true;
      }
      const target = this.bPressTarget;
      this.invalidatePendingBPress();
      this.navRepeatState = null;
      if (target === "details") {
        if (this.state.detailsOpen) this.closeDetails(false);
      } else if (target === "overlay") {
        this.dismiss();
      }
      return true;
    }
    return false;
  }

  private handleOverlayNavigation(buttons: Set<string>, previous = this.prevButtons): void {
    const now = Date.now();
    const newlyPressed = new Set<string>();
    buttons.forEach((b) => {
      if (!previous.has(b)) newlyPressed.add(b);
    });

    if (newlyPressed.size > 0) this.setInputMode("controller");
    if (this.handleBButton(buttons, previous)) return;
    if (newlyPressed.size > 0) this.resetAutoDismiss();
    // Re-capture hides the modal to get a clean frame. Wait for Y to be up first.
    if (newlyPressed.has("Y")) this.pendingYRelease = true;
    if (this.pendingYRelease && !buttons.has("Y")) {
      this.pendingYRelease = false;
      this.emitAction("recapture");
      return;
    }
    // History stepping respects bounds so edge triggers never swallow simultaneous inputs.
    const canStepBack = this.state.error
      ? this.history.sessions.length > 0
      : this.history.index > 0;
    const canStepForward =
      !this.state.error && this.history.index < this.history.sessions.length - 1;
    if (newlyPressed.has("L2") && canStepBack) {
      this.emitAction("prev_capture");
      return;
    }
    if (newlyPressed.has("R2") && canStepForward) {
      this.emitAction("next_capture");
      return;
    }
    if (this.state.error || !this.state.result) return;

    // Single-press actions (check tab switches independently so simultaneous inputs aren't dropped).
    if (newlyPressed.has("A")) {
      this.emitAction("save_word");
    } else if (newlyPressed.has("X")) {
      this.setDetailsOpen(!this.state.detailsOpen);
      this.emitAction("toggle_details");
    } else if (newlyPressed.has("L1")) {
      this.emitAction("prev_defined");
    } else if (newlyPressed.has("R1")) {
      this.emitAction("next_defined");
    }
    if (this.state.detailsOpen) {
      if (newlyPressed.has("DPAD_LEFT")) this.emitAction("prev_tab");
      else if (newlyPressed.has("DPAD_RIGHT")) this.emitAction("next_tab");
    }

    // D-pad hold-to-repeat derived from the same shared helper as handleModalButton.
    const repeatCandidates: Array<[string, OverlayAction]> = (
      [
        ["DPAD_UP", "prev_entry"],
        ["DPAD_DOWN", "next_entry"],
        ["DPAD_LEFT", "prev_word"],
        ["DPAD_RIGHT", "next_word"],
      ] as Array<[string, OverlayAction]>
    ).filter(([btn]) => isRepeatableOverlayButton(btn, this.state.detailsOpen));

    const matched = repeatCandidates.find(([btn]) => buttons.has(btn));
    if (matched) {
      const [btn, action] = matched;
      if (newlyPressed.has(btn)) {
        this.emitAction(action);
        this.navRepeatState = { button: btn, nextAt: now + 340 };
      } else if (this.navRepeatState && this.navRepeatState.button === btn && now >= this.navRepeatState.nextAt) {
        this.emitAction(action);
        this.navRepeatState = { button: btn, nextAt: now + 120 };
      }
    } else {
      this.navRepeatState = null;
    }
  }

  private async pollButtons(): Promise<void> {
    if (this.settingsVisible || this.isMenuBlockingInput()) return;
    if (!this.settingsLoaded) return this.refreshSettings();
    if (this.currentTrigger === "none" && !this.state.visible) return;

    try {
      const revision = this.inputRevision;
      const res = await call(
        "get_hidraw_button_state"
      );
      // Discard samples taken before opening Settings, opening a side menu, or changing the shortcut.
      if (revision !== this.inputRevision || this.isMenuBlockingInput()) return;
      if (!res || !res.success) {
        this.hidrawActive = false;
        this.bPressTarget = null;
        this.navRepeatState = null;
        if (this.releaseFallbackTimer) {
          clearTimeout(this.releaseFallbackTimer);
          this.releaseFallbackTimer = null;
        }
        return;
      }
      this.hidrawActive = true;
      this.evdevFallback = !!res.evdev_fallback;

      const buttons = new Set(res.buttons || []);
      if (this.resyncButtonsAfterMenu) {
        this.resyncButtonsAfterMenu = false;
        this.prevButtons = buttons;
        return;
      }

      if (this.modalMounted && this.state.visible) {
        if (this.state.loading) {
          this.handleBButton(buttons, this.prevButtons);
          this.navRepeatState = null;
        } else if (this.evdevFallback) {
          // Steam may stop sending game-facing events while its modal owns focus.
          // Keep polling the shortcut and B release, but dispatch each action only once.
          this.handleOverlayNavigation(buttons.has("B") ? new Set(["B"]) : new Set());
        } else {
          this.handleOverlayNavigation(buttons);
        }
      } else {
        this.navRepeatState = null;
      }

      const isTargetPressed = this.currentTrigger !== "none" && this.isTriggerActive(buttons);

      if (this.waitForTriggerRelease) {
        this.waitForTriggerRelease = isTargetPressed;
      } else if (isTargetPressed) {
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
          if (this.state.visible) this.closeOnRelease = true;
          else void this.triggerCapture();
        }
      } else {
        if (this.holdStartTime !== null) {
          this.updateState({ holding: false });
        }
        this.holdStartTime = null;
        this.isTriggered = false;
        if (this.closeOnRelease) this.dismiss();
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
}

export const shortcutManager = new ShortcutManager();
