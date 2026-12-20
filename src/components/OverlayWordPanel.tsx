import { surfaceReading } from "../utils/readings";
import { FC } from "react";
import { senseSaveKey, type SenseChoice } from "../utils/vocabulary";
import { shortcutManager, OverlayState } from "../utils/shortcutManager";
import { KanjiDetail } from "./KanjiDetail";
import { GrammarDetail } from "./GrammarDetail";
import type { KanjiInfo, WordResult } from "../utils/types";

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

interface WordPanelProps {
  state: OverlayState;
  selectedWord: WordResult;
  selectedWordIdx: number;
  selectedChoice?: SenseChoice;
  choices: SenseChoice[];
  safeChoiceIdx: number;
  words: WordResult[];
  isSaved: boolean;
  savedSet: Set<string>;
  saveError: string;
  savingWord: boolean;
  detailSenseRefs: React.MutableRefObject<(HTMLButtonElement | null)[]>;
  setSaveError: (error: string) => void;
  setSelectedChoiceIdx: (index: number) => void;
  setSelectedWordIdx: (index: number) => void;
  handleSaveCurrentChoice: (choice: SenseChoice | undefined, index: number) => void;
  handleGrammarBusyChange: (busy: boolean) => void;
}

export const OverlayWordPanel: FC<WordPanelProps> = ({
  state,
  selectedWord,
  selectedWordIdx,
  selectedChoice,
  choices,
  safeChoiceIdx,
  words,
  isSaved,
  savedSet,
  saveError,
  savingWord,
  detailSenseRefs,
  setSaveError,
  setSelectedChoiceIdx,
  setSelectedWordIdx,
  handleSaveCurrentChoice,
  handleGrammarBusyChange,
}) => {
  const { headword, reading } = formatHeadword(selectedChoice, selectedWord?.word.surface || "");
  const activePos = selectedChoice?.sense.pos?.length
    ? selectedChoice.sense.pos.join(", ")
    : selectedChoice?.word.pos || selectedWord?.word.pos || "";
  const kanjiList = collectKanji(selectedWord);

  if (!state.detailsOpen) {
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
  }

  return (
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
  );
};
