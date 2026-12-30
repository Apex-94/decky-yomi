// Pure, stateless overlay navigation and per-capture session helpers.
// Kept free of DOM, timers, and RPC calls so every transition is unit-testable.
import type { ExplainResponse } from "./rpc";
import type { AnalysisResult, WordResult } from "./types";

export type DetailsTab = "senses" | "grammar" | "kanji";
export type OverlayView = "compact" | "details";
export type BPressTarget = "details" | "overlay" | "consumed" | null;
export type ExplainMode = "word" | "sentence";

export interface CaptureSession {
  id: number;
  resultRev: number;
  appId: string;
  result: AnalysisResult;
  priorDialogue: string[];
  wordIdx: number;
  senseByWord: Record<number, number>;
  savedKeys: string[];
  explanations: Record<string, ExplainResponse>;
  compactScrollTop: number;
  detailsScrollByTab: Record<DetailsTab, number>;
  detailsTab: DetailsTab;
}

const EMPTY_TAB_SCROLLS: Record<DetailsTab, number> = {
  senses: 0,
  grammar: 0,
  kanji: 0,
};

export function wordHasKanji(wordResult?: WordResult): boolean {
  if (!wordResult) return false;
  if ((wordResult.lookup?.kanji?.length ?? 0) > 0) return true;
  return (wordResult.components ?? []).some(
    (part) => (part.lookup?.kanji?.length ?? 0) > 0
  );
}

export function getAvailableDetailsTabsForWord(
  result: AnalysisResult,
  wordIdx: number
): DetailsTab[] {
  const words = result.words ?? [];
  const selectedWord = words[wordIdx];
  const hasParticles = words.some((w) => w.skipped && w.grammar);
  const hasSenses =
    (selectedWord?.lookup?.entries?.length ?? 0) > 0 ||
    (selectedWord?.components ?? []).some((p) => (p.lookup?.entries?.length ?? 0) > 0);
  return getAvailableDetailsTabs({
    hasSenses,
    hasGrammarOrSentence: Boolean(selectedWord?.grammar || result.raw_text),
    hasParticles,
    hasKanji: wordHasKanji(selectedWord),
  });
}

export function firstDefinedWordIndex(words: WordResult[]): number {
  const idx = words.findIndex(
    (w) => !w.skipped && (w.lookup?.entries?.length ?? 0) > 0
  );
  return idx >= 0 ? idx : 0;
}

export function explanationKey(
  wordIdx: number,
  mode: ExplainMode,
  senseKey?: string
): string {
  if (mode === "word" && senseKey) {
    return `${wordIdx}:word:${senseKey}`;
  }
  return `${wordIdx}:${mode}`;
}

export function createCaptureSession(
  id: number,
  appId: string,
  result: AnalysisResult,
  priorDialogue: string[] = []
): CaptureSession {
  return {
    id,
    resultRev: 0,
    appId,
    result,
    priorDialogue: priorDialogue.slice(-4),
    wordIdx: firstDefinedWordIndex(result.words ?? []),
    senseByWord: {},
    savedKeys: [],
    explanations: {},
    compactScrollTop: 0,
    detailsScrollByTab: { ...EMPTY_TAB_SCROLLS },
    detailsTab: "senses",
  };
}

/**
 * Replace a session's AnalysisResult in place (e.g. after flipping an OCR hint).
 * Preserves id/appId so history never gains a duplicate slot, increments resultRev
 * to invalidate in-flight async work, and resets word-indexed caches.
 */
export function replaceSessionResult(
  session: CaptureSession,
  result: AnalysisResult
): CaptureSession {
  return {
    ...session,
    resultRev: session.resultRev + 1,
    result,
    wordIdx: firstDefinedWordIndex(result.words ?? []),
    senseByWord: {},
    savedKeys: [],
    explanations: {},
    compactScrollTop: 0,
    detailsScrollByTab: { ...EMPTY_TAB_SCROLLS },
    detailsTab: "senses",
  };
}

export function setSessionWord(
  session: CaptureSession,
  wordIdx: number
): CaptureSession {
  const len = session.result.words?.length ?? 0;
  const clamped = len > 0 ? Math.max(0, Math.min(len - 1, Math.trunc(wordIdx))) : 0;
  if (session.wordIdx === clamped) return session;
  const nextTab = normalizeDetailsTab(
    getAvailableDetailsTabsForWord(session.result, clamped),
    session.detailsTab
  );
  return {
    ...session,
    wordIdx: clamped,
    detailsTab: nextTab,
    detailsScrollByTab: { ...EMPTY_TAB_SCROLLS },
  };
}

export function setSessionSense(
  session: CaptureSession,
  wordIdx: number,
  senseIdx: number
): CaptureSession {
  const len = session.result.words?.length ?? 0;
  if (len === 0 || wordIdx < 0 || wordIdx >= len) return session;
  const safeSense = Math.max(0, Math.trunc(senseIdx));
  if (session.senseByWord[wordIdx] === safeSense) return session;
  return {
    ...session,
    senseByWord: { ...session.senseByWord, [wordIdx]: safeSense },
  };
}

export function addSessionSavedKey(
  session: CaptureSession,
  key: string
): CaptureSession {
  if (!key || session.savedKeys.includes(key)) return session;
  return { ...session, savedKeys: [...session.savedKeys, key] };
}

export function setSessionExplanation(
  session: CaptureSession,
  wordIdx: number,
  mode: ExplainMode,
  response: ExplainResponse,
  senseKey?: string
): CaptureSession {
  if (response.source === "error") return session;
  const len = session.result.words?.length ?? 0;
  if (len === 0 || wordIdx < 0 || wordIdx >= len) return session;
  const key = explanationKey(wordIdx, mode, senseKey);
  return {
    ...session,
    explanations: { ...session.explanations, [key]: response },
  };
}

export function setSessionScrollTop(
  session: CaptureSession,
  view: OverlayView,
  scrollTop: number,
  tab: DetailsTab = session.detailsTab
): CaptureSession {
  const clamped = Math.max(0, scrollTop);
  if (view === "details") {
    if (session.detailsScrollByTab[tab] === clamped) return session;
    return {
      ...session,
      detailsScrollByTab: { ...session.detailsScrollByTab, [tab]: clamped },
    };
  }
  if (session.compactScrollTop === clamped) return session;
  return { ...session, compactScrollTop: clamped };
}

export function setSessionDetailsTab(
  session: CaptureSession,
  detailsTab: DetailsTab
): CaptureSession {
  if (session.detailsTab === detailsTab) return session;
  return { ...session, detailsTab };
}

function wrapIndex(index: number, length: number): number {
  return ((index % length) + length) % length;
}

export function stepWordIndex(
  words: WordResult[],
  currentIdx: number,
  dir: 1 | -1,
  requireLookup: boolean
): number {
  const len = words.length;
  if (!len) return 0;
  const base = wrapIndex(currentIdx, len);
  for (let offset = 1; offset <= len; offset++) {
    const candidate = wrapIndex(base + dir * offset, len);
    const w = words[candidate];
    const hasLookup = !w.skipped && (w.lookup?.entries?.length ?? 0) > 0;
    if (requireLookup ? hasLookup : !w.skipped) {
      return candidate;
    }
  }
  return wrapIndex(base + dir, len);
}

export function resolveBPressTarget(
  detailsOpen: boolean,
  hasSession: boolean
): "details" | "overlay" {
  return detailsOpen && hasSession ? "details" : "overlay";
}

export function isRepeatableOverlayButton(
  button: string,
  detailsOpen: boolean
): boolean {
  if (button === "DPAD_UP" || button === "DPAD_DOWN") return true;
  if (!detailsOpen && (button === "DPAD_LEFT" || button === "DPAD_RIGHT")) return true;
  return false;
}

export function getAvailableDetailsTabs(options: {
  hasSenses?: boolean;
  hasGrammarOrSentence: boolean;
  hasParticles: boolean;
  hasKanji: boolean;
}): DetailsTab[] {
  const tabs: DetailsTab[] = [];
  if (options.hasSenses !== false) {
    tabs.push("senses");
  }
  if (options.hasGrammarOrSentence || options.hasParticles) {
    tabs.push("grammar");
  }
  if (options.hasKanji) {
    tabs.push("kanji");
  }
  return tabs.length > 0 ? tabs : ["senses"];
}

export function normalizeDetailsTab(
  tabs: DetailsTab[],
  current: DetailsTab
): DetailsTab {
  return tabs.includes(current) ? current : (tabs[0] ?? "senses");
}

export function stepDetailsTab(
  tabs: DetailsTab[],
  current: DetailsTab,
  dir: 1 | -1
): DetailsTab {
  if (tabs.length === 0) return "senses";
  const idx = tabs.indexOf(current);
  const base = idx >= 0 ? idx : 0;
  return tabs[wrapIndex(base + dir, tabs.length)];
}

export function stepFocusIndex(
  current: number,
  itemCount: number,
  dir: 1 | -1
): number {
  if (itemCount <= 0) return 0;
  return wrapIndex(current + dir, itemCount);
}

export const MAX_CAPTURE_HISTORY = 5;

export interface CaptureHistoryState {
  sessions: CaptureSession[];
  index: number;
}

export function emptyCaptureHistory(): CaptureHistoryState {
  return { sessions: [], index: -1 };
}

export function activeCaptureSession(
  history: CaptureHistoryState
): CaptureSession | null {
  if (history.index < 0 || history.index >= history.sessions.length) return null;
  return history.sessions[history.index];
}

/**
 * Append a new CaptureSession to the bounded history ring.
 * Clears prior entries when appId changes so words from one game never leak into another.
 */
export function pushCaptureSession(
  history: CaptureHistoryState,
  session: CaptureSession,
  maxLen: number = MAX_CAPTURE_HISTORY
): CaptureHistoryState {
  const base = clearHistoryIfDifferentApp(history, session.appId).sessions;
  const priorDialogue = base
    .map((s) => s.result.raw_text)
    .filter((text) => text && text !== session.result.raw_text)
    .slice(-4);
  const stampedSession: CaptureSession = {
    ...session,
    priorDialogue,
  };
  const combined = [...base, stampedSession];
  const trimmed =
    combined.length > maxLen ? combined.slice(combined.length - maxLen) : combined;
  return { sessions: trimmed, index: trimmed.length - 1 };
}

export function updateActiveHistorySession(
  history: CaptureHistoryState,
  updater: (session: CaptureSession) => CaptureSession
): CaptureHistoryState {
  const current = activeCaptureSession(history);
  if (!current) return history;
  const updated = updater(current);
  if (updated === current) return history;
  const sessions = history.sessions.slice();
  sessions[history.index] = updated;
  return { sessions, index: history.index };
}

/** Clamp history navigation to [0, len - 1] with no wraparound. */
export function stepCaptureHistory(
  history: CaptureHistoryState,
  dir: 1 | -1
): CaptureHistoryState {
  const len = history.sessions.length;
  if (len === 0) return history;
  const nextIdx = Math.max(0, Math.min(len - 1, history.index + dir));
  if (nextIdx === history.index) return history;
  return { sessions: history.sessions, index: nextIdx };
}

export function clearHistoryIfDifferentApp(
  history: CaptureHistoryState,
  appId: string
): CaptureHistoryState {
  const latest = history.sessions[history.sessions.length - 1];
  if (latest && latest.appId !== appId) {
    return emptyCaptureHistory();
  }
  return history;
}

/**
 * Compute minimal container-scoped scrollTop so [itemTop, itemTop + itemHeight]
 * stays visible inside a single scroll container without scrolling outer hosts.
 */
export function computeScrollOffsetForItem(
  currentScrollTop: number,
  containerHeight: number,
  itemTop: number,
  itemHeight: number,
  padding = 6
): number {
  const safeCurrent = Math.max(0, currentScrollTop);
  if (containerHeight <= 0) return safeCurrent;
  const viewTop = safeCurrent;
  const viewBottom = safeCurrent + containerHeight;
  const targetTop = Math.max(0, itemTop - padding);
  const targetBottom = itemTop + Math.max(0, itemHeight) + padding;

  if (itemHeight + padding * 2 >= containerHeight) {
    return targetTop;
  }
  if (targetTop < viewTop) {
    return targetTop;
  }
  if (targetBottom > viewBottom) {
    return Math.max(0, targetBottom - containerHeight);
  }
  return safeCurrent;
}

export interface ContextWindow {
  startIdx: number;
  endIdx: number;
  hasBefore: boolean;
  hasAfter: boolean;
}

/**
 * Pick a compact contiguous slice of words centered around selectedWordIdx
 * so Details shows a single readable context line before expanding.
 */
export function buildContextSentenceWindow(
  words: WordResult[],
  selectedWordIdx: number,
  maxChars = 20
): ContextWindow {
  const len = words.length;
  if (len === 0) {
    return { startIdx: 0, endIdx: -1, hasBefore: false, hasAfter: false };
  }
  const safeIdx = Math.max(0, Math.min(len - 1, Math.trunc(selectedWordIdx)));
  const safeMax = Math.max(1, maxChars);
  let startIdx = safeIdx;
  let endIdx = safeIdx;
  let used = words[safeIdx].word.surface.length;

  while (startIdx > 0 || endIdx < len - 1) {
    const prevLen = startIdx > 0 ? words[startIdx - 1].word.surface.length : Infinity;
    const nextLen = endIdx < len - 1 ? words[endIdx + 1].word.surface.length : Infinity;
    const canPrev = startIdx > 0 && used + prevLen <= safeMax;
    const canNext = endIdx < len - 1 && used + nextLen <= safeMax;
    if (!canPrev && !canNext) break;
    // Prefer alternating outward symmetrically around the selected word.
    const leftCount = safeIdx - startIdx;
    const rightCount = endIdx - safeIdx;
    if (canPrev && (!canNext || leftCount <= rightCount)) {
      startIdx -= 1;
      used += prevLen;
    } else {
      endIdx += 1;
      used += nextLen;
    }
  }

  return {
    startIdx,
    endIdx,
    hasBefore: startIdx > 0,
    hasAfter: endIdx < len - 1,
  };
}
