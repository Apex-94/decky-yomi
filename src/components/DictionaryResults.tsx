import { surfaceReading } from "../utils/readings";
import { useState, useEffect, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ButtonItem,
  Focusable,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { classifyAnalysisError } from "../utils/errors";
import { KanjiDetail } from "./KanjiDetail";
import { GrammarDetail } from "./GrammarDetail";
import type { AnalysisResult, EngineStatus, OcrHint, Settings } from "../utils/types";

import {
  senseChoices,
  senseSaveKey,
  saveSenseChoice,
  saveUnknownWord,
  type SenseChoice,
} from "../utils/vocabulary";

interface DictionaryResultsProps {
  result: AnalysisResult | null;
  onSaveWord?: () => void;
  onResultUpdate?: (result: AnalysisResult) => void;
  onRetry?: () => void;
  onAdjustRegion?: () => void;
  onOpenSetup?: () => void;
  engineStatus?: EngineStatus | null;
}

export const DictionaryResults: FC<DictionaryResultsProps> = ({
  result,
  onSaveWord,
  onResultUpdate,
  onRetry,
  onAdjustRegion,
  onOpenSetup,
  engineStatus,
}) => {
  const [expandedWord, setExpandedWord] = useState<number | null>(null);
  const [savedKeys, setSavedKeys] = useState<Set<string>>(new Set());
  const [saveErrors, setSaveErrors] = useState<Record<string, string>>({});
  const [savingKey, setSavingKey] = useState<string | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);

  useEffect(() => {
    call<[], Settings>("get_settings").then(setSettings).catch(() => {});
  }, []);

  useEffect(() => {
    setSavedKeys(new Set());
    setSaveErrors({});
    setExpandedWord(null);
  }, [result]);

  // ── Empty state ──
  if (!result) {
    return (
      <PanelSection title="📖 Results">
        <PanelSectionRow>
          <div
            style={{
              opacity: 0.55,
              textAlign: "center",
              padding: "16px 8px",
              fontSize: "12px",
            }}
          >
            Capture a dialogue box or edit text above to look up words.
          </div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  // ── Error state ──
  if (result.error) {
    const failureKind = classifyAnalysisError(result.error, engineStatus);
    return (
      <PanelSection
        title={
          failureKind === "missing_engine"
            ? "⚠️ Engine Required"
            : failureKind === "empty_text"
            ? "⚠️ No Text Detected"
            : failureKind === "ocr_failed"
            ? "❌ OCR Failed"
            : "❌ Capture Failed"
        }
      >
        <PanelSectionRow>
          <div
            role="alert"
            style={{
              color: "#ff6b6b",
              padding: "8px",
              fontSize: "13px",
              background: "rgba(255, 107, 107, 0.1)",
              borderRadius: "6px",
              overflowWrap: "anywhere",
            }}
          >
            {result.error}
          </div>
        </PanelSectionRow>
        {failureKind === "missing_engine" && onOpenSetup && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={onOpenSetup}>
              📥 Open Setup
            </ButtonItem>
          </PanelSectionRow>
        )}
        {failureKind === "empty_text" && onAdjustRegion && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={onAdjustRegion}>
              📐 Adjust Capture Region
            </ButtonItem>
          </PanelSectionRow>
        )}
        {onRetry && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={onRetry}>
              🔄 Retry Capture
            </ButtonItem>
          </PanelSectionRow>
        )}
      </PanelSection>
    );
  }

  // ── Save sense / unknown word handlers ──
  const handleSaveSense = async (choice: SenseChoice, key: string) => {
    setSavingKey(key);
    setSaveErrors((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
    try {
      await saveSenseChoice(choice, result.raw_text);
      setSavedKeys((prev) => new Set(prev).add(key));
      onSaveWord?.();
    } catch (e) {
      setSaveErrors((prev) => ({ ...prev, [key]: "Could not save word: " + String(e) }));
    } finally {
      setSavingKey(null);
    }
  };

  const handleSaveUnknown = async (wordIdx: number) => {
    const word = result.words[wordIdx]?.word;
    if (!word) return;
    const key = `unknown/${wordIdx}`;
    setSavingKey(key);
    setSaveErrors((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
    try {
      await saveUnknownWord(word, result.raw_text);
      setSavedKeys((prev) => new Set(prev).add(key));
      onSaveWord?.();
    } catch (e) {
      setSaveErrors((prev) => ({ ...prev, [key]: "Could not save word: " + String(e) }));
    } finally {
      setSavingKey(null);
    }
  };

  const visibleCount = result.words?.filter((w) => !w.skipped).length ?? 0;

  return (
    <PanelSection title={`📖 Words (${visibleCount})`}>
      {result.raw_text && (
        <PanelSectionRow>
          <div
            style={{
              fontSize: "13px",
              lineHeight: "1.5",
              padding: "6px 10px",
              background: "rgba(255, 255, 255, 0.05)",
              borderRadius: "6px",
              wordBreak: "break-word",
              overflowWrap: "anywhere",
            }}
          >
            {result.ocr_speaker && <div style={{ opacity: 0.75 }}>Possible speaker · {result.ocr_speaker}</div>}
            {result.raw_text}
            {(result.soft_hints?.length ?? 0) > 0 && onResultUpdate && (
              <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", marginTop: "6px" }}>
                {result.soft_hints!.map((hint: OcrHint, hIdx: number) => (
                  <button
                    key={hIdx}
                    type="button"
                    onClick={async () => {
                      const nextText =
                        result.raw_text.slice(0, hint.start) +
                        hint.replacement +
                        result.raw_text.slice(hint.end);
                      try {
                        const updated = await call<[string, string], AnalysisResult>(
                          "analyze_text",
                          nextText,
                          result.image_path || ""
                        );
                        if (updated && !updated.error) {
                          const delta = hint.replacement.length - (hint.end - hint.start);
                          const nextHints: OcrHint[] = (result.soft_hints ?? []).map((h) => {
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
                          onResultUpdate({ ...updated, soft_hints: nextHints });
                        }
                      } catch {
                        // Keep existing results on transient error
                      }
                    }}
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
        </PanelSectionRow>
      )}

      {result.words?.map((wordResult, idx) => {
        if (wordResult.skipped) return null;

        const word = wordResult.word;
        const lookup = wordResult.lookup;
        const isExpanded = expandedWord === idx;
        const choices = senseChoices(wordResult);
        const firstChoice = choices[0];
        const reading = settings?.show_readings !== false ? surfaceReading(word) : "";

        return (
          <Focusable key={idx}>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                onClick={() => setExpandedWord(isExpanded ? null : idx)}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "baseline",
                    gap: "8px",
                  }}
                >
                  <span style={{ fontSize: "16px", fontWeight: "bold", overflowWrap: "anywhere" }}>
                    {isExpanded ? "▾ " : "▸ "}
                    {word.surface}
                  </span>
                  {reading && (
                    <span style={{ fontSize: "12px", opacity: 0.72, flexShrink: 0 }}>
                      {reading}
                    </span>
                  )}
                </div>

                {firstChoice ? (
                  <div
                    style={{
                      fontSize: "12px",
                      opacity: 0.78,
                      marginTop: "2px",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {firstChoice.sense.glosses.slice(0, 3).join(", ")}
                  </div>
                ) : (
                  <div style={{ fontSize: "11px", opacity: 0.5, marginTop: "2px" }}>
                    No dictionary entry found
                  </div>
                )}
              </ButtonItem>
            </PanelSectionRow>

            {isExpanded && (lookup || wordResult.grammar) && (
              <div
                style={{
                  padding: "10px 12px",
                  margin: "0 8px 8px 8px",
                  background: "rgba(0, 0, 0, 0.28)",
                  borderRadius: "6px",
                  border: "1px solid rgba(255, 255, 255, 0.1)",
                  fontSize: "13px",
                }}
              >
                {settings?.show_pos !== false && word.pos && word.pos !== "unknown" && (
                  <div
                    style={{
                      display: "inline-block",
                      padding: "2px 6px",
                      borderRadius: "3px",
                      background: "rgba(100, 180, 255, 0.15)",
                      color: "#8cc4ff",
                      fontSize: "10px",
                      marginBottom: "8px",
                    }}
                  >
                    {word.pos}
                  </div>
                )}

                {wordResult.components && wordResult.components.length > 0 && (
                  <p style={{ margin: "0 0 8px", fontSize: "12px", opacity: 0.85 }}>
                    {wordResult.components.map((p) => p.word.surface).join(" + ")}
                  </p>
                )}

                {choices.map((choice) => {
                  const key = senseSaveKey(choice, idx);
                  const headword =
                    choice.entry.headword ||
                    choice.entry.kanji[0] ||
                    choice.entry.kana[0] ||
                    choice.word.surface;
                  const entryReading = choice.entry.reading || choice.entry.kana[0] || "";
                  const showEntryReading =
                    settings?.show_readings !== false && entryReading && entryReading !== headword;
                  const senseSaved = savedKeys.has(key);
                  const senseErr = saveErrors[key];
                  const isSavingThis = savingKey === key;

                  return (
                    <div
                      key={key}
                      style={{
                        marginBottom: "10px",
                        paddingBottom: "8px",
                        borderBottom: "1px solid rgba(255,255,255,0.08)",
                      }}
                    >
                      <div style={{ fontWeight: "bold", fontSize: "14px", overflowWrap: "anywhere" }}>
                        {choice.componentIndex >= 0 && <small>{choice.word.surface} → </small>}
                        {headword}
                        {showEntryReading && <span> 【{entryReading}】</span>}
                      </div>

                      <div
                        style={{
                          marginLeft: "8px",
                          marginTop: "4px",
                          lineHeight: "1.4",
                          overflowWrap: "anywhere",
                          wordBreak: "break-word",
                        }}
                      >
                        <span style={{ color: "#888", fontSize: "11px" }}>
                          {choice.senseIndex + 1}.{" "}
                        </span>
                        {settings?.show_pos !== false && choice.sense.pos?.length > 0 && (
                          <span style={{ color: "#6ba3d6", fontSize: "10px", fontStyle: "italic" }}>
                            [{choice.sense.pos.join(", ")}]{" "}
                          </span>
                        )}
                        <span style={{ whiteSpace: "pre-line" }}>
                          {choice.sense.glosses.join(", ")}
                        </span>
                      </div>

                      {senseErr && (
                        <div
                          role="alert"
                          style={{
                            marginTop: "6px",
                            fontSize: "11px",
                            color: "#ff9b9b",
                            overflowWrap: "anywhere",
                          }}
                        >
                          {senseErr}
                        </div>
                      )}

                      <div style={{ marginTop: "6px" }}>
                        <ButtonItem
                          layout="below"
                          onClick={() => { void handleSaveSense(choice, key); }}
                          disabled={senseSaved || savingKey !== null}
                        >
                          {senseSaved ? "✓ Saved" : isSavingThis ? "Saving..." : "Save sense"}
                        </ButtonItem>
                      </div>
                    </div>
                  );
                })}

                {wordResult.grammar && (
                  <GrammarDetail
                    wordResult={wordResult}
                    sentence={result.raw_text || ""}
                    variant="panel"
                  />
                )}

                {lookup?.kanji && lookup.kanji.length > 0 && <KanjiDetail kanjiList={lookup.kanji} />}

                {choices.length === 0 && (
                  <>
                    {saveErrors[`unknown/${idx}`] && (
                      <div role="alert" style={{ marginBottom: "6px", fontSize: "11px", color: "#ff9b9b" }}>
                        {saveErrors[`unknown/${idx}`]}
                      </div>
                    )}
                    <ButtonItem
                      layout="below"
                      disabled={savingKey !== null || savedKeys.has(`unknown/${idx}`)}
                      onClick={() => { void handleSaveUnknown(idx); }}
                    >
                      {savedKeys.has(`unknown/${idx}`)
                        ? "✓ Saved"
                        : savingKey === `unknown/${idx}`
                        ? "Saving..."
                        : "Save word without definition"}
                    </ButtonItem>
                  </>
                )}
              </div>
            )}
          </Focusable>
        );
      })}
    </PanelSection>
  );
};
