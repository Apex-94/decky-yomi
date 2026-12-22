import { FC, MutableRefObject } from "react";
import { surfaceReading } from "../utils/readings";
import type { OcrHint, WordResult } from "../utils/types";

interface SentenceStripProps {
  rawText: string;
  words: WordResult[];
  softHints?: OcrHint[];
  selectedWordIdx: number;
  onSelectWord: (idx: number) => void;
  chipRefs: MutableRefObject<(HTMLButtonElement | null)[]>;
  interactive?: boolean;
}

export const SentenceStrip: FC<SentenceStripProps> = ({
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

interface SoftHintButtonsProps {
  hints?: OcrHint[];
  onFlipHint: (hint: OcrHint) => void;
}

export const SoftHintButtons: FC<SoftHintButtonsProps> = ({ hints, onFlipHint }) => {
  if (!hints?.length) return null;
  return (
    <div style={{ display: "flex", gap: "6px", flexWrap: "wrap", marginTop: "6px" }}>
      {hints.map((hint, hIdx) => (
        <button
          key={hIdx}
          type="button"
          onClick={() => onFlipHint(hint)}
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
  );
};
