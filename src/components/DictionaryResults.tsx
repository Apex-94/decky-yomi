import { flipOcrHint } from "../utils/ocrHints";
import { surfaceReading } from "../utils/readings";
import { useState, useEffect, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ButtonItem,
  DialogButton,
  Focusable,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { classifyAnalysisError } from "../utils/errors";
import { KanjiDetail } from "./KanjiDetail";
import { GrammarDetail } from "./GrammarDetail";
import {
  compactPos,
  formatHeadwordDisplay,
  groupSentenceTokens,
  rubySegments,
} from "../utils/japaneseDisplay";
import type { AnalysisResult, EngineStatus, OcrHint, Settings, WordResult } from "../utils/types";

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

const renderRubySegments = (
  surface: string,
  reading: string,
  rtStyle: React.CSSProperties
) => {
  const segments = rubySegments(surface, reading);
  return segments.map((seg, i) =>
    seg.rt ? (
      <ruby key={i} style={{ rubyAlign: "center" }}>
        {seg.text}
        <rt style={rtStyle}>{seg.rt}</rt>
      </ruby>
    ) : (
      <span key={i}>{seg.text}</span>
    )
  );
};

const RubySentence: FC<{
  rawText: string;
  words: WordResult[];
  showReadings: boolean;
  selectedIdx: number | null;
  onSelectWord: (idx: number) => void;
  fontSize?: number;
}> = ({ rawText, words, showReadings, selectedIdx, onSelectWord, fontSize = 16 }) => {
  if (!words.length) {
    return (
      <div style={{ fontSize: `${fontSize}px`, lineHeight: 1.65, lineBreak: "strict", overflowWrap: "anywhere" }}>
        {rawText}
      </div>
    );
  }

  const { groups, trailingText } = groupSentenceTokens(rawText, words);
  const rtStyle: React.CSSProperties = {
    fontSize: "10px",
    fontWeight: 500,
    lineHeight: 1.15,
    color: "#bdd1e5",
  };

  return (
    <div
      style={{
        fontSize: `${fontSize}px`,
        lineHeight: showReadings ? 2.0 : 1.65,
        lineBreak: "strict",
        wordBreak: "normal",
        overflowWrap: "break-word",
      }}
    >
      {groups.map((group, gIdx) => {
        const content = group.items.map(({ idx, wordResult: w, gap, joinPrev, joinNext }) => {
          if (w.skipped && !w.grammar) {
            return (
              <span key={idx} style={{ color: "rgba(237, 242, 246, 0.76)" }}>
                {gap}
                {w.word.surface}
              </span>
            );
          }

          const isSelected = selectedIdx === idx;
          const hasEntry = Boolean(w.lookup?.entries?.length);
          const reading = showReadings && !w.skipped ? surfaceReading(w.word) : "";
          const isJoined = joinPrev || joinNext;
          const radius =
            joinPrev && joinNext
              ? "0"
              : joinPrev
              ? "0 3px 3px 0"
              : joinNext
              ? "3px 0 0 3px"
              : "3px";

          return (
            <span key={idx}>
              {gap}
              <button
                type="button"
                onClick={() => onSelectWord(idx)}
                style={{
                  display: "inline-block",
                  verticalAlign: "baseline",
                  appearance: "none",
                  WebkitAppearance: "none",
                  background: isSelected ? "rgba(26, 159, 255, 0.28)" : "transparent",
                  border: "none",
                  borderWidth: 0,
                  borderStyle: "none",
                  borderBottom: isSelected
                    ? "1px solid transparent"
                    : w.skipped && w.grammar
                    ? "1px dotted rgba(210, 229, 255, 0.42)"
                    : hasEntry
                    ? "1px dotted rgba(158, 176, 192, 0.42)"
                    : "1px solid transparent",
                  borderRadius: radius,
                  padding: isJoined ? "1px 0" : "1px 2px",
                  margin: 0,
                  outline: "none",
                  boxShadow: isSelected ? "inset 0 -2px 0 #66c0f4" : "none",
                  fontSize: "inherit",
                  lineHeight: 1.25,
                  fontFamily: "inherit",
                  fontWeight: 500,
                  color: isSelected ? "#ffffff" : hasEntry ? "#edf2f6" : "#a8b6c4",
                  cursor: "pointer",
                }}
              >
                {reading
                  ? renderRubySegments(w.word.surface, reading, {
                      ...rtStyle,
                      color: isSelected ? "#d6ecff" : rtStyle.color,
                    })
                  : w.word.surface}
              </button>
            </span>
          );
        });

        return group.nowrap ? (
          <span key={gIdx} style={{ whiteSpace: "nowrap" }}>
            {content}
          </span>
        ) : (
          <span key={gIdx}>{content}</span>
        );
      })}
      {trailingText && (
        <span style={{ color: "rgba(237, 242, 246, 0.76)" }}>{trailingText}</span>
      )}
    </div>
  );
};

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
    call("get_settings").then(setSettings).catch(() => {});
  }, []);

  useEffect(() => {
    setSavedKeys(new Set());
    setSaveErrors({});
    setExpandedWord(null);
  }, [result]);

  if (!result) {
    return (
      <div
        style={{
          opacity: 0.6,
          textAlign: "center",
          padding: "18px 8px",
          fontSize: "12px",
          borderTop: "1px solid rgba(255,255,255,0.08)",
        }}
      >
        Capture dialogue or enter Japanese text to read.
      </div>
    );
  }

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

  const renderSoftHints = () => {
    if (!(result.soft_hints?.length ?? 0) || !onResultUpdate) return null;
    return (
      <div style={{ display: "flex", gap: "4px", flexWrap: "wrap", marginTop: "4px" }}>
        {result.soft_hints!.map((hint: OcrHint, hIdx: number) => (
          <button
            key={hIdx}
            type="button"
            onClick={async () => {
              try {
                const updated = await flipOcrHint(result, hint);
                if (updated) onResultUpdate(updated);
              } catch {
                // Keep existing results on transient error
              }
            }}
            style={{
              fontSize: "10px",
              background: "rgba(240, 180, 41, 0.16)",
              border: "1px dotted #f0b429",
              color: "#f0b429",
              borderRadius: "4px",
              padding: "1px 6px",
              cursor: "pointer",
            }}
          >
            {hint.original} → {hint.replacement}
          </button>
        ))}
      </div>
    );
  };

  const renderCompactSaveButton = (choice: SenseChoice, key: string) => {
    const senseSaved = savedKeys.has(key);
    const isSavingThis = savingKey === key;
    return (
      <button
        type="button"
        disabled={senseSaved || savingKey !== null}
        onClick={() => { void handleSaveSense(choice, key); }}
        style={{
          flexShrink: 0,
          fontSize: "11px",
          padding: "2px 8px",
          borderRadius: "4px",
          border: senseSaved ? "1px solid rgba(63,185,80,0.5)" : "1px solid rgba(102,192,244,0.45)",
          background: senseSaved ? "rgba(63,185,80,0.18)" : "rgba(26,159,255,0.18)",
          color: senseSaved ? "#7ee787" : "#cde8ff",
          cursor: senseSaved ? "default" : "pointer",
          whiteSpace: "nowrap",
        }}
      >
        {senseSaved ? "✓ Saved" : isSavingThis ? "…" : "+ Save"}
      </button>
    );
  };

  const visibleEntries = (result.words || [])
    .map((wordResult, idx) => ({ wordResult, idx }))
    .filter(({ wordResult }) => !wordResult.skipped);
  const visibleCount = visibleEntries.length;
  const showReadings = settings?.show_readings !== false;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px", minWidth: 0 }}>
      {result.raw_text && (
        <div
          style={{
            padding: "8px 10px",
            background: "rgba(255, 255, 255, 0.045)",
            borderRadius: "6px",
            border: "1px solid rgba(255,255,255,0.08)",
          }}
        >
          {result.ocr_speaker && (
            <div style={{ fontSize: "10px", color: "#9eb0c0", marginBottom: "2px" }}>
              Speaker · {result.ocr_speaker}
            </div>
          )}
          <RubySentence
            rawText={result.raw_text}
            words={result.words || []}
            showReadings={showReadings}
            selectedIdx={expandedWord}
            onSelectWord={(idx) => {
              setExpandedWord(idx);
              const row = document.getElementById(`yomi-word-row-${idx}`);
              row?.scrollIntoView({ block: "nearest", behavior: "smooth" });
            }}
            fontSize={16}
          />
          {renderSoftHints()}
        </div>
      )}

      <div
        style={{
          fontSize: "10px",
          fontWeight: 700,
          letterSpacing: "0.05em",
          textTransform: "uppercase",
          color: "#9eb0c0",
          padding: "0 2px",
        }}
      >
        Words ({visibleCount})
      </div>

      <div style={{ display: "flex", flexDirection: "column", borderTop: "1px solid rgba(255,255,255,0.08)" }}>
        {visibleEntries.map(({ wordResult, idx }) => {
          const word = wordResult.word;
          const lookup = wordResult.lookup;
          const isExpanded = expandedWord === idx;
          const choices = senseChoices(wordResult);
          const firstChoice = choices[0];
          const reading = showReadings ? surfaceReading(word) : "";
          const rowGrammarCue = firstChoice && wordResult.grammar?.summary ? wordResult.grammar.summary : "";

          return (
            <Focusable key={idx} id={`yomi-word-row-${idx}`}>
              <button
                type="button"
                onClick={() => setExpandedWord(isExpanded ? null : idx)}
                style={{
                  width: "100%",
                  textAlign: "left",
                  border: 0,
                  borderBottom: isExpanded ? 0 : "1px solid rgba(255,255,255,0.08)",
                  borderRadius: 0,
                  outline: "none",
                  boxShadow: isExpanded ? "inset 3px 0 0 #66c0f4" : "none",
                  padding: "7px 5px",
                  background: isExpanded ? "rgba(26, 159, 255, 0.12)" : "transparent",
                  cursor: "pointer",
                  display: "flex",
                  flexDirection: "column",
                  gap: "2px",
                }}
              >
                <div style={{ display: "flex", alignItems: "baseline", gap: "6px", width: "100%", minWidth: 0 }}>
                  <span style={{ fontSize: "15px", fontWeight: 700, color: "#f4f7fb", overflowWrap: "anywhere" }}>
                    {word.surface}
                  </span>
                  {reading && (
                    <span style={{ fontSize: "11.5px", color: "#bdd1e5", flexShrink: 0 }}>
                      {reading}
                    </span>
                  )}
                  <span style={{ marginLeft: "auto", fontSize: "11px", color: "#8fa2b3", flexShrink: 0 }}>
                    {isExpanded ? "▾" : "▸"}
                  </span>
                </div>
                {firstChoice ? (
                  <div
                    style={{
                      fontSize: "12.5px",
                      lineHeight: 1.4,
                      color: "#dce5ee",
                      overflowWrap: "anywhere",
                    }}
                  >
                    {firstChoice.sense.glosses.slice(0, 3).join(", ")}
                  </div>
                ) : (
                  <div style={{ fontSize: "11px", color: "#7f8f9e" }}>No dictionary entry</div>
                )}
              </button>

              {isExpanded && (lookup || wordResult.grammar) && (
                <div
                  style={{
                    padding: "6px 6px 8px",
                    background: "rgba(0, 0, 0, 0.25)",
                    borderBottom: "1px solid rgba(255,255,255,0.1)",
                    fontSize: "12.5px",
                  }}
                >
                  {wordResult.components && wordResult.components.length > 0 && (
                    <div style={{ marginBottom: "5px", fontSize: "11px", color: "#9eb0c0" }}>
                      {wordResult.components.map((p) => p.word.surface).join(" + ")}
                    </div>
                  )}

                  {rowGrammarCue && (
                    <div
                      style={{
                        marginBottom: "6px",
                        fontSize: "11px",
                        color: "#9ecbff",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {rowGrammarCue}
                    </div>
                  )}

                  {choices.map((choice) => {
                    const key = senseSaveKey(choice, idx);
                    const chHw = formatHeadwordDisplay(
                      choice.word,
                      choice.entry.headword ||
                        choice.entry.kanji[0] ||
                        choice.entry.kana[0],
                      choice.entry.reading || choice.entry.kana[0]
                    );
                    const sensePos = compactPos(
                      choice.sense.pos?.length ? choice.sense.pos : choice.word.pos
                    );
                    const showInlineHeadword =
                      choice.componentIndex >= 0 || chHw.showArrow;
                    const showHeadwordReading =
                      showReadings &&
                      ((chHw.showArrow && chHw.arrowReading) ||
                        (!chHw.showArrow && chHw.primaryReading && chHw.primaryReading !== reading));
                    const senseErr = saveErrors[key];

                    return (
                      <div
                        key={key}
                        style={{
                          marginBottom: "6px",
                          paddingBottom: "6px",
                          borderBottom: "1px solid rgba(255,255,255,0.06)",
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: "6px" }}>
                          <div style={{ minWidth: 0, flex: 1, overflowWrap: "anywhere" }}>
                            {(showInlineHeadword || showHeadwordReading || (settings?.show_pos !== false && sensePos)) && (
                              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "baseline", gap: "5px", marginBottom: "2px" }}>
                                {showInlineHeadword && (
                                  <span style={{ fontWeight: 700, fontSize: "12.5px", color: "#79c0ff" }}>
                                    {choice.componentIndex >= 0 && <small style={{ color: "#9eb0c0", fontWeight: 400 }}>{choice.word.surface} </small>}
                                    → {chHw.headword}
                                    {showReadings && chHw.arrowReading ? `(${chHw.arrowReading})` : ""}
                                  </span>
                                )}
                                {!showInlineHeadword && showHeadwordReading && (
                                  <span style={{ fontWeight: 600, fontSize: "12px", color: "#bdd1e5" }}>
                                    {chHw.headword}({chHw.primaryReading})
                                  </span>
                                )}
                                {settings?.show_pos !== false && sensePos && (
                                  <span
                                    style={{
                                      fontSize: "10px",
                                      color: "#9ecbff",
                                      background: "rgba(100, 180, 255, 0.14)",
                                      padding: "1px 5px",
                                      borderRadius: "3px",
                                    }}
                                  >
                                    {sensePos}
                                  </span>
                                )}
                              </div>
                            )}
                            <div style={{ lineHeight: 1.4, color: "#e6edf3" }}>
                              {choices.length > 1 && (
                                <span style={{ color: "#8fa2b3", fontSize: "10.5px" }}>
                                  {choice.senseIndex + 1}.{" "}
                                </span>
                              )}
                              <span style={{ whiteSpace: "pre-line" }}>
                                {choice.sense.glosses.join(", ")}
                              </span>
                            </div>
                          </div>
                          {renderCompactSaveButton(choice, key)}
                        </div>
                        {senseErr && (
                          <div role="alert" style={{ marginTop: "4px", fontSize: "11px", color: "#ff9b9b", overflowWrap: "anywhere" }}>
                            {senseErr}
                          </div>
                        )}
                      </div>
                    );
                  })}

                  {wordResult.grammar && (
                    <GrammarDetail wordResult={wordResult} sentence={result.raw_text || ""} variant="panel" />
                  )}

                  {lookup?.kanji && lookup.kanji.length > 0 && <KanjiDetail kanjiList={lookup.kanji} />}

                  {choices.length === 0 && (
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: "6px" }}>
                      {saveErrors[`unknown/${idx}`] ? (
                        <div role="alert" style={{ fontSize: "11px", color: "#ff9b9b" }}>
                          {saveErrors[`unknown/${idx}`]}
                        </div>
                      ) : (
                        <span style={{ fontSize: "11px", color: "#9eb0c0" }}>No dictionary match</span>
                      )}
                      <DialogButton
                        disabled={savingKey !== null || savedKeys.has(`unknown/${idx}`)}
                        onClick={() => { void handleSaveUnknown(idx); }}
                        style={{ padding: "3px 8px", fontSize: "11px" }}
                      >
                        {savedKeys.has(`unknown/${idx}`) ? "✓ Saved" : "+ Save"}
                      </DialogButton>
                    </div>
                  )}
                </div>
              )}
            </Focusable>
          );
        })}
      </div>
    </div>
  );
};
