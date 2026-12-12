import { useEffect, useRef, useState, FC } from "react";
import { call } from "../utils/diagnostics";
import { surfaceReading } from "../utils/readings";
import type { WordResult } from "../utils/types";

interface GrammarDetailProps {
  wordResult: WordResult;
  sentence: string;
  entryId?: string;
  headword?: string;
  glosses?: string[];
  variant?: "overlay" | "panel";
  onInteraction?: () => void;
  onBusyChange?: (busy: boolean) => void;
}

interface ExplainResponse {
  explained: boolean;
  text: string;
  source: "slm" | "deterministic" | "error";
  error?: string;
}

export const GrammarDetail: FC<GrammarDetailProps> = ({
  wordResult,
  sentence,
  entryId = "",
  headword,
  glosses,
  variant = "overlay",
  onInteraction,
  onBusyChange,
}) => {
  const [explainingMode, setExplainingMode] = useState<"word" | "sentence" | null>(null);
  const [explanationMode, setExplanationMode] = useState<"word" | "sentence">("word");
  const [explanation, setExplanation] = useState<ExplainResponse | null>(null);
  const onBusyChangeRef = useRef(onBusyChange);
  onBusyChangeRef.current = onBusyChange;

  const grammar = wordResult.grammar;
  const word = wordResult.word;

  // Count deliberate detail views locally. Browsing never requests an AI explanation.
  useEffect(() => {
    if (!entryId) return;
    const timer = setTimeout(() => {
      void call<[string, string], void>("record_live_lookup", entryId, word.surface).catch(() => {});
    }, 300);
    return () => clearTimeout(timer);
  }, [entryId, word.surface]);

  const generation = useRef(0);
  useEffect(() => {
    setExplainingMode(null);
    setExplanation(null);
    onBusyChangeRef.current?.(false);
    return () => {
      generation.current++;
      onBusyChangeRef.current?.(false);
    };
  }, [word.surface, sentence, grammar?.summary, entryId]);

  if (!grammar && !sentence) return null;

  const firstEntry = wordResult.lookup?.entries?.[0];
  const resolvedHeadword =
    headword ||
    firstEntry?.headword ||
    firstEntry?.kanji?.[0] ||
    firstEntry?.kana?.[0] ||
    word.base ||
    word.surface;
  const resolvedGlosses =
    glosses && glosses.length > 0
      ? glosses
      : firstEntry?.senses?.[0]?.glosses ?? [];

  const handleExplain = async (mode: "word" | "sentence") => {
    onInteraction?.();
    onBusyChange?.(true);
    setExplainingMode(mode);
    setExplanationMode(mode);
    const request = generation.current;
    try {
      const res = await call<
        [string, string, string, string, string[], Record<string, any> | undefined, "word" | "sentence", string],
        ExplainResponse
      >(
        "explain_grammar_ai",
        sentence,
        word.surface,
        surfaceReading(word),
        resolvedHeadword,
        resolvedGlosses,
        grammar,
        mode, entryId
      );
      if (request === generation.current) setExplanation(res);
    } catch (e) {
      if (request === generation.current) setExplanation({
        explained: false,
        text: "",
        source: "error",
        error: String(e),
      });
    } finally {
      if (request === generation.current) {
        setExplainingMode(null);
        onBusyChange?.(false);
        onInteraction?.();
      }
    }
  };

  const isOverlay = variant === "overlay";
  const boxStyle = isOverlay
    ? {
        borderTop: "1px solid rgba(255, 255, 255, 0.08)",
        paddingTop: "8px",
      }
    : {
        marginTop: "8px",
        paddingTop: "8px",
        borderTop: "1px solid rgba(255, 255, 255, 0.08)",
      };

  return (
    <div style={boxStyle}>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          gap: "8px",
          flexWrap: "wrap",
          marginBottom: "6px",
        }}
      >
        <div
          style={{
            fontSize: "11px",
            fontWeight: "bold",
            opacity: 0.8,
            textTransform: "uppercase",
            letterSpacing: "0.5px",
          }}
        >
          📘 Grammar & Nuance
        </div>
        <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
          <button
            type="button"
            disabled={explainingMode !== null}
            onClick={() => {
              void handleExplain("word");
            }}
            style={{
              background: "rgba(163, 113, 247, 0.18)",
              border: "1px solid rgba(210, 168, 255, 0.4)",
              color: "#d2a8ff",
              padding: "3px 9px",
              borderRadius: "5px",
              fontSize: "11px",
              fontWeight: "bold",
              cursor: explainingMode !== null ? "default" : "pointer",
            }}
          >
            {explainingMode === "word" ? "⏳ Thinking..." : "✨ Explain Word"}
          </button>
          <button
            type="button"
            disabled={explainingMode !== null || !sentence}
            onClick={() => {
              void handleExplain("sentence");
            }}
            style={{
              background: "rgba(88, 166, 255, 0.16)",
              border: "1px solid rgba(121, 192, 255, 0.4)",
              color: "#79c0ff",
              padding: "3px 9px",
              borderRadius: "5px",
              fontSize: "11px",
              fontWeight: "bold",
              cursor: explainingMode !== null || !sentence ? "default" : "pointer",
            }}
          >
            {explainingMode === "sentence" ? "⏳ Thinking..." : "💬 Explain Dialogue"}
          </button>
        </div>
      </div>

      {grammar && (
        <div
          style={{
            background: "rgba(255, 255, 255, 0.04)",
            border: "1px solid rgba(255, 255, 255, 0.1)",
            borderRadius: "6px",
            padding: "8px 10px",
            fontSize: "12px",
            lineHeight: 1.45,
            color: "#e6edf3",
          }}
        >
          {grammar.summary && (
            <div style={{ fontWeight: "bold", color: "#79c0ff", marginBottom: "4px", overflowWrap: "anywhere" }}>
              {grammar.summary}
            </div>
          )}
          {grammar.notes?.map((note, idx) => (
            <div key={idx} style={{ opacity: 0.92, marginTop: idx > 0 ? "3px" : 0, overflowWrap: "anywhere" }}>
              • {note}
            </div>
          ))}
          {grammar.ambiguity && (
            <div
              style={{
                marginTop: "6px",
                padding: "4px 7px",
                borderRadius: "4px",
                background: "rgba(255, 215, 0, 0.12)",
                border: "1px solid rgba(255, 215, 0, 0.3)",
                color: "#ffd866",
                fontSize: "11px",
                overflowWrap: "anywhere",
              }}
            >
              ⚠ {grammar.ambiguity}
            </div>
          )}
        </div>
      )}

      {explanation && (
        <div
          style={{
            marginTop: "6px",
            padding: "8px 10px",
            borderRadius: "6px",
            background: explanation.source === "error"
              ? "rgba(255, 107, 107, 0.14)"
              : "rgba(163, 113, 247, 0.12)",
            border: explanation.source === "error"
              ? "1px solid rgba(255, 107, 107, 0.35)"
              : "1px solid rgba(210, 168, 255, 0.3)",
            fontSize: "12px",
            lineHeight: 1.45,
            color: explanation.source === "error" ? "#ff9b9b" : "#f0f6fc",
            overflowWrap: "anywhere",
            whiteSpace: "pre-wrap",
          }}
        >
          {explanation.error ? (
            explanation.error
          ) : (
            <>
              <div style={{ fontSize: "10px", fontWeight: "bold", opacity: 0.78, marginBottom: "3px" }}>
                {explanation.source === "slm"
                  ? (explanationMode === "sentence" ? "💬 Dialogue in Context" : "✨ Word in Context")
                  : "ℹ️ Grammar Summary"}
              </div>
              {explanation.text}
            </>
          )}
        </div>
      )}
    </div>
  );
};
