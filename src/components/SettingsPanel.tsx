import { useEffect, useLayoutEffect, useState, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ToggleField,
  SliderField,
  DropdownItem,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { useQuickAccessVisible } from "@decky/api";
import { shortcutManager, resolveRegionBox } from "../utils/shortcutManager";
import { AiSettings } from "./AiSettings";
import { DictionarySettings } from "./DictionarySettings";
import { DownloadManager } from "./DownloadManager";
import { OcrSettings } from "./OcrSettings";
import type { AIStatus, CustomDictInfo, EngineStatus, Settings } from "../utils/types";

interface SettingsPanelProps {
  engineStatus?: EngineStatus | null;
  onInstalled?: () => void;
  onPreviewRegion?: () => void;
  onTestCapture?: () => void;
}

export const SettingsPanel: FC<SettingsPanelProps> = ({
  engineStatus,
  onInstalled,
  onPreviewRegion,
  onTestCapture,
}) => {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [saving, setSaving] = useState(false);
  const [importStatus, setImportStatus] = useState<string | null>(null);
  const [customDicts, setCustomDicts] = useState<CustomDictInfo[]>([]);
  const [aiStatus, setAiStatus] = useState<AIStatus | null>(null);

  // Decky keeps this tab mounted when Quick Access closes.
  const quickAccessVisible = useQuickAccessVisible();
  useLayoutEffect(() => {
    if (!quickAccessVisible) return;
    shortcutManager.setSettingsVisible(true);
    return () => shortcutManager.setSettingsVisible(false);
  }, [quickAccessVisible]);

  const refreshCustomDicts = () => {
    call<[], CustomDictInfo[]>("get_custom_dicts")
      .then(setCustomDicts)
      .catch(() => {});
  };

  const refreshAiStatus = () => {
    call<[], AIStatus>("get_ai_status")
      .then(setAiStatus)
      .catch(() => {});
    refreshCustomDicts();
  };

  useEffect(() => {
    let settled = false;
    const stallTimer = setTimeout(() => {
      if (!settled) {
        setImportStatus("Backend is still starting or failed to respond. Check Decky logs or reopen Settings.");
      }
    }, 6000);
    call<[], Settings>("get_settings")
      .then((loaded) => {
        settled = true;
        clearTimeout(stallTimer);
        setSettings(loaded);
      })
      .catch((e) => {
        settled = true;
        clearTimeout(stallTimer);
        setImportStatus("Could not load settings. Reopen this tab to retry: " + String(e));
      });
    refreshAiStatus();
    return () => {
      settled = true;
      clearTimeout(stallTimer);
    };
  }, []);

  const updateSettingsBatch = async (patch: Partial<Settings>) => {
    if (!settings) return;
    const optimistic = { ...settings, ...patch };
    if (
      "ocr_mode" in patch ||
      "custom_region_x" in patch ||
      "custom_region_y" in patch ||
      "custom_region_w" in patch ||
      "custom_region_h" in patch
    ) {
      shortcutManager.showRegionPreview(
        resolveRegionBox(optimistic),
        Boolean(shortcutManager.getState().regionPreview.pinned)
      );
    }
    setSaving(true);
    try {
      const updated = await call<[dict: Record<string, any>], Settings>(
        "update_settings",
        patch as Record<string, any>
      );
      setSettings(updated);
      if ("hotkey_trigger" in patch) shortcutManager.setTrigger(updated.hotkey_trigger);
    } catch (e) {
      setImportStatus("Could not save settings: " + String(e));
    }
    setSaving(false);
  };

  const updateSetting = (key: keyof Settings, value: any) =>
    updateSettingsBatch({ [key]: value });

  if (!settings) {
    return (
      <PanelSection title="⚙️ Settings">
        <PanelSectionRow>
          <div style={{ textAlign: "center", opacity: 0.5 }}>
            {importStatus || "Loading settings…"}
          </div>
        </PanelSectionRow>
      </PanelSection>
    );
  }

  return (
    <>
      <OcrSettings
        settings={settings}
        onUpdateSetting={updateSetting}
        onUpdateBatch={updateSettingsBatch}
        onError={setImportStatus}
      />

      <PanelSection title="📖 Dictionary Display">
        <PanelSectionRow>
          <ToggleField
            label="Auto Word Segmentation"
            description="Break text into individual words automatically"
            checked={settings.auto_segment}
            onChange={(v) => updateSetting("auto_segment", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Show Readings (Furigana)"
            description="Display kana readings above words"
            checked={settings.show_readings}
            onChange={(v) => updateSetting("show_readings", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Show Parts of Speech"
            description="Display grammatical categories"
            checked={settings.show_pos}
            onChange={(v) => updateSetting("show_pos", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Show Kanji Details"
            description="Meanings & readings for individual kanji"
            checked={settings.show_kanji_detail}
            onChange={(v) => updateSetting("show_kanji_detail", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Skip Particles"
            description="Don't look up は、が、を、に, etc."
            checked={settings.skip_particles}
            onChange={(v) => updateSetting("skip_particles", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Quick Toast Notification"
            description="Flash first result briefly on capture"
            checked={settings.toast_quick_result}
            onChange={(v) => updateSetting("toast_quick_result", v)}
          />
        </PanelSectionRow>

        {settings.toast_quick_result && (
          <>
            <PanelSectionRow>
              <SliderField
                label="Toast Duration"
                description={`${settings.toast_duration || 4} seconds`}
                min={2}
                max={8}
                step={1}
                value={settings.toast_duration || 4}
                onChange={(v) => updateSetting("toast_duration", v)}
                notchCount={7}
                notchLabels={[
                  { notchIndex: 0, label: "2s" },
                  { notchIndex: 2, label: "4s" },
                  { notchIndex: 6, label: "8s" },
                ]}
              />
            </PanelSectionRow>

            <PanelSectionRow>
              <DropdownItem
                label="Toast Content"
                rgOptions={[
                  { label: "Full (Word, Reading & Meaning)", data: "full" },
                  { label: "Compact (Word & Reading)", data: "compact" },
                ]}
                selectedOption={settings.toast_detail || "full"}
                onChange={(opt) => updateSetting("toast_detail", opt.data)}
              />
            </PanelSectionRow>
          </>
        )}
      </PanelSection>

      <PanelSection title="🔬 Advanced">
        <PanelSectionRow>
          <SliderField
            label="Max Results per Word"
            description={`Currently: ${settings.max_results}`}
            min={1}
            max={10}
            step={1}
            value={settings.max_results}
            onChange={(v) => updateSetting("max_results", v)}
            notchCount={10}
            notchLabels={[
              { notchIndex: 0, label: "1" },
              { notchIndex: 4, label: "5" },
              { notchIndex: 9, label: "10" },
            ]}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Log OCR Text Preview"
            description="Include recognized text snippets in plugin logs (off by default for privacy)"
            checked={!!settings.log_ocr_text}
            onChange={(v) => updateSetting("log_ocr_text", v)}
          />
        </PanelSectionRow>
      </PanelSection>

      <AiSettings
        settings={settings}
        aiStatus={aiStatus}
        onRefreshAiStatus={refreshAiStatus}
        onUpdateSetting={updateSetting}
      />

      <DictionarySettings
        settings={settings}
        customDicts={customDicts}
        saving={saving}
        importStatus={importStatus}
        setImportStatus={setImportStatus}
        onRefreshCustomDicts={refreshCustomDicts}
        onUpdateSetting={updateSetting}
      />

      <DownloadManager
        engineStatus={engineStatus}
        onInstalled={onInstalled}
        onPreviewRegion={onPreviewRegion}
        onTestCapture={onTestCapture}
      />
    </>
  );
};
