import { useState, useEffect, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ButtonItem,
  DropdownItem,
  TextField,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { CaptureMethod } from "./CaptureMethod";
import { captureMethod, runningAppId, shortcutManager, resolveRegionBox, tagDialogue } from "../utils/shortcutManager";
import type {
  Region,
  Settings,
  AnalysisResult,
  EngineStatus,
  LiveDialogueHistoryItem,
  LiveDialogueHistoryResponse,
} from "../utils/types";

interface OCRPanelProps {
  onCapture: (region?: Region, mode?: "ocr" | "live" | "frame" | "calibrate") => void;
  loading: boolean;
  text: string;
  speakerToRestore?: string;
  setText: (text: string) => void;
  onAnalyze: (result: AnalysisResult) => void;
  engineStatus?: EngineStatus | null;
}

export const OCRPanel: FC<OCRPanelProps> = ({
  onCapture,
  loading,
  onAnalyze,
  text,
  speakerToRestore,
  setText,
  engineStatus,
}) => {
  const [error, setError] = useState("");
  const [analyzing, setAnalyzing] = useState(false);
  const [ocrMode, setOcrMode] = useState<string>("bottom_30");
  const [settingsCache, setSettingsCache] = useState<Settings | null>(null);
  const [liveHistory, setLiveHistory] = useState<LiveDialogueHistoryItem[]>([]);

  const refreshLiveHistory = async (appId?: string) => {
    try {
      const res = await call<[appId: string, limit: number], LiveDialogueHistoryResponse>(
        "get_live_dialogue_history",
        appId || "",
        30
      );
      setLiveHistory(res?.lines || []);
    } catch {
      // Ignore if backend history endpoint isn't ready yet
    }
  };

  useEffect(() => {
    call<[], Settings>("get_settings")
      .then((s) => {
        setSettingsCache(s);
        if (s.ocr_mode === "region") {
          setOcrMode("bottom_30");
        } else {
          setOcrMode(s.ocr_mode || "bottom_30");
        }
      })
      .catch((e) => setError(String(e)));
  }, []);

  const appId = runningAppId();
  const live = !!settingsCache && captureMethod(settingsCache, appId) === "live";
  useEffect(() => {
    setLiveHistory([]);
    if (live && !loading) void refreshLiveHistory(appId);
  }, [live, appId, loading]);

  const handleModeChange = async (newMode: string) => {
    setOcrMode(newMode);
    try {
      const updated = await call<[Record<string, any>], Settings>("update_settings", { ocr_mode: newMode });
      setSettingsCache(updated);
      shortcutManager.showRegionPreview(resolveRegionBox(updated), false);
    } catch (e) {
      setError(String(e));
    }
  };

  const handleCapture = () => {
    setError("");
    onCapture(undefined, "ocr");
  };

  const handleCaptureLive = () => {
    setError("");
    onCapture(undefined, "live");
  };

  const handleSelectHistoryLine = async (entry: LiveDialogueHistoryItem) => {
    const line = entry.text;
    if (!line || !manualLookupReady) return;
    setText(line);
    setAnalyzing(true);
    setError("");
    try {
      const result = entry.id
        ? await call<[string, string], AnalysisResult>("analyze_history_line", appId, entry.id)
        : await call<[string, string, string], AnalysisResult>("analyze_text", line, "", "live");
      if (result.error) setError(result.error);
      else onAnalyze(tagDialogue(result));
    } catch (e) {
      setError(String(e));
    } finally {
      setAnalyzing(false);
    }
  };

  const ocrReady = !engineStatus || engineStatus.ocr;
  const manualLookupReady = !engineStatus || (engineStatus.segmentation && engineStatus.dictionary);

  return (
    <PanelSection title="📖 Read Dialogue">
      {settingsCache && <CaptureMethod settings={settingsCache} disabled={loading} onChange={setSettingsCache} />}
      {settingsCache && !live && (
        <>
          <PanelSectionRow>
            <DropdownItem
              label="Capture Region"
              description="Applies to screen captures and the in-game shortcut."
              rgOptions={[
                { label: "Auto-Detect Dialogue Box (AI)", data: "auto" },
                { label: "VN Dialogue Box (Bottom 30%)", data: "bottom_30" },
                { label: "VN Dialogue Box (Bottom 40%)", data: "bottom_40" },
                { label: "Screen Center (50%)", data: "center" },
                { label: "Custom Region (Settings)", data: "custom" },
                { label: "Full Screen (100%)", data: "fullscreen" },
              ]}
              selectedOption={ocrMode}
              onChange={(opt) => handleModeChange(opt.data)}
            />
          </PanelSectionRow>

          <PanelSectionRow>
            <ButtonItem
              layout="below"
              onClick={handleCapture}
              disabled={loading || !ocrReady}
            >
              {loading
                ? "⏳ Reading screen..."
                : !ocrReady
                ? "🎯 Capture & Analyze (Install OCR in Setup)"
                : "🎯 Capture & Analyze"}
            </ButtonItem>
          </PanelSectionRow>
        </>
      )}
      {live && (
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={handleCaptureLive}
            disabled={loading}
          >
            {loading ? "⏳ Reading live stream..." : "⚡ Read Live Dialogue"}
          </ButtonItem>
        </PanelSectionRow>
      )}

      {live && ocrReady && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={loading || !ocrReady}
            onClick={() => onCapture(undefined, "calibrate")}>
            Verify dialogue with screen OCR (optional)
          </ButtonItem>
        </PanelSectionRow>
      )}
      {live && settingsCache?.live_mining_context && (
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={loading} onClick={() => onCapture(undefined, "frame")}>
            Read dialogue with screenshot for mining
          </ButtonItem>
        </PanelSectionRow>
      )}

      {live && liveHistory.length > 0 && (
        <PanelSectionRow>
          <DropdownItem
            label={`📜 Dialogue History (${liveHistory.length})`}
            description="Jump back to any recent live line without re-capturing"
            rgOptions={[
              { label: "Select a recent line...", data: "" },
              ...liveHistory.map((item, idx) => ({
                label: `${idx === 0 ? "• " : ""}${item.text.replace(/\s+/g, " ").slice(0, 42)}`,
                data: String(idx),
              })),
              { label: "🗑️ Clear History", data: "__clear__" },
            ]}
            selectedOption=""
            onChange={(opt) => {
              if (opt.data === "__clear__") {
                void call<[appId: string], { ok: boolean }>(
                  "clear_live_dialogue_history",
                  appId
                ).then(() => setLiveHistory([]));
                return;
              }
              if (opt.data !== "") {
                const entry = liveHistory[Number(opt.data)];
                if (entry?.text) void handleSelectHistoryLine(entry);
              }
            }}
          />
        </PanelSectionRow>
      )}

      {settingsCache && !live && <PanelSectionRow>
        <ButtonItem
          layout="below"
          onClick={() => {
            const box = resolveRegionBox({
              ...(settingsCache || {}),
              ocr_mode: ocrMode as Settings["ocr_mode"],
            });
            shortcutManager.showRegionPreview(box, false);
          }}
        >
          👁️ Preview Capture Box (4.5s)
        </ButtonItem>
      </PanelSectionRow>}

      {speakerToRestore && !live && (
        <PanelSectionRow>
          <ButtonItem layout="below" onClick={() => setText(speakerToRestore + text)}>
            Include {speakerToRestore} in editable text
          </ButtonItem>
        </PanelSectionRow>
      )}
      <PanelSectionRow>
        <TextField
          label="Edit or enter Japanese text"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </PanelSectionRow>

      <PanelSectionRow>
        <ButtonItem
          layout="below"
          disabled={!text.trim() || analyzing || loading || !manualLookupReady}
          onClick={async () => {
            setAnalyzing(true);
            setError("");
            try {
              onAnalyze(await call<[string], AnalysisResult>("analyze_text", text));
            } catch (e) {
              setError(String(e));
            } finally {
              setAnalyzing(false);
            }
          }}
        >
          {analyzing
            ? "Looking up…"
            : !manualLookupReady
            ? "Look up text (Install Dictionary & Tokenizer)"
            : "🔍 Look up text"}
        </ButtonItem>
      </PanelSectionRow>

      {error && (
        <PanelSectionRow>
          <div role="alert" style={{ color: "#ff9b9b", fontSize: "12px" }}>
            {error}
          </div>
        </PanelSectionRow>
      )}
    </PanelSection>
  );
};
