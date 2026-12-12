import { surfaceReading } from "../utils/readings";
import { useState, useEffect, useRef, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ButtonItem,
  Focusable,
  DialogButton,
} from "@decky/ui";
import { call, trace } from "../utils/diagnostics";
import { toaster, useQuickAccessVisible } from "@decky/api";
import { captureMethod, resolveRegionBox, runningAppId, shortcutManager, tagDialogue } from "../utils/shortcutManager";
import { OCRPanel } from "./OCRPanel";
import { DictionaryResults } from "./DictionaryResults";
import { VocabList } from "./VocabList";
import { SettingsPanel } from "./SettingsPanel";
import { DownloadManager } from "./DownloadManager";
import type { AnalysisResult, EngineStatus, Settings } from "../utils/types";

type Tab = "read" | "vocab" | "settings" | "setup";

const TAB_LABELS: Record<Tab, string> = {
  read: "📖 Read",
  vocab: "📚 Vocab",
  settings: "⚙️ Settings",
  setup: "📥 Setup",
};

export const MainPanel: FC = () => {
  const quickAccessVisible = useQuickAccessVisible();
  useEffect(() => {
    shortcutManager.setQuickAccessVisible(quickAccessVisible);
    return () => shortcutManager.setQuickAccessVisible(false);
  }, [quickAccessVisible]);
  const [activeTab, setActiveTab] = useState<Tab>("read");
  const [analysisResult, setAnalysisResult] = useState<AnalysisResult | null>(null);
  const [text, setText] = useState("");
  const [loading, setLoading] = useState(false);
  const [engineStatus, setEngineStatus] = useState<EngineStatus | null>(null);
  const didInitialSetupCheck = useRef(false);
  const statusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const refreshEngineStatus = () => {
    if (statusTimerRef.current) {
      clearTimeout(statusTimerRef.current);
      statusTimerRef.current = null;
    }
    call<[], EngineStatus>("get_engine_status")
      .then((status) => {
        setEngineStatus(status);
        if (status.loading) {
          statusTimerRef.current = setTimeout(() => {
            refreshEngineStatus();
          }, 700);
          return;
        }
        if (!didInitialSetupCheck.current) {
          didInitialSetupCheck.current = true;
          if (!status.segmentation || !status.dictionary) {
            setActiveTab("setup");
          }
        }
      })
      .catch(() => {});
  };

  useEffect(() => {
    let previous: AnalysisResult | null = null;
    return shortcutManager.subscribe(({ result }) => {
      if (result?.raw_text && result !== previous) {
        previous = result;
        setText(result.raw_text);
        setAnalysisResult(result);
      }
    });
  }, []);

  useEffect(() => {
    trace("ui.tab", activeTab);
  }, [activeTab]);

  useEffect(() => {
    trace("ui.mount");
    return () => trace("ui.unmount");
  }, []);

  useEffect(() => {
    refreshEngineStatus();
    return () => {
      if (statusTimerRef.current) {
        clearTimeout(statusTimerRef.current);
        statusTimerRef.current = null;
      }
    };
  }, []);

  const handlePreviewRegion = async () => {
    try {
      const settings = await call<[], Settings>("get_settings");
      shortcutManager.showRegionPreview(resolveRegionBox(settings || {}), false);
    } catch {
      shortcutManager.showRegionPreview(resolveRegionBox({}), false);
    }
  };

  const handleCapture = async (region?: any, mode?: "ocr" | "live" | "frame" | "calibrate") => {
    setLoading(true);
    setActiveTab("read");
    try {
      const appId = runningAppId();
      const action = mode ?? (region ? "ocr" : captureMethod(await call<[], Settings>("get_settings"), appId));
      const result = action === "live" || action === "frame"
        ? tagDialogue(await call<[string, boolean, boolean], AnalysisResult>(
            "capture_live_dialogue", appId, false, action === "frame"))
        : await call<[any, string, boolean], AnalysisResult>(
            "capture_and_analyze", region ?? null, appId, action === "calibrate");
      setAnalysisResult(result);
      if (result.raw_text) setText(result.raw_text);
      if (!result.error) {
        try {
          const settings = await call<[], Settings>("get_settings");
          if (settings.toast_quick_result && result.words) {
            const firstValid = result.words.find(
              (w) => !w.skipped && w.lookup?.entries && w.lookup.entries.length > 0
            );
            if (firstValid && firstValid.lookup?.entries?.[0]) {
              const entry = firstValid.lookup.entries[0];
              const reading = surfaceReading(firstValid.word);
              const gloss = entry.senses?.[0]?.glosses?.slice(0, 2).join(", ");
              const isCompact = settings.toast_detail === "compact";
              const durationMs = (settings.toast_duration || 4) * 1000;

              toaster.toast({
                title: `Decky Yomi: ${firstValid.word.surface} ${reading ? `(${reading})` : ""}`,
                body: isCompact ? (reading || "Word detected") : (gloss || "Looked up successfully"),
                duration: durationMs,
              });
            } else if (result.raw_text) {
              toaster.toast({
                title: "Decky Yomi — Text Detected",
                body: result.raw_text.slice(0, 50),
                duration: (settings.toast_duration || 4) * 1000,
              });
            }
          }
        } catch {
          // Ignore toast errors if not available
        }
      } else {
        toaster.toast({
          title: "Decky Yomi — Error",
          body: result.error,
          duration: 4000,
        });
      }
    } catch (e) {
      console.error("Decky Yomi: capture failed", e);
      setAnalysisResult({
        error: `Frontend error: ${e}`,
        raw_text: "",
        words: [],
        image_path: "",
        timestamp: new Date().toISOString(),
      });
    }
    refreshEngineStatus();
    setLoading(false);
  };

  const handleAdjustRegion = async () => {
    await handlePreviewRegion();
    setActiveTab("settings");
  };

  const enginesLoading = Boolean(engineStatus?.loading);
  const missingRequired =
    engineStatus !== null &&
    !enginesLoading &&
    (!engineStatus.ocr || !engineStatus.segmentation || !engineStatus.dictionary);
  const manualLookupReady =
    engineStatus !== null && engineStatus.segmentation && engineStatus.dictionary;
  const visibleTabs: Tab[] =
    missingRequired || activeTab === "setup"
      ? ["setup", "read", "vocab", "settings"]
      : ["read", "vocab", "settings"];

  return (
    <div style={{ boxSizing: "border-box", width: "100%", maxWidth: "100%", minWidth: 0, padding: "0 12px 80px" }}>
      {enginesLoading && (
        <PanelSection>
          <PanelSectionRow>
            <div
              role="status"
              style={{
                padding: "8px 12px",
                background: "rgba(88, 166, 255, 0.14)",
                borderRadius: "8px",
                fontSize: "12px",
                border: "1px solid rgba(88, 166, 255, 0.35)",
              }}
            >
              ⏳ Loading {engineStatus?.loading_component || "Japanese engines"}...
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}
      {/* First-run / missing engine status banner */}
      {missingRequired && activeTab !== "setup" && (
        <PanelSection>
          <PanelSectionRow>
            <div
              style={{
                padding: "8px 12px",
                background: "rgba(255, 165, 0, 0.15)",
                borderRadius: "8px",
                fontSize: "12px",
                border: "1px solid rgba(255, 165, 0, 0.3)",
              }}
            >
              ⚠️ {manualLookupReady
                ? "Live Dialogue and manual lookup are available. Install OCR only for screen capture."
                : "Required engines are not downloaded yet."}
              <div style={{ marginTop: "6px" }}>
                <ButtonItem layout="below" onClick={() => setActiveTab("setup")}>
                  📥 Open Setup
                </ButtonItem>
              </div>
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {/* Tab Navigation */}
      <PanelSection>
        <Focusable
          style={{
            display: "grid",
            gridTemplateColumns: `repeat(${visibleTabs.length}, minmax(0, 1fr))`,
            gap: "4px",
            padding: "0",
          }}
        >
          {visibleTabs.map((tab) => (
            <DialogButton
              style={{
                boxSizing: "border-box",
                width: "100%",
                minWidth: 0,
                margin: 0,
                padding: "10px 4px",
                textAlign: "center",
                fontSize: 12,
                boxShadow: activeTab === tab ? "inset 0 -3px #66c0f4" : "none",
              }}
              key={tab}
              onClick={() => setActiveTab(tab)}
            >
              {TAB_LABELS[tab]}
            </DialogButton>
          ))}
        </Focusable>
      </PanelSection>

      {/* Tab Content */}
      {activeTab === "read" && (
        <>
          <OCRPanel
            text={text}
            speakerToRestore={text === analysisResult?.raw_text ? analysisResult.ocr_speaker : undefined}
            setText={setText}
            onCapture={handleCapture}
            loading={loading}
            engineStatus={engineStatus}
            onAnalyze={(result) => {
              setAnalysisResult(result);
              refreshEngineStatus();
            }}
          />
          <DictionaryResults
            result={analysisResult}
            engineStatus={engineStatus}
            onRetry={() => { void handleCapture(); }}
            onAdjustRegion={() => { void handleAdjustRegion(); }}
            onOpenSetup={() => setActiveTab(missingRequired ? "setup" : "settings")}
          />
        </>
      )}

      {activeTab === "vocab" && <VocabList />}

      {activeTab === "settings" && (
        <SettingsPanel
          engineStatus={engineStatus}
          onInstalled={refreshEngineStatus}
          onPreviewRegion={() => { void handlePreviewRegion(); }}
          onTestCapture={() => { void handleCapture(undefined, "ocr"); }}
        />
      )}

      {activeTab === "setup" && (
        <DownloadManager
          isFirstRun
          engineStatus={engineStatus}
          onInstalled={refreshEngineStatus}
          onPreviewRegion={() => { void handlePreviewRegion(); }}
          onTestCapture={() => { void handleCapture(undefined, "ocr"); }}
        />
      )}
    </div>
  );
};
