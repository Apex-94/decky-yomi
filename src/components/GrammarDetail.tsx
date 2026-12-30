import { useEffect, useLayoutEffect, useRef, useState, FC, type MutableRefObject } from "react";
import { call } from "../utils/diagnostics";
import { surfaceReading } from "../utils/readings";
import type { ExplainResponse } from "../utils/rpc";
import type { WordResult } from "../utils/types";
import { IconBook, IconChat, IconSparkle } from "./OverlayIcons";

interface GrammarDetailProps {
  wordResult: WordResult;
  sentence: string;
  headword?: string;
  glosses?: string[];
  variant?: "overlay" | "panel";
  cacheScopeKey?: string;
  priorHistory?: string[];
  cachedWord?: ExplainResponse;
  cachedSentence?: ExplainResponse;
  focusedAction?: "word" | "sentence" | null;
  touchMode?: boolean;
  explainWordButtonRef?: MutableRefObject<HTMLButtonElement | null>;
  explainSentenceButtonRef?: MutableRefObject<HTMLButtonElement | null>;
  explainTrigger?: { seq: number; scope: string; mode: "word" | "sentence" } | null;
  onExplainTriggerConsumed?: (seq: number) => void;
  onCacheExplanation?: (mode: "word" | "sentence", response: ExplainResponse) => void;
  onExplanationReady?: (el: HTMLElement | null) => void;
  onInteraction?: () => void;
  onBusyChange?: (busy: boolean) => void;
}

export const GrammarDetail: FC<GrammarDetailProps> = ({
  wordResult,
  sentence,
  headword,
  glosses,
  variant = "overlay",
  cacheScopeKey,
  priorHistory,
  cachedWord,
  cachedSentence,
  focusedAction = null,
  touchMode = false,
  explainWordButtonRef,
  explainSentenceButtonRef,
  explainTrigger = null,
  onExplainTriggerConsumed,
  onCacheExplanation,
  onExplanationReady,
  onInteraction,
  onBusyChange,
}) => {
  const [explainingState, setExplainingState] = useState<{
    seq: number;
    scope: string;
    mode: "word" | "sentence";
  } | null>(null);
  const [explanationMode, setExplanationMode] = useState<"word" | "sentence">(() =>
    cachedWord ? "word" : cachedSentence ? "sentence" : "word"
  );
  const [localResult, setLocalResult] = useState<{
    scope: string;
    mode: "word" | "sentence";
    response: ExplainResponse;
  } | null>(null);
  const onBusyChangeRef = useRef(onBusyChange);
  const mountedRef = useRef(true);
  const requestSeqRef = useRef(0);
  const lastTriggerSeqRef = useRef(0);
  const explanationElRef = useRef<HTMLDivElement | null>(null);
  const pendingRevealRef = useRef(false);
  const handleExplainRef = useRef<(mode: "word" | "sentence") => Promise<void>>(async () => {});
  const scopeKey =
    cacheScopeKey ??
    `${sentence}\u0000${wordResult.word.surface}\u0000${wordResult.grammar?.summary ?? ""}`;
  const activeScopeRef = useRef(scopeKey);
  const prevScopeRef = useRef(scopeKey);

  // Clear pending spinner synchronously when scope changes so returning to a word
  // before or after an invalidated request settles never leaves buttons disabled.
  if (explainingState !== null && explainingState.scope !== scopeKey) {
    setExplainingState(null);
  }

  useEffect(() => {
    onBusyChangeRef.current = onBusyChange;
  }, [onBusyChange]);

  useEffect(() => {
    activeScopeRef.current = scopeKey;
    if (prevScopeRef.current !== scopeKey) {
      prevScopeRef.current = scopeKey;
      requestSeqRef.current++;
      onBusyChangeRef.current?.(false);
    }
  }, [scopeKey]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestSeqRef.current++;
      onBusyChangeRef.current?.(false);
    };
  }, []);

  const grammar = wordResult.grammar;
  const word = wordResult.word;

  const activeCached = explanationMode === "sentence" ? cachedSentence : cachedWord;
  const scopedLocal =
    localResult && localResult.scope === scopeKey && localResult.mode === explanationMode
      ? localResult.response
      : null;
  const explanation =
    scopedLocal?.source === "error"
      ? scopedLocal
      : activeCached ?? scopedLocal;
  const activeExplainingMode =
    explainingState && explainingState.scope === scopeKey
      ? explainingState.mode
      : null;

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
    if (activeExplainingMode !== null) return;
    if (mode === "sentence" && !sentence) return;
    const seq = ++requestSeqRef.current;
    const reqScope = scopeKey;
    onInteraction?.();
    onBusyChangeRef.current?.(true);
    pendingRevealRef.current = true;
    setExplainingState({ seq, scope: reqScope, mode });
    setExplanationMode(mode);
    setLocalResult(null);
    try {
      const res = await call(
        "explain_grammar_ai",
        sentence,
        word.surface,
        surfaceReading(word),
        resolvedHeadword,
        resolvedGlosses,
        grammar,
        mode,
        priorHistory
      );
      if (
        !mountedRef.current ||
        seq !== requestSeqRef.current ||
        activeScopeRef.current !== reqScope
      ) {
        return;
      }
      if (res.source !== "error" && onCacheExplanation) {
        onCacheExplanation(mode, res);
      } else {
        setLocalResult({ scope: reqScope, mode, response: res });
      }
    } catch (e) {
      if (
        !mountedRef.current ||
        seq !== requestSeqRef.current ||
        activeScopeRef.current !== reqScope
      ) {
        return;
      }
      setLocalResult({
        scope: reqScope,
        mode,
        response: {
          explained: false,
          text: "",
          source: "error",
          error: String(e),
        },
      });
    } finally {
      if (mountedRef.current) {
        setExplainingState((prev) => (prev && prev.seq === seq ? null : prev));
      }
      if (
        mountedRef.current &&
        seq === requestSeqRef.current &&
        activeScopeRef.current === reqScope
      ) {
        onBusyChangeRef.current?.(false);
        onInteraction?.();
      }
    }
  };

  useLayoutEffect(() => {
    if (!pendingRevealRef.current || !explanation) return;
    pendingRevealRef.current = false;
    onExplanationReady?.(explanationElRef.current);
  }, [explanation, onExplanationReady]);

  useEffect(() => {
    handleExplainRef.current = handleExplain;
  });

  useEffect(() => {
    if (!explainTrigger || explainTrigger.seq === lastTriggerSeqRef.current) return;
    lastTriggerSeqRef.current = explainTrigger.seq;
    onExplainTriggerConsumed?.(explainTrigger.seq);
    if (explainTrigger.scope !== scopeKey) return;
    if (!grammar && !sentence) return;
    if (explainTrigger.mode === "sentence" && !sentence) return;
    void handleExplainRef.current(explainTrigger.mode);
  }, [explainTrigger, scopeKey, grammar, sentence, onExplainTriggerConsumed]);

  if (!grammar && !sentence) return null;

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
            display: "flex",
            alignItems: "center",
            gap: "6px",
            fontSize: "11px",
            fontWeight: "bold",
            opacity: 0.85,
            textTransform: "uppercase",
            letterSpacing: "0.5px",
          }}
        >
          <IconBook size={13} />
          <span>Grammar & Nuance</span>
        </div>
        <div style={{ display: "flex", gap: "6px", flexWrap: "wrap" }}>
          <button
            ref={explainWordButtonRef}
            type="button"
            disabled={activeExplainingMode !== null}
            aria-current={focusedAction === "word" ? "true" : undefined}
            onClick={() => {
              void handleExplain("word");
            }}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "5px",
              minHeight: touchMode ? "44px" : "32px",
              background: !touchMode && focusedAction === "word" ? "rgba(163, 113, 247, 0.34)" : "rgba(163, 113, 247, 0.16)",
              border: !touchMode && focusedAction === "word" ? "2px solid #ffffff" : "2px solid rgba(210, 168, 255, 0.35)",
              color: "#d2a8ff",
              padding: touchMode ? "8px 14px" : "5px 11px",
              borderRadius: "6px",
              fontSize: "12px",
              fontWeight: "bold",
              cursor: activeExplainingMode !== null ? "default" : "pointer",
              boxSizing: "border-box",
              WebkitTapHighlightColor: "transparent",
            }}
          >
            {!touchMode && (
              <span
                aria-hidden="true"
                style={{
                  display: "inline-block",
                  width: "9px",
                  textAlign: "center",
                  opacity: focusedAction === "word" ? 1 : 0,
                }}
              >
                ▸
              </span>
            )}
            <IconSparkle size={12} />
            <span>{activeExplainingMode === "word" ? "Thinking..." : "Explain Word"}</span>
          </button>
          <button
            ref={explainSentenceButtonRef}
            type="button"
            disabled={activeExplainingMode !== null || !sentence}
            aria-current={focusedAction === "sentence" ? "true" : undefined}
            onClick={() => {
              void handleExplain("sentence");
            }}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: "5px",
              minHeight: touchMode ? "44px" : "32px",
              background: !touchMode && focusedAction === "sentence" ? "rgba(88, 166, 255, 0.34)" : "rgba(88, 166, 255, 0.14)",
              border: !touchMode && focusedAction === "sentence" ? "2px solid #ffffff" : "2px solid rgba(121, 192, 255, 0.35)",
              color: "#79c0ff",
              padding: touchMode ? "8px 14px" : "5px 11px",
              borderRadius: "6px",
              fontSize: "12px",
              fontWeight: "bold",
              cursor: activeExplainingMode !== null || !sentence ? "default" : "pointer",
              boxSizing: "border-box",
              WebkitTapHighlightColor: "transparent",
            }}
          >
            {!touchMode && (
              <span
                aria-hidden="true"
                style={{
                  display: "inline-block",
                  width: "9px",
                  textAlign: "center",
                  opacity: focusedAction === "sentence" ? 1 : 0,
                }}
              >
                ▸
              </span>
            )}
            <IconChat size={12} />
            <span>{activeExplainingMode === "sentence" ? "Thinking..." : "Explain Dialogue"}</span>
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
          ref={explanationElRef}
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
