import { flipOcrHint } from "../utils/ocrHints";
import { surfaceReading } from "../utils/readings";
import { FC, useState, useEffect, useLayoutEffect, useRef, useCallback } from "react";
import { findModuleChild, showModal, ModalRoot, Focusable, GamepadButton, findSP } from "@decky/ui";
import { toaster } from "@decky/api";
import { call, trace } from "../utils/diagnostics";
import { classifyAnalysisError } from "../utils/errors";
import { senseChoices, senseSaveKey, saveSenseChoice, type SenseChoice } from "../utils/vocabulary";
import { shortcutManager, resolveRegionBox, OverlayState, OverlayAction } from "../utils/shortcutManager";
import {
  compactPos,
  formatHeadwordDisplay,
  getParticleContext,
  groupSensesByEntry,
  splitPosAndSources,
} from "../utils/japaneseDisplay";
import { RubySentence } from "./RubySentence";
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

  const headword =
    selectedChoice?.entry.headword ||
    selectedChoice?.entry.kanji[0] ||
    selectedChoice?.entry.kana[0] ||
    selectedWord?.word.surface ||
    "";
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
        width: "min(960px, 94vw)",
        maxWidth: "94vw",
        maxHeight: "82vh",
        overflowY: "auto",
        backgroundColor: "rgba(16, 20, 28, 0.96)",
        color: "#FFFFFF",
        borderRadius: "10px",
        border: "1px solid rgba(255, 255, 255, 0.16)",
        boxShadow: "0 14px 36px rgba(0, 0, 0, 0.82)",
        backdropFilter: "blur(14px)",
        padding: "10px 14px",
        fontFamily: "'Segoe UI', 'Noto Sans CJK JP', sans-serif",
        boxSizing: "border-box",
      }}
    >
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
              gap: "8px",
              borderBottom: "1px solid rgba(255, 255, 255, 0.12)",
              paddingBottom: "6px",
              marginBottom: "8px",
            }}
          >
            <div style={{ flex: 1, minWidth: 0 }}>
              {state.result.ocr_speaker && <small>Possible speaker · {state.result.ocr_speaker}</small>}
              <RubySentence
                rawText={state.result.raw_text}
                words={words}
                showReadings
                softHints={state.result.soft_hints ?? []}
                selectedIdx={selectedWordIdx}
                onSelectWord={(idx) => {
                  shortcutManager.resetAutoDismiss();
                  setSelectedWordIdx(idx);
                }}
                chipRefs={chipRefs}
                interactive={!state.detailsOpen}
                fontSize={20}
                rtFontSize={10.5}
                rtColor="rgba(214, 228, 244, 0.90)"
                maxHeight={138}
                showTooltips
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
                      Change {hint.original} to {hint.replacement}
                    </button>
                  ))}
                </div>
              )}
            </div>
            {state.detailsOpen && (
              <div style={{ display: "flex", gap: "8px", flexShrink: 0 }}>
                <button
                  onClick={() => shortcutManager.closeDetails()}
                  style={{
                    background: "rgba(88, 166, 255, 0.2)",
                    border: "1px solid rgba(88, 166, 255, 0.55)",
                    color: "#ffffff",
                    padding: "4px 10px",
                    borderRadius: "6px",
                    outline: "none",
                    cursor: "pointer",
                    fontSize: "12px",
                    fontWeight: "bold",
                  }}
                >
                  ◀ Back
                </button>
              </div>
            )}
          </div>

          {!state.detailsOpen && selectedWord && (() => {
            const hw = formatHeadwordDisplay(
              selectedWord.word,
              selectedChoice?.entry.headword ||
                selectedChoice?.entry.kanji[0] ||
                selectedChoice?.entry.kana[0],
              selectedChoice?.entry.reading || selectedChoice?.entry.kana[0]
            );
            const { pos: posLabel, sources: sourceLabels } = splitPosAndSources(activePos);
            const grammarCue =
              selectedChoice && selectedWord.grammar?.summary
                ? selectedWord.grammar.summary
                : "";

            return (
              <div
                style={{
                  background: "rgba(0, 0, 0, 0.34)",
                  borderRadius: "8px",
                  padding: "8px 12px",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: "12px",
                  border: "1px solid rgba(255, 255, 255, 0.09)",
                }}
              >
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "baseline", gap: "6px", flexWrap: "wrap" }}>
                    <span style={{ fontSize: "18.5px", fontWeight: 700, color: "#ffffff", overflowWrap: "anywhere" }}>
                      {hw.surface}
                    </span>
                    {hw.primaryReading && (
                      <span style={{ fontSize: "13.5px", color: "#c9d1d9" }}>
                        ({hw.primaryReading})
                      </span>
                    )}
                    {hw.showArrow && (
                      <span style={{ fontSize: "16px", fontWeight: 700, color: "#79c0ff", overflowWrap: "anywhere" }}>
                        → {hw.headword}
                        {hw.arrowReading ? `(${hw.arrowReading})` : ""}
                      </span>
                    )}
                    {posLabel && (
                      <span
                        style={{
                          fontSize: "10.5px",
                          background: "rgba(100, 180, 255, 0.14)",
                          padding: "1px 6px",
                          borderRadius: "4px",
                          color: "#9ecbff",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {posLabel}
                      </span>
                    )}
                    {sourceLabels.map((src) => (
                      <span
                        key={src}
                        style={{
                          fontSize: "10.5px",
                          color: "#f0c869",
                          background: "rgba(240, 180, 41, 0.10)",
                          border: "1px solid rgba(240, 180, 41, 0.35)",
                          padding: "0 5px",
                          borderRadius: "4px",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {src}
                      </span>
                    ))}
                    {choices.length > 1 && (
                      <span
                        style={{
                          display: "inline-flex",
                          alignItems: "center",
                          gap: "3px",
                          fontSize: "10.5px",
                          color: "#79c0ff",
                          background: "rgba(88, 166, 255, 0.14)",
                          padding: "1px 5px",
                          borderRadius: "4px",
                          border: "1px solid rgba(121, 192, 255, 0.35)",
                        }}
                      >
                        <button
                          type="button"
                          aria-label="Previous sense"
                          onClick={() => {
                            setSaveError("");
                            setSelectedChoiceIdx((safeChoiceIdx - 1 + choices.length) % choices.length);
                          }}
                          style={{ background: "none", border: "none", outline: "none", color: "inherit", cursor: "pointer", padding: "0 4px" }}
                        >
                          ▲
                        </button>
                        {safeChoiceIdx + 1}/{choices.length}
                        <button
                          type="button"
                          aria-label="Next sense"
                          onClick={() => {
                            setSaveError("");
                            setSelectedChoiceIdx((safeChoiceIdx + 1) % choices.length);
                          }}
                          style={{ background: "none", border: "none", outline: "none", color: "inherit", cursor: "pointer", padding: "0 4px" }}
                        >
                          ▼
                        </button>
                      </span>
                    )}
                  </div>

                  {selectedChoice && selectedChoice.componentIndex >= 0 && (
                    <div style={{ fontSize: "11.5px", opacity: 0.78, marginTop: "2px" }}>
                      Part: {selectedChoice.word.surface}
                    </div>
                  )}

                  <div
                    style={{
                      marginTop: "3px",
                      fontSize: "13.5px",
                      color: "#e6edf3",
                      lineHeight: 1.42,
                      whiteSpace: "pre-line",
                      overflowWrap: "anywhere",
                    }}
                  >
                    {selectedChoice ? (
                      <div>
                        {choices.length > 1 && (
                          <span style={{ opacity: 0.65, marginRight: "5px" }}>
                            {selectedChoice.senseIndex + 1}.
                          </span>
                        )}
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

                  {grammarCue && (
                    <div
                      style={{
                        marginTop: "2px",
                        fontSize: "11.5px",
                        color: "#9ecbff",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {grammarCue}
                    </div>
                  )}

                  {saveError && (
                    <div
                      role="alert"
                      style={{
                        marginTop: "6px",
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

                <div style={{ display: "flex", alignItems: "center", gap: "6px", flexShrink: 0 }}>
                  {selectedChoice && (
                    <button
                      type="button"
                      disabled={savingWord || isSaved}
                      onClick={() => handleSaveCurrentChoice(selectedChoice, selectedWordIdx)}
                      style={{
                        background: isSaved ? "rgba(46, 160, 67, 0.35)" : "#238636",
                        border: isSaved ? "1px solid #3fb950" : "1px solid rgba(255, 255, 255, 0.18)",
                        color: "#FFFFFF",
                        minHeight: "32px",
                        padding: "6px 12px",
                        borderRadius: "6px",
                        outline: "none",
                        fontSize: "12.5px",
                        fontWeight: 700,
                        whiteSpace: "nowrap",
                        cursor: isSaved ? "default" : "pointer",
                      }}
                    >
                      {isSaved ? "✓ Saved" : savingWord ? "Saving…" : "💾 Save"}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => shortcutManager.setDetailsOpen(true)}
                    style={{
                      background: "rgba(255, 255, 255, 0.09)",
                      border: "1px solid rgba(255, 255, 255, 0.2)",
                      color: "#FFFFFF",
                      minHeight: "32px",
                      padding: "6px 11px",
                      borderRadius: "6px",
                      outline: "none",
                      fontSize: "12px",
                      fontWeight: 600,
                      whiteSpace: "nowrap",
                      cursor: "pointer",
                    }}
                  >
                    🔎 Details
                  </button>
                </div>
              </div>
            );
          })()}

          {state.detailsOpen && selectedWord && (() => {
            const detailHw = formatHeadwordDisplay(
              selectedWord.word,
              selectedChoice?.entry.headword ||
                selectedChoice?.entry.kanji[0] ||
                selectedChoice?.entry.kana[0],
              selectedChoice?.entry.reading || selectedChoice?.entry.kana[0]
            );
            const isParticleDetail = Boolean(selectedWord.skipped && selectedWord.grammar);
            const particleCtx = isParticleDetail ? getParticleContext(words, selectedWordIdx) : null;

            return (
              <div
                style={{
                  background: "rgba(0, 0, 0, 0.38)",
                  borderRadius: "8px",
                  padding: "10px 12px",
                  border: "1px solid rgba(255, 255, 255, 0.14)",
                  display: "flex",
                  flexDirection: "column",
                  gap: "8px",
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                  <div style={{ fontSize: "14px", fontWeight: "bold", color: "#79c0ff", display: "flex", alignItems: "baseline", gap: "10px", flexWrap: "wrap" }}>
                    <span>
                      Details — {detailHw.surface}
                      {detailHw.primaryReading && (
                        <span style={{ fontWeight: "normal", color: "#c9d1d9" }}>
                          ({detailHw.primaryReading})
                        </span>
                      )}
                      {detailHw.showArrow && (
                        <span style={{ fontWeight: 700, color: "#79c0ff" }}>
                          {" → "}
                          {detailHw.headword}
                          {detailHw.arrowReading ? `(${detailHw.arrowReading})` : ""}
                        </span>
                      )}
                    </span>
                    {particleCtx && (
                      <span style={{ fontSize: "12px", fontWeight: 400, color: "#9eb0c0" }}>
                        {particleCtx.leadingEllipsis ? "…" : ""}
                        {particleCtx.prev}
                        <strong style={{ color: "#ffffff", margin: "0 2px" }}>
                          {particleCtx.surface}
                        </strong>
                        {particleCtx.next}
                        {particleCtx.trailingEllipsis ? "…" : ""}
                      </span>
                    )}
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

                {/* Alternate senses (hidden when a grammar-only particle has 0 senses) */}
                {(choices.length > 0 || !selectedWord.grammar) && (
                  <div style={{ maxHeight: "290px", overflowY: "auto", display: "flex", flexDirection: "column", gap: "6px" }}>
                    <div style={{ fontSize: "11px", fontWeight: "bold", opacity: 0.75, textTransform: "uppercase", letterSpacing: "0.5px" }}>
                      Alternate Senses ({choices.length})
                    </div>
                    {choices.length > 0 ? (
                      groupSensesByEntry(choices, selectedWord).map((group) => (
                        <div key={group.key} style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
                          <div style={{ display: "flex", alignItems: "baseline", gap: "6px", flexWrap: "wrap", padding: "0 2px" }}>
                            <span style={{ fontWeight: 700, fontSize: "13px", color: "#79c0ff" }}>
                              {group.headword}
                              {group.showReading ? `(${group.reading})` : ""}
                            </span>
                            {group.componentSurface && (
                              <span style={{ fontSize: "11px", color: "#9eb0c0" }}>
                                ({group.componentSurface})
                              </span>
                            )}
                            {group.dominantPos && (
                              <span style={{ fontSize: "10px", background: "rgba(100, 180, 255, 0.14)", color: "#9ecbff", padding: "1px 5px", borderRadius: "3px" }}>
                                {group.dominantPos}
                              </span>
                            )}
                            {group.sources.map((src) => (
                              <span
                                key={src}
                                style={{
                                  fontSize: "10px",
                                  color: "#f0c869",
                                  background: "rgba(240, 180, 41, 0.10)",
                                  border: "1px solid rgba(240, 180, 41, 0.35)",
                                  padding: "0 5px",
                                  borderRadius: "3px",
                                }}
                              >
                                {src}
                              </span>
                            ))}
                          </div>
                          {group.items.map(({ choice, cIdx, pos: chPos, sources: chSources }) => {
                            const active = cIdx === safeChoiceIdx;
                            const choiceSaved = savedSet.has(senseSaveKey(choice, selectedWordIdx));
                            const showSensePos = Boolean(chPos && chPos !== group.dominantPos);
                            const extraSources = chSources.filter((src) => !group.sources.includes(src));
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
                                  display: "flex",
                                  alignItems: "baseline",
                                  gap: "6px",
                                  background: active ? "rgba(88, 166, 255, 0.20)" : "rgba(255, 255, 255, 0.04)",
                                  border: active ? "1px solid rgba(121, 192, 255, 0.7)" : "1px solid rgba(255, 255, 255, 0.09)",
                                  boxShadow: active ? "inset 3px 0 0 #79c0ff" : "none",
                                  outline: "none",
                                  borderRadius: "6px",
                                  padding: "5px 9px",
                                  color: "#e6edf3",
                                  fontSize: "13px",
                                  lineHeight: 1.38,
                                  cursor: "pointer",
                                  boxSizing: "border-box",
                                }}
                              >
                                {choices.length > 1 && (
                                  <span style={{ color: active ? "#79c0ff" : "#8fa2b3", fontSize: "11.5px", fontWeight: 600, flexShrink: 0 }}>
                                    {choice.senseIndex + 1}.
                                  </span>
                                )}
                                <span style={{ flex: 1, minWidth: 0, whiteSpace: "pre-line", overflowWrap: "anywhere" }}>
                                  {showSensePos && (
                                    <span style={{ fontSize: "10px", background: "rgba(100, 180, 255, 0.14)", color: "#9ecbff", padding: "0 4px", borderRadius: "3px", marginRight: "5px" }}>
                                      {chPos}
                                    </span>
                                  )}
                                  {extraSources.map((src) => (
                                    <span
                                      key={src}
                                      style={{
                                        fontSize: "10px",
                                        color: "#f0c869",
                                        background: "rgba(240, 180, 41, 0.10)",
                                        border: "1px solid rgba(240, 180, 41, 0.35)",
                                        padding: "0 4px",
                                        borderRadius: "3px",
                                        marginRight: "5px",
                                      }}
                                    >
                                      {src}
                                    </span>
                                  ))}
                                  {choice.sense.glosses.join(", ")}
                                </span>
                                {choiceSaved && (
                                  <span style={{ marginLeft: "auto", fontSize: "11px", fontWeight: 700, color: "#3fb950", flexShrink: 0 }}>
                                    ✓ Saved
                                  </span>
                                )}
                              </button>
                            );
                          })}
                        </div>
                      ))
                    ) : (
                      <div style={{ fontSize: "12px", opacity: 0.65, fontStyle: "italic" }}>
                        No dictionary senses available for this word.
                      </div>
                    )}
                  </div>
                )}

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
                            {part.word.pos
                              ? ` · ${compactPos(part.word.pos) || part.word.pos.split(",")[0]}`
                              : ""}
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
                    hideRedundantSummary={isParticleDetail}
                    onInteraction={() => shortcutManager.resetAutoDismiss()}
                    onBusyChange={handleGrammarBusyChange}
                  />
                )}

                {/* Kanji Breakdown */}
                {kanjiList.length > 0 && <KanjiDetail kanjiList={kanjiList} />}
              </div>
            );
          })()}

          <div
            style={{
              marginTop: "6px",
              paddingTop: "5px",
              borderTop: "1px solid rgba(255, 255, 255, 0.08)",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              flexWrap: "wrap",
              gap: "8px 12px",
              fontSize: "10.5px",
              color: "rgba(255, 255, 255, 0.65)",
            }}
          >
            <div style={{ display: "flex", flexWrap: "wrap", gap: "10px" }}>
              {state.detailsOpen ? (
                <>
                  {choices.length > 1 && <span>▲▼ Sense</span>}
                  {Boolean(selectedChoice) && <span>Ⓐ Save</span>}
                  <span>Ⓧ / Ⓑ Back</span>
                </>
              ) : (
                <>
                  <span>◀▶ Word</span>
                  <span>L1/R1 Defined</span>
                  <span>▲▼ Sense</span>
                  <span>Ⓐ Save</span>
                  <span>Ⓧ Details</span>
                </>
              )}
            </div>
            {!state.detailsOpen && (
              <div style={{ display: "flex", gap: "6px", flexShrink: 0 }}>
                <button
                  type="button"
                  onClick={() => shortcutManager.triggerCapture()}
                  style={{
                    background: "rgba(88, 166, 255, 0.18)",
                    border: "1px solid rgba(121, 192, 255, 0.48)",
                    color: "#a8d4ff",
                    padding: "2px 8px",
                    borderRadius: "4px",
                    outline: "none",
                    cursor: "pointer",
                    fontSize: "11px",
                    fontWeight: 600,
                  }}
                >
                  ↻ Ⓨ Re-read
                </button>
                <button
                  type="button"
                  onClick={() => shortcutManager.dismiss()}
                  style={{
                    background: "rgba(255, 255, 255, 0.08)",
                    border: "1px solid rgba(255, 255, 255, 0.14)",
                    color: "#e6edf3",
                    padding: "2px 8px",
                    borderRadius: "4px",
                    outline: "none",
                    cursor: "pointer",
                    fontSize: "11px",
                    fontWeight: 600,
                  }}
                >
                  ✕ Ⓑ Close
                </button>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};

const OPEN_GUARD_MS = 250;

const OverlayModalHost: FC<{
  closeModal?: () => void;
  onBackDown: () => void;
  ignoreUnpairedCancel: () => boolean;
}> = ({ closeModal, onBackDown, ignoreUnpairedCancel }) => {
  useLayoutEffect(() => {
    shortcutManager.setModalMounted(true);
    return () => shortcutManager.setModalMounted(false);
  }, []);

  const cancelHeld = useRef(false);
  const handleCancel = () => {
    if (cancelHeld.current) return;
    if (ignoreUnpairedCancel()) {
      trace("overlay.unpaired_cancel");
      return;
    }
    void shortcutManager.requestDismissAfterRelease();
  };

  return (
    <ModalRoot onCancel={handleCancel} closeModal={closeModal} bAllowFullSize bHideCloseIcon>
      <Focusable
        preferredFocus
        onCancelButton={handleCancel}
        onButtonDown={(evt) => {
          if (evt.detail.button === GamepadButton.CANCEL && !cancelHeld.current && !evt.detail.is_repeat) {
            cancelHeld.current = true;
            onBackDown();
            shortcutManager.beginModalCancel();
          }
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
            void shortcutManager.requestDismissAfterRelease(true);
          }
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

  useEffect(() => {
    return shortcutManager.subscribe((newState) => {
      setState(newState);
    });
  }, []);

  const showResults = state.visible && !state.loading;
  // Reserve controller focus for the interactive result or error card.
  useEffect(() => {
    if (!showResults) return undefined;
    let active = true;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let closeCurrent: (() => void) | undefined;
    const stillVisible = () => {
      const current = shortcutManager.getState();
      return active && current.visible && !current.loading;
    };

    const open = (retry: boolean) => {
      if (!stillVisible()) return;
      const started = performance.now();
      let backDown = false;
      let finished = false;
      const guarded = () => !backDown && performance.now() - started < OPEN_GUARD_MS;
      const closed = () => {
        // Steam can send both fnOnClose and ClosedPromise for the same modal.
        if (finished || !stillVisible()) return;
        finished = true;
        closeCurrent = undefined;
        const elapsed = performance.now() - started;
        trace("overlay.closed", `${Math.round(elapsed)}ms backDown=${backDown}`);
        if (retry || !guarded() || shortcutManager.isHidrawButtonPressed("B")) {
          shortcutManager.handleModalClosed();
          return;
        }

        // Steam may remove the modal even if we ignored the initial cancel.
        // Check for a real B tap that occurred between controller polls.
        let physicalBack = false;
        void call("get_hidraw_button_state").then(sample => {
          if (!stillVisible() || retryTimer === undefined) return;
          const now = sample.sample_ms;
          physicalBack = sample.buttons.includes("B") || (now !== undefined &&
            !!sample.changes?.some(change =>
              change.buttons.includes("B") && now - change.at <= performance.now() - started
            ));
        }).catch(() => { /* The regular polling path still tracks Back. */ });
        retryTimer = setTimeout(() => {
          retryTimer = undefined;
          if (!stillVisible()) return;
          if (physicalBack || backDown || shortcutManager.isHidrawButtonPressed("B")) {
            shortcutManager.handleModalClosed();
            return;
          }
          open(true);
        }, Math.max(80, OPEN_GUARD_MS - elapsed));
      };

      try {
        const targetWin = typeof findSP === "function" ? findSP() || window : window;
        trace("overlay.open", retry ? "retry" : "result");
        const handle = showModal(
          <OverlayModalHost
            onBackDown={() => { backDown = true; }}
            ignoreUnpairedCancel={guarded}
          />,
          targetWin,
          {
            strTitle: "Decky Yomi",
            bHideActionIcons: true,
            bNeverPopOut: true,
            fnOnClose: closed,
          }
        );
        if (!handle?.Close) throw new Error("Missing Steam modal handle");
        if (!finished) closeCurrent = () => handle.Close();
        handle.ClosedPromise?.then(closed);
      } catch (error) {
        console.warn("Decky Yomi could not open the Steam modal", error);
        shortcutManager.handleModalClosed();
        toaster.toast({ title: "Decky Yomi", body: "Could not open the overlay. Use the Read tab in Quick Access." });
      }
    };
    open(false);
    return () => {
      active = false;
      if (retryTimer !== undefined) clearTimeout(retryTimer);
      closeCurrent?.();
    };
  }, [showResults]);

  const preview = state.regionPreview;
  const status = state.loading
    ? state.loadingMessage
    : state.holding ? `Holding ${state.triggerButton}...` : "";
  const isVisible = showResults || Boolean(status) || preview.visible;

  return (
    <>
      {useUIComposition && isVisible && <CompositionRequest level={showResults ? UIComposition.Overlay : UIComposition.Notification} />}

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
          <div
            style={{
              position: "fixed",
              left: `${preview.x}vw`,
              top: `${preview.y}vh`,
              width: `${preview.w}vw`,
              height: `${preview.h}vh`,
              border: "3px solid #66c0f4",
              boxShadow: "0 0 0 9999px rgba(0, 0, 0, 0.32), inset 0 0 18px rgba(102, 192, 244, 0.35)",
              borderRadius: "6px",
              boxSizing: "border-box",
            }}
          >
            <div
              style={{
                position: "absolute",
                top: preview.y > 10 ? "-28px" : "8px",
                left: "8px",
                background: "rgba(15, 22, 32, 0.92)",
                color: "#66c0f4",
                padding: "3px 10px",
                borderRadius: "4px",
                fontSize: "12px",
                fontWeight: "bold",
                whiteSpace: "nowrap",
              }}
            >
              OCR Capture Box ({preview.w}%×{preview.h}%)
            </div>
          </div>
        </div>
      )}

      {/* Passive status only. No modal or controller focus during OCR. */}
      <div
        id="decky-yomi-overlay-container"
        style={{
          position: "fixed",
          inset: 0,
          zIndex: 900000,
          pointerEvents: "none",
        }}
      >
        {!showResults && status && (
          <div
            style={{
              position: "fixed",
              bottom: "24px",
              left: "50%",
              transform: "translateX(-50%)",
              background: "rgba(16, 20, 28, 0.92)",
              color: "#FFFFFF",
              padding: "8px 16px",
              borderRadius: "999px",
              border: "1px solid rgba(102, 192, 244, 0.55)",
              fontSize: "13px",
              fontWeight: "bold",
            }}
          >
            {status}
          </div>
        )}
      </div>
    </>
  );
};
