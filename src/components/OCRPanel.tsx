import { useState, useEffect, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ButtonItem,
  DropdownItem,
  TextField,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { OCR_REGION_OPTIONS, shortcutManager, resolveRegionBox } from "../utils/shortcutManager";
import type { Region, Settings, AnalysisResult, EngineStatus } from "../utils/types";

interface OCRPanelProps {
  onCapture: (region?: Region) => void;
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
    onCapture();
  };

  const ocrReady = !engineStatus || engineStatus.ocr;
  const manualLookupReady = !engineStatus || (engineStatus.segmentation && engineStatus.dictionary);

  return (
    <PanelSection title="📖 Read Dialogue">
      <PanelSectionRow>
        <DropdownItem
          label="Capture Region"
          description="Hold L4 in-game or capture below"
          rgOptions={OCR_REGION_OPTIONS}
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

      <PanelSectionRow>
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
      </PanelSectionRow>

      {speakerToRestore && (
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
