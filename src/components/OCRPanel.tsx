import { useState, useEffect, useRef, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ButtonItem,
  DropdownItem,
  TextField,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { shortcutManager, resolveRegionBox } from "../utils/shortcutManager";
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
  const modeEditedRef = useRef(false);

  useEffect(() => {
    let active = true;
    call("get_settings")
      .then((s) => {
        if (!active || modeEditedRef.current) return;
        setSettingsCache(s);
        if (s.ocr_mode === "region") {
          setOcrMode("bottom_30");
        } else {
          setOcrMode(s.ocr_mode || "bottom_30");
        }
      })
      .catch((e) => {
        if (active) setError(String(e));
      });
    return () => {
      active = false;
    };
  }, []);

  const handleModeChange = async (newMode: Settings["ocr_mode"]) => {
    modeEditedRef.current = true;
    setOcrMode(newMode);
    try {
      const updated = await call("update_settings", { ocr_mode: newMode });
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
              const result = await call("analyze_text", text);
              if (result.error !== undefined) setError(result.error);
              else onAnalyze(result);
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
