import { flipOcrHint } from "../utils/ocrHints";
import { surfaceReading } from "../utils/readings";
import { FC, useState, useEffect, useLayoutEffect, useRef, useCallback } from "react";
import { findModuleChild, showModal, ModalRoot, Focusable, GamepadButton, findSP } from "@decky/ui";
import { toaster, useQuickAccessVisible } from "@decky/api";
import { call } from "../utils/diagnostics";
import { classifyAnalysisError } from "../utils/errors";
import { senseChoices, senseSaveKey, saveSenseChoice, type SenseChoice } from "../utils/vocabulary";
import {
  buildParticleContextParts,
  formatCompactPos,
  formatDictSourceLabel,
  findGroupedSenseIndex,
  groupSenseChoices,
  isSaveTargetDistinctFromSentence,
  senseGroupCounterLabel,
  truncatePreviewText,
  type GroupedSense,
  type SenseGroupKind,
} from "../utils/senseDisplay";
import { IconRefresh, IconSave, IconSearch } from "./OverlayIcons";
import {
  LONG_PRESS_DURATION_MS,
  classifySwipeGesture,
  exceedsTapThreshold,
  isDuplicateSyntheticClick,
  resolveWordTapAction,
} from "../utils/touchInteraction";
import { shortcutManager, resolveRegionBox, OverlayState, OverlayAction } from "../utils/shortcutManager";
import {
  buildContextSentenceWindow,
  computeScrollOffsetForItem,
  explanationKey,
  getAvailableDetailsTabs,
  normalizeDetailsTab,
  stepDetailsTab,
  stepFocusIndex,
  stepWordIndex,
  type DetailsTab,
  type ExplainMode,
} from "../utils/overlayNav";
import { KanjiDetail } from "./KanjiDetail";
import { GrammarDetail } from "./GrammarDetail";
import type { KanjiInfo, OcrHint, WordResult } from "../utils/types";

enum UIComposition {
  Hidden = 0,
  Notification = 1,
  Overlay = 2,
  Opaque = 3,
  OverlayKeyboard = 4,
}

// Find Steam's internal composition request hook to surface CEF over Gamescope
const useUIComposition: ((composition: UIComposition) => void) | undefined =
  typeof findModuleChild === "function"
    ? findModuleChild((m: any) => {
        if (typeof m !== "object" || !m) return undefined;
        for (const prop in m) {
          const fn = m[prop];
          if (
            typeof fn === "function" &&
            fn.toString().includes("AddMinimumCompositionStateRequest") &&
            fn.toString().includes("ChangeMinimumCompositionStateRequest") &&
            fn.toString().includes("RemoveMinimumCompositionStateRequest") &&
            !fn.toString().includes("m_mapCompositionStateRequests")
          ) {
            return fn;
          }
        }
      })
    : undefined;

const CompositionRequest: FC<{ level: UIComposition }> = ({ level }) => {
  useUIComposition!(level);
  return null;
};

interface SentenceStripProps {
  rawText: string;
  words: WordResult[];
  softHints?: OcrHint[];
  selectedWordIdx: number;
  previewWordIdx?: number | null;
  onSelectWord: (idx: number) => void;
  onLongPressWord?: (idx: number) => void;
  chipRefs: React.MutableRefObject<(HTMLButtonElement | null)[]>;
  containerRef?: React.MutableRefObject<HTMLDivElement | null>;
  onScroll?: (scrollTop: number) => void;
  maxHeight?: string;
  interactive?: boolean;
  allowClickWhenInactive?: boolean;
  touchMode?: boolean;
}

const SentenceStrip: FC<SentenceStripProps> = ({
  rawText,
  words,
  softHints = [],
  selectedWordIdx,
  previewWordIdx = null,
  onSelectWord,
  onLongPressWord,
  chipRefs,
  containerRef,
  onScroll,
  maxHeight = "230px",
  interactive = true,
  allowClickWhenInactive = false,
  touchMode = false,
}) => {
  const canClick = interactive || allowClickWhenInactive;
  const tapStateRef = useRef<{ idx: number; x: number; y: number; moved: boolean; longFired: boolean } | null>(null);
  const longPressTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastTouchTapRef = useRef(0);
  const [pressedIdx, setPressedIdx] = useState<number | null>(null);

  const clearLongPress = useCallback(() => {
    if (longPressTimerRef.current) {
      clearTimeout(longPressTimerRef.current);
      longPressTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => clearLongPress(), [clearLongPress]);

  const makeChipHandlers = (idx: number) => ({
    onPointerDown: (e: React.PointerEvent<HTMLButtonElement>) => {
      if (!canClick) return;
      tapStateRef.current = { idx, x: e.clientX, y: e.clientY, moved: false, longFired: false };
      setPressedIdx(idx);
      clearLongPress();
      if (onLongPressWord) {
        longPressTimerRef.current = setTimeout(() => {
          longPressTimerRef.current = null;
          if (tapStateRef.current && tapStateRef.current.idx === idx && !tapStateRef.current.moved) {
            tapStateRef.current.longFired = true;
            lastTouchTapRef.current = Date.now();
            setPressedIdx(null);
            onLongPressWord(idx);
          }
        }, LONG_PRESS_DURATION_MS);
      }
    },
    onPointerMove: (e: React.PointerEvent<HTMLButtonElement>) => {
      const cur = tapStateRef.current;
      if (!cur || cur.idx !== idx) return;
      if (!cur.moved && exceedsTapThreshold(cur.x, cur.y, e.clientX, e.clientY)) {
        cur.moved = true;
        clearLongPress();
        setPressedIdx(null);
      }
    },
    onPointerUp: (e: React.PointerEvent<HTMLButtonElement>) => {
      const cur = tapStateRef.current;
      tapStateRef.current = null;
      clearLongPress();
      setPressedIdx(null);
      if (!canClick || !cur || cur.idx !== idx || cur.moved || cur.longFired) return;
      if (e.pointerType === "touch") {
        lastTouchTapRef.current = Date.now();
        onSelectWord(idx);
      }
    },
    onPointerCancel: () => {
      tapStateRef.current = null;
      clearLongPress();
      setPressedIdx(null);
    },
    onClick: () => {
      if (!canClick) return;
      if (isDuplicateSyntheticClick(lastTouchTapRef.current, Date.now())) return;
      onSelectWord(idx);
    },
  });
  if (!words.length) {
    return (
      <div style={{ fontSize: "19px", fontWeight: 600, color: "#f0f6fc", lineHeight: 1.5, wordBreak: "break-word" }}>
        {rawText}
      </div>
    );
  }

  let prevEnd = 0;
  return (
    <div
      ref={containerRef}
      onScroll={onScroll ? (e) => onScroll(e.currentTarget.scrollTop) : undefined}
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "flex-end",
        gap: "5px 4px",
        lineHeight: 1.35,
        maxHeight,
        overflowY: "auto",
        touchAction: "pan-y",
        overscrollBehavior: "contain",
        WebkitTapHighlightColor: "transparent",
        paddingBottom: "4px",
      }}
    >
      {words.map((w, idx) => {
        const start = w.word.start ?? prevEnd;
        const end = w.word.end ?? start + w.word.surface.length;
        const hasSpaceBefore = start > prevEnd && rawText.slice(prevEnd, start).includes(" ");
        prevEnd = end;

        if (w.skipped) {
          if (w.grammar) {
            const pSelected = selectedWordIdx === idx;
            const pPreviewed = previewWordIdx === idx;
            const pFocused = !touchMode && (pPreviewed || (interactive && pSelected));
            return (
              <button
                key={idx}
                ref={(el) => {
                  chipRefs.current[idx] = el;
                }}
                type="button"
                disabled={!canClick}
                aria-pressed={pSelected}
                {...makeChipHandlers(idx)}
                title={w.grammar.summary}
                style={{
                  fontSize: "16px",
                  minHeight: touchMode ? "40px" : undefined,
                  color: pFocused || pSelected ? "#ffffff" : "rgba(230, 237, 243, 0.78)",
                  background: pFocused
                    ? "rgba(88, 166, 255, 0.30)"
                    : pSelected
                    ? "rgba(88, 166, 255, 0.24)"
                    : "transparent",
                  border: pFocused
                    ? "2px solid #ffffff"
                    : pSelected
                    ? "2px solid rgba(121, 192, 255, 0.75)"
                    : "2px dashed rgba(255, 255, 255, 0.22)",
                  borderRadius: "6px",
                  padding: touchMode ? "4px 10px" : "2px 6px",
                  marginLeft: hasSpaceBefore ? "6px" : undefined,
                  cursor: canClick ? "pointer" : "default",
                  transform: pressedIdx === idx ? "scale(0.96)" : undefined,
                  boxSizing: "border-box",
                  WebkitTapHighlightColor: "transparent",
                }}
              >
                {w.word.surface}
              </button>
            );
          }
          return (
            <span
              key={idx}
              style={{
                fontSize: "17px",
                color: "rgba(230, 237, 243, 0.72)",
                padding: "4px 2px",
                marginLeft: hasSpaceBefore ? "6px" : undefined,
              }}
            >
              {w.word.surface}
            </span>
          );
        }

        const isSelected = selectedWordIdx === idx;
        const isPreviewed = previewWordIdx === idx;
        const hasFocusRing = !touchMode && (isPreviewed || (interactive && isSelected));
        const hasLookup = (w.lookup?.entries?.length ?? 0) > 0;
        const reading = surfaceReading(w.word);
        const hasSoftHint = softHints.some((h) => h.start < end && h.end > start);

        return (
          <button
            key={idx}
            ref={(el) => {
              chipRefs.current[idx] = el;
            }}
            type="button"
            disabled={!canClick}
            aria-pressed={isSelected}
            {...makeChipHandlers(idx)}
            style={{
              display: "inline-flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              minHeight: touchMode ? "40px" : undefined,
              marginLeft: hasSpaceBefore ? "6px" : undefined,
              background: hasFocusRing
                ? "rgba(88, 166, 255, 0.28)"
                : isSelected
                ? "rgba(88, 166, 255, 0.24)"
                : hasLookup
                ? "rgba(255, 255, 255, 0.08)"
                : "rgba(255, 255, 255, 0.03)",
              border: hasFocusRing
                ? "2px solid #ffffff"
                : isSelected
                ? "2px solid rgba(121, 192, 255, 0.8)"
                : "2px solid rgba(255, 255, 255, 0.14)",
              borderBottom: hasFocusRing
                ? "2px solid #79c0ff"
                : isSelected
                ? "2px solid rgba(121, 192, 255, 0.85)"
                : hasSoftHint
                ? "2px dotted #f0b429"
                : hasLookup
                ? "2px dotted rgba(255, 255, 255, 0.45)"
                : "2px solid rgba(255, 255, 255, 0.14)",
              borderRadius: "8px",
              padding: touchMode ? "4px 10px" : "2px 7px",
              cursor: canClick ? "pointer" : "default",
              WebkitTapHighlightColor: "transparent",
              color: hasFocusRing || isSelected ? "#ffffff" : hasLookup ? "#e6edf3" : "#9ea7b3",
              transform: pressedIdx === idx ? "scale(0.96)" : undefined,
              boxSizing: "border-box",
              maxWidth: "100%",
            }}
          >
            {reading && (
              <span style={{ fontSize: "10px", opacity: 0.9, lineHeight: 1.1, marginBottom: "1px" }}>
                {reading}
              </span>
            )}
            <span
              style={{
                fontSize: "17px",
                fontWeight: 600,
                display: "inline-flex",
                alignItems: "center",
                gap: "3px",
                wordBreak: "break-word",
              }}
            >
              {interactive && !touchMode && (
                <span
                  aria-hidden="true"
                  style={{
                    fontSize: "10px",
                    display: "inline-block",
                    width: "9px",
                    textAlign: "center",
                    opacity: isSelected ? 1 : 0,
                  }}
                >
                  ▸
                </span>
              )}
              {w.word.surface}
            </span>
          </button>
        );
      })}
    </div>
  );
};

function collectKanji(wordResult?: WordResult): KanjiInfo[] {
  if (!wordResult) return [];
  const seen = new Set<string>();
  const out: KanjiInfo[] = [];
  for (const part of [wordResult, ...(wordResult.components ?? [])]) {
    for (const k of part.lookup?.kanji ?? []) {
      if (!seen.has(k.character)) {
        seen.add(k.character);
        out.push(k);
      }
    }
  }
  return out;
}

function formatHeadword(choice: SenseChoice | undefined, fallbackSurface: string) {
  const headword =
    choice?.entry.headword ||
    choice?.entry.kanji[0] ||
    choice?.entry.kana[0] ||
    fallbackSurface;
  const reading = choice?.entry.reading || choice?.entry.kana[0] || "";
  return { headword, reading: reading && reading !== headword ? reading : "" };
}

function scrollItemIntoContainer(container: HTMLElement | null, item: HTMLElement | null, padding = 6) {
  if (!container || !item) return;
  const containerRect = container.getBoundingClientRect();
  const itemRect = item.getBoundingClientRect();
  const itemTop = itemRect.top - containerRect.top + container.scrollTop;
  const itemHeight = itemRect.height || item.offsetHeight;
  const nextTop = computeScrollOffsetForItem(
    container.scrollTop,
    container.clientHeight,
    itemTop,
    itemHeight,
    padding
  );
  if (nextTop !== container.scrollTop) {
    container.scrollTop = nextTop;
  }
}

const OverlayResultsCard: FC = () => {
  const [state, setState] = useState<OverlayState>(shortcutManager.getState());
  const [savingKeys, setSavingKeys] = useState<Set<string>>(() => new Set());
  const [saveErrorState, setSaveErrorState] = useState<{ scope: string; message: string } | null>(null);
  const [grammarFocusState, setGrammarFocusState] = useState<{ scope: string; idx: number }>({ scope: "", idx: 0 });
  const [explainTrigger, setExplainTrigger] = useState<{ seq: number; scope: string; mode: ExplainMode } | null>(null);
  const [expandedSentenceKey, setExpandedSentenceKey] = useState<string | null>(null);
  const [expandedGroupsState, setExpandedGroupsState] = useState<{ scope: string; groups: SenseGroupKind[] }>({
    scope: "",
    groups: [],
  });
  const [detailsScrollCue, setDetailsScrollCue] = useState<{ above: boolean; below: boolean }>({ above: false, below: false });
  const [compactScrollCue, setCompactScrollCue] = useState<{ above: boolean; below: boolean }>({ above: false, below: false });
  const [wordActionsState, setWordActionsState] = useState<{ scope: string; wordIdx: number } | null>(null);
  const swipeStartRef = useRef<{ x: number; y: number } | null>(null);
  const historySwipeRef = useRef<{ x: number; y: number } | null>(null);
  const touchPointersRef = useRef<Set<number>>(new Set());
  const dragGuardRef = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  const saveTouchActivatedRef = useRef(0);
  const explainSeqRef = useRef(0);
  const cardRef = useRef<HTMLDivElement | null>(null);
  const sentenceStripRef = useRef<HTMLDivElement | null>(null);
  const detailsBodyRef = useRef<HTMLDivElement | null>(null);
  const chipRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const detailSenseRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const explainWordBtnRef = useRef<HTMLButtonElement | null>(null);
  const explainSentenceBtnRef = useRef<HTMLButtonElement | null>(null);
  const particleBtnRefs = useRef<Record<number, HTMLButtonElement | null>>({});
  const restoringScrollRef = useRef(false);
  const prevScrollKeyRef = useRef("");
  const prevWordScrollRef = useRef<{ key: string; idx: number }>({ key: "", idx: -1 });
  const prevSenseScrollRef = useRef<{ key: string; idx: number }>({ key: "", idx: -1 });
  const prevGrammarFocusScrollRef = useRef<{ key: string; idx: number }>({ key: "", idx: -1 });
  const scrollTargetRef = useRef<{ compact: number; details: number }>({ compact: 0, details: 0 });
  const saveScopeRef = useRef("");

  useEffect(() => {
    return shortcutManager.subscribe((newState) => {
      setState(newState);
    });
  }, []);

  const session = state.session;
  const sessionId = session?.id ?? 0;
  const resultRev = session?.resultRev ?? 0;
  const words = state.result?.words || [];
  const selectedWordIdx = session ? Math.min(session.wordIdx, Math.max(0, words.length - 1)) : 0;
  const selectedWord = words[selectedWordIdx];
  const rawText = state.result?.raw_text ?? "";
  const selectedSurf = selectedWord?.word.surface || "";
  const selectedSurfRead = selectedWord ? surfaceReading(selectedWord.word) : "";
  const choices = senseChoices(selectedWord);
  const groupedSenses = groupSenseChoices(choices, selectedSurf, selectedSurfRead);
  const orderedSenses = groupedSenses.ordered;
  const rawChoiceIdx = session?.senseByWord[selectedWordIdx];
  const safeChoiceIdx =
    rawChoiceIdx !== undefined
      ? Math.min(rawChoiceIdx, Math.max(0, choices.length - 1))
      : (orderedSenses[0]?.canonicalIndex ?? 0);
  const activeGroupedIdx = findGroupedSenseIndex(orderedSenses, safeChoiceIdx);
  const activeGroupedSense = orderedSenses[activeGroupedIdx];
  const effectiveChoiceIdx = activeGroupedSense?.canonicalIndex ?? safeChoiceIdx;
  const selectedChoice = activeGroupedSense?.choice ?? choices[effectiveChoiceIdx];
  const savedSet = new Set(session?.savedKeys ?? []);
  const saveKey = selectedChoice ? senseSaveKey(selectedChoice, selectedWordIdx) : "";
  const savingEntryKey = saveKey ? `${sessionId}:${resultRev}:${saveKey}` : "";
  const savingWord = savingEntryKey !== "" && savingKeys.has(savingEntryKey);
  const isSaved = saveKey !== "" && savedSet.has(saveKey);
  const saveScope = `${sessionId}:${resultRev}:${selectedWordIdx}:${effectiveChoiceIdx}`;
  const saveError = saveErrorState?.scope === saveScope ? saveErrorState.message : "";
  const setSaveError = useCallback(
    (message: string) => setSaveErrorState(message ? { scope: saveScopeRef.current, message } : null),
    []
  );

  saveScopeRef.current = saveScope;

  const detailsScope = `${sessionId}:${resultRev}`;
  const wordGroupScope = `${detailsScope}:${selectedWordIdx}`;
  const expandedGroups =
    expandedGroupsState.scope === wordGroupScope ? expandedGroupsState.groups : [];
  const toggleSenseGroup = useCallback(
    (group: SenseGroupKind) => {
      shortcutManager.resetAutoDismiss();
      setExpandedGroupsState((prev) => {
        const current = prev.scope === wordGroupScope ? prev.groups : [];
        const next = current.includes(group)
          ? current.filter((g) => g !== group)
          : [...current, group];
        return { scope: wordGroupScope, groups: next };
      });
    },
    [wordGroupScope]
  );
  const sentenceExpanded = state.detailsOpen && expandedSentenceKey === detailsScope;
  const kanjiList = collectKanji(selectedWord);
  const particleItems = words
    .map((pw, idx) => ({ pw, idx }))
    .filter(({ pw }) => pw.skipped && pw.grammar);
  const hasGrammarSection = Boolean(selectedWord?.grammar || rawText);
  const availableTabs = getAvailableDetailsTabs({
    hasSenses: choices.length > 0,
    hasGrammarOrSentence: hasGrammarSection,
    hasParticles: particleItems.length > 0,
    hasKanji: kanjiList.length > 0,
  });
  const activeTab: DetailsTab = normalizeDetailsTab(
    availableTabs,
    session?.detailsTab ?? "senses"
  );
  scrollTargetRef.current = {
    compact: session?.compactScrollTop ?? 0,
    details: session?.detailsScrollByTab[activeTab] ?? 0,
  };
  const wordSenseScope = saveKey || "none";
  const grammarScope = `${sessionId}:${resultRev}:${selectedWordIdx}:${wordSenseScope}`;
  const grammarActions: Array<
    | { kind: "explain"; mode: ExplainMode }
    | { kind: "particle"; wordIdx: number }
  > = [
    ...(hasGrammarSection
      ? [
          { kind: "explain" as const, mode: "word" as const },
          ...(rawText ? [{ kind: "explain" as const, mode: "sentence" as const }] : []),
        ]
      : []),
    ...particleItems.map(({ idx }) => ({ kind: "particle" as const, wordIdx: idx })),
  ];
  const rawGrammarFocus = grammarFocusState.scope === grammarScope ? grammarFocusState.idx : 0;
  const safeGrammarFocus = Math.min(rawGrammarFocus, Math.max(0, grammarActions.length - 1));
  const focusedGrammarItem = activeTab === "grammar" ? grammarActions[safeGrammarFocus] : undefined;
  const focusedExplainAction: ExplainMode | null =
    focusedGrammarItem?.kind === "explain" ? focusedGrammarItem.mode : null;

  const handleExplainTriggerConsumed = useCallback((seq: number) => {
    setExplainTrigger((prev) => (prev && prev.seq === seq ? null : prev));
  }, []);

  const updateDetailsScrollCue = useCallback(() => {
    const el = detailsBodyRef.current;
    if (!el) {
      setDetailsScrollCue((prev) => (prev.above || prev.below ? { above: false, below: false } : prev));
      return;
    }
    const above = el.scrollTop > 4;
    const below = el.scrollTop + el.clientHeight < el.scrollHeight - 4;
    setDetailsScrollCue((prev) => (prev.above === above && prev.below === below ? prev : { above, below }));
  }, []);

  const updateCompactScrollCue = useCallback(() => {
    const el = sentenceStripRef.current;
    if (!el) {
      setCompactScrollCue((prev) => (prev.above || prev.below ? { above: false, below: false } : prev));
      return;
    }
    const above = el.scrollTop > 4;
    const below = el.scrollTop + el.clientHeight < el.scrollHeight - 4;
    setCompactScrollCue((prev) => (prev.above === above && prev.below === below ? prev : { above, below }));
  }, []);

  const handleExplanationReady = useCallback(
    (explanationEl: HTMLElement | null) => {
      const container = detailsBodyRef.current;
      if (!container) return;
      if (explanationEl) {
        const containerRect = container.getBoundingClientRect();
        const itemRect = explanationEl.getBoundingClientRect();
        const itemTop = itemRect.top - containerRect.top + container.scrollTop;
        container.scrollTop = Math.max(0, itemTop - 10);
      }
      updateDetailsScrollCue();
    },
    [updateDetailsScrollCue]
  );

  const scrollDetailsBy = useCallback(
    (delta: number) => {
      shortcutManager.resetAutoDismiss();
      const el = detailsBodyRef.current;
      if (!el) return;
      el.scrollTop += delta;
      updateDetailsScrollCue();
    },
    [updateDetailsScrollCue]
  );

  // Restore each view/tab/word's independent scroll offset on the active scroll container.
  useLayoutEffect(() => {
    if (sessionId === 0) return;
    const container = state.detailsOpen ? detailsBodyRef.current : sentenceStripRef.current;
    if (!container) return;
    const viewKey = `${sessionId}:${resultRev}:${selectedWordIdx}:${state.detailsOpen ? `d:${activeTab}` : "c"}`;
    if (prevScrollKeyRef.current === viewKey) return;
    prevScrollKeyRef.current = viewKey;
    const target = state.detailsOpen
      ? scrollTargetRef.current.details
      : scrollTargetRef.current.compact;
    restoringScrollRef.current = true;
    container.scrollTop = target;
    if (state.detailsOpen) updateDetailsScrollCue();
    else updateCompactScrollCue();
    requestAnimationFrame(() => {
      restoringScrollRef.current = false;
    });
  }, [state.detailsOpen, sessionId, resultRev, selectedWordIdx, activeTab, updateDetailsScrollCue, updateCompactScrollCue]);

  // Synchronously clamp active word chip and sense row inside their single scroll container before paint.
  useLayoutEffect(() => {
    const viewKey = `${sessionId}:${resultRev}:${state.detailsOpen ? "d" : "c"}`;
    if (!state.detailsOpen) {
      const prev = prevWordScrollRef.current;
      prevWordScrollRef.current = { key: viewKey, idx: selectedWordIdx };
      if (prev.key !== viewKey && scrollTargetRef.current.compact > 0) {
        updateCompactScrollCue();
        return;
      }
      if (prev.key === viewKey && prev.idx === selectedWordIdx) {
        updateCompactScrollCue();
        return;
      }
      scrollItemIntoContainer(sentenceStripRef.current, chipRefs.current[selectedWordIdx], 6);
      updateCompactScrollCue();
    }
  }, [sessionId, resultRev, selectedWordIdx, state.detailsOpen, updateCompactScrollCue]);

  useLayoutEffect(() => {
    if (state.detailsOpen && activeTab === "senses") {
      const viewKey = `${sessionId}:${resultRev}:${selectedWordIdx}:senses`;
      const prev = prevSenseScrollRef.current;
      prevSenseScrollRef.current = { key: viewKey, idx: effectiveChoiceIdx };
      if (prev.key !== viewKey && scrollTargetRef.current.details > 0) {
        updateDetailsScrollCue();
        return;
      }
      if (prev.key === viewKey && prev.idx === effectiveChoiceIdx) {
        updateDetailsScrollCue();
        return;
      }
      scrollItemIntoContainer(detailsBodyRef.current, detailSenseRefs.current[activeGroupedIdx], 6);
      updateDetailsScrollCue();
    } else {
      // Leaving senses unmounts its list items, so returning re-checks visibility.
      prevSenseScrollRef.current = { key: "", idx: -1 };
      if (state.detailsOpen) updateDetailsScrollCue();
    }
  }, [sessionId, resultRev, selectedWordIdx, state.detailsOpen, activeTab, effectiveChoiceIdx, activeGroupedIdx, updateDetailsScrollCue]);

  // Manual group expand/collapse only refreshes scroll cues — never snaps back to the active sense.
  useLayoutEffect(() => {
    if (state.detailsOpen && activeTab === "senses") {
      updateDetailsScrollCue();
    }
  }, [expandedGroupsState, state.detailsOpen, activeTab, updateDetailsScrollCue]);

  // Keep focused Grammar & AI controls visible inside detailsBodyRef during D-pad stepping.
  useLayoutEffect(() => {
    if (state.detailsOpen && activeTab === "grammar") {
      const viewKey = `${sessionId}:${resultRev}:${selectedWordIdx}:grammar`;
      const prev = prevGrammarFocusScrollRef.current;
      prevGrammarFocusScrollRef.current = { key: viewKey, idx: safeGrammarFocus };
      if (prev.key !== viewKey && scrollTargetRef.current.details > 0) {
        updateDetailsScrollCue();
        return;
      }
      if (prev.key === viewKey && prev.idx === safeGrammarFocus) {
        return;
      }
      const item = navContextRef.current.grammarActions[safeGrammarFocus];
      const targetEl =
        item?.kind === "explain"
          ? item.mode === "word"
            ? explainWordBtnRef.current
            : explainSentenceBtnRef.current
          : item?.kind === "particle"
          ? particleBtnRefs.current[item.wordIdx] ?? null
          : null;
      scrollItemIntoContainer(detailsBodyRef.current, targetEl, 10);
      updateDetailsScrollCue();
    } else {
      prevGrammarFocusScrollRef.current = { key: "", idx: -1 };
    }
  }, [sessionId, resultRev, selectedWordIdx, state.detailsOpen, activeTab, safeGrammarFocus, updateDetailsScrollCue]);

  useEffect(() => {
    if (!state.detailsOpen) return;
    const el = detailsBodyRef.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => updateDetailsScrollCue());
    ro.observe(el);
    return () => ro.disconnect();
  }, [state.detailsOpen, activeTab, selectedWordIdx, sentenceExpanded, updateDetailsScrollCue]);

  const activeExplainTrigger =
    explainTrigger &&
    explainTrigger.scope === grammarScope &&
    state.detailsOpen &&
    activeTab === "grammar"
      ? explainTrigger
      : null;

  const handleSaveCurrentChoice = useCallback(
    async (choice: SenseChoice | undefined, wordIdx: number) => {
      if (!choice || sessionId === 0) return;
      const reqSessionId = sessionId;
      const reqResultRev = resultRev;
      const reqScope = saveScopeRef.current;
      shortcutManager.resetAutoDismiss();
      const key = senseSaveKey(choice, wordIdx);
      const entryKey = `${reqSessionId}:${reqResultRev}:${key}`;
      setSavingKeys((prev) => new Set(prev).add(entryKey));
      setSaveErrorState(null);
      try {
        await saveSenseChoice(choice, rawText);
        shortcutManager.markSaved(reqSessionId, reqResultRev, key);
      } catch (error) {
        if (saveScopeRef.current === reqScope) {
          setSaveErrorState({ scope: reqScope, message: String(error) });
        }
      } finally {
        setSavingKeys((prev) => {
          if (!prev.has(entryKey)) return prev;
          const next = new Set(prev);
          next.delete(entryKey);
          return next;
        });
      }
      const latest = shortcutManager.getState().session;
      if (latest && latest.id === reqSessionId && latest.resultRev === reqResultRev) {
        shortcutManager.resetAutoDismiss();
      }
    },
    [rawText, sessionId, resultRev]
  );

  const handleFlipHint = useCallback(async (hint: OcrHint) => {
    const cur = state.result;
    if (!cur?.raw_text) return;
    shortcutManager.resetAutoDismiss();
    try {
      const updated = await flipOcrHint(cur, hint);
      if (updated && shortcutManager.getState().result === cur) shortcutManager.updateResult(updated);
    } catch {
      // Keep current overlay result on transient error
    }
  }, [state.result]);

  const handleGrammarBusyChange = useCallback((busy: boolean) => {
    shortcutManager.setAutoDismissPaused(busy);
  }, []);

  const navContextRef = useRef({
    words,
    selectedWordIdx,
    activeGroupedIdx,
    orderedSenses,
    selectedChoice,
    savingWord,
    savedSet,
    detailsOpen: state.detailsOpen,
    availableTabs,
    activeTab,
    grammarScope,
    grammarActions,
    safeGrammarFocus,
    handleSaveCurrentChoice,
  });
  navContextRef.current = {
    words,
    selectedWordIdx,
    activeGroupedIdx,
    orderedSenses,
    selectedChoice,
    savingWord,
    savedSet,
    detailsOpen: state.detailsOpen,
    availableTabs,
    activeTab,
    grammarScope,
    grammarActions,
    safeGrammarFocus,
    handleSaveCurrentChoice,
  };

  useEffect(() => {
    return shortcutManager.onAction((action: OverlayAction) => {
      const ctx = navContextRef.current;
      const len = ctx.words.length;
      if (action === "dismiss") {
        shortcutManager.dismiss();
        return;
      }
      if (action === "recapture") {
        shortcutManager.triggerCapture();
        return;
      }
      if (action === "prev_capture") {
        shortcutManager.stepHistory(-1);
        return;
      }
      if (action === "next_capture") {
        shortcutManager.stepHistory(1);
        return;
      }
      if (action === "toggle_details" || action === "back") {
        return;
      }
      if (!len) return;

      switch (action) {
        case "prev_word":
          shortcutManager.selectWord(stepWordIndex(ctx.words, ctx.selectedWordIdx, -1, false));
          break;
        case "next_word":
          shortcutManager.selectWord(stepWordIndex(ctx.words, ctx.selectedWordIdx, 1, false));
          break;
        case "prev_defined":
          shortcutManager.selectWord(stepWordIndex(ctx.words, ctx.selectedWordIdx, -1, true));
          break;
        case "next_defined":
          shortcutManager.selectWord(stepWordIndex(ctx.words, ctx.selectedWordIdx, 1, true));
          break;
        case "prev_tab":
          if (ctx.detailsOpen && ctx.availableTabs.length > 1) {
            shortcutManager.setDetailsTab(stepDetailsTab(ctx.availableTabs, ctx.activeTab, -1));
          }
          break;
        case "next_tab":
          if (ctx.detailsOpen && ctx.availableTabs.length > 1) {
            shortcutManager.setDetailsTab(stepDetailsTab(ctx.availableTabs, ctx.activeTab, 1));
          }
          break;
        case "prev_entry":
        case "next_entry": {
          const dir: 1 | -1 = action === "next_entry" ? 1 : -1;
          if (ctx.detailsOpen && ctx.activeTab === "grammar") {
            if (ctx.grammarActions.length > 1) {
              shortcutManager.resetAutoDismiss();
              setGrammarFocusState({
                scope: ctx.grammarScope,
                idx: stepFocusIndex(ctx.safeGrammarFocus, ctx.grammarActions.length, dir),
              });
            }
          } else if (ctx.detailsOpen && ctx.activeTab === "kanji") {
            shortcutManager.resetAutoDismiss();
            if (detailsBodyRef.current) detailsBodyRef.current.scrollTop += dir * 120;
          } else if (ctx.orderedSenses.length > 1) {
            shortcutManager.resetAutoDismiss();
            setSaveErrorState(null);
            const nextRow = ctx.orderedSenses[
              (ctx.activeGroupedIdx + dir + ctx.orderedSenses.length) % ctx.orderedSenses.length
            ];
            shortcutManager.selectSense(ctx.selectedWordIdx, nextRow.canonicalIndex);
          }
          break;
        }
        case "save_word": {
          if (ctx.detailsOpen && ctx.activeTab === "grammar") {
            const target = ctx.grammarActions[ctx.safeGrammarFocus];
            if (target?.kind === "explain") {
              setExplainTrigger({
                seq: ++explainSeqRef.current,
                scope: ctx.grammarScope,
                mode: target.mode,
              });
              break;
            }
            if (target?.kind === "particle") {
              shortcutManager.resetAutoDismiss();
              shortcutManager.selectWord(target.wordIdx);
              break;
            }
          }
          if (!ctx.selectedChoice) {
            setSaveErrorState({ scope: saveScopeRef.current, message: "No dictionary entry to save for this word." });
          } else if (!ctx.savingWord) {
            const key = senseSaveKey(ctx.selectedChoice, ctx.selectedWordIdx);
            if (!ctx.savedSet.has(key)) {
              void ctx.handleSaveCurrentChoice(ctx.selectedChoice, ctx.selectedWordIdx);
            }
          }
          break;
        }
      }
    });
  }, []);

  const handleWordTap = useCallback(
    (idx: number) => {
      shortcutManager.resetAutoDismiss();
      setWordActionsState(null);
      const tapped = state.result?.words?.[idx];
      const action = resolveWordTapAction({
        tappedIdx: idx,
        selectedIdx: selectedWordIdx,
        detailsOpen: state.detailsOpen,
        isParticle: Boolean(tapped?.skipped && tapped?.grammar),
      });
      if (action === "open_grammar") {
        shortcutManager.openWordDetailsTab(idx, "grammar");
      } else if (action === "open_details") {
        shortcutManager.setDetailsOpen(true);
      } else if (action === "select") {
        shortcutManager.selectWord(idx);
      }
    },
    [state.result, selectedWordIdx, state.detailsOpen]
  );

  useEffect(() => {
    const activeTouchPointers = touchPointersRef.current;
    return () => {
      activeTouchPointers.clear();
      shortcutManager.setTouchActive(false);
    };
  }, []);

  if (!state.visible) return null;

  const { headword, reading } = formatHeadword(selectedChoice, selectedWord?.word.surface || "");
  const compactPos = formatCompactPos(
    selectedChoice?.sense.pos ?? [],
    selectedChoice?.word.pos || selectedWord?.word.pos || ""
  );
  const previewWordIdx =
    state.detailsOpen && activeTab === "grammar" && focusedGrammarItem?.kind === "particle"
      ? focusedGrammarItem.wordIdx
      : null;
  const isTouchMode = state.inputMode === "touch";
  const saveDemoted = !isTouchMode && state.detailsOpen && activeTab === "grammar" && focusedGrammarItem !== undefined;
  const wordActionsScope = `${detailsScope}:${state.detailsOpen ? "d" : "c"}`;
  const wordActionsOpen =
    wordActionsState && wordActionsState.scope === wordActionsScope ? wordActionsState.wordIdx : null;

  const dragGuardHandlers = {
    onPointerDown: (e: React.PointerEvent) => {
      dragGuardRef.current = { x: e.clientX, y: e.clientY, moved: false };
    },
    onPointerMove: (e: React.PointerEvent) => {
      const g = dragGuardRef.current;
      if (g && !g.moved && exceedsTapThreshold(g.x, g.y, e.clientX, e.clientY)) {
        g.moved = true;
      }
    },
    onPointerCancel: () => {
      dragGuardRef.current = null;
    },
  };
  const wasDragged = () => {
    const moved = Boolean(dragGuardRef.current?.moved);
    dragGuardRef.current = null;
    return moved;
  };
  // Activate Save on touch pointerup while the exact button is still mounted, so switching
  // from controller to touch mode never unmounts the button before its synthesized click fires.
  const makeSaveTapProps = (disabled: boolean) => ({
    onPointerDown: (e: React.PointerEvent) => {
      dragGuardRef.current = { x: e.clientX, y: e.clientY, moved: false };
    },
    onPointerMove: (e: React.PointerEvent) => {
      const g = dragGuardRef.current;
      if (g && !g.moved && exceedsTapThreshold(g.x, g.y, e.clientX, e.clientY)) {
        g.moved = true;
      }
    },
    onPointerUp: (e: React.PointerEvent) => {
      if (disabled || e.pointerType !== "touch") return;
      if (wasDragged()) return;
      saveTouchActivatedRef.current = Date.now();
      void handleSaveCurrentChoice(selectedChoice, selectedWordIdx);
    },
    onPointerCancel: () => {
      dragGuardRef.current = null;
    },
    onClick: () => {
      if (disabled) return;
      if (isDuplicateSyntheticClick(saveTouchActivatedRef.current, Date.now())) return;
      if (wasDragged()) return;
      void handleSaveCurrentChoice(selectedChoice, selectedWordIdx);
    },
  });
  const renderWordActionsMenu = () =>
    wordActionsOpen !== null && words[wordActionsOpen] ? (
      <div
        role="menu"
        aria-label="Word actions"
        style={{
          marginTop: "6px",
          display: "flex",
          alignItems: "center",
          gap: "6px",
          flexWrap: "wrap",
          background: "rgba(24, 32, 46, 0.96)",
          border: "1px solid rgba(121, 192, 255, 0.45)",
          borderRadius: "8px",
          padding: "6px 8px",
        }}
      >
        <span style={{ fontSize: "12px", fontWeight: 700, color: "#79c0ff", marginRight: "4px" }}>
          {words[wordActionsOpen].word.surface}
        </span>
        <button
          type="button"
          onClick={() => {
            setWordActionsState(null);
            shortcutManager.openWordDetailsTab(wordActionsOpen, "senses");
          }}
          style={{ minHeight: isTouchMode ? "40px" : "30px", padding: "4px 10px", borderRadius: "6px", background: "rgba(88, 166, 255, 0.18)", border: "1px solid rgba(121, 192, 255, 0.4)", color: "#fff", fontSize: "12px", cursor: "pointer" }}
        >
          Details
        </button>
        <button
          type="button"
          onClick={() => {
            setWordActionsState(null);
            shortcutManager.openWordDetailsTab(wordActionsOpen, "grammar");
          }}
          style={{ minHeight: isTouchMode ? "40px" : "30px", padding: "4px 10px", borderRadius: "6px", background: "rgba(163, 113, 247, 0.2)", border: "1px solid rgba(210, 168, 255, 0.4)", color: "#d2a8ff", fontSize: "12px", cursor: "pointer" }}
        >
          Grammar & AI
        </button>
        {collectKanji(words[wordActionsOpen]).length > 0 && (
          <button
            type="button"
            onClick={() => {
              setWordActionsState(null);
              shortcutManager.openWordDetailsTab(wordActionsOpen, "kanji");
            }}
            style={{ minHeight: isTouchMode ? "40px" : "30px", padding: "4px 10px", borderRadius: "6px", background: "rgba(255, 255, 255, 0.1)", border: "1px solid rgba(255, 255, 255, 0.22)", color: "#fff", fontSize: "12px", cursor: "pointer" }}
          >
            Kanji
          </button>
        )}
        <button
          type="button"
          onClick={() => setWordActionsState(null)}
          aria-label="Close word actions"
          style={{ marginLeft: "auto", minHeight: isTouchMode ? "40px" : "30px", minWidth: isTouchMode ? "40px" : "30px", borderRadius: "6px", background: "rgba(255, 255, 255, 0.08)", border: "none", color: "#fff", cursor: "pointer" }}
        >
          ✕
        </button>
      </div>
    ) : null;

  return (
    <div
      ref={cardRef}
      onPointerDown={(e) => {
        shortcutManager.resetAutoDismiss();
        if (e.pointerType === "touch") {
          touchPointersRef.current.add(e.pointerId);
          shortcutManager.setTouchActive(true);
          shortcutManager.setInputMode("touch");
        }
      }}
      onPointerUp={(e) => {
        if (e.pointerType === "touch") {
          touchPointersRef.current.delete(e.pointerId);
          if (touchPointersRef.current.size === 0) shortcutManager.setTouchActive(false);
        }
      }}
      onPointerCancel={(e) => {
        if (e.pointerType === "touch") {
          touchPointersRef.current.delete(e.pointerId);
          if (touchPointersRef.current.size === 0) shortcutManager.setTouchActive(false);
        }
      }}
      onPointerMove={() => shortcutManager.notifyInteraction()}
      onTouchStart={() => shortcutManager.resetAutoDismiss()}
      onTouchMove={() => shortcutManager.notifyInteraction()}
      onWheel={() => shortcutManager.notifyInteraction()}
      onScrollCapture={() => shortcutManager.notifyInteraction()}
      onClickCapture={() => shortcutManager.resetAutoDismiss()}
      onKeyDownCapture={() => shortcutManager.resetAutoDismiss()}
      onFocusCapture={() => shortcutManager.resetAutoDismiss()}
      style={{
        display: "flex",
        flexDirection: "column",
        width: "min(960px, 94vw)",
        maxWidth: "94vw",
        maxHeight: "min(82vh, 620px)",
        overflow: "hidden",
        pointerEvents: "auto",
        touchAction: "pan-y",
        backgroundColor: "rgba(16, 20, 28, 0.96)",
        color: "#FFFFFF",
        borderRadius: "14px",
        border: "1px solid rgba(255, 255, 255, 0.18)",
        boxShadow: "0 16px 40px rgba(0, 0, 0, 0.85)",
        backdropFilter: "blur(14px)",
        padding: "14px 18px",
        fontFamily: "'Segoe UI', 'Noto Sans CJK JP', sans-serif",
        boxSizing: "border-box",
      }}
    >
      {state.loading && (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            padding: "10px 4px",
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "12px" }}>
            <span style={{ fontSize: "22px" }}>🔍</span>
            <div>
              <div style={{ fontSize: "16px", fontWeight: "bold" }}>Decky Yomi</div>
              <div style={{ fontSize: "13px", opacity: 0.7 }}>
                {state.loadingMessage || "Reading Japanese dialogue..."}
              </div>
            </div>
          </div>
          <button
            onClick={() => shortcutManager.dismiss()}
            style={{
              background: "rgba(255, 255, 255, 0.1)",
              border: "none",
              color: "#FFFFFF",
              padding: "6px 14px",
              borderRadius: "6px",
              cursor: "pointer",
              fontSize: "13px",
            }}
          >
            Cancel
          </button>
        </div>
      )}

      {!state.loading && state.error && (() => {
        const failureKind = classifyAnalysisError(state.error);
        const handleAdjustRegion = async () => {
          shortcutManager.dismiss();
          try {
            const settings = await call("get_settings");
            shortcutManager.showRegionPreview(resolveRegionBox(settings || {}), false);
          } catch {
            shortcutManager.showRegionPreview(resolveRegionBox({}), false);
          }
        };
        const title =
          failureKind === "missing_engine"
            ? "⚠️ Engine Unavailable"
            : failureKind === "empty_text"
            ? "⚠️ No Text Detected"
            : failureKind === "ocr_failed"
            ? "⚠️ OCR Failed"
            : "⚠️ Capture Failed";
        return (
          <div>
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                marginBottom: "8px",
              }}
            >
              <div style={{ color: "#ff6b6b", fontWeight: "bold", fontSize: "15px" }}>
                {title}
              </div>
              <button
                onClick={() => shortcutManager.dismiss()}
                style={{
                  background: "transparent",
                  border: "none",
                  color: "#FFFFFF",
                  fontSize: "16px",
                  cursor: "pointer",
                }}
              >
                ✕
              </button>
            </div>
            <div
              style={{
                fontSize: "13px",
                color: "rgba(255, 255, 255, 0.85)",
                background: "rgba(255, 107, 107, 0.15)",
                padding: "10px 12px",
                borderRadius: "8px",
                marginBottom: "10px",
              }}
            >
              {state.error}
              {failureKind === "missing_engine" && (
                <div style={{ marginTop: "6px", fontSize: "12px", opacity: 0.9 }}>
                  Open Decky Yomi → Setup in the Quick Access Menu to install missing engines.
                </div>
              )}
              {failureKind === "empty_text" && (
                <div style={{ marginTop: "6px", fontSize: "12px", opacity: 0.9 }}>
                  Preview the capture box or adjust the region in Quick Access Menu → Settings.
                </div>
              )}
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: "8px", alignItems: "center" }}>
              <button
                onClick={() => shortcutManager.triggerCapture()}
                style={{
                  background: "rgba(88, 166, 255, 0.22)",
                  border: "1px solid rgba(88, 166, 255, 0.5)",
                  color: "#79c0ff",
                  padding: "6px 12px",
                  borderRadius: "6px",
                  cursor: "pointer",
                  fontSize: "12px",
                  fontWeight: "bold",
                }}
              >
                🔄 Retry
              </button>
              {failureKind === "empty_text" && (
                <button
                  onClick={() => { void handleAdjustRegion(); }}
                  style={{
                    background: "rgba(255, 255, 255, 0.12)",
                    border: "1px solid rgba(255, 255, 255, 0.25)",
                    color: "#FFFFFF",
                    padding: "6px 12px",
                    borderRadius: "6px",
                    cursor: "pointer",
                    fontSize: "12px",
                    fontWeight: "bold",
                  }}
                >
                  📐 Adjust Region
                </button>
              )}
              {state.historyCount > 0 && (
                <button
                  type="button"
                  onClick={() => shortcutManager.stepHistory(-1)}
                  style={{
                    background: "rgba(255, 255, 255, 0.12)",
                    border: "1px solid rgba(255, 255, 255, 0.25)",
                    color: "#FFFFFF",
                    padding: "6px 12px",
                    borderRadius: "6px",
                    cursor: "pointer",
                    fontSize: "12px",
                    fontWeight: "bold",
                  }}
                >
                  ◀ Previous
                </button>
              )}
              <button
                onClick={() => shortcutManager.dismiss()}
                style={{
                  background: "rgba(255, 255, 255, 0.1)",
                  border: "none",
                  color: "#FFFFFF",
                  padding: "6px 12px",
                  borderRadius: "6px",
                  cursor: "pointer",
                  fontSize: "12px",
                }}
              >
                ✕ Close
              </button>
              <span style={{ marginLeft: "auto", fontSize: "11px", color: "rgba(255, 255, 255, 0.65)" }}>
                {state.historyCount > 0 ? "L2 Previous · " : ""}Ⓨ Retry · Ⓑ Close
              </span>
            </div>
          </div>
        );
      })()}

      {!state.loading && !state.error && state.result && (
        <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}>
          {!state.detailsOpen ? (
            <div style={{ flexShrink: 0, borderBottom: "1px solid rgba(255, 255, 255, 0.12)", paddingBottom: "10px", marginBottom: "10px" }}>
              {/* Full-width top utility bar prevents a dead right-hand column next to SentenceStrip */}
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "10px", marginBottom: "8px" }}>
                <div style={{ fontSize: "12px", color: "rgba(230, 237, 243, 0.72)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {state.result.ocr_speaker ? `Possible speaker · ${state.result.ocr_speaker}` : "Decky Yomi"}
                </div>
                <div style={{ display: "flex", gap: "8px", flexShrink: 0, alignItems: "center" }}>
                  {state.historyCount > 1 && (
                    <div
                      onPointerDown={(e) => {
                        historySwipeRef.current = { x: e.clientX, y: e.clientY };
                      }}
                      onPointerUp={(e) => {
                        const start = historySwipeRef.current;
                        historySwipeRef.current = null;
                        if (!start) return;
                        const dir = classifySwipeGesture(e.clientX - start.x, e.clientY - start.y, 44);
                        if (dir === "left") shortcutManager.stepHistory(1);
                        else if (dir === "right") shortcutManager.stepHistory(-1);
                      }}
                      onPointerCancel={() => {
                        historySwipeRef.current = null;
                      }}
                      style={{ display: "inline-flex", alignItems: "center", gap: "3px", background: "rgba(255, 255, 255, 0.08)", borderRadius: "6px", padding: "2px 4px", fontSize: "11px", color: "#c9d1d9", touchAction: "pan-y" }}
                    >
                      <button
                        type="button"
                        disabled={state.historyIndex <= 0}
                        onClick={() => shortcutManager.stepHistory(-1)}
                        aria-label="Previous capture"
                        style={{ background: "none", border: "none", color: "inherit", opacity: state.historyIndex <= 0 ? 0.35 : 1, cursor: state.historyIndex <= 0 ? "default" : "pointer", padding: "4px 8px", minWidth: isTouchMode ? "44px" : "30px", minHeight: isTouchMode ? "44px" : "30px", WebkitTapHighlightColor: "transparent" }}
                      >
                        ◀
                      </button>
                      <span>{state.historyIndex + 1}/{state.historyCount}</span>
                      <button
                        type="button"
                        disabled={state.historyIndex >= state.historyCount - 1}
                        onClick={() => shortcutManager.stepHistory(1)}
                        aria-label="Next capture"
                        style={{ background: "none", border: "none", color: "inherit", opacity: state.historyIndex >= state.historyCount - 1 ? 0.35 : 1, cursor: state.historyIndex >= state.historyCount - 1 ? "default" : "pointer", padding: "4px 8px", minWidth: isTouchMode ? "44px" : "30px", minHeight: isTouchMode ? "44px" : "30px", WebkitTapHighlightColor: "transparent" }}
                      >
                        ▶
                      </button>
                    </div>
                  )}
                  <button
                    onClick={() => shortcutManager.triggerCapture()}
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: "5px",
                      minHeight: isTouchMode ? "44px" : "32px",
                      background: "rgba(88, 166, 255, 0.18)",
                      border: "1px solid rgba(88, 166, 255, 0.45)",
                      color: "#79c0ff",
                      padding: "4px 12px",
                      borderRadius: "6px",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: "bold",
                      WebkitTapHighlightColor: "transparent",
                    }}
                  >
                    <IconRefresh size={12} />
                    <span>Re-read</span>
                  </button>
                  <button
                    onClick={() => shortcutManager.dismiss()}
                    style={{
                      minHeight: isTouchMode ? "44px" : "32px",
                      minWidth: isTouchMode ? "44px" : undefined,
                      background: "rgba(255, 255, 255, 0.12)",
                      border: "none",
                      color: "#FFFFFF",
                      padding: "4px 12px",
                      borderRadius: "6px",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: "bold",
                      WebkitTapHighlightColor: "transparent",
                    }}
                  >
                    ✕ Close
                  </button>
                </div>
              </div>
              <SentenceStrip
                rawText={state.result.raw_text}
                words={words}
                softHints={state.result.soft_hints ?? []}
                selectedWordIdx={selectedWordIdx}
                onSelectWord={handleWordTap}
                onLongPressWord={(idx) => setWordActionsState({ scope: wordActionsScope, wordIdx: idx })}
                chipRefs={chipRefs}
                containerRef={sentenceStripRef}
                onScroll={(scrollTop) => {
                  updateCompactScrollCue();
                  if (!restoringScrollRef.current) {
                    shortcutManager.recordScrollTop("compact", scrollTop, activeTab);
                  }
                }}
                maxHeight="230px"
                interactive
                touchMode={isTouchMode}
              />
              {renderWordActionsMenu()}
              {compactScrollCue.below && (
                <div style={{ textAlign: "center", fontSize: "10px", color: "#79c0ff", opacity: 0.85, marginTop: "2px", lineHeight: 1 }}>
                  ▼ More words below
                </div>
              )}
              {(state.result.soft_hints?.length ?? 0) > 0 && (
                <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", marginTop: "6px" }}>
                  {state.result.soft_hints!.map((hint, hIdx) => (
                    <button
                      key={hIdx}
                      type="button"
                      onClick={() => handleFlipHint(hint)}
                      style={{
                        fontSize: "11px",
                        background: "rgba(240, 180, 41, 0.16)",
                        border: "1px dotted #f0b429",
                        color: "#f0b429",
                        borderRadius: "6px",
                        padding: "2px 8px",
                        cursor: "pointer",
                      }}
                    >
                      Change {hint.original} to {hint.replacement}
                    </button>
                  ))}
                </div>
              )}
            </div>
          ) : (
            /* Pinned Details top chrome: Back / History / Save + 1-line expandable context sentence */
            <div style={{ flexShrink: 0, display: "flex", flexDirection: "column", gap: "8px", marginBottom: "8px" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", flexWrap: "nowrap", minHeight: isTouchMode ? "44px" : "36px" }}>
                <button
                  onClick={() => shortcutManager.closeDetails()}
                  style={{
                    flexShrink: 0,
                    minHeight: isTouchMode ? "44px" : "34px",
                    background: "rgba(88, 166, 255, 0.2)",
                    border: "1px solid rgba(88, 166, 255, 0.55)",
                    color: "#ffffff",
                    padding: isTouchMode ? "6px 14px" : "5px 12px",
                    borderRadius: "6px",
                    cursor: "pointer",
                    fontSize: "12px",
                    fontWeight: "bold",
                    WebkitTapHighlightColor: "transparent",
                  }}
                >
                  {isTouchMode ? "← Back" : "◀ Back"}
                </button>
                <div style={{ display: "flex", alignItems: "center", gap: "8px", minWidth: 0, flex: "0 1 auto", justifyContent: "flex-end" }}>
                  {state.historyCount > 1 && (
                    <div
                      onPointerDown={(e) => {
                        historySwipeRef.current = { x: e.clientX, y: e.clientY };
                      }}
                      onPointerUp={(e) => {
                        const start = historySwipeRef.current;
                        historySwipeRef.current = null;
                        if (!start) return;
                        const dir = classifySwipeGesture(e.clientX - start.x, e.clientY - start.y, 44);
                        if (dir === "left") shortcutManager.stepHistory(1);
                        else if (dir === "right") shortcutManager.stepHistory(-1);
                      }}
                      onPointerCancel={() => {
                        historySwipeRef.current = null;
                      }}
                      style={{ display: "inline-flex", alignItems: "center", gap: "3px", background: "rgba(255, 255, 255, 0.08)", borderRadius: "6px", padding: "2px 6px", fontSize: "11px", color: "#c9d1d9", touchAction: "pan-y" }}
                    >
                      <button
                        type="button"
                        disabled={state.historyIndex <= 0}
                        onClick={() => shortcutManager.stepHistory(-1)}
                        aria-label="Previous capture"
                        style={{ background: "none", border: "none", color: "inherit", opacity: state.historyIndex <= 0 ? 0.35 : 1, cursor: state.historyIndex <= 0 ? "default" : "pointer", padding: "4px 8px", minWidth: isTouchMode ? "44px" : "30px", minHeight: isTouchMode ? "44px" : "30px", WebkitTapHighlightColor: "transparent" }}
                      >
                        {isTouchMode ? "‹" : "◀"}
                      </button>
                      <span>History {state.historyIndex + 1}/{state.historyCount}</span>
                      <button
                        type="button"
                        disabled={state.historyIndex >= state.historyCount - 1}
                        onClick={() => shortcutManager.stepHistory(1)}
                        aria-label="Next capture"
                        style={{ background: "none", border: "none", color: "inherit", opacity: state.historyIndex >= state.historyCount - 1 ? 0.35 : 1, cursor: state.historyIndex >= state.historyCount - 1 ? "default" : "pointer", padding: "4px 8px", minWidth: isTouchMode ? "44px" : "30px", minHeight: isTouchMode ? "44px" : "30px", WebkitTapHighlightColor: "transparent" }}
                      >
                        {isTouchMode ? "›" : "▶"}
                      </button>
                    </div>
                  )}
                  {isTouchMode ? (
                    <button
                      type="button"
                      onClick={() => shortcutManager.dismiss()}
                      aria-label="Close overlay"
                      style={{
                        flexShrink: 0,
                        minWidth: "44px",
                        minHeight: "44px",
                        background: "rgba(255, 255, 255, 0.12)",
                        border: "none",
                        color: "#FFFFFF",
                        borderRadius: "6px",
                        fontSize: "15px",
                        fontWeight: "bold",
                        cursor: "pointer",
                        WebkitTapHighlightColor: "transparent",
                      }}
                    >
                      ✕
                    </button>
                  ) : selectedChoice && (() => {
                    const isDistinctTarget = isSaveTargetDistinctFromSentence(
                      selectedChoice,
                      selectedSurf,
                      selectedSurfRead
                    );
                    const targetPreview = activeGroupedSense
                      ? `${activeGroupedSense.headword}${activeGroupedSense.reading ? ` (${activeGroupedSense.reading})` : ""} · ${truncatePreviewText(activeGroupedSense.glossText, 30)}`
                      : "";
                    return (
                      <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "nowrap", minWidth: 0, flex: "0 1 auto", justifyContent: "flex-end" }}>
                        {targetPreview && (
                          <span
                            title={`${activeGroupedSense?.headword ?? ""} ${activeGroupedSense?.reading ? `(${activeGroupedSense.reading})` : ""} — ${activeGroupedSense?.glossText ?? ""}`}
                            style={{
                              flex: "0 1 auto",
                              minWidth: 0,
                              fontSize: "11px",
                              color: isDistinctTarget ? "#ffd866" : "rgba(201, 209, 217, 0.8)",
                              background: isDistinctTarget ? "rgba(240, 180, 41, 0.14)" : "rgba(255, 255, 255, 0.06)",
                              border: isDistinctTarget ? "1px solid rgba(240, 180, 41, 0.4)" : "1px solid rgba(255, 255, 255, 0.1)",
                              borderRadius: "5px",
                              padding: "3px 7px",
                              maxWidth: "280px",
                              overflow: "hidden",
                              whiteSpace: "nowrap",
                              textOverflow: "ellipsis",
                            }}
                          >
                            {isDistinctTarget ? "Save target: " : "Saving: "}
                            {targetPreview}
                          </span>
                        )}
                        <button
                          disabled={savingWord || isSaved}
                          {...makeSaveTapProps(savingWord || isSaved)}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: "5px",
                            flexShrink: 0,
                            whiteSpace: "nowrap",
                            minHeight: "34px",
                            WebkitTapHighlightColor: "transparent",
                            background: isSaved
                              ? "rgba(46, 160, 67, 0.35)"
                              : saveDemoted
                              ? "rgba(35, 134, 54, 0.24)"
                              : "#238636",
                            border: isSaved
                              ? "2px solid #3fb950"
                              : saveDemoted
                              ? "1px solid rgba(63, 185, 80, 0.45)"
                              : "1px solid rgba(255, 255, 255, 0.2)",
                            color: saveDemoted && !isSaved ? "#a9e5b3" : "#FFFFFF",
                            padding: "6px 12px",
                            borderRadius: "6px",
                            fontSize: "12px",
                            fontWeight: "bold",
                            cursor: isSaved ? "default" : "pointer",
                          }}
                        >
                          {!isSaved && !savingWord && <IconSave size={12} />}
                          <span>{isSaved ? "✓ Saved" : savingWord ? "Saving..." : "Save Selected Sense"}</span>
                        </button>
                      </div>
                    );
                  })()}
                </div>
              </div>

              <div
                style={{
                  background: "rgba(255, 255, 255, 0.04)",
                  border: "1px solid rgba(255, 255, 255, 0.1)",
                  borderRadius: "8px",
                  padding: "6px 10px",
                }}
              >
                {sentenceExpanded ? (
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "6px" }}>
                      <span style={{ fontSize: "11px", opacity: 0.7 }}>
                        {state.result.ocr_speaker ? `Possible speaker · ${state.result.ocr_speaker}` : "Sentence Context"}
                      </span>
                      <button
                        type="button"
                        onClick={() => setExpandedSentenceKey(null)}
                        style={{ background: "none", border: "none", color: "#79c0ff", fontSize: "11px", fontWeight: 600, cursor: "pointer", padding: "4px 10px", minHeight: "30px", WebkitTapHighlightColor: "transparent" }}
                      >
                        Collapse ▲
                      </button>
                    </div>
                    <SentenceStrip
                      rawText={state.result.raw_text}
                      words={words}
                      softHints={state.result.soft_hints ?? []}
                      selectedWordIdx={selectedWordIdx}
                      previewWordIdx={previewWordIdx}
                      onSelectWord={handleWordTap}
                      onLongPressWord={(idx) => setWordActionsState({ scope: wordActionsScope, wordIdx: idx })}
                      chipRefs={chipRefs}
                      maxHeight="160px"
                      interactive={false}
                      allowClickWhenInactive
                      touchMode={isTouchMode}
                    />
                    {renderWordActionsMenu()}
                  </div>
                ) : (() => {
                  const centerIdx = previewWordIdx ?? selectedWordIdx;
                  const win = buildContextSentenceWindow(words, centerIdx, 24);
                  return (
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "10px" }}>
                      <div style={{ flex: 1, minWidth: 0, fontSize: "14px", color: "rgba(230, 237, 243, 0.85)", overflow: "hidden", whiteSpace: "nowrap", textOverflow: "ellipsis" }}>
                        {words.length > 0 ? (
                          <>
                            {win.hasBefore && <span style={{ opacity: 0.5 }}>…</span>}
                            {words.slice(win.startIdx, win.endIdx + 1).map((cw, offset) => {
                              const idx = win.startIdx + offset;
                              const isPreview = idx === previewWordIdx;
                              const isActive = idx === selectedWordIdx;
                              return (
                                <span
                                  key={idx}
                                  style={
                                    isPreview
                                      ? {
                                          background: "rgba(88, 166, 255, 0.34)",
                                          border: "2px solid #ffffff",
                                          borderRadius: "4px",
                                          padding: "0 4px",
                                          margin: "0 2px",
                                          color: "#ffffff",
                                          fontWeight: 700,
                                        }
                                      : isActive
                                      ? {
                                          background: "rgba(88, 166, 255, 0.2)",
                                          border: "1px solid rgba(121, 192, 255, 0.5)",
                                          borderRadius: "4px",
                                          padding: "0 4px",
                                          margin: "0 2px",
                                          color: "#f0f6fc",
                                          fontWeight: 600,
                                        }
                                      : undefined
                                  }
                                >
                                  {cw.word.surface}
                                </span>
                              );
                            })}
                            {win.hasAfter && <span style={{ opacity: 0.5 }}>…</span>}
                          </>
                        ) : (
                          rawText
                        )}
                      </div>
                      <button
                        type="button"
                        onClick={() => setExpandedSentenceKey(detailsScope)}
                        style={{
                          flexShrink: 0,
                          background: "rgba(255, 255, 255, 0.08)",
                          border: "1px solid rgba(255, 255, 255, 0.16)",
                          color: "#79c0ff",
                          borderRadius: "5px",
                          fontSize: "11px",
                          fontWeight: 600,
                          padding: "4px 10px",
                          minHeight: "30px",
                          WebkitTapHighlightColor: "transparent",
                          cursor: "pointer",
                        }}
                      >
                        Expand ▼
                      </button>
                    </div>
                  );
                })()}
              </div>
            </div>
          )}

          {!state.detailsOpen && selectedWord && (() => {
            const surf = selectedWord.word.surface;
            const surfRead = surfaceReading(selectedWord.word);
            const showDistinctHeadword =
              headword !== surf || (reading !== "" && reading !== surfRead);
            return (
            <div
              style={{
                flex: "0 1 auto",
                minHeight: "104px",
                overflowY: "auto",
                touchAction: "pan-y",
                overscrollBehavior: "contain",
                WebkitTapHighlightColor: "transparent",
                background: "rgba(0, 0, 0, 0.35)",
                borderRadius: "8px",
                padding: "12px 14px",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "flex-start",
                gap: "16px",
                border: "1px solid rgba(255, 255, 255, 0.1)",
              }}
            >
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "nowrap", minWidth: 0 }}>
                  <span style={{ fontSize: "19px", fontWeight: "bold", color: "#ffffff", whiteSpace: "nowrap" }}>
                    {surf}
                  </span>
                  {surfRead && surfRead !== surf && (
                    <span style={{ fontSize: "14px", color: "#c9d1d9", whiteSpace: "nowrap" }}>
                      ({surfRead})
                    </span>
                  )}
                  {showDistinctHeadword && (
                    <span style={{ fontSize: "16px", fontWeight: "bold", color: "#58a6ff", whiteSpace: "nowrap" }}>
                      → {headword}
                      {reading && reading !== headword && reading !== surfRead ? ` (${reading})` : ""}
                    </span>
                  )}
                  {!showDistinctHeadword && reading && reading !== surfRead && reading !== surf && (
                    <span style={{ fontSize: "14px", opacity: 0.9, whiteSpace: "nowrap" }}>
                      ({reading})
                    </span>
                  )}
                  {compactPos && (
                    <span
                      style={{
                        fontSize: "11px",
                        background: "rgba(255, 255, 255, 0.12)",
                        padding: "2px 7px",
                        borderRadius: "4px",
                        color: "#c9d1d9",
                        whiteSpace: "nowrap",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        maxWidth: "180px",
                      }}
                    >
                      {compactPos}
                    </span>
                  )}
                  {orderedSenses.length > 1 && (
                    <span
                      style={{
                        marginLeft: "auto",
                        flexShrink: 0,
                        display: "inline-flex",
                        alignItems: "center",
                        gap: "2px",
                        fontSize: "11px",
                        color: "#79c0ff",
                        background: "rgba(88, 166, 255, 0.15)",
                        padding: "1px 4px",
                        borderRadius: "5px",
                        border: "1px solid rgba(121, 192, 255, 0.35)",
                      }}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          setSaveError("");
                          const nextRow = orderedSenses[(activeGroupedIdx - 1 + orderedSenses.length) % orderedSenses.length];
                          shortcutManager.selectSense(selectedWordIdx, nextRow.canonicalIndex);
                        }}
                        style={{ background: "none", border: "none", color: "inherit", cursor: "pointer", padding: "4px 9px", minWidth: isTouchMode ? "44px" : "30px", minHeight: isTouchMode ? "44px" : "32px", WebkitTapHighlightColor: "transparent" }}
                      >
                        ▲
                      </button>
                      <span>{senseGroupCounterLabel(activeGroupedSense, groupedSenses)}</span>
                      <button
                        type="button"
                        onClick={() => {
                          setSaveError("");
                          const nextRow = orderedSenses[(activeGroupedIdx + 1) % orderedSenses.length];
                          shortcutManager.selectSense(selectedWordIdx, nextRow.canonicalIndex);
                        }}
                        style={{ background: "none", border: "none", color: "inherit", cursor: "pointer", padding: "4px 9px", minWidth: isTouchMode ? "44px" : "30px", minHeight: isTouchMode ? "44px" : "32px", WebkitTapHighlightColor: "transparent" }}
                      >
                        ▼
                      </button>
                    </span>
                  )}
                </div>

                {selectedChoice && selectedChoice.componentIndex >= 0 && (
                  <div style={{ fontSize: "12px", opacity: 0.78, marginTop: "2px" }}>
                    Part: {selectedChoice.word.surface}
                  </div>
                )}

                <div
                  style={{
                    marginTop: "8px",
                    fontSize: "15px",
                    fontWeight: 500,
                    color: "#f0f6fc",
                    lineHeight: 1.45,
                    whiteSpace: "pre-line",
                    overflowWrap: "anywhere",
                    wordBreak: "break-word",
                  }}
                >
                  {selectedChoice ? (
                    <div>
                      <span style={{ opacity: 0.65, marginRight: "6px" }}>
                        {activeGroupedSense ? activeGroupedSense.groupPosition : selectedChoice.senseIndex + 1}.
                      </span>
                      <span>{selectedChoice.sense.glosses.join(", ")}</span>
                    </div>
                  ) : selectedWord.grammar ? (
                    <div style={{ color: "#d2e5ff" }}>
                      {selectedWord.grammar.summary || selectedWord.grammar.notes?.[0]}
                    </div>
                  ) : (
                    <span style={{ fontStyle: "italic", opacity: 0.65 }}>
                      No dictionary entry found
                    </span>
                  )}
                </div>

                {saveError && (
                  <div
                    role="alert"
                    style={{
                      marginTop: "8px",
                      fontSize: "12px",
                      color: "#ff9b9b",
                      background: "rgba(255, 107, 107, 0.14)",
                      padding: "4px 8px",
                      borderRadius: "4px",
                    }}
                  >
                    {saveError}
                  </div>
                )}
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: "6px", flexShrink: 0 }}>
                {selectedChoice && (
                  <button
                    disabled={savingWord || isSaved}
                    {...makeSaveTapProps(savingWord || isSaved)}
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      justifyContent: "center",
                      gap: "5px",
                      minHeight: isTouchMode ? "46px" : "34px",
                      background: isSaved ? "rgba(46, 160, 67, 0.35)" : "#238636",
                      border: isSaved ? "2px solid #3fb950" : "1px solid rgba(255, 255, 255, 0.2)",
                      color: "#FFFFFF",
                      padding: "8px 14px",
                      borderRadius: "6px",
                      fontSize: "13px",
                      fontWeight: "bold",
                      cursor: isSaved ? "default" : "pointer",
                      WebkitTapHighlightColor: "transparent",
                    }}
                  >
                    {!isSaved && !savingWord && <IconSave size={13} />}
                    <span>{isSaved ? "✓ Saved" : savingWord ? "Saving..." : "Save"}</span>
                  </button>
                )}
                <button
                  onClick={() => shortcutManager.setDetailsOpen(true)}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: "5px",
                    minHeight: isTouchMode ? "44px" : "32px",
                    background: "rgba(255, 255, 255, 0.1)",
                    border: "1px solid rgba(255, 255, 255, 0.22)",
                    color: "#FFFFFF",
                    padding: "6px 12px",
                    borderRadius: "6px",
                    fontSize: "12px",
                    fontWeight: 600,
                    cursor: "pointer",
                    WebkitTapHighlightColor: "transparent",
                  }}
                >
                  <IconSearch size={12} />
                  <span>Details</span>
                </button>
              </div>
            </div>
            );
          })()}

          {state.detailsOpen && selectedWord && (
            <div
              style={{
                flex: 1,
                minHeight: 0,
                background: "rgba(0, 0, 0, 0.34)",
                borderRadius: "8px",
                padding: "10px 14px",
                border: "1px solid rgba(255, 255, 255, 0.12)",
                display: "flex",
                flexDirection: "column",
                gap: "8px",
                overflow: "hidden",
              }}
            >
              <div style={{ flexShrink: 0, display: "flex", justifyContent: "space-between", alignItems: "baseline", gap: "8px", flexWrap: "wrap" }}>
                <div style={{ fontSize: "17px", fontWeight: "bold", color: "#ffffff" }}>
                  {selectedWord.word.surface}
                  {surfaceReading(selectedWord.word) && (
                    <span style={{ fontSize: "13px", fontWeight: "normal", color: "#c9d1d9", marginLeft: "6px" }}>
                      ({surfaceReading(selectedWord.word)})
                    </span>
                  )}
                  {isSaveTargetDistinctFromSentence(selectedChoice, selectedSurf, selectedSurfRead) && activeGroupedSense && (
                    <span style={{ fontSize: "12px", fontWeight: 500, color: "#ffd866", marginLeft: "10px" }}>
                      Selected entry: {activeGroupedSense.headword}
                      {activeGroupedSense.reading ? ` (${activeGroupedSense.reading})` : ""}
                    </span>
                  )}
                </div>
                {activeTab === "senses" && activeGroupedSense && (
                  <span style={{ fontSize: "11px", color: "rgba(201, 209, 217, 0.8)" }}>
                    {senseGroupCounterLabel(activeGroupedSense, groupedSenses)}
                    {groupedSenses.collapsedCount > 0 ? ` · ${groupedSenses.collapsedCount} dup merged` : ""}
                  </span>
                )}
              </div>

              {saveError && (
                <div
                  role="alert"
                  style={{
                    flexShrink: 0,
                    fontSize: "12px",
                    color: "#ff9b9b",
                    background: "rgba(255, 107, 107, 0.14)",
                    padding: "6px 8px",
                    borderRadius: "4px",
                  }}
                >
                  {saveError}
                </div>
              )}

              {/* Pinned Details sub-tabs (switchable via DPAD_LEFT / DPAD_RIGHT or tap) */}
              {availableTabs.length > 1 && (
                <div
                  role="tablist"
                  style={{ flexShrink: 0, display: "flex", gap: "6px", flexWrap: "wrap", borderBottom: "1px solid rgba(255, 255, 255, 0.1)", paddingBottom: "8px" }}
                >
                  {availableTabs.map((tab) => {
                    const selected = activeTab === tab;
                    const label =
                      tab === "senses"
                        ? `Senses (${groupedSenses.primary.length})`
                        : tab === "grammar"
                        ? "Grammar & AI"
                        : `Kanji (${kanjiList.length})`;
                    return (
                      <button
                        key={tab}
                        type="button"
                        role="tab"
                        aria-selected={selected}
                        onClick={() => shortcutManager.setDetailsTab(tab)}
                        style={{
                          flex: isTouchMode ? 1 : undefined,
                          minHeight: isTouchMode ? "44px" : undefined,
                          background: selected ? "rgba(88, 166, 255, 0.28)" : "rgba(255, 255, 255, 0.06)",
                          border: selected ? "2px solid #79c0ff" : "1px solid rgba(255, 255, 255, 0.14)",
                          borderRadius: "6px",
                          padding: isTouchMode ? "6px 12px" : "4px 10px",
                          fontSize: "12px",
                          fontWeight: selected ? 700 : 500,
                          color: selected ? "#ffffff" : "rgba(230, 237, 243, 0.8)",
                          cursor: "pointer",
                          WebkitTapHighlightColor: "transparent",
                        }}
                      >
                        {label}
                      </button>
                    );
                  })}
                </div>
              )}

              {detailsScrollCue.above && (
                <button
                  type="button"
                  onClick={() => scrollDetailsBy(-160)}
                  style={{
                    flexShrink: 0,
                    minHeight: "26px",
                    background: "rgba(88, 166, 255, 0.08)",
                    border: "1px solid rgba(121, 192, 255, 0.2)",
                    borderRadius: "5px",
                    color: "#79c0ff",
                    fontSize: "10px",
                    fontWeight: 600,
                    cursor: "pointer",
                    padding: "2px 8px",
                    WebkitTapHighlightColor: "transparent",
                  }}
                >
                  ▲ More above
                </button>
              )}

              {/* Single scrollable body for whichever Details tab is active */}
              <div
                ref={detailsBodyRef}
                onTouchStart={(e) => {
                  const t = e.touches[0];
                  if (t) swipeStartRef.current = { x: t.clientX, y: t.clientY };
                }}
                onTouchEnd={(e) => {
                  const start = swipeStartRef.current;
                  swipeStartRef.current = null;
                  const t = e.changedTouches[0];
                  if (!start || !t || availableTabs.length <= 1) return;
                  const dir = classifySwipeGesture(t.clientX - start.x, t.clientY - start.y);
                  if (dir !== "none") {
                    shortcutManager.setDetailsTab(stepDetailsTab(availableTabs, activeTab, dir === "left" ? 1 : -1));
                  }
                }}
                onScroll={(e) => {
                  updateDetailsScrollCue();
                  if (!restoringScrollRef.current) {
                    shortcutManager.recordScrollTop("details", e.currentTarget.scrollTop, activeTab);
                  }
                }}
                style={{
                  flex: 1,
                  minHeight: 0,
                  overflowY: "auto",
                  touchAction: "pan-y",
                  overscrollBehavior: "contain",
                  WebkitTapHighlightColor: "transparent",
                  display: "flex",
                  flexDirection: "column",
                  gap: "8px",
                  paddingRight: "4px",
                }}
              >
              {/* Senses tab */}
              {activeTab === "senses" && (
              <>
              <div style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                {orderedSenses.length > 0 ? (() => {
                  const renderSenseRow = (row: GroupedSense, flatIdx: number) => {
                    const active = row.canonicalIndex === effectiveChoiceIdx;
                    const choiceSaved = savedSet.has(senseSaveKey(row.choice, selectedWordIdx));
                    const readingDisplay = [row.reading, ...row.alternateReadings]
                      .filter(Boolean)
                      .filter((r) => r !== row.headword)
                      .join(" / ");
                    const shouldClamp = row.isCustomDict && row.glossText.length > 140 && !active;
                    return (
                      <button
                        key={`${row.group}-${row.canonicalIndex}`}
                        ref={(el) => {
                          detailSenseRefs.current[flatIdx] = el;
                        }}
                        type="button"
                        aria-pressed={active}
                        {...dragGuardHandlers}
                        onClick={() => {
                          if (wasDragged()) return;
                          shortcutManager.resetAutoDismiss();
                          setSaveError("");
                          shortcutManager.selectSense(selectedWordIdx, row.canonicalIndex);
                        }}
                        style={{
                          textAlign: "left",
                          width: "100%",
                          minHeight: isTouchMode ? "48px" : undefined,
                          background: active ? "rgba(88, 166, 255, 0.22)" : "rgba(255, 255, 255, 0.04)",
                          border: !isTouchMode && active
                            ? "2px solid #ffffff"
                            : active
                            ? "2px solid #79c0ff"
                            : "2px solid rgba(255, 255, 255, 0.08)",
                          borderLeft: active ? "4px solid #79c0ff" : "4px solid rgba(255, 255, 255, 0.08)",
                          borderRadius: "6px",
                          padding: isTouchMode ? "10px 12px" : "8px 10px",
                          color: "#ffffff",
                          cursor: "pointer",
                          boxSizing: "border-box",
                          WebkitTapHighlightColor: "transparent",
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "baseline", gap: "6px", flexWrap: "wrap" }}>
                          <span
                            aria-hidden="true"
                            style={{
                              display: "inline-block",
                              width: "12px",
                              fontSize: "11px",
                              color: isTouchMode ? "#79c0ff" : undefined,
                              opacity: active ? 1 : 0,
                              flexShrink: 0,
                            }}
                          >
                            {isTouchMode ? "✓" : "▶"}
                          </span>
                          <span style={{ fontWeight: "bold", fontSize: "14px", color: "#79c0ff" }}>
                            {row.headword}
                            {readingDisplay ? `【${readingDisplay}】` : ""}
                          </span>
                          {row.choice.componentIndex >= 0 && (
                            <span style={{ fontSize: "11px", opacity: 0.78 }}>
                              ({row.choice.word.surface})
                            </span>
                          )}
                          {row.posTags.length > 0 && (
                            <span
                              title={row.posTags.join(", ")}
                              style={{ fontSize: "10px", background: "rgba(255,255,255,0.12)", padding: "1px 6px", borderRadius: "3px", overflowWrap: "anywhere" }}
                            >
                              {formatCompactPos(row.posTags, row.choice.word.pos) || row.posTags.join(", ")}
                            </span>
                          )}
                          {row.isCustomDict && row.sources.map((src) => (
                            <span
                              key={src}
                              style={{
                                fontSize: "10px",
                                color: "#d2e5ff",
                                background: "rgba(88, 166, 255, 0.16)",
                                border: "1px solid rgba(121, 192, 255, 0.28)",
                                padding: "1px 6px",
                                borderRadius: "999px",
                              }}
                            >
                              {formatDictSourceLabel(src)}
                            </span>
                          ))}
                          {row.alternateReadings.length > 0 && (
                            <span style={{ fontSize: "10px", opacity: 0.72 }}>
                              ({row.alternateReadings.length + 1} readings merged)
                            </span>
                          )}
                          {choiceSaved && (
                            <span style={{ marginLeft: "auto", fontSize: "11px", fontWeight: "bold", color: "#3fb950" }}>
                              ✓ Saved
                            </span>
                          )}
                        </div>
                        <div
                          style={{
                            marginTop: "4px",
                            fontSize: "13px",
                            color: "#e6edf3",
                            lineHeight: 1.4,
                            whiteSpace: "pre-line",
                            overflowWrap: "anywhere",
                            wordBreak: "break-word",
                            ...(shouldClamp
                              ? {
                                  display: "-webkit-box",
                                  WebkitLineClamp: 3,
                                  WebkitBoxOrient: "vertical" as const,
                                  overflow: "hidden",
                                }
                              : {}),
                          }}
                        >
                          {row.groupPosition}. {row.glossText}
                        </div>
                        {shouldClamp && (
                          <div style={{ marginTop: "3px", fontSize: "10px", color: "#79c0ff", opacity: 0.85 }}>
                            Select to expand full entry
                          </div>
                        )}
                      </button>
                    );
                  };

                  const sections: Array<{ kind: SenseGroupKind; title: string; rows: GroupedSense[]; collapsible: boolean }> = [
                    { kind: "primary", title: "", rows: groupedSenses.primary, collapsible: false },
                    { kind: "other_reading", title: "Other readings", rows: groupedSenses.otherReadings, collapsible: true },
                    { kind: "dictionary", title: "Dictionary sources", rows: groupedSenses.dictionarySources, collapsible: true },
                    { kind: "word_part", title: "Word parts", rows: groupedSenses.wordParts, collapsible: true },
                  ];
                  let runningIdx = 0;
                  return sections.map((sec) => {
                    if (sec.rows.length === 0) return null;
                    const startIdx = runningIdx;
                    runningIdx += sec.rows.length;
                    const isOpen =
                      !sec.collapsible ||
                      expandedGroups.includes(sec.kind) ||
                      activeGroupedSense?.group === sec.kind;
                    return (
                      <div key={sec.kind} style={{ display: "flex", flexDirection: "column", gap: "6px", marginTop: sec.collapsible ? "4px" : 0 }}>
                        {sec.collapsible && (
                          <button
                            type="button"
                            aria-expanded={isOpen}
                            onClick={() => toggleSenseGroup(sec.kind)}
                            style={{
                              display: "flex",
                              justifyContent: "space-between",
                              alignItems: "center",
                              width: "100%",
                              background: "rgba(255, 255, 255, 0.04)",
                              border: "1px solid rgba(255, 255, 255, 0.1)",
                              borderRadius: "6px",
                              padding: "6px 10px",
                              color: "#c9d1d9",
                              fontSize: "12px",
                              fontWeight: 600,
                              cursor: "pointer",
                            }}
                          >
                            <span>
                              {sec.title} ({sec.rows.length})
                              {sec.kind === "word_part" && selectedWord.components?.length ? (
                                <span style={{ fontWeight: 400, opacity: 0.72, marginLeft: "6px" }}>
                                  · {selectedWord.components.map((p) => p.word.surface).join(", ")}
                                </span>
                              ) : null}
                            </span>
                            <span aria-hidden="true" style={{ fontSize: "12px", opacity: 0.8 }}>
                              {isOpen ? "▾" : "›"}
                            </span>
                          </button>
                        )}
                        {isOpen && sec.rows.map((row, offset) => renderSenseRow(row, startIdx + offset))}
                      </div>
                    );
                  });
                })() : (
                  <div style={{ fontSize: "12px", opacity: 0.65, fontStyle: "italic" }}>
                    No dictionary senses available for this word.
                  </div>
                )}
              </div>
              </>
              )}

              {/* Grammar & AI tab */}
              {activeTab === "grammar" && (
              <>
              {hasGrammarSection && (
                <GrammarDetail
                  wordResult={selectedWord}
                  sentence={state.result.raw_text}
                  headword={headword}
                  glosses={selectedChoice?.sense.glosses}
                  variant="overlay"
                  cacheScopeKey={grammarScope}
                  priorHistory={session?.priorDialogue ?? []}
                  cachedWord={session?.explanations[explanationKey(selectedWordIdx, "word", wordSenseScope)]}
                  cachedSentence={session?.explanations[explanationKey(selectedWordIdx, "sentence")]}
                  focusedAction={focusedExplainAction}
                  touchMode={isTouchMode}
                  explainWordButtonRef={explainWordBtnRef}
                  explainSentenceButtonRef={explainSentenceBtnRef}
                  explainTrigger={activeExplainTrigger}
                  onExplainTriggerConsumed={handleExplainTriggerConsumed}
                  onCacheExplanation={(mode, response) =>
                    shortcutManager.cacheExplanation(
                      sessionId,
                      resultRev,
                      selectedWordIdx,
                      mode,
                      response,
                      mode === "word" ? wordSenseScope : undefined
                    )
                  }
                  onExplanationReady={handleExplanationReady}
                  onInteraction={() => shortcutManager.resetAutoDismiss()}
                  onBusyChange={handleGrammarBusyChange}
                />
              )}

              {/* Particles in Sentence (selectable even when skipped in Left/Right) */}
              {particleItems.length > 0 && (
                <div style={{ borderTop: "1px solid rgba(255, 255, 255, 0.08)", paddingTop: "8px" }}>
                  <div style={{ fontSize: "11px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px", marginBottom: "6px" }}>
                    Particles in Sentence
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                    {particleItems.map(({ pw, idx: pIdx }) => {
                      const isActiveParticle = pIdx === selectedWordIdx;
                      const isFocusedParticle =
                        focusedGrammarItem?.kind === "particle" && focusedGrammarItem.wordIdx === pIdx;
                      const ctxParts = buildParticleContextParts(words, pIdx);
                      return (
                        <button
                          key={pIdx}
                          ref={(el) => {
                            particleBtnRefs.current[pIdx] = el;
                          }}
                          type="button"
                          aria-pressed={isActiveParticle}
                          title={pw.grammar?.summary}
                          onClick={() => {
                            shortcutManager.resetAutoDismiss();
                            shortcutManager.selectWord(pIdx);
                          }}
                          style={{
                            display: "inline-flex",
                            alignItems: "center",
                            gap: "4px",
                            minHeight: isTouchMode ? "44px" : "32px",
                            background: !isTouchMode && isFocusedParticle
                              ? "rgba(88, 166, 255, 0.30)"
                              : isActiveParticle
                              ? "rgba(88, 166, 255, 0.20)"
                              : "rgba(255, 255, 255, 0.05)",
                            border: !isTouchMode && isFocusedParticle
                              ? "2px solid #ffffff"
                              : isActiveParticle
                              ? "2px solid rgba(121, 192, 255, 0.75)"
                              : "2px solid rgba(255, 255, 255, 0.12)",
                            borderRadius: "6px",
                            padding: isTouchMode ? "6px 12px" : "4px 10px",
                            color: "#ffffff",
                            fontSize: "12px",
                            cursor: "pointer",
                            boxSizing: "border-box",
                            WebkitTapHighlightColor: "transparent",
                          }}
                        >
                          {!isTouchMode && (
                            <span
                              aria-hidden="true"
                              style={{
                                display: "inline-block",
                                width: "10px",
                                textAlign: "center",
                                opacity: isFocusedParticle || isActiveParticle ? 1 : 0,
                              }}
                            >
                              {isFocusedParticle ? "▸" : isActiveParticle ? "✓" : ""}
                            </span>
                          )}
                          {isTouchMode && isActiveParticle && (
                            <span aria-hidden="true" style={{ color: "#79c0ff" }}>✓</span>
                          )}
                          {ctxParts.before && (
                            <span style={{ opacity: 0.68 }}>{ctxParts.before}</span>
                          )}
                          <strong style={{ color: "#79c0ff", fontSize: "13px" }}>{ctxParts.surface}</strong>
                          {ctxParts.after && (
                            <span style={{ opacity: 0.68 }}>{ctxParts.after}</span>
                          )}
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}
              </>
              )}

              {/* Kanji tab */}
              {activeTab === "kanji" && kanjiList.length > 0 && <KanjiDetail kanjiList={kanjiList} />}
              </div>

              {detailsScrollCue.below && (
                <button
                  type="button"
                  onClick={() => scrollDetailsBy(160)}
                  style={{
                    flexShrink: 0,
                    minHeight: isTouchMode ? "34px" : "26px",
                    background: "rgba(88, 166, 255, 0.08)",
                    border: "1px solid rgba(121, 192, 255, 0.2)",
                    borderRadius: "5px",
                    color: "#79c0ff",
                    fontSize: "10px",
                    fontWeight: 600,
                    cursor: "pointer",
                    padding: "2px 8px",
                    WebkitTapHighlightColor: "transparent",
                  }}
                >
                  ▼ More below
                </button>
              )}

              {isTouchMode && selectedChoice && (
                <button
                  type="button"
                  disabled={savingWord || isSaved}
                  {...makeSaveTapProps(savingWord || isSaved)}
                  style={{
                    flexShrink: 0,
                    width: "100%",
                    minHeight: "48px",
                    display: "inline-flex",
                    alignItems: "center",
                    justifyContent: "center",
                    gap: "8px",
                    background: isSaved ? "rgba(46, 160, 67, 0.35)" : "#238636",
                    border: isSaved ? "2px solid #3fb950" : "1px solid rgba(255, 255, 255, 0.22)",
                    borderRadius: "8px",
                    color: "#FFFFFF",
                    fontSize: "14px",
                    fontWeight: "bold",
                    cursor: isSaved ? "default" : "pointer",
                    WebkitTapHighlightColor: "transparent",
                  }}
                >
                  {!isSaved && !savingWord && <IconSave size={15} />}
                  <span>
                    {isSaved
                      ? "✓ Saved"
                      : savingWord
                      ? "Saving..."
                      : `Save ${activeGroupedSense?.headword || selectedSurf}${activeGroupedSense ? ` · Sense ${activeGroupedSense.groupPosition}` : ""}`}
                  </span>
                </button>
              )}
            </div>
          )}

          {!isTouchMode && (
          <div
            style={{
              flexShrink: 0,
              marginTop: "8px",
              paddingTop: "8px",
              borderTop: "1px solid rgba(255, 255, 255, 0.08)",
              display: "flex",
              flexWrap: "wrap",
              gap: "12px",
              fontSize: "11px",
              color: "rgba(255, 255, 255, 0.7)",
            }}
          >
            {state.detailsOpen ? (
              <>
                {(activeTab !== "kanji" || detailsScrollCue.above || detailsScrollCue.below) && (
                  <span>
                    {activeTab === "grammar"
                      ? "▲▼ Select"
                      : activeTab === "kanji"
                      ? "▲▼ Scroll"
                      : "▲▼ Sense"}
                  </span>
                )}
                <span>
                  {activeTab === "grammar"
                    ? focusedGrammarItem?.kind === "particle"
                      ? "Ⓐ Pick particle"
                      : "Ⓐ Run"
                    : "Ⓐ Save"}
                </span>
                {availableTabs.length > 1 && <span>◀▶ Tab</span>}
                <span>L1/R1 Word</span>
                {state.historyCount > 1 && <span>L2/R2 History</span>}
                <span>Ⓧ / Ⓑ Back</span>
              </>
            ) : (
              <>
                <span>◀▶ Word</span>
                <span>L1/R1 Defined</span>
                <span>▲▼ Sense</span>
                {state.historyCount > 1 && <span>L2/R2 History</span>}
                <span>Ⓐ Save</span>
                <span>Ⓧ Details</span>
                <span>Ⓨ Re-read</span>
                <span>Ⓑ Close</span>
              </>
            )}
          </div>
          )}
        </div>
      )}
    </div>
  );
};

const OverlayModalHost: FC<{ closeModal?: () => void }> = ({ closeModal }) => {
  const backdropTapRef = useRef<{ x: number; y: number; moved: boolean } | null>(null);
  useEffect(() => {
    shortcutManager.setModalMounted(true);
    return () => shortcutManager.setModalMounted(false);
  }, []);

  const handleCancel = () => {
    void shortcutManager.requestDismissAfterRelease();
  };

  return (
    <ModalRoot onCancel={handleCancel} closeModal={closeModal} bAllowFullSize bHideCloseIcon>
      <Focusable
        preferredFocus
        onCancelButton={handleCancel}
        onButtonDown={(evt) => {
          if (evt.detail.button === GamepadButton.CANCEL) {
            shortcutManager.handleModalCancelDown();
            shortcutManager.resetAutoDismiss();
            evt.stopPropagation();
            return;
          }
          const buttonMap: Partial<Record<GamepadButton, string>> = {
            [GamepadButton.DIR_UP]: "DPAD_UP",
            [GamepadButton.DIR_DOWN]: "DPAD_DOWN",
            [GamepadButton.DIR_LEFT]: "DPAD_LEFT",
            [GamepadButton.DIR_RIGHT]: "DPAD_RIGHT",
            [GamepadButton.BUMPER_LEFT]: "L1",
            [GamepadButton.BUMPER_RIGHT]: "R1",
            [GamepadButton.TRIGGER_LEFT]: "L2",
            [GamepadButton.TRIGGER_RIGHT]: "R2",
            [GamepadButton.OK]: "A",
            [GamepadButton.SECONDARY]: "X",
          };
          const button = buttonMap[evt.detail.button];
          if (button) shortcutManager.handleModalButton(button, evt.detail.is_repeat);
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        onButtonUp={(evt) => {
          if (evt.detail.button === GamepadButton.OPTIONS) shortcutManager.handleModalButton("Y");
          if (evt.detail.button === GamepadButton.CANCEL) shortcutManager.handleModalCancelUp();
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        onPointerDown={(e) => {
          if (e.target === e.currentTarget) {
            backdropTapRef.current = { x: e.clientX, y: e.clientY, moved: false };
            e.stopPropagation();
          } else {
            backdropTapRef.current = null;
          }
        }}
        onPointerMove={(e) => {
          const cur = backdropTapRef.current;
          if (cur && !cur.moved && exceedsTapThreshold(cur.x, cur.y, e.clientX, e.clientY)) {
            cur.moved = true;
          }
        }}
        onPointerUp={(e) => {
          const cur = backdropTapRef.current;
          backdropTapRef.current = null;
          if (cur && e.target === e.currentTarget && !cur.moved) {
            e.stopPropagation();
            e.preventDefault();
            shortcutManager.dismiss();
          }
        }}
        onPointerCancel={() => {
          backdropTapRef.current = null;
        }}
        style={{ position: "fixed", inset: 0, display: "flex", alignItems: "center", justifyContent: "center" }}
      >
        <OverlayResultsCard />
      </Focusable>
    </ModalRoot>
  );
};

export const InGameOverlay: FC = () => {
  const [state, setState] = useState<OverlayState>(shortcutManager.getState());
  const quickAccessVisible = useQuickAccessVisible();

  useEffect(() => {
    return shortcutManager.subscribe((newState) => {
      setState(newState);
    });
  }, []);

  useEffect(() => {
    shortcutManager.setQuickAccessVisible(Boolean(quickAccessVisible));
    return () => shortcutManager.setQuickAccessVisible(false);
  }, [quickAccessVisible]);

  // Inline rendering cannot transfer controller focus away from the game.
  useEffect(() => {
    if (!state.visible) return undefined;
    let active = true;
    const closed = () => {
      if (!active) return;
      active = false;
      shortcutManager.dismiss();
    };
    try {
      const targetWin = typeof findSP === "function" ? findSP() || window : window;
      const handle = showModal(<OverlayModalHost />, targetWin, {
        strTitle: "Decky Yomi",
        bHideActionIcons: true,
        bNeverPopOut: true,
        fnOnClose: closed,
      });
      if (!handle?.Close) throw new Error("Missing Steam modal handle");
      handle.ClosedPromise?.then(closed);
      return () => {
        if (!active) return;
        active = false;
        handle.Close();
      };
    } catch (error) {
      console.warn("Decky Yomi could not open the Steam modal", error);
      closed();
      toaster.toast({ title: "Decky Yomi", body: "Could not open the overlay. Use the Read tab in Quick Access." });
      return undefined;
    }
  }, [state.visible]);

  const preview = state.regionPreview;
  const isVisible = state.visible || state.holding || preview.visible;

  return (
    <>
      {useUIComposition && isVisible && <CompositionRequest level={state.visible ? UIComposition.Overlay : UIComposition.Notification} />}

      {/* Live OCR Region Helper Lines Overlay */}
      {preview.visible && (
        <div
          id="decky-yomi-region-guide"
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 899990,
            pointerEvents: "none",
          }}
        >
          {/* Dimmed outer masks */}
          <div style={{ position: "absolute", top: 0, left: 0, right: 0, height: `${preview.y}%`, background: "rgba(0, 0, 0, 0.42)" }} />
          <div style={{ position: "absolute", top: `${preview.y + preview.h}%`, left: 0, right: 0, bottom: 0, background: "rgba(0, 0, 0, 0.42)" }} />
          <div style={{ position: "absolute", top: `${preview.y}%`, left: 0, width: `${preview.x}%`, height: `${preview.h}%`, background: "rgba(0, 0, 0, 0.42)" }} />
          <div style={{ position: "absolute", top: `${preview.y}%`, left: `${preview.x + preview.w}%`, right: 0, height: `${preview.h}%`, background: "rgba(0, 0, 0, 0.42)" }} />

          {/* Active capture box with dashed border, corner brackets & alignment helper lines */}
          <div
            style={{
              position: "absolute",
              left: `${preview.x}%`,
              top: `${preview.y}%`,
              width: `${preview.w}%`,
              height: `${preview.h}%`,
              border: "2px dashed #58a6ff",
              boxShadow: "0 0 0 1px rgba(0, 0, 0, 0.7), inset 0 0 18px rgba(88, 166, 255, 0.14)",
              boxSizing: "border-box",
            }}
          >
            {/* Corner brackets */}
            <div style={{ position: "absolute", top: -2, left: -2, width: 16, height: 16, borderTop: "3px solid #79c0ff", borderLeft: "3px solid #79c0ff" }} />
            <div style={{ position: "absolute", top: -2, right: -2, width: 16, height: 16, borderTop: "3px solid #79c0ff", borderRight: "3px solid #79c0ff" }} />
            <div style={{ position: "absolute", bottom: -2, left: -2, width: 16, height: 16, borderBottom: "3px solid #79c0ff", borderLeft: "3px solid #79c0ff" }} />
            <div style={{ position: "absolute", bottom: -2, right: -2, width: 16, height: 16, borderBottom: "3px solid #79c0ff", borderRight: "3px solid #79c0ff" }} />

            {/* Horizontal alignment helper lines (thirds + center baseline) */}
            <div style={{ position: "absolute", left: 0, right: 0, top: "33.3%", borderTop: "1px dashed rgba(121, 192, 255, 0.45)" }} />
            <div style={{ position: "absolute", left: 0, right: 0, top: "50%", borderTop: "1px solid rgba(255, 215, 0, 0.55)" }} />
            <div style={{ position: "absolute", left: 0, right: 0, top: "66.6%", borderTop: "1px dashed rgba(121, 192, 255, 0.45)" }} />

            {/* Vertical alignment helper lines (thirds + center) */}
            <div style={{ position: "absolute", top: 0, bottom: 0, left: "33.3%", borderLeft: "1px dashed rgba(121, 192, 255, 0.35)" }} />
            <div style={{ position: "absolute", top: 0, bottom: 0, left: "50%", borderLeft: "1px solid rgba(255, 215, 0, 0.45)" }} />
            <div style={{ position: "absolute", top: 0, bottom: 0, left: "66.6%", borderLeft: "1px dashed rgba(121, 192, 255, 0.35)" }} />

            {/* Coordinate label badge */}
            <div
              style={{
                position: "absolute",
                top: preview.y > 6 ? "-26px" : "6px",
                left: "6px",
                background: "rgba(16, 20, 28, 0.92)",
                color: "#79c0ff",
                border: "1px solid rgba(88, 166, 255, 0.6)",
                borderRadius: "6px",
                padding: "2px 8px",
                fontSize: "12px",
                fontWeight: 600,
                whiteSpace: "nowrap",
              }}
            >
              📐 OCR Box: X {preview.x}% · Y {preview.y}% · {preview.w}% × {preview.h}%
            </div>
          </div>
        </div>
      )}

      <div
        id="decky-yomi-overlay-container"
        style={{
          position: "fixed",
          bottom: "36px",
          left: "50%",
          transform: "translateX(-50%)",
          zIndex: 899999,
          pointerEvents: "none",
          opacity: state.holding && !state.visible ? 1 : 0,
          transition: "opacity 0.15s ease",
          boxSizing: "border-box",
        }}
      >
        {/* Hold feedback badge */}
        {state.holding && !state.visible && (
          <div
            style={{
              background: "rgba(16, 20, 28, 0.95)",
              color: "#FFFFFF",
              borderRadius: "24px",
              padding: "10px 22px",
              display: "flex",
              alignItems: "center",
              gap: "12px",
              border: "1px solid rgba(88, 166, 255, 0.4)",
              boxShadow: "0 10px 30px rgba(0, 0, 0, 0.8)",
              fontSize: "14px",
              fontWeight: 600,
              letterSpacing: "0.2px",
            }}
          >
            <span style={{ fontSize: "16px" }}>📖</span>
            <span>Holding <strong>{state.triggerButton || "L4"}</strong> to read dialogue...</span>
          </div>
        )}
      </div>
    </>
  );
};
