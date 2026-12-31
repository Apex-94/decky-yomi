import { flipOcrHint } from "../utils/ocrHints";
import { surfaceReading } from "../utils/readings";
import { FC, useState, useEffect, useRef, useCallback } from "react";
import { findModuleChild, showModal, ModalRoot, Focusable, GamepadButton, findSP } from "@decky/ui";
import { toaster } from "@decky/api";
import { call } from "../utils/diagnostics";
import { classifyAnalysisError } from "../utils/errors";
import { senseChoices, senseSaveKey, saveSenseChoice, type SenseChoice } from "../utils/vocabulary";
import {
  exceedsTapThreshold,
  isDuplicateTargetClick,
  shouldActivateOnPointerUp,
} from "../utils/touchInteraction";
import { shortcutManager, resolveRegionBox, OverlayState, OverlayAction } from "../utils/shortcutManager";
import { KanjiDetail } from "./KanjiDetail";
import { GrammarDetail } from "./GrammarDetail";
import type { AnalysisResult, KanjiInfo, OcrHint, Settings, WordResult } from "../utils/types";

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
  onSelectWord: (idx: number) => void;
  chipRefs: React.MutableRefObject<(HTMLButtonElement | null)[]>;
  maxHeight?: string;
  interactive?: boolean;
}

const SentenceStrip: FC<SentenceStripProps> = ({
  rawText,
  words,
  softHints = [],
  selectedWordIdx,
  onSelectWord,
  chipRefs,
  maxHeight = "180px",
  interactive = true,
}) => {
  const tapStateRef = useRef<{ pointerId: number; idx: number; x: number; y: number; moved: boolean } | null>(null);
  const lastActivatedRef = useRef<{ key: string; at: number } | null>(null);
  const lastDraggedRef = useRef<{ key: string; at: number } | null>(null);

  const makeChipHandlers = (idx: number) => {
    const chipKey = `word:${idx}`;
    return {
      onPointerDown: (e: React.PointerEvent<HTMLButtonElement>) => {
        tapStateRef.current = { pointerId: e.pointerId, idx, x: e.clientX, y: e.clientY, moved: false };
      },
      onPointerMove: (e: React.PointerEvent<HTMLButtonElement>) => {
        const cur = tapStateRef.current;
        if (!cur || cur.idx !== idx || cur.pointerId !== e.pointerId) return;
        if (!cur.moved && exceedsTapThreshold(cur.x, cur.y, e.clientX, e.clientY)) {
          cur.moved = true;
        }
      },
      onPointerUp: (e: React.PointerEvent<HTMLButtonElement>) => {
        const cur = tapStateRef.current;
        if (!cur || cur.pointerId !== e.pointerId) return;
        tapStateRef.current = null;
        if (cur.idx !== idx) return;
        const now = Date.now();
        if (cur.moved) {
          lastDraggedRef.current = { key: chipKey, at: now };
          return;
        }
        if (shouldActivateOnPointerUp({ moved: cur.moved, button: e.button, pointerType: e.pointerType })) {
          lastActivatedRef.current = { key: chipKey, at: now };
          onSelectWord(idx);
        }
      },
      onPointerCancel: (e: React.PointerEvent<HTMLButtonElement>) => {
        if (tapStateRef.current?.pointerId === e.pointerId) tapStateRef.current = null;
      },
      onClick: () => {
        const now = Date.now();
        if (isDuplicateTargetClick(lastActivatedRef.current, chipKey, now)) return;
        if (isDuplicateTargetClick(lastDraggedRef.current, chipKey, now)) return;
        onSelectWord(idx);
      },
    };
  };

  if (!words.length) {
    return (
      <div style={{ fontSize: "16px", fontWeight: 600, color: "#f0f6fc", lineHeight: 1.4, wordBreak: "break-word" }}>
        {rawText}
      </div>
    );
  }

  let prevEnd = 0;
  return (
    <div
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "flex-end",
        gap: "4px 3px",
        lineHeight: 1.3,
        maxHeight,
        overflowY: "auto",
        touchAction: "pan-y",
        overscrollBehavior: "contain",
        WebkitTapHighlightColor: "transparent",
        paddingBottom: "2px",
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
            return (
              <button
                key={idx}
                ref={(el) => {
                  chipRefs.current[idx] = el;
                }}
                type="button"
                aria-pressed={pSelected}
                {...makeChipHandlers(idx)}
                title={w.grammar.summary}
                style={{
                  fontSize: "13px",
                  color: pSelected ? "#ffffff" : "rgba(230, 237, 243, 0.78)",
                  background: pSelected ? "rgba(88, 166, 255, 0.28)" : "transparent",
                  border: pSelected && interactive ? "2px solid #ffffff" : pSelected ? "1.5px solid #79c0ff" : "1px dashed rgba(255, 255, 255, 0.22)",
                  borderRadius: "5px",
                  padding: "2px 5px",
                  marginLeft: hasSpaceBefore ? "5px" : undefined,
                  cursor: "pointer",
                  touchAction: "manipulation",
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
                fontSize: "14px",
                color: "rgba(230, 237, 243, 0.72)",
                padding: "2px 1px",
                marginLeft: hasSpaceBefore ? "5px" : undefined,
              }}
            >
              {w.word.surface}
            </span>
          );
        }

        const isSelected = selectedWordIdx === idx;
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
            aria-pressed={isSelected}
            {...makeChipHandlers(idx)}
            style={{
              display: "inline-flex",
              flexDirection: "column",
              alignItems: "center",
              marginLeft: hasSpaceBefore ? "5px" : undefined,
              background: isSelected
                ? "rgba(88, 166, 255, 0.28)"
                : hasLookup
                ? "rgba(255, 255, 255, 0.08)"
                : "rgba(255, 255, 255, 0.03)",
              border: isSelected && interactive ? "2px solid #ffffff" : isSelected ? "1.5px solid #79c0ff" : "1px solid rgba(255, 255, 255, 0.16)",
              borderBottom: isSelected
                ? "2px solid #79c0ff"
                : hasSoftHint
                ? "2px dotted #f0b429"
                : hasLookup
                ? "2px dotted rgba(255, 255, 255, 0.45)"
                : "1px solid rgba(255, 255, 255, 0.14)",
              outline: isSelected && interactive ? "1px solid rgba(121, 192, 255, 0.55)" : "none",
              outlineOffset: "1px",
              borderRadius: "6px",
              padding: "2px 6px",
              cursor: "pointer",
              touchAction: "manipulation",
              WebkitTapHighlightColor: "transparent",
              color: isSelected ? "#ffffff" : hasLookup ? "#e6edf3" : "#9ea7b3",
              boxSizing: "border-box",
              maxWidth: "100%",
            }}
          >
            {reading && (
              <span style={{ fontSize: "9px", opacity: 0.9, lineHeight: 1.05, marginBottom: "1px" }}>
                {reading}
              </span>
            )}
            <span
              style={{
                fontSize: "14px",
                fontWeight: isSelected ? 700 : 500,
                display: "inline-flex",
                alignItems: "center",
                gap: "3px",
                wordBreak: "break-word",
              }}
            >
              {isSelected && <span aria-hidden="true" style={{ fontSize: "9px" }}>▸</span>}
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

const OverlayResultsCard: FC = () => {
  const [state, setState] = useState<OverlayState>(shortcutManager.getState());
  const [selectedWordIdx, setSelectedWordIdx] = useState<number>(0);
  const [selectedChoiceIdx, setSelectedChoiceIdx] = useState<number>(0);
  const [savingWord, setSavingWord] = useState<boolean>(false);
  const [savedSet, setSavedSet] = useState<Set<string>>(new Set());
  const [saveError, setSaveError] = useState("");
  const lastResult = useRef<OverlayState["result"]>(null);
  const prevDetailsOpen = useRef<boolean>(false);
  const selectedWordIdxRef = useRef<number>(0);
  selectedWordIdxRef.current = selectedWordIdx;
  const chipRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const detailSenseRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const controlTapRef = useRef<Map<string, { pointerId: number; x: number; y: number; moved: boolean }>>(new Map());
  const lastActivatedRef = useRef<{ key: string; at: number } | null>(null);
  const lastDraggedRef = useRef<{ key: string; at: number } | null>(null);

  useEffect(() => {
    return shortcutManager.subscribe((newState) => {
      setState(newState);
      if (newState.result?.words.length && newState.result !== lastResult.current) {
        lastResult.current = newState.result;
        setSaveError("");
        const firstDef = newState.result.words.findIndex(
          (w) => !w.skipped && w.lookup?.entries && w.lookup.entries.length > 0
        );
        setSelectedWordIdx(firstDef >= 0 ? firstDef : 0);
        setSelectedChoiceIdx(0);
        setSavedSet(new Set());
      }
      if (prevDetailsOpen.current && !newState.detailsOpen) {
        requestAnimationFrame(() => {
          const el = chipRefs.current[selectedWordIdxRef.current];
          if (el && typeof el.scrollIntoView === "function") {
            el.scrollIntoView({ block: "nearest", inline: "nearest" });
          }
        });
      }
      prevDetailsOpen.current = newState.detailsOpen;
    });
  }, []);

  useEffect(() => {
    setSelectedChoiceIdx(0);
    setSaveError("");
    const el = chipRefs.current[selectedWordIdx];
    if (el && typeof el.scrollIntoView === "function") {
      el.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }, [selectedWordIdx]);

  const words = state.result?.words || [];
  const selectedWord = words[selectedWordIdx];
  const choices = senseChoices(selectedWord);
  const safeChoiceIdx = Math.min(selectedChoiceIdx, Math.max(0, choices.length - 1));
  const selectedChoice = choices[safeChoiceIdx];
  const saveKey = selectedChoice ? senseSaveKey(selectedChoice, selectedWordIdx) : "";
  const isSaved = saveKey !== "" && savedSet.has(saveKey);

  useEffect(() => {
    if (state.detailsOpen) {
      const el = detailSenseRefs.current[safeChoiceIdx];
      if (el && typeof el.scrollIntoView === "function") {
        el.scrollIntoView({ block: "nearest", inline: "nearest" });
      }
    }
  }, [state.detailsOpen, safeChoiceIdx]);

  const handleSaveCurrentChoice = useCallback(
    async (choice: SenseChoice | undefined, wordIdx: number) => {
      if (!choice) return;
      shortcutManager.resetAutoDismiss();
      const key = senseSaveKey(choice, wordIdx);
      setSavingWord(true);
      setSaveError("");
      try {
        await saveSenseChoice(choice, state.result?.raw_text ?? "");
        setSavedSet((prev) => new Set(prev).add(key));
      } catch (error) {
        setSaveError(String(error));
      }
      setSavingWord(false);
      shortcutManager.resetAutoDismiss();
    },
    [state.result?.raw_text]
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
    safeChoiceIdx,
    selectedChoice,
    choicesLen: choices.length,
    savingWord,
    savedSet,
    handleSaveCurrentChoice,
  });
  navContextRef.current = {
    words,
    selectedWordIdx,
    safeChoiceIdx,
    selectedChoice,
    choicesLen: choices.length,
    savingWord,
    savedSet,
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
      if (action === "toggle_details" || action === "back") {
        return;
      }
      if (!len) return;

      const stepMatching = (dir: 1 | -1, requireLookup: boolean) => {
        for (let offset = 1; offset <= len; offset++) {
          const candidate = (ctx.selectedWordIdx + dir * offset + len) % len;
          const w = ctx.words[candidate];
          const hasLookup = !w.skipped && (w.lookup?.entries?.length ?? 0) > 0;
          if (requireLookup ? hasLookup : !w.skipped) {
            setSelectedWordIdx(candidate);
            return;
          }
        }
        setSelectedWordIdx((ctx.selectedWordIdx + dir + len) % len);
      };

      switch (action) {
        case "prev_word":
          stepMatching(-1, false);
          break;
        case "next_word":
          stepMatching(1, false);
          break;
        case "prev_defined":
          stepMatching(-1, true);
          break;
        case "next_defined":
          stepMatching(1, true);
          break;
        case "prev_entry":
          if (ctx.choicesLen > 1) {
            shortcutManager.resetAutoDismiss();
            setSaveError("");
            setSelectedChoiceIdx((ctx.safeChoiceIdx - 1 + ctx.choicesLen) % ctx.choicesLen);
          }
          break;
        case "next_entry":
          if (ctx.choicesLen > 1) {
            shortcutManager.resetAutoDismiss();
            setSaveError("");
            setSelectedChoiceIdx((ctx.safeChoiceIdx + 1) % ctx.choicesLen);
          }
          break;
        case "save_word": {
          if (ctx.selectedChoice && !ctx.savingWord) {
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

  if (!state.visible) return null;

  const { headword, reading } = formatHeadword(selectedChoice, selectedWord?.word.surface || "");
  const activePos = selectedChoice?.sense.pos?.length
    ? selectedChoice.sense.pos.join(", ")
    : selectedChoice?.word.pos || selectedWord?.word.pos || "";
  const kanjiList = collectKanji(selectedWord);

  const makeControlTapProps = (key: string, action: () => void, disabled = false) => ({
    onPointerDown: (e: React.PointerEvent) => {
      if (disabled) return;
      controlTapRef.current.set(key, { pointerId: e.pointerId, x: e.clientX, y: e.clientY, moved: false });
    },
    onPointerMove: (e: React.PointerEvent) => {
      const g = controlTapRef.current.get(key);
      if (!g || g.pointerId !== e.pointerId) return;
      if (!g.moved && exceedsTapThreshold(g.x, g.y, e.clientX, e.clientY)) g.moved = true;
    },
    onPointerUp: (e: React.PointerEvent) => {
      const g = controlTapRef.current.get(key);
      if (!g || g.pointerId !== e.pointerId) return;
      controlTapRef.current.delete(key);
      if (disabled) return;
      const now = Date.now();
      if (g.moved) {
        lastDraggedRef.current = { key, at: now };
        return;
      }
      if (shouldActivateOnPointerUp({ moved: g.moved, button: e.button, pointerType: e.pointerType })) {
        lastActivatedRef.current = { key, at: now };
        action();
      }
    },
    onPointerCancel: (e: React.PointerEvent) => {
      if (controlTapRef.current.get(key)?.pointerId === e.pointerId) controlTapRef.current.delete(key);
    },
    onClick: () => {
      if (disabled) return;
      const now = Date.now();
      if (isDuplicateTargetClick(lastActivatedRef.current, key, now)) return;
      if (isDuplicateTargetClick(lastDraggedRef.current, key, now)) return;
      action();
    },
  });

  return (
    <div
      onPointerDown={() => shortcutManager.resetAutoDismiss()}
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
        width: "min(1080px, 95vw)",
        maxWidth: "95vw",
        maxHeight: "min(88vh, 660px)",
        overflow: "hidden",
        pointerEvents: "auto",
        touchAction: "pan-y",
        backgroundColor: "rgba(16, 20, 28, 0.96)",
        color: "#FFFFFF",
        borderRadius: "12px",
        border: "1px solid rgba(255, 255, 255, 0.18)",
        boxShadow: "0 16px 40px rgba(0, 0, 0, 0.85)",
        backdropFilter: "blur(14px)",
        padding: "10px 14px",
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
            type="button"
            onClick={() => shortcutManager.dismiss()}
            style={{
              background: "rgba(255, 255, 255, 0.1)",
              border: "none",
              color: "#FFFFFF",
              padding: "5px 12px",
              borderRadius: "6px",
              cursor: "pointer",
              fontSize: "11.5px",
              touchAction: "manipulation",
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
                type="button"
                onClick={() => shortcutManager.dismiss()}
                style={{
                  background: "transparent",
                  border: "none",
                  color: "#FFFFFF",
                  fontSize: "15px",
                  cursor: "pointer",
                  touchAction: "manipulation",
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
                type="button"
                onClick={() => shortcutManager.triggerCapture()}
                style={{
                  background: "rgba(88, 166, 255, 0.22)",
                  border: "1px solid rgba(88, 166, 255, 0.5)",
                  color: "#79c0ff",
                  padding: "5px 10px",
                  borderRadius: "6px",
                  cursor: "pointer",
                  fontSize: "11px",
                  fontWeight: "bold",
                  touchAction: "manipulation",
                }}
              >
                🔄 Retry
              </button>
              {failureKind === "empty_text" && (
                <button
                  type="button"
                  onClick={() => { void handleAdjustRegion(); }}
                  style={{
                    background: "rgba(255, 255, 255, 0.12)",
                    border: "1px solid rgba(255, 255, 255, 0.25)",
                    color: "#FFFFFF",
                    padding: "5px 10px",
                    borderRadius: "6px",
                    cursor: "pointer",
                    fontSize: "11px",
                    fontWeight: "bold",
                    touchAction: "manipulation",
                  }}
                >
                  📐 Adjust Region
                </button>
              )}
              <button
                type="button"
                onClick={() => shortcutManager.dismiss()}
                style={{
                  background: "rgba(255, 255, 255, 0.1)",
                  border: "none",
                  color: "#FFFFFF",
                  padding: "5px 10px",
                  borderRadius: "6px",
                  cursor: "pointer",
                  fontSize: "11px",
                  touchAction: "manipulation",
                }}
              >
                ✕ Close
              </button>
              <span style={{ marginLeft: "auto", fontSize: "10px", color: "rgba(255, 255, 255, 0.65)" }}>
                Ⓨ Retry · Ⓑ Close
              </span>
            </div>
          </div>
        );
      })()}

      {!state.loading && !state.error && state.result && (
        <div style={{ display: "flex", flexDirection: "column", flex: 1, minHeight: 0 }}>
          {/* Slim full-width top bar above SentenceStrip eliminates the dead right-hand column */}
          <div
            style={{
              flexShrink: 0,
              borderBottom: "1px solid rgba(255, 255, 255, 0.12)",
              paddingBottom: "7px",
              marginBottom: "8px",
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", marginBottom: "5px" }}>
              <div style={{ fontSize: "11px", color: "rgba(230, 237, 243, 0.72)", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {state.result.ocr_speaker ? `Possible speaker · ${state.result.ocr_speaker}` : "Decky Yomi"}
              </div>
              <div style={{ display: "flex", gap: "6px", flexShrink: 0, alignItems: "center" }}>
                {state.detailsOpen ? (
                  <>
                    <button
                      type="button"
                      onClick={() => shortcutManager.closeDetails()}
                      style={{
                        background: "rgba(88, 166, 255, 0.2)",
                        border: "1px solid rgba(88, 166, 255, 0.55)",
                        color: "#ffffff",
                        padding: "3px 9px",
                        borderRadius: "5px",
                        cursor: "pointer",
                        fontSize: "11px",
                        fontWeight: "bold",
                        touchAction: "manipulation",
                      }}
                    >
                      ◀ Back
                    </button>
                    {selectedChoice && (
                      <button
                        type="button"
                        disabled={savingWord || isSaved}
                        {...makeControlTapProps("save:details", () => { void handleSaveCurrentChoice(selectedChoice, selectedWordIdx); }, savingWord || isSaved)}
                        style={{
                          background: isSaved ? "rgba(46, 160, 67, 0.35)" : "#238636",
                          border: isSaved ? "2px solid #3fb950" : "1px solid rgba(255, 255, 255, 0.2)",
                          color: "#FFFFFF",
                          padding: "3px 9px",
                          borderRadius: "5px",
                          fontSize: "11px",
                          fontWeight: "bold",
                          cursor: isSaved ? "default" : "pointer",
                          touchAction: "manipulation",
                        }}
                      >
                        {isSaved ? "✓ Saved" : savingWord ? "Saving..." : "💾 Save Selected Sense"}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => shortcutManager.dismiss()}
                      style={{
                        background: "rgba(255, 255, 255, 0.12)",
                        border: "none",
                        color: "#FFFFFF",
                        padding: "3px 9px",
                        borderRadius: "5px",
                        cursor: "pointer",
                        fontSize: "11px",
                        fontWeight: "bold",
                        touchAction: "manipulation",
                      }}
                    >
                      ✕ Close
                    </button>
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      onClick={() => shortcutManager.triggerCapture()}
                      style={{
                        background: "rgba(88, 166, 255, 0.18)",
                        border: "1px solid rgba(88, 166, 255, 0.45)",
                        color: "#79c0ff",
                        padding: "3px 9px",
                        borderRadius: "5px",
                        cursor: "pointer",
                        fontSize: "11px",
                        fontWeight: "bold",
                        touchAction: "manipulation",
                      }}
                    >
                      🔄 Re-read
                    </button>
                    <button
                      type="button"
                      onClick={() => shortcutManager.dismiss()}
                      style={{
                        background: "rgba(255, 255, 255, 0.12)",
                        border: "none",
                        color: "#FFFFFF",
                        padding: "3px 9px",
                        borderRadius: "5px",
                        cursor: "pointer",
                        fontSize: "11px",
                        fontWeight: "bold",
                        touchAction: "manipulation",
                      }}
                    >
                      ✕ Close
                    </button>
                  </>
                )}
              </div>
            </div>
            <SentenceStrip
              rawText={state.result.raw_text}
              words={words}
              softHints={state.result.soft_hints ?? []}
              selectedWordIdx={selectedWordIdx}
              onSelectWord={(idx) => {
                shortcutManager.resetAutoDismiss();
                setSelectedWordIdx(idx);
              }}
              chipRefs={chipRefs}
              maxHeight={state.detailsOpen ? "92px" : "180px"}
              interactive={!state.detailsOpen}
            />
            {!state.detailsOpen && (state.result.soft_hints?.length ?? 0) > 0 && (
              <div style={{ display: "flex", gap: "5px", flexWrap: "wrap", marginTop: "5px" }}>
                {state.result.soft_hints!.map((hint, hIdx) => (
                  <button
                    key={hIdx}
                    type="button"
                    onClick={() => handleFlipHint(hint)}
                    style={{
                      fontSize: "10px",
                      background: "rgba(240, 180, 41, 0.16)",
                      border: "1px dotted #f0b429",
                      color: "#f0b429",
                      borderRadius: "5px",
                      padding: "2px 6px",
                      cursor: "pointer",
                      touchAction: "manipulation",
                    }}
                  >
                    Change {hint.original} to {hint.replacement}
                  </button>
                ))}
              </div>
            )}
          </div>

          {!state.detailsOpen && selectedWord && (() => {
            const surf = selectedWord.word.surface;
            const surfRead = surfaceReading(selectedWord.word);
            const showDistinctHeadword =
              headword !== surf || (reading !== "" && reading !== surfRead);
            return (
            <div
              style={{
                flex: "0 1 auto",
                minHeight: 0,
                overflowY: "auto",
                touchAction: "pan-y",
                overscrollBehavior: "contain",
                background: "rgba(0, 0, 0, 0.35)",
                borderRadius: "8px",
                padding: "8px 11px",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "flex-start",
                gap: "12px",
                border: "1px solid rgba(255, 255, 255, 0.1)",
              }}
            >
              <div style={{ flex: 1, minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "baseline", gap: "6px", flexWrap: "wrap" }}>
                  <span style={{ fontSize: "16px", fontWeight: "bold", color: "#ffffff", wordBreak: "break-word" }}>
                    {surf}
                  </span>
                  {surfRead && (
                    <span style={{ fontSize: "12px", color: "#c9d1d9" }}>
                      ({surfRead})
                    </span>
                  )}
                  {showDistinctHeadword && (
                    <span style={{ fontSize: "14px", fontWeight: "bold", color: "#58a6ff", wordBreak: "break-word" }}>
                      → {headword}
                      {reading ? `【${reading}】` : ""}
                    </span>
                  )}
                  {!showDistinctHeadword && reading && (
                    <span style={{ fontSize: "12px", opacity: 0.9 }}>
                      【{reading}】
                    </span>
                  )}
                  {activePos && activePos !== "unknown" && (
                    <span
                      style={{
                        fontSize: "10px",
                        background: "rgba(255, 255, 255, 0.12)",
                        padding: "1px 5px",
                        borderRadius: "4px",
                        color: "#c9d1d9",
                        maxWidth: "100%",
                        overflowWrap: "anywhere",
                      }}
                    >
                      {activePos}
                    </span>
                  )}
                  {choices.length > 1 && (
                    <span
                      style={{
                        display: "inline-flex",
                        alignItems: "center",
                        gap: "4px",
                        fontSize: "10px",
                        color: "#79c0ff",
                        background: "rgba(88, 166, 255, 0.15)",
                        padding: "1px 5px",
                        borderRadius: "4px",
                        border: "1px solid rgba(121, 192, 255, 0.35)",
                      }}
                    >
                      <button
                        type="button"
                        onClick={() => {
                          setSaveError("");
                          setSelectedChoiceIdx((safeChoiceIdx - 1 + choices.length) % choices.length);
                        }}
                        style={{ background: "none", border: "none", color: "inherit", cursor: "pointer", padding: "1px 4px", touchAction: "manipulation" }}
                      >
                        ▲
                      </button>
                      Sense {safeChoiceIdx + 1}/{choices.length}
                      <button
                        type="button"
                        onClick={() => {
                          setSaveError("");
                          setSelectedChoiceIdx((safeChoiceIdx + 1) % choices.length);
                        }}
                        style={{ background: "none", border: "none", color: "inherit", cursor: "pointer", padding: "1px 4px", touchAction: "manipulation" }}
                      >
                        ▼
                      </button>
                    </span>
                  )}
                </div>

                {selectedChoice && selectedChoice.componentIndex >= 0 && (
                  <div style={{ fontSize: "10.5px", opacity: 0.78, marginTop: "2px" }}>
                    Part: {selectedChoice.word.surface}
                  </div>
                )}

                <div
                  style={{
                    marginTop: "5px",
                    fontSize: "12.5px",
                    color: "#e6edf3",
                    lineHeight: 1.38,
                    whiteSpace: "pre-line",
                    overflowWrap: "anywhere",
                    wordBreak: "break-word",
                  }}
                >
                  {selectedChoice ? (
                    <div>
                      <span style={{ opacity: 0.65, marginRight: "6px" }}>
                        {selectedChoice.senseIndex + 1}.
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

              <div style={{ display: "flex", flexDirection: "column", gap: "5px", flexShrink: 0 }}>
                {selectedChoice && (
                  <button
                    type="button"
                    disabled={savingWord || isSaved}
                    {...makeControlTapProps("save:compact", () => { void handleSaveCurrentChoice(selectedChoice, selectedWordIdx); }, savingWord || isSaved)}
                    style={{
                      background: isSaved ? "rgba(46, 160, 67, 0.35)" : "#238636",
                      border: isSaved ? "2px solid #3fb950" : "1px solid rgba(255, 255, 255, 0.2)",
                      color: "#FFFFFF",
                      padding: "5px 11px",
                      borderRadius: "6px",
                      fontSize: "11.5px",
                      fontWeight: "bold",
                      cursor: isSaved ? "default" : "pointer",
                      touchAction: "manipulation",
                    }}
                  >
                    {isSaved ? "✓ Saved" : savingWord ? "Saving..." : "💾 Save"}
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => shortcutManager.setDetailsOpen(true)}
                  style={{
                    background: "rgba(255, 255, 255, 0.1)",
                    border: "1px solid rgba(255, 255, 255, 0.22)",
                    color: "#FFFFFF",
                    padding: "4px 10px",
                    borderRadius: "6px",
                    fontSize: "11px",
                    fontWeight: 600,
                    cursor: "pointer",
                    touchAction: "manipulation",
                  }}
                >
                  🔎 Details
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
                overflowY: "auto",
                touchAction: "pan-y",
                overscrollBehavior: "contain",
                background: "rgba(0, 0, 0, 0.38)",
                borderRadius: "8px",
                padding: "8px 11px",
                border: "1px solid rgba(255, 255, 255, 0.14)",
                display: "flex",
                flexDirection: "column",
                gap: "8px",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                <div style={{ fontSize: "12.5px", fontWeight: "bold", color: "#79c0ff", display: "flex", alignItems: "center", gap: "6px", flexWrap: "wrap" }}>
                  <span>
                    Details — {selectedWord.word.surface}
                    {surfaceReading(selectedWord.word) && (
                      <span style={{ fontWeight: "normal", color: "#c9d1d9", marginLeft: "5px" }}>
                        ({surfaceReading(selectedWord.word)})
                      </span>
                    )}
                  </span>
                </div>
                <span style={{ fontSize: "10px", color: "rgba(201, 209, 217, 0.72)" }}>
                  {choices.length > 0 ? `Sense ${safeChoiceIdx + 1}/${choices.length}` : ""}
                </span>
              </div>

              {saveError && (
                <div
                  role="alert"
                  style={{
                    fontSize: "11px",
                    color: "#ff9b9b",
                    background: "rgba(255, 107, 107, 0.14)",
                    padding: "4px 7px",
                    borderRadius: "4px",
                  }}
                >
                  {saveError}
                </div>
              )}

              {/* Alternate senses */}
              <div style={{ display: "flex", flexDirection: "column", gap: "5px" }}>
                <div style={{ fontSize: "10px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px" }}>
                  Alternate Senses ({choices.length})
                </div>
                {choices.length > 0 ? (
                  choices.map((choice, cIdx) => {
                    const active = cIdx === safeChoiceIdx;
                    const choiceSaved = savedSet.has(senseSaveKey(choice, selectedWordIdx));
                    const chHead = formatHeadword(choice, selectedWord.word.surface);
                    const chPos = choice.sense.pos?.join(", ") || choice.word.pos;
                    return (
                      <button
                        key={cIdx}
                        ref={(el) => {
                          detailSenseRefs.current[cIdx] = el;
                        }}
                        type="button"
                        aria-pressed={active}
                        {...makeControlTapProps(`sense:${cIdx}`, () => {
                          shortcutManager.resetAutoDismiss();
                          setSaveError("");
                          setSelectedChoiceIdx(cIdx);
                        })}
                        style={{
                          textAlign: "left",
                          width: "100%",
                          background: active ? "rgba(88, 166, 255, 0.22)" : "rgba(255, 255, 255, 0.04)",
                          border: active ? "2px solid #ffffff" : "1px solid rgba(255, 255, 255, 0.1)",
                          borderLeft: active ? "4px solid #79c0ff" : "1px solid rgba(255, 255, 255, 0.1)",
                          borderRadius: "5px",
                          padding: "5px 8px",
                          color: "#ffffff",
                          cursor: "pointer",
                          boxSizing: "border-box",
                          WebkitTapHighlightColor: "transparent",
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "baseline", gap: "6px", flexWrap: "wrap" }}>
                          {active && <span aria-hidden="true" style={{ fontSize: "10px" }}>▶</span>}
                          <span style={{ fontWeight: "bold", fontSize: "12px", color: "#79c0ff" }}>
                            {chHead.headword}
                            {chHead.reading ? `【${chHead.reading}】` : ""}
                          </span>
                          {choice.componentIndex >= 0 && (
                            <span style={{ fontSize: "10px", opacity: 0.75 }}>
                              ({choice.word.surface})
                            </span>
                          )}
                          {chPos && chPos !== "unknown" && (
                            <span style={{ fontSize: "9.5px", background: "rgba(255,255,255,0.12)", padding: "1px 4px", borderRadius: "3px", overflowWrap: "anywhere" }}>
                              {chPos}
                            </span>
                          )}
                          {choiceSaved && (
                            <span style={{ marginLeft: "auto", fontSize: "10px", fontWeight: "bold", color: "#3fb950" }}>
                              ✓ Saved
                            </span>
                          )}
                        </div>
                        <div style={{ marginTop: "2px", fontSize: "11.5px", color: "#e6edf3", lineHeight: 1.35, whiteSpace: "pre-line", overflowWrap: "anywhere", wordBreak: "break-word" }}>
                          {choice.senseIndex + 1}. {choice.sense.glosses.join(", ")}
                        </div>
                      </button>
                    );
                  })
                ) : (
                  <div style={{ fontSize: "11px", opacity: 0.65, fontStyle: "italic" }}>
                    No dictionary senses available for this word.
                  </div>
                )}
              </div>

              {/* Word Components */}
              {selectedWord.components && selectedWord.components.length > 0 && (
                <div style={{ borderTop: "1px solid rgba(255, 255, 255, 0.08)", paddingTop: "6px" }}>
                  <div style={{ fontSize: "10px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px", marginBottom: "4px" }}>
                    Word Components
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "5px" }}>
                    {selectedWord.components.map((part, pIdx) => {
                      const partReading = surfaceReading(part.word);
                      const partGloss = part.lookup?.entries?.[0]?.senses?.[0]?.glosses?.slice(0, 2).join(", ");
                      return (
                        <div
                          key={pIdx}
                          style={{
                            background: "rgba(255, 255, 255, 0.05)",
                            border: "1px solid rgba(255, 255, 255, 0.12)",
                            borderRadius: "5px",
                            padding: "3px 7px",
                            fontSize: "11px",
                            maxWidth: "100%",
                            overflowWrap: "anywhere",
                          }}
                        >
                          <strong>{part.word.surface}</strong>
                          {partReading ? ` (${partReading})` : ""}
                          {part.word.pos ? ` · ${part.word.pos.split(",")[0]}` : ""}
                          {partGloss ? `: ${partGloss}` : ""}
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Grammar & Form Breakdown */}
              {(selectedWord.grammar || state.result.raw_text) && (
                <GrammarDetail
                  wordResult={selectedWord}
                  sentence={state.result.raw_text}
                  headword={headword}
                  glosses={selectedChoice?.sense.glosses}
                  variant="overlay"
                  onInteraction={() => shortcutManager.resetAutoDismiss()}
                  onBusyChange={handleGrammarBusyChange}
                />
              )}

              {/* Particles in Sentence (selectable even when skipped in Left/Right) */}
              {words.some((w) => w.skipped && w.grammar) && (
                <div style={{ borderTop: "1px solid rgba(255, 255, 255, 0.08)", paddingTop: "6px" }}>
                  <div style={{ fontSize: "10px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px", marginBottom: "4px" }}>
                    Particles in Sentence
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "5px" }}>
                    {words.map((pw, pIdx) => {
                      if (!pw.skipped || !pw.grammar) return null;
                      const isActiveParticle = pIdx === selectedWordIdx;
                      return (
                        <button
                          key={pIdx}
                          type="button"
                          aria-pressed={isActiveParticle}
                          onClick={() => {
                            shortcutManager.resetAutoDismiss();
                            setSelectedWordIdx(pIdx);
                          }}
                          style={{
                            background: isActiveParticle ? "rgba(88, 166, 255, 0.25)" : "rgba(255, 255, 255, 0.05)",
                            border: isActiveParticle ? "1.5px solid #ffffff" : "1px solid rgba(255, 255, 255, 0.14)",
                            borderRadius: "5px",
                            padding: "3px 7px",
                            color: "#ffffff",
                            fontSize: "11px",
                            cursor: "pointer",
                            touchAction: "manipulation",
                          }}
                        >
                          <strong>{pw.word.surface}</strong>
                          <span style={{ opacity: 0.78, marginLeft: "4px" }}>
                            ({pw.grammar.summary})
                          </span>
                        </button>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Kanji Breakdown */}
              {kanjiList.length > 0 && <KanjiDetail kanjiList={kanjiList} />}
            </div>
          )}

          <div
            style={{
              flexShrink: 0,
              marginTop: "6px",
              paddingTop: "5px",
              borderTop: "1px solid rgba(255, 255, 255, 0.08)",
              display: "flex",
              flexWrap: "wrap",
              gap: "10px",
              fontSize: "10px",
              color: "rgba(255, 255, 255, 0.7)",
            }}
          >
            {state.detailsOpen ? (
              <>
                <span>▲▼ Sense</span>
                <span>Ⓐ Save</span>
                <span>Ⓧ / Ⓑ Back</span>
              </>
            ) : (
              <>
                <span>◀▶ Word</span>
                <span>L1/R1 Defined</span>
                <span>▲▼ Sense</span>
                <span>Ⓐ Save</span>
                <span>Ⓧ Details</span>
                <span>Ⓨ Re-read</span>
                <span>Ⓑ Close</span>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

const OverlayModalHost: FC<{ closeModal?: () => void }> = ({ closeModal }) => {
  const backdropTapRef = useRef<{ pointerId: number; x: number; y: number; moved: boolean } | null>(null);
  useEffect(() => {
    shortcutManager.setModalMounted(true);
    return () => shortcutManager.setModalMounted(false);
  }, []);

  const cancelHeld = useRef(false);
  const handleCancel = () => {
    if (!cancelHeld.current) void shortcutManager.requestDismissAfterRelease();
  };

  return (
    <ModalRoot onCancel={handleCancel} closeModal={closeModal} bAllowFullSize bHideCloseIcon bDisableBackgroundDismiss>
      <Focusable
        preferredFocus
        onCancelButton={handleCancel}
        onButtonDown={(evt) => {
          if (evt.detail.button === GamepadButton.CANCEL) cancelHeld.current = true;
          const buttonMap: Partial<Record<GamepadButton, string>> = {
            [GamepadButton.DIR_UP]: "DPAD_UP",
            [GamepadButton.DIR_DOWN]: "DPAD_DOWN",
            [GamepadButton.DIR_LEFT]: "DPAD_LEFT",
            [GamepadButton.DIR_RIGHT]: "DPAD_RIGHT",
            [GamepadButton.BUMPER_LEFT]: "L1",
            [GamepadButton.BUMPER_RIGHT]: "R1",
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
          if (evt.detail.button === GamepadButton.CANCEL && cancelHeld.current) {
            cancelHeld.current = false;
            handleCancel();
          }
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        onPointerDown={(e) => {
          if (e.target === e.currentTarget) {
            backdropTapRef.current = { pointerId: e.pointerId, x: e.clientX, y: e.clientY, moved: false };
            e.stopPropagation();
          } else {
            backdropTapRef.current = null;
          }
        }}
        onPointerMove={(e) => {
          const cur = backdropTapRef.current;
          if (cur && cur.pointerId === e.pointerId && !cur.moved && exceedsTapThreshold(cur.x, cur.y, e.clientX, e.clientY)) {
            cur.moved = true;
          }
        }}
        onPointerUp={(e) => {
          const cur = backdropTapRef.current;
          if (!cur || cur.pointerId !== e.pointerId) return;
          backdropTapRef.current = null;
          if (e.target === e.currentTarget && !cur.moved) {
            e.stopPropagation();
            e.preventDefault();
            shortcutManager.dismiss();
          }
        }}
        onPointerCancel={(e) => {
          if (backdropTapRef.current?.pointerId === e.pointerId) backdropTapRef.current = null;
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

  useEffect(() => {
    return shortcutManager.subscribe((newState) => {
      setState(newState);
    });
  }, []);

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
