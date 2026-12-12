import { surfaceReading } from "../utils/readings";
import { FC, useState, useEffect, useRef, useCallback } from "react";
import { findModuleChild, showModal, ModalRoot, Focusable, findSP, Router } from "@decky/ui";
import type { ShowModalResult } from "@decky/ui";
import { call } from "../utils/diagnostics";
import { classifyAnalysisError } from "../utils/errors";
import { senseChoices, senseSaveKey, saveSenseChoice, type SenseChoice } from "../utils/vocabulary";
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
  if (useUIComposition) {
    useUIComposition(level);
  }
  return null;
};

interface SentenceStripProps {
  rawText: string;
  words: WordResult[];
  softHints?: OcrHint[];
  selectedWordIdx: number;
  onSelectWord: (idx: number) => void;
  chipRefs: React.MutableRefObject<(HTMLButtonElement | null)[]>;
  interactive?: boolean;
}

const SentenceStrip: FC<SentenceStripProps> = ({
  rawText,
  words,
  softHints = [],
  selectedWordIdx,
  onSelectWord,
  chipRefs,
  interactive = true,
}) => {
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
      style={{
        display: "flex",
        flexWrap: "wrap",
        alignItems: "flex-end",
        gap: "6px 4px",
        lineHeight: 1.4,
        maxHeight: "150px",
        overflowY: "auto",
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
            return (
              <button
                key={idx}
                ref={(el) => {
                  chipRefs.current[idx] = el;
                }}
                type="button"
                disabled={!interactive}
                aria-pressed={pSelected}
                onClick={() => onSelectWord(idx)}
                title={w.grammar.summary}
                style={{
                  fontSize: "16px",
                  color: pSelected ? "#ffffff" : "rgba(230, 237, 243, 0.78)",
                  background: pSelected ? "rgba(88, 166, 255, 0.28)" : "transparent",
                  border: pSelected ? "2px solid #ffffff" : "1px dashed rgba(255, 255, 255, 0.22)",
                  borderRadius: "6px",
                  padding: "2px 6px",
                  marginLeft: hasSpaceBefore ? "6px" : undefined,
                  cursor: interactive ? "pointer" : "default",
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
            disabled={!interactive}
            aria-pressed={isSelected}
            onClick={() => onSelectWord(idx)}
            style={{
              display: "inline-flex",
              flexDirection: "column",
              alignItems: "center",
              marginLeft: hasSpaceBefore ? "6px" : undefined,
              background: isSelected
                ? "rgba(88, 166, 255, 0.28)"
                : hasLookup
                ? "rgba(255, 255, 255, 0.08)"
                : "rgba(255, 255, 255, 0.03)",
              border: isSelected ? "2px solid #ffffff" : "1px solid rgba(255, 255, 255, 0.16)",
              borderBottom: isSelected
                ? "3px solid #79c0ff"
                : hasSoftHint
                ? "2px dotted #f0b429"
                : hasLookup
                ? "2px dotted rgba(255, 255, 255, 0.45)"
                : "1px solid rgba(255, 255, 255, 0.14)",
              outline: isSelected ? "2px solid rgba(121, 192, 255, 0.55)" : "none",
              outlineOffset: "1px",
              borderRadius: "8px",
              padding: "3px 8px",
              cursor: interactive ? "pointer" : "default",
              color: isSelected ? "#ffffff" : hasLookup ? "#e6edf3" : "#9ea7b3",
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
                fontWeight: isSelected ? 700 : 500,
                display: "inline-flex",
                alignItems: "center",
                gap: "4px",
                wordBreak: "break-word",
              }}
            >
              {isSelected && <span aria-hidden="true" style={{ fontSize: "11px" }}>▸</span>}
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

  useEffect(() => {
    const appId = String((Router as any)?.MainRunningApp?.appid ?? "");
    if (appId) shortcutManager.setActiveAppId(appId);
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
    const nextText =
      cur.raw_text.slice(0, hint.start) + hint.replacement + cur.raw_text.slice(hint.end);
    try {
      const updated = await call<[string, string], AnalysisResult>(
        "analyze_text",
        nextText,
        cur.image_path || ""
      );
      if (updated && !updated.error) {
        const delta = hint.replacement.length - (hint.end - hint.start);
        const nextHints: OcrHint[] = (cur.soft_hints ?? []).map((h) => {
          if (h.start === hint.start && h.end === hint.end) {
            return {
              ...hint,
              original: hint.replacement,
              replacement: hint.original,
              end: hint.start + hint.replacement.length,
            };
          }
          if (h.start >= hint.end) {
            return { ...h, start: h.start + delta, end: h.end + delta };
          }
          return h;
        });
        shortcutManager.updateResult({ ...updated, soft_hints: nextHints });
      }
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
        width: "min(880px, 92vw)",
        maxWidth: "92vw",
        maxHeight: "82vh",
        overflowY: "auto",
        backgroundColor: "rgba(16, 20, 28, 0.96)",
        color: "#FFFFFF",
        borderRadius: "14px",
        border: "1px solid rgba(255, 255, 255, 0.18)",
        boxShadow: "0 16px 40px rgba(0, 0, 0, 0.85)",
        backdropFilter: "blur(14px)",
        padding: "16px 20px",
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
            const settings = await call<[], Settings>("get_settings");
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
                Ⓨ Retry · Ⓑ Close
              </span>
            </div>
          </div>
        );
      })()}

      {!state.loading && !state.error && state.result && (
        <div>
          {/* Sentence Strip stays visible in both main overlay and Details */}
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "flex-start",
              gap: "12px",
              borderBottom: "1px solid rgba(255, 255, 255, 0.12)",
              paddingBottom: "10px",
              marginBottom: "12px",
            }}
          >
            <div style={{ flex: 1, minWidth: 0 }}>
              {state.result.ocr_speaker && <small>Possible speaker · {state.result.ocr_speaker}</small>}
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
                interactive={!state.detailsOpen}
              />
              {!state.detailsOpen && (state.result.soft_hints?.length ?? 0) > 0 && (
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
                      Flip {hint.original} ↔ {hint.replacement}
                    </button>
                  ))}
                </div>
              )}
            </div>
            <div style={{ display: "flex", gap: "8px", flexShrink: 0 }}>
              {state.detailsOpen ? (
                <button
                  onClick={() => shortcutManager.closeDetails()}
                  style={{
                    background: "rgba(88, 166, 255, 0.2)",
                    border: "1px solid rgba(88, 166, 255, 0.55)",
                    color: "#ffffff",
                    padding: "5px 12px",
                    borderRadius: "6px",
                    cursor: "pointer",
                    fontSize: "12px",
                    fontWeight: "bold",
                  }}
                >
                  ◀ Back
                </button>
              ) : (
                <>
                  <button
                    onClick={() => shortcutManager.triggerCapture()}
                    style={{
                      background: "rgba(88, 166, 255, 0.18)",
                      border: "1px solid rgba(88, 166, 255, 0.45)",
                      color: "#79c0ff",
                      padding: "4px 10px",
                      borderRadius: "6px",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: "bold",
                    }}
                  >
                    🔄 Re-read
                  </button>
                  <button
                    onClick={() => shortcutManager.dismiss()}
                    style={{
                      background: "rgba(255, 255, 255, 0.12)",
                      border: "none",
                      color: "#FFFFFF",
                      padding: "4px 10px",
                      borderRadius: "6px",
                      cursor: "pointer",
                      fontSize: "12px",
                      fontWeight: "bold",
                    }}
                  >
                    ✕ Close
                  </button>
                </>
              )}
            </div>
          </div>

          {!state.detailsOpen && selectedWord && (() => {
            const surf = selectedWord.word.surface;
            const surfRead = surfaceReading(selectedWord.word);
            const showDistinctHeadword =
              headword !== surf || (reading !== "" && reading !== surfRead);
            return (
            <div
              style={{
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
                <div style={{ display: "flex", alignItems: "baseline", gap: "8px", flexWrap: "wrap" }}>
                  <span style={{ fontSize: "19px", fontWeight: "bold", color: "#ffffff", wordBreak: "break-word" }}>
                    {surf}
                  </span>
                  {surfRead && (
                    <span style={{ fontSize: "14px", color: "#c9d1d9" }}>
                      ({surfRead})
                    </span>
                  )}
                  {showDistinctHeadword && (
                    <span style={{ fontSize: "17px", fontWeight: "bold", color: "#58a6ff", wordBreak: "break-word" }}>
                      → {headword}
                      {reading ? `【${reading}】` : ""}
                    </span>
                  )}
                  {!showDistinctHeadword && reading && (
                    <span style={{ fontSize: "14px", opacity: 0.9 }}>
                      【{reading}】
                    </span>
                  )}
                  {activePos && activePos !== "unknown" && (
                    <span
                      style={{
                        fontSize: "11px",
                        background: "rgba(255, 255, 255, 0.12)",
                        padding: "2px 6px",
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
                        fontSize: "11px",
                        color: "#79c0ff",
                        background: "rgba(88, 166, 255, 0.15)",
                        padding: "1px 6px",
                        borderRadius: "4px",
                        border: "1px solid rgba(121, 192, 255, 0.35)",
                      }}
                    >
                      <button
                        onClick={() => {
                          setSaveError("");
                          setSelectedChoiceIdx((safeChoiceIdx - 1 + choices.length) % choices.length);
                        }}
                        style={{ background: "none", border: "none", color: "inherit", cursor: "pointer", padding: "0 2px" }}
                      >
                        ▲
                      </button>
                      Sense {safeChoiceIdx + 1}/{choices.length}
                      <button
                        onClick={() => {
                          setSaveError("");
                          setSelectedChoiceIdx((safeChoiceIdx + 1) % choices.length);
                        }}
                        style={{ background: "none", border: "none", color: "inherit", cursor: "pointer", padding: "0 2px" }}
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
                    marginTop: "6px",
                    fontSize: "14px",
                    color: "#e6edf3",
                    lineHeight: 1.45,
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

              <div style={{ display: "flex", flexDirection: "column", gap: "6px", flexShrink: 0 }}>
                {selectedChoice && (
                  <button
                    disabled={savingWord || isSaved}
                    onClick={() => handleSaveCurrentChoice(selectedChoice, selectedWordIdx)}
                    style={{
                      background: isSaved ? "rgba(46, 160, 67, 0.35)" : "#238636",
                      border: isSaved ? "2px solid #3fb950" : "1px solid rgba(255, 255, 255, 0.2)",
                      color: "#FFFFFF",
                      padding: "8px 14px",
                      borderRadius: "6px",
                      fontSize: "13px",
                      fontWeight: "bold",
                      cursor: isSaved ? "default" : "pointer",
                    }}
                  >
                    {isSaved ? "✓ Saved" : savingWord ? "Saving..." : "💾 Save"}
                  </button>
                )}
                <button
                  onClick={() => shortcutManager.setDetailsOpen(true)}
                  style={{
                    background: "rgba(255, 255, 255, 0.1)",
                    border: "1px solid rgba(255, 255, 255, 0.22)",
                    color: "#FFFFFF",
                    padding: "6px 12px",
                    borderRadius: "6px",
                    fontSize: "12px",
                    fontWeight: 600,
                    cursor: "pointer",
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
                background: "rgba(0, 0, 0, 0.38)",
                borderRadius: "8px",
                padding: "12px 14px",
                border: "1px solid rgba(255, 255, 255, 0.14)",
                display: "flex",
                flexDirection: "column",
                gap: "12px",
              }}
            >
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                <div style={{ fontSize: "14px", fontWeight: "bold", color: "#79c0ff", display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                  <span>
                    Details — {selectedWord.word.surface}
                    {surfaceReading(selectedWord.word) && (
                      <span style={{ fontWeight: "normal", color: "#c9d1d9", marginLeft: "6px" }}>
                        ({surfaceReading(selectedWord.word)})
                      </span>
                    )}
                  </span>
                </div>
                {selectedChoice && (
                  <button
                    disabled={savingWord || isSaved}
                    onClick={() => handleSaveCurrentChoice(selectedChoice, selectedWordIdx)}
                    style={{
                      background: isSaved ? "rgba(46, 160, 67, 0.35)" : "#238636",
                      border: isSaved ? "2px solid #3fb950" : "1px solid rgba(255, 255, 255, 0.2)",
                      color: "#FFFFFF",
                      padding: "6px 12px",
                      borderRadius: "6px",
                      fontSize: "12px",
                      fontWeight: "bold",
                      cursor: isSaved ? "default" : "pointer",
                    }}
                  >
                    {isSaved ? "✓ Saved" : savingWord ? "Saving..." : "💾 Save Selected Sense"}
                  </button>
                )}
              </div>

              {saveError && (
                <div
                  role="alert"
                  style={{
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

              {/* Alternate senses */}
              <div style={{ maxHeight: "220px", overflowY: "auto", display: "flex", flexDirection: "column", gap: "6px" }}>
                <div style={{ fontSize: "11px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px" }}>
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
                        onClick={() => {
                          shortcutManager.resetAutoDismiss();
                          setSaveError("");
                          setSelectedChoiceIdx(cIdx);
                        }}
                        style={{
                          textAlign: "left",
                          width: "100%",
                          background: active ? "rgba(88, 166, 255, 0.22)" : "rgba(255, 255, 255, 0.04)",
                          border: active ? "2px solid #ffffff" : "1px solid rgba(255, 255, 255, 0.1)",
                          borderLeft: active ? "4px solid #79c0ff" : "1px solid rgba(255, 255, 255, 0.1)",
                          borderRadius: "6px",
                          padding: "8px 10px",
                          color: "#ffffff",
                          cursor: "pointer",
                          boxSizing: "border-box",
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "baseline", gap: "8px", flexWrap: "wrap" }}>
                          {active && <span aria-hidden="true">▶</span>}
                          <span style={{ fontWeight: "bold", fontSize: "14px", color: "#79c0ff" }}>
                            {chHead.headword}
                            {chHead.reading ? `【${chHead.reading}】` : ""}
                          </span>
                          {choice.componentIndex >= 0 && (
                            <span style={{ fontSize: "11px", opacity: 0.75 }}>
                              ({choice.word.surface})
                            </span>
                          )}
                          {chPos && chPos !== "unknown" && (
                            <span style={{ fontSize: "10px", background: "rgba(255,255,255,0.12)", padding: "1px 5px", borderRadius: "3px", overflowWrap: "anywhere" }}>
                              {chPos}
                            </span>
                          )}
                          {choiceSaved && (
                            <span style={{ marginLeft: "auto", fontSize: "11px", fontWeight: "bold", color: "#3fb950" }}>
                              ✓ Saved
                            </span>
                          )}
                        </div>
                        <div style={{ marginTop: "4px", fontSize: "13px", color: "#e6edf3", lineHeight: 1.4, whiteSpace: "pre-line", overflowWrap: "anywhere", wordBreak: "break-word" }}>
                          {choice.senseIndex + 1}. {choice.sense.glosses.join(", ")}
                        </div>
                      </button>
                    );
                  })
                ) : (
                  <div style={{ fontSize: "12px", opacity: 0.65, fontStyle: "italic" }}>
                    No dictionary senses available for this word.
                  </div>
                )}
              </div>

              {/* Word Components */}
              {selectedWord.components && selectedWord.components.length > 0 && (
                <div style={{ borderTop: "1px solid rgba(255, 255, 255, 0.08)", paddingTop: "8px" }}>
                  <div style={{ fontSize: "11px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px", marginBottom: "6px" }}>
                    Word Components
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                    {selectedWord.components.map((part, pIdx) => {
                      const partReading = surfaceReading(part.word);
                      const partGloss = part.lookup?.entries?.[0]?.senses?.[0]?.glosses?.slice(0, 2).join(", ");
                      return (
                        <div
                          key={pIdx}
                          style={{
                            background: "rgba(255, 255, 255, 0.05)",
                            border: "1px solid rgba(255, 255, 255, 0.12)",
                            borderRadius: "6px",
                            padding: "4px 8px",
                            fontSize: "12px",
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
                <div style={{ borderTop: "1px solid rgba(255, 255, 255, 0.08)", paddingTop: "8px" }}>
                  <div style={{ fontSize: "11px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px", marginBottom: "6px" }}>
                    Particles in Sentence
                  </div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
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
                            borderRadius: "6px",
                            padding: "4px 8px",
                            color: "#ffffff",
                            fontSize: "12px",
                            cursor: "pointer",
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
              marginTop: "10px",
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
  const handleCancel = () => {
    void shortcutManager.requestDismissAfterRelease();
  };

  return (
    <ModalRoot onCancel={handleCancel} closeModal={closeModal} bAllowFullSize bHideCloseIcon>
      <Focusable
        preferredFocus
        onCancelButton={handleCancel}
        onButtonDown={(evt) => {
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        onButtonUp={(evt) => {
          shortcutManager.resetAutoDismiss();
          evt.stopPropagation();
        }}
        style={{ display: "flex", justifyContent: "center" }}
      >
        <OverlayResultsCard />
      </Focusable>
    </ModalRoot>
  );
};

export const InGameOverlay: FC = () => {
  const [state, setState] = useState<OverlayState>(shortcutManager.getState());
  const modalRef = useRef<ShowModalResult | null>(null);
  const [modalActive, setModalActive] = useState<boolean>(false);

  useEffect(() => {
    const appId = String((Router as any)?.MainRunningApp?.appid ?? "");
    if (appId) shortcutManager.setActiveAppId(appId);
    return shortcutManager.subscribe((newState) => {
      setState(newState);
    });
  }, []);

  // Open/close native Steam Modal when interactive overlay becomes visible so ABXY/DPAD don't leak to game
  useEffect(() => {
    if (state.visible && !modalRef.current && typeof showModal === "function") {
      try {
        const targetWin = typeof findSP === "function" ? findSP() || window : window;
        modalRef.current = showModal(<OverlayModalHost />, targetWin, {
          strTitle: "Decky Yomi",
          bHideActionIcons: true,
          fnOnClose: () => {
            modalRef.current = null;
            setModalActive(false);
            if (shortcutManager.getState().visible) {
              shortcutManager.dismiss();
            }
          },
        });
        setModalActive(true);
      } catch (e) {
        console.warn("showModal fallback to inline overlay:", e);
        modalRef.current = null;
        setModalActive(false);
      }
    } else if (!state.visible && modalRef.current) {
      const handle = modalRef.current;
      modalRef.current = null;
      setModalActive(false);
      try {
        handle.Close();
      } catch {}
    }
  }, [state.visible]);

  useEffect(() => {
    return () => {
      if (modalRef.current) {
        try {
          modalRef.current.Close();
        } catch {}
        modalRef.current = null;
      }
    };
  }, []);

  const preview = state.regionPreview;
  const showInlineCard = state.visible && !modalActive;
  const isVisible = showInlineCard || state.holding || preview.visible;

  return (
    <>
      {isVisible && <CompositionRequest level={showInlineCard ? UIComposition.Overlay : UIComposition.Notification} />}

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
          pointerEvents: showInlineCard ? "auto" : "none",
          opacity: showInlineCard || (state.holding && !state.visible) ? 1 : 0,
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

        {/* Fallback inline card if showModal is unavailable */}
        {showInlineCard && <OverlayResultsCard />}
      </div>
    </>
  );
};
