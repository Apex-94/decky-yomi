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
  wordIdx: number;
  senseByWord: Record<number, number>;
  savedKeys: string[];
  explanations: Record<string, ExplainResponse>;
  compactScrollTop: number;
  detailsScrollTop: number;
  detailsTab: DetailsTab;
}

export function firstDefinedWordIndex(words: WordResult[]): number {
  const idx = words.findIndex(
    (w) => !w.skipped && (w.lookup?.entries?.length ?? 0) > 0
  );
  return idx >= 0 ? idx : 0;
}

export function explanationKey(wordIdx: number, mode: ExplainMode): string {
  return `${wordIdx}:${mode}`;
}

export function createCaptureSession(
  id: number,
  appId: string,
  result: AnalysisResult
): CaptureSession {
  return {
    id,
    resultRev: 0,
    appId,
    result,
    wordIdx: firstDefinedWordIndex(result.words ?? []),
    senseByWord: {},
    savedKeys: [],
    explanations: {},
    compactScrollTop: 0,
    detailsScrollTop: 0,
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
    detailsScrollTop: 0,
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
  return { ...session, wordIdx: clamped };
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
  response: ExplainResponse
): CaptureSession {
  if (response.source === "error") return session;
  const len = session.result.words?.length ?? 0;
  if (len === 0 || wordIdx < 0 || wordIdx >= len) return session;
  const key = explanationKey(wordIdx, mode);
  return {
    ...session,
    explanations: { ...session.explanations, [key]: response },
  };
}

export function setSessionScrollTop(
  session: CaptureSession,
  view: OverlayView,
  scrollTop: number
): CaptureSession {
  const clamped = Math.max(0, scrollTop);
  if (view === "details") {
    if (session.detailsScrollTop === clamped) return session;
    return { ...session, detailsScrollTop: clamped };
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
