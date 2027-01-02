import { useState, useEffect, useRef, FC } from "react";
import {
  DialogButton,
  DropdownItem,
  Focusable,
  TextField,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { shortcutManager, resolveRegionBox } from "../utils/shortcutManager";
import type { Region, Settings, AnalysisResult, EngineStatus } from "../utils/types";

const REGION_OPTIONS = [
  { label: "Auto-Detect Dialogue Box (AI)", data: "auto" },
  { label: "VN Dialogue Box (Bottom 30%)", data: "bottom_30" },
  { label: "VN Dialogue Box (Bottom 40%)", data: "bottom_40" },
  { label: "Screen Center (50%)", data: "center" },
  { label: "Custom Region (Settings)", data: "custom" },
  { label: "Full Screen (100%)", data: "fullscreen" },
];

const REGION_SHORT_LABEL: Record<string, string> = {
  auto: "Auto",
  bottom_30: "Bot 30%",
  bottom_40: "Bot 40%",
  center: "Center",
  custom: "Custom",
  fullscreen: "Full",
};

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
  const [ocrMode, setOcrMode] = useState<string>("auto");
  const [settingsCache, setSettingsCache] = useState<Settings | null>(null);
  const [showEditDrawer, setShowEditDrawer] = useState(false);
  const [showRegionDrawer, setShowRegionDrawer] = useState(false);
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
          setOcrMode(s.ocr_mode || "auto");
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

  const handlePreview = () => {
    const box = resolveRegionBox({
      ...(settingsCache || {}),
      ocr_mode: ocrMode as Settings["ocr_mode"],
    });
    shortcutManager.showRegionPreview(box, false);
  };

  const handleManualLookup = async () => {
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
  };

  const ocrReady = !engineStatus || engineStatus.ocr;
  const manualLookupReady = !engineStatus || (engineStatus.segmentation && engineStatus.dictionary);
  const shortRegion = REGION_SHORT_LABEL[ocrMode] || ocrMode;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "6px", marginBottom: "8px" }}>
      <Focusable
        flow-children="horizontal"
        style={{
          display: "grid",
          gridTemplateColumns: "minmax(0, 1fr) max-content 32px 32px",
          alignItems: "stretch",
          gap: "4px",
          width: "100%",
        }}
      >
        <DialogButton
          disabled={loading || !ocrReady}
          onClick={handleCapture}
          style={{
            boxSizing: "border-box",
            width: "100%",
            minWidth: 0,
            minHeight: "32px",
            margin: 0,
            padding: "6px 8px",
            fontSize: "12px",
            fontWeight: 600,
            background: "rgba(26, 159, 255, 0.22)",
            borderColor: "rgba(102, 192, 244, 0.5)",
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          {loading ? "Reading…" : !ocrReady ? "Setup OCR" : "Capture"}
        </DialogButton>
        <DialogButton
          aria-label="Choose capture region"
          onClick={() => {
            setShowRegionDrawer((prev) => !prev);
            setShowEditDrawer(false);
          }}
          style={{
            boxSizing: "border-box",
            width: "auto",
            minWidth: 0,
            maxWidth: "88px",
            minHeight: "32px",
            margin: 0,
            padding: "6px 7px",
            fontSize: "11px",
            background: showRegionDrawer ? "rgba(102, 192, 244, 0.2)" : undefined,
            borderColor: showRegionDrawer ? "rgba(102, 192, 244, 0.55)" : undefined,
            whiteSpace: "nowrap",
          }}
        >
          {shortRegion} ▾
        </DialogButton>
        <DialogButton
          onClick={handlePreview}
          aria-label="Preview capture box"
          style={{
            boxSizing: "border-box",
            width: "32px",
            minWidth: 0,
            maxWidth: "32px",
            minHeight: "32px",
            margin: 0,
            padding: "6px 0",
            fontSize: "12px",
            textAlign: "center",
          }}
        >
          👁
        </DialogButton>
        <DialogButton
          onClick={() => {
            setShowEditDrawer((prev) => !prev);
            setShowRegionDrawer(false);
          }}
          aria-label="Edit or enter text"
          style={{
            boxSizing: "border-box",
            width: "32px",
            minWidth: 0,
            maxWidth: "32px",
            minHeight: "32px",
            margin: 0,
            padding: "6px 0",
            fontSize: "12px",
            textAlign: "center",
            background: showEditDrawer ? "rgba(102, 192, 244, 0.2)" : undefined,
            borderColor: showEditDrawer ? "rgba(102, 192, 244, 0.55)" : undefined,
          }}
        >
          ✎
        </DialogButton>
      </Focusable>

      {showRegionDrawer && (
        <div style={{ background: "rgba(255,255,255,0.04)", borderRadius: "4px", padding: "2px 6px" }}>
          <DropdownItem
            label="Capture Region"
            rgOptions={REGION_OPTIONS}
            selectedOption={ocrMode}
            onChange={(opt) => {
              void handleModeChange(opt.data);
              setShowRegionDrawer(false);
            }}
            bottomSeparator="none"
          />
        </div>
      )}

      {showEditDrawer && (
        <div style={{ display: "flex", flexDirection: "column", gap: "4px" }}>
          {speakerToRestore && (
            <DialogButton
              onClick={() => setText(speakerToRestore + text)}
              style={{ width: "100%", padding: "4px 8px", fontSize: "11px" }}
            >
              Include {speakerToRestore}
            </DialogButton>
          )}
          <Focusable
            flow-children="horizontal"
            style={{ display: "grid", gridTemplateColumns: "minmax(0, 1fr) auto", gap: "6px", alignItems: "center" }}
          >
            <TextField
              placeholder="Enter or edit Japanese text…"
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
            <DialogButton
              disabled={!text.trim() || analyzing || loading || !manualLookupReady}
              onClick={() => { void handleManualLookup(); }}
              style={{ boxSizing: "border-box", width: "auto", minWidth: 0, margin: 0, padding: "6px 10px", fontSize: "12px", whiteSpace: "nowrap" }}
            >
              {analyzing ? "…" : "Go"}
            </DialogButton>
          </Focusable>
        </div>
      )}

      {error && (
        <div role="alert" style={{ color: "#ff9b9b", fontSize: "11px" }}>
          {error}
        </div>
      )}
    </div>
  );
};
