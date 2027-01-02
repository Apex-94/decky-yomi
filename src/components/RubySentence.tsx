import { FC, type CSSProperties, type MutableRefObject } from "react";
import { surfaceReading } from "../utils/readings";
import {
  groupSentenceTokens,
  isInteractiveToken,
  rubySegments,
} from "../utils/japaneseDisplay";
import type { OcrHint, WordResult } from "../utils/types";

interface RubySentenceProps {
  rawText: string;
  words: WordResult[];
  showReadings: boolean;
  selectedIdx: number | null;
  onSelectWord: (idx: number) => void;
  softHints?: OcrHint[];
  chipRefs?: MutableRefObject<(HTMLButtonElement | null)[]>;
  interactive?: boolean;
  fontSize?: number;
  rtFontSize?: number;
  rtColor?: string;
  maxHeight?: number;
  showTooltips?: boolean;
}

const renderRubySegments = (
  surface: string,
  reading: string,
  rtStyle: CSSProperties
) => {
  return rubySegments(surface, reading).map((seg, i) =>
    seg.rt ? (
      <ruby key={i} style={{ rubyAlign: "center" }}>
        {seg.text}
        <rt className="decky-yomi-reading" style={rtStyle} aria-label={seg.rt} />
      </ruby>
    ) : (
      <span key={i}>{seg.text}</span>
    )
  );
};

export const RubySentence: FC<RubySentenceProps> = ({
  rawText,
  words,
  showReadings,
  selectedIdx,
  onSelectWord,
  softHints = [],
  chipRefs,
  interactive = true,
  fontSize = 16,
  rtFontSize = 10,
  rtColor = "#bdd1e5",
  maxHeight,
  showTooltips = false,
}) => {
  if (!words.length) {
    return (
      <div
        style={{
          fontSize: `${fontSize}px`,
          fontWeight: fontSize >= 19 ? 600 : undefined,
          color: "#f0f6fc",
          lineHeight: 1.55,
          lineBreak: "strict",
          overflowWrap: "break-word",
        }}
      >
        {rawText}
      </div>
    );
  }

  const { groups, trailingText } = groupSentenceTokens(rawText, words);
  const rtStyle: CSSProperties = {
    fontSize: `${rtFontSize}px`,
    fontWeight: 500,
    lineHeight: 1.15,
    color: rtColor,
  };
  const isOverlayScale = fontSize >= 19;
  const radiusSize = isOverlayScale ? 4 : 3;

  return (
    <div
      style={{
        fontSize: `${fontSize}px`,
        lineHeight: showReadings ? (isOverlayScale ? 2.05 : 2.0) : 1.65,
        maxHeight: maxHeight ? `${maxHeight}px` : undefined,
        overflowY: maxHeight ? "auto" : undefined,
        lineBreak: "strict",
        wordBreak: "normal",
        overflowWrap: "break-word",
        letterSpacing: isOverlayScale ? "0.01em" : undefined,
      }}
    >
      {/* Keep the sentence intact when copied or searched as plain text. */}
      <style>{`rt.decky-yomi-reading::before { content: attr(aria-label); }`}</style>
      {groups.map((group, gIdx) => {
        const content = group.items.map(({ idx, wordResult: w, start, end, gap, joinPrev, joinNext }) => {
          if (!isInteractiveToken(w)) {
            return (
              <span key={idx} style={{ color: "rgba(230, 237, 243, 0.78)" }}>
                {gap}
                {w.word.surface}
              </span>
            );
          }

          const isSelected = selectedIdx === idx;
          const hasLookup = Boolean(w.lookup?.entries?.length);
          const reading = showReadings && !w.skipped ? surfaceReading(w.word) : "";
          const hasSoftHint = !w.skipped && softHints.some((h) => h.start < end && h.end > start);
          const isJoined = joinPrev || joinNext;
          const radius =
            joinPrev && joinNext
              ? "0"
              : joinPrev
              ? `0 ${radiusSize}px ${radiusSize}px 0`
              : joinNext
              ? `${radiusSize}px 0 0 ${radiusSize}px`
              : `${radiusSize}px`;

          return (
            <span key={idx}>
              {gap}
              <button
                ref={
                  chipRefs
                    ? (el) => {
                        chipRefs.current[idx] = el;
                      }
                    : undefined
                }
                type="button"
                disabled={!interactive}
                aria-pressed={isSelected}
                onClick={() => onSelectWord(idx)}
                title={showTooltips ? w.grammar?.summary : undefined}
                style={{
                  display: "inline-block",
                  verticalAlign: "baseline",
                  appearance: "none",
                  WebkitAppearance: "none",
                  background: isSelected ? "rgba(88, 166, 255, 0.28)" : "transparent",
                  border: "none",
                  borderWidth: 0,
                  borderStyle: "none",
                  borderBottom: isSelected
                    ? "1px solid transparent"
                    : hasSoftHint
                    ? "2px dotted #f0b429"
                    : w.skipped && w.grammar
                    ? "1px dotted rgba(210, 229, 255, 0.42)"
                    : hasLookup
                    ? "1px dotted rgba(255, 255, 255, 0.36)"
                    : "1px solid transparent",
                  borderRadius: radius,
                  padding: isJoined ? "1px 0" : isOverlayScale ? "1px 3px" : "1px 2px",
                  margin: 0,
                  outline: "none",
                  boxShadow: isSelected ? "inset 0 -2px 0 #79c0ff" : "none",
                  opacity: 1,
                  fontSize: "inherit",
                  lineHeight: 1.25,
                  fontFamily: "inherit",
                  fontWeight: 500,
                  color: isSelected
                    ? "#ffffff"
                    : hasLookup
                    ? "#f0f6fc"
                    : w.skipped
                    ? "rgba(230, 237, 243, 0.80)"
                    : "#a8b6c4",
                  cursor: interactive ? "pointer" : "default",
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
        <span style={{ color: "rgba(230, 237, 243, 0.78)" }}>{trailingText}</span>
      )}
    </div>
  );
};
