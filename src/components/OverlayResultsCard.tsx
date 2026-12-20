import { flipOcrHint } from "../utils/ocrHints";
import { FC, useState, useEffect, useRef, useCallback } from "react";
import { call } from "../utils/diagnostics";
import { classifyAnalysisError } from "../utils/errors";
import { senseChoices, senseSaveKey, saveSenseChoice, type SenseChoice } from "../utils/vocabulary";
import { shortcutManager, resolveRegionBox, OverlayState, OverlayAction } from "../utils/shortcutManager";
import type { OcrHint, Settings } from "../utils/types";
import { SentenceStrip } from "./SentenceStrip";
import { OverlayWordPanel } from "./OverlayWordPanel";

export const OverlayResultsCard: FC = () => {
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
                      Change {hint.original} to {hint.replacement}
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

          {selectedWord && (
            <OverlayWordPanel
              state={state}
              selectedWord={selectedWord}
              selectedWordIdx={selectedWordIdx}
              selectedChoice={selectedChoice}
              choices={choices}
              safeChoiceIdx={safeChoiceIdx}
              words={words}
              isSaved={isSaved}
              savedSet={savedSet}
              saveError={saveError}
              savingWord={savingWord}
              detailSenseRefs={detailSenseRefs}
              setSaveError={setSaveError}
              setSelectedChoiceIdx={setSelectedChoiceIdx}
              setSelectedWordIdx={setSelectedWordIdx}
              handleSaveCurrentChoice={handleSaveCurrentChoice}
              handleGrammarBusyChange={handleGrammarBusyChange}
            />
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
