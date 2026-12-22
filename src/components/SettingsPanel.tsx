import { useEffect, useLayoutEffect, useState, FC } from "react";
import {
  PanelSection,
  PanelSectionRow,
  ToggleField,
  SliderField,
  DropdownItem,
  ButtonItem,
  DialogButton,
  Focusable,
  TextField,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import { openFilePicker, FileSelectionType, toaster, useQuickAccessVisible } from "@decky/api";
import { DownloadManager } from "./DownloadManager";
import { shortcutManager, resolveRegionBox } from "../utils/shortcutManager";
import type { AIStatus, CustomDictInfo, EngineStatus, Settings, YoloxStatus } from "../utils/types";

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
  const [installingReader, setInstallingReader] = useState(false);
  const [installingYolox, setInstallingYolox] = useState(false);
  const [yoloxStatus, setYoloxStatus] = useState<YoloxStatus | null>(null);
  const [saving, setSaving] = useState(false);
  const [importingDict, setImportingDict] = useState(false);
  const [importStatus, setImportStatus] = useState<string | null>(null);
  const [customDicts, setCustomDicts] = useState<CustomDictInfo[]>([]);
  const [pinPreview, setPinPreview] = useState(false);
  const [aiStatus, setAiStatus] = useState<AIStatus | null>(null);
  const [detectingRegion, setDetectingRegion] = useState(false);
  const [aiActionStatus, setAiActionStatus] = useState<string | null>(null);
  const [slmEndpointDraft, setSlmEndpointDraft] = useState("");
  const [slmModelDraft, setSlmModelDraft] = useState("");
  const [slmApiKeyDraft, setSlmApiKeyDraft] = useState("");
  const [availableModels, setAvailableModels] = useState<string[]>([]);
  const [fetchingModels, setFetchingModels] = useState(false);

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
    call<[], YoloxStatus>("get_yolox_status")
      .then(setYoloxStatus)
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
        setSlmEndpointDraft(loaded.ai_slm_endpoint ?? "");
        setSlmModelDraft(loaded.ai_slm_model ?? "");
        setSlmApiKeyDraft("");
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

  const latestYolox = yoloxStatus?.latest_version || "v5-lite";
  const yoloxUpdateAvailable = Boolean(
    yoloxStatus && (yoloxStatus.update_available ?? (yoloxStatus.verified && yoloxStatus.version !== latestYolox))
  );
  const yoloxBusy = installingYolox || Boolean(yoloxStatus?.installing);

  useEffect(() => {
    if (!yoloxBusy) return;
    let cancelled = false;
    const timer = setInterval(() => {
      call<[], YoloxStatus>("get_yolox_status")
        .then((status) => {
          if (!cancelled) setYoloxStatus(status);
        })
        .catch(() => {});
    }, 400);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [yoloxBusy]);

  const handleInstallYolox = async (enableAfter: boolean) => {
    setInstallingYolox(true);
    try {
      const result = await call<[], YoloxStatus & { ok?: boolean }>("install_yolox");
      setYoloxStatus(result);
      if (!result.ok) {
        if (enableAfter && result.verified) {
          await updateSetting("enable_yolox_speakers", true);
          toaster.toast({
            title: "Decky Yomi",
            body: result.error || `Using verified ${result.version} offline.`,
          });
          return;
        }
        throw new Error(result.error || "YOLOX model unavailable");
      }
      onInstalled?.();
      if (enableAfter) {
        await updateSetting("enable_yolox_speakers", true);
      } else {
        toaster.toast({
          title: "Decky Yomi",
          body: `Speaker Lite upgraded to ${result.version}.`,
        });
      }
    } catch (error) {
      toaster.toast({ title: "Decky Yomi", body: String(error) });
    } finally {
      setInstallingYolox(false);
    }
  };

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
      shortcutManager.showRegionPreview(resolveRegionBox(optimistic), pinPreview);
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

  const handleAutoDetectRegion = async () => {
    setDetectingRegion(true);
    setImportStatus(null);
    try {
      const res = await call<
        [],
        {
          success: boolean;
          region?: { x: number; y: number; w: number; h: number };
          box_count?: number;
          error?: string;
        }
      >("detect_dialogue_region");
      if (res.success && res.region) {
        const wPct = Math.max(5, Math.min(100, Math.round(res.region.w)));
        const hPct = Math.max(5, Math.min(100, Math.round(res.region.h)));
        const xPct = Math.max(0, Math.min(100 - wPct, Math.round(res.region.x)));
        const yPct = Math.max(0, Math.min(100 - hPct, Math.round(res.region.y)));
        await updateSettingsBatch({
          ocr_mode: "custom",
          custom_region_x: xPct,
          custom_region_y: yPct,
          custom_region_w: wPct,
          custom_region_h: hPct,
        });
        toaster.toast({
          title: "Decky Yomi",
          body: `Dialogue box locked: ${xPct}%, ${yPct}% (${wPct}%×${hPct}%)`,
        });
      } else {
        toaster.toast({
          title: "Decky Yomi",
          body: res.error || "No dialogue text boxes detected on screen",
        });
      }
    } catch (e) {
      toaster.toast({ title: "Decky Yomi", body: "Auto-detect failed: " + String(e) });
    }
    setDetectingRegion(false);
  };

  const handleImportYomitanDict = async () => {
    setImportingDict(true);
    setImportStatus(null);
    try {
      const res = await openFilePicker(
        FileSelectionType.FILE,
        "/home/deck",
        true,
        false,
        undefined,
        ["zip"]
      );

      const targetPath = res.realpath || res.path;
      if (targetPath) {
        setImportStatus(`Importing ${targetPath.split("/").pop()}...`);
        const result = await call<[string], { imported: boolean; title?: string; terms?: number; ignored_banks?: string[]; error?: string }>(
          "import_yomitan_dict",
          targetPath
        );

        if (result.imported) {
          const skipped = result.ignored_banks?.length ? ` · Skipped banks: ${result.ignored_banks.join(", ")}` : "";
          const msg = `Imported "${result.title}" (${result.terms} terms)${skipped}`;
          setImportStatus(`✅ ${msg}`);
          refreshCustomDicts();
          try {
            toaster.toast({
              title: "Decky Yomi",
              body: msg,
              duration: 4000,
            });
          } catch {}
        } else {
          setImportStatus(`❌ Import failed: ${result.error}`);
        }
      }
    } catch (e) {
      console.error("Yomitan dict file picker failed:", e);
      setImportStatus("Import cancelled or failed");
    }
    setImportingDict(false);
  };

  const handleDownloadPixivDict = async () => {
    setImportingDict(true);
    setImportStatus("Downloading & importing Pixiv Encyclopedia (Full)... This may take a few minutes.");
    try {
      const result = await call<[string], { imported: boolean; title?: string; terms?: number; error?: string }>(
        "download_pixiv_dict",
        "full"
      );
      if (result.imported) {
        const msg = `Imported "${result.title}" (${result.terms?.toLocaleString()} terms)`;
        setImportStatus(`✅ ${msg}`);
        refreshCustomDicts();
        try {
          toaster.toast({
            title: "Decky Yomi",
            body: msg,
            duration: 4000,
          });
        } catch {}
      } else {
        setImportStatus(`❌ Pixiv download failed: ${result.error}`);
      }
    } catch (e) {
      setImportStatus(`❌ Pixiv download failed: ${String(e)}`);
    }
    setImportingDict(false);
  };

  const handleDeleteCustomDict = async (table: string, name: string) => {
    try {
      const res = await call<[string], { deleted: boolean; error?: string }>("delete_custom_dict", table);
      if (res.deleted) {
        setImportStatus(`Removed "${name}"`);
        if (settings?.dict_priority_order?.includes(table)) {
          updateSetting(
            "dict_priority_order",
            settings.dict_priority_order.filter((id) => id !== table)
          );
        }
        refreshCustomDicts();
      } else if (res.error) {
        setImportStatus(`❌ ${res.error}`);
      }
    } catch (e) {
      setImportStatus(`❌ Could not remove "${name}": ${String(e)}`);
    }
  };

  const getOrderedDictionaries = () => {
    const customFirst = settings?.custom_dict_priority ?? true;
    const defaultSortedCustom = [...customDicts].sort((a, b) => {
      const aPixiv = a.name.toLowerCase().includes("pixiv") ? 0 : 1;
      const bPixiv = b.name.toLowerCase().includes("pixiv") ? 0 : 1;
      return aPixiv - bPixiv || a.name.localeCompare(b.name);
    });
    const customItems = defaultSortedCustom.map((d) => ({
      id: d.table,
      label: d.name,
      terms: d.terms,
      isCustom: true,
    }));
    const jmdictItem = { id: "jmdict", label: "JMdict (Built-in)", terms: null as number | null, isCustom: false };
    const defaultList = customFirst ? [...customItems, jmdictItem] : [jmdictItem, ...customItems];

    const savedOrder = settings?.dict_priority_order ?? [];
    if (!savedOrder.length) return defaultList;

    const byId = new Map(defaultList.map((d) => [d.id, d]));
    const ordered: typeof defaultList = [];
    for (const id of savedOrder) {
      const item = byId.get(id);
      if (item) {
        ordered.push(item);
        byId.delete(id);
      }
    }
    for (const item of defaultList) {
      if (byId.has(item.id)) ordered.push(item);
    }
    return ordered;
  };

  const moveDictionary = (dictId: string, delta: -1 | 1) => {
    const ordered = getOrderedDictionaries();
    const idx = ordered.findIndex((d) => d.id === dictId);
    const targetIdx = idx + delta;
    if (idx < 0 || targetIdx < 0 || targetIdx >= ordered.length) return;
    const nextOrder = ordered.map((d) => d.id);
    [nextOrder[idx], nextOrder[targetIdx]] = [nextOrder[targetIdx], nextOrder[idx]];
    updateSetting("dict_priority_order", nextOrder);
  };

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
      {/* ── Hardware Controls & Shortcuts ── */}
      <PanelSection title="🎮 In-Game Shortcut & Overlay">
        <PanelSectionRow>
          <DropdownItem
            label="In-Game Shortcut Button"
            description="Hold for 0.5s to capture dialogue & show overlay without opening QAM"
            rgOptions={[
              { label: "L4 (Rear Left Upper)", data: "L4" },
              { label: "R4 (Rear Right Upper)", data: "R4" },
              { label: "L5 (Rear Left Lower)", data: "L5" },
              { label: "R5 (Rear Right Lower)", data: "R5" },
              { label: "Select / View Button", data: "select" },
              { label: "Disabled", data: "none" },
            ]}
            selectedOption={settings.hotkey_trigger || "L4"}
            onChange={(opt) => updateSetting("hotkey_trigger", opt.data)}
          />
        </PanelSectionRow>
      </PanelSection>

      {/* ── OCR Engine & Processing ── */}
      <PanelSection title="🔧 OCR & Pre-Processing">
        <PanelSectionRow>
          <DropdownItem
            label="OCR Engine"
            description="MeikiOCR is much faster and trained for game/VN text; Manga-OCR is best for manga"
            rgOptions={[
              { label: "MeikiOCR (Fast Game/VN ONNX)", data: "meikiocr" },
              { label: "Manga-OCR (Vertical Manga / PyTorch)", data: "manga_ocr" },
            ]}
            selectedOption={settings.ocr_engine || "meikiocr"}
            onChange={(opt) => updateSetting("ocr_engine", opt.data)}
          />
        </PanelSectionRow>


        <PanelSectionRow>
          <DropdownItem
            label="Capture Region Preset"
            description="Area of screen fed into Japanese OCR"
            rgOptions={[
              { label: "Auto-Detect Dialogue Box (AI)", data: "auto" },
              { label: "VN Dialogue Box (Bottom 30%)", data: "bottom_30" },
              { label: "VN Dialogue Box (Bottom 40%)", data: "bottom_40" },
              { label: "Screen Center (50%)", data: "center" },
              { label: "Custom Region (Sliders)", data: "custom" },
              { label: "Full Screen (100%)", data: "fullscreen" },
            ]}
            selectedOption={
              settings.ocr_mode === "region" ? "bottom_30" : (settings.ocr_mode || "bottom_30")
            }
            onChange={(opt) => updateSetting("ocr_mode", opt.data)}
          />
        </PanelSectionRow>

        {(() => {
          const box = resolveRegionBox(settings);
          return (
            <>
              <PanelSectionRow>
                <div style={{ width: "100%", padding: "4px 0" }}>
                  <div
                    style={{
                      position: "relative",
                      width: "100%",
                      aspectRatio: "16 / 10",
                      background: "linear-gradient(135deg, #121722 0%, #1b2434 100%)",
                      borderRadius: "6px",
                      border: "1px solid rgba(255,255,255,0.18)",
                      overflow: "hidden",
                    }}
                  >
                    <div
                      style={{
                        position: "absolute",
                        left: `${box.x}%`,
                        top: `${box.y}%`,
                        width: `${box.w}%`,
                        height: `${box.h}%`,
                        border: "1.5px dashed #58a6ff",
                        background: "rgba(88, 166, 255, 0.16)",
                        boxSizing: "border-box",
                      }}
                    >
                      <div style={{ position: "absolute", left: 0, right: 0, top: "50%", borderTop: "1px solid rgba(255, 215, 0, 0.55)" }} />
                      <div style={{ position: "absolute", top: 0, bottom: 0, left: "50%", borderLeft: "1px solid rgba(255, 215, 0, 0.45)" }} />
                    </div>
                    <div
                      style={{
                        position: "absolute",
                        bottom: "4px",
                        right: "6px",
                        fontSize: "10px",
                        color: "rgba(255,255,255,0.75)",
                        background: "rgba(0,0,0,0.55)",
                        padding: "1px 5px",
                        borderRadius: "4px",
                      }}
                    >
                      {box.x}%, {box.y}% · {box.w}%×{box.h}%
                    </div>
                  </div>
                </div>
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={detectingRegion}
                  onClick={() => { void handleAutoDetectRegion(); }}
                >
                  {detectingRegion ? "⏳ Scanning Screen..." : "🎯 Auto-Detect Dialogue Box"}
                </ButtonItem>
              </PanelSectionRow>
              <PanelSectionRow>
                <ToggleField
                  label="Show Helper Lines on Screen"
                  description="Overlay guide lines over the game while positioning"
                  checked={pinPreview}
                  onChange={(v) => {
                    setPinPreview(v);
                    if (v) {
                      shortcutManager.showRegionPreview(box, true);
                    } else {
                      shortcutManager.hideRegionPreview();
                    }
                  }}
                />
              </PanelSectionRow>
            </>
          );
        })()}

        {settings.ocr_mode === "custom" && (
          <>
            <PanelSectionRow>
              <div style={{ fontSize: "12px", opacity: 0.85, padding: "2px 0" }}>
                📐 Custom Box: ({settings.custom_region_x ?? 0}%, {settings.custom_region_y ?? 70}%) — Size: {settings.custom_region_w ?? 100}% × {settings.custom_region_h ?? 30}%
              </div>
            </PanelSectionRow>
            <PanelSectionRow>
              <SliderField
                label="Left Offset (X)"
                description={`${settings.custom_region_x ?? 0}% from left`}
                min={0}
                max={90}
                step={5}
                value={settings.custom_region_x ?? 0}
                onChange={(v) => updateSetting("custom_region_x", v)}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <SliderField
                label="Top Offset (Y)"
                description={`${settings.custom_region_y ?? 70}% from top`}
                min={0}
                max={90}
                step={5}
                value={settings.custom_region_y ?? 70}
                onChange={(v) => updateSetting("custom_region_y", v)}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <SliderField
                label="Box Width"
                description={`${settings.custom_region_w ?? 100}% width`}
                min={10}
                max={100}
                step={5}
                value={settings.custom_region_w ?? 100}
                onChange={(v) => updateSetting("custom_region_w", v)}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <SliderField
                label="Box Height"
                description={`${settings.custom_region_h ?? 30}% height`}
                min={10}
                max={100}
                step={5}
                value={settings.custom_region_h ?? 30}
                onChange={(v) => updateSetting("custom_region_h", v)}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                onClick={async () => {
                  await updateSetting("custom_region_x", 0);
                  await updateSetting("custom_region_y", 70);
                  await updateSetting("custom_region_w", 100);
                  await updateSetting("custom_region_h", 30);
                }}
              >
                Reset Custom Box to Bottom 30%
              </ButtonItem>
            </PanelSectionRow>
          </>
        )}



        <PanelSectionRow>
          <ToggleField
            label="Enhance Contrast"
            description="Boosts text contrast in transparent dialogue boxes"
            checked={settings.ocr_preprocess ?? true}
            onChange={(v) => updateSetting("ocr_preprocess", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Auto-Copy to Clipboard"
            description="Copies extracted sentence to Linux clipboard (wl-copy)"
            checked={settings.auto_copy_clipboard ?? false}
            onChange={(v) => updateSetting("auto_copy_clipboard", v)}
          />
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="OCR Accuracy">
        <PanelSectionRow>
          <ToggleField
            label="Filter Game HUD & UI Noise"
            description="Drop RPG status bars, HP/Gold counters, and button hints before word lookup"
            checked={settings.enable_hud_filter !== false}
            onChange={(v) => updateSetting("enable_hud_filter", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Remember Dialogue Area"
            description="Auto remembers the dialogue area per game. In Bottom 40% and Auto, Speaker Lite can reread names where they appeared before."
            checked={!!settings.enable_roi_cache}
            onChange={(v) => updateSetting("enable_roi_cache", v)}
          />
        </PanelSectionRow>

        {(["enable_vocr6_retry", "enable_textspot_names"] as const).map((key) => {
          const detect = key === "enable_textspot_names";
          return (
            <PanelSectionRow key={key}>
              <ToggleField
                label={detect ? "Suggest Missed Speakers" : "Retry Uncertain Speaker Names"}
                description={detect
                  ? "Experimental. Downloads TextSpot8 and VOCR6 Large (2.6 MB) from GitHub for non-commercial use. Suggestions leave the dialogue intact."
                  : "Experimental. Downloads VOCR6 Large (2.5 MB) from GitHub for non-commercial use. Suggestions run offline."}
                checked={!!settings[key]}
                disabled={installingReader || yoloxBusy || saving}
                onChange={async (enabled) => {
                  if (!enabled) return updateSetting(key, false);
                  setInstallingReader(true);
                  try {
                    const result = await call<[boolean], { ok?: boolean; error?: string }>("install_vocr6", detect);
                    if (!result.ok) throw new Error(result.error || "Model unavailable");
                    await updateSetting(key, true);
                  } catch (error) {
                    toaster.toast({ title: "Decky Yomi", body: String(error) });
                  } finally {
                    setInstallingReader(false);
                  }
                }}
              />
            </PanelSectionRow>
          );
        })}

        {settings.enable_textspot_names && ["bottom_40", "auto", "fullscreen"].includes(settings.ocr_mode || "") && (
          <>
            <PanelSectionRow>
              <ToggleField
                label="Try Extra Speaker Suggestions"
                description="Experimental. Checks unresolved names beside quoted dialogue in Bottom 40%, Auto, and Full Screen. Leaves dialogue intact. If name retries are on, close character scores trigger a second reading."
                checked={!!settings.enable_hybrid_speakers}
                disabled={installingReader || yoloxBusy || saving}
                onChange={(v) => updateSetting("enable_hybrid_speakers", v)}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField
                label="Try Visual Layout Detector (Speaker Lite)"
                description={yoloxBusy
                  ? `Downloading and verifying ${latestYolox} (${yoloxStatus?.percent ?? 0}%)...`
                  : yoloxUpdateAvailable
                    ? `Verified ${yoloxStatus?.version}. ${latestYolox} (3.5 MB) is available below; ${yoloxStatus?.version} keeps working offline.`
                    : `${yoloxStatus?.verified ? `Verified ${yoloxStatus.version}.` : `Downloads and verifies ${latestYolox} (3.5 MB).`} Finds missed names. With name retries on, repeated readings can also correct uncertain characters. The original stays available.`}
                checked={!!settings.enable_yolox_speakers}
                disabled={installingReader || yoloxBusy || saving}
                onChange={(enabled) => {
                  if (!enabled) return updateSetting("enable_yolox_speakers", false);
                  void handleInstallYolox(true);
                }}
              />
            </PanelSectionRow>
            {yoloxUpdateAvailable && (
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={installingReader || yoloxBusy || saving}
                  onClick={() => { void handleInstallYolox(false); }}
                >
                  {yoloxBusy
                    ? `⏳ Downloading Speaker Lite ${latestYolox} (${yoloxStatus?.percent ?? 0}%)...`
                    : `⬆️ Upgrade Speaker Lite to ${latestYolox} (3.5 MB)`}
                </ButtonItem>
              </PanelSectionRow>
            )}
          </>
        )}

        <PanelSectionRow>
          <ToggleField
            label="Fix Missing Voicing Marks"
            description="Use the dictionary to restore marks like ゛ and ゜ in words."
            checked={settings.enable_mecab_dakuten_fix !== false}
            onChange={(v) => updateSetting("enable_mecab_dakuten_fix", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Show Suggested Corrections"
            description="Choose a suggested change such as か to が. Select it again to undo."
            checked={settings.enable_soft_hints !== false}
            onChange={(v) => updateSetting("enable_soft_hints", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Retry Hard-to-Read Text"
            description="Try MangaOCR when MeikiOCR is unsure. This can take several seconds."
            checked={settings.auto_ocr_fallback !== false}
            onChange={(v) => updateSetting("auto_ocr_fallback", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ToggleField
            label="Wait for Stable Typewriter Text"
            description="Sample two close frames so animated dialogue finishes printing before OCR"
            checked={!!settings.stable_capture}
            onChange={(v) => updateSetting("stable_capture", v)}
          />
        </PanelSectionRow>

      </PanelSection>

      {/* ── Dictionary Display ── */}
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

      {/* ── Vocabulary & Mining ── */}
      

      {/* ── Advanced ── */}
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

      {/* ── Local AI & Memory (Experimental / Optional) ── */}
      <PanelSection title="🤖 Local AI & Memory">
        <PanelSectionRow>
          <SliderField
            label="AI CPU Thread Cap"
            description="Limits PyTorch / ONNX threads to protect game frame times"
            value={settings.ai_cpu_threads ?? 2}
            min={1}
            max={4}
            step={1}
            showValue={true}
            onChange={(v) => updateSetting("ai_cpu_threads", v)}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <SliderField
            label="Idle Model Unload"
            description="Free optional MangaOCR RAM after inactivity (0 = keep loaded)"
            value={settings.ai_idle_unload_seconds ?? 120}
            min={0}
            max={300}
            step={30}
            showValue={true}
            valueSuffix="s"
            onChange={(v) => updateSetting("ai_idle_unload_seconds", v)}
          />
        </PanelSectionRow>

        {aiStatus && (
          <PanelSectionRow>
            <div style={{ fontSize: "11px", opacity: 0.78, lineHeight: 1.45, width: "100%" }}>
              <div>
                MangaOCR RAM:{" "}
                <strong>
                  {aiStatus.manga_ocr_loaded
                    ? "Loaded"
                    : aiStatus.manga_ocr_deferred
                    ? "Deferred (0 MB)"
                    : "Not Loaded"}
                </strong>
              </div>
            </div>
          </PanelSectionRow>
        )}

        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={async () => {
              try {
                await call<[], { unloaded: boolean }>("unload_ai_models");
                setAiActionStatus("Unloaded optional OCR models from RAM.");
                refreshAiStatus();
              } catch (e) {
                setAiActionStatus("Unload failed: " + String(e));
              }
            }}
          >
            🧹 Unload Optional Models Now
          </ButtonItem>
        </PanelSectionRow>

        <PanelSectionRow>
          <TextField
            label="AI Endpoint URL"
            description="OpenAI-compatible HTTPS URL (Gemini, Groq, OpenRouter) or local/LAN Ollama"
            placeholder="https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
            mustBeURL={false}
            value={slmEndpointDraft}
            onChange={(e) => setSlmEndpointDraft(e.target.value)}
            onBlur={() => {
              const trimmed = slmEndpointDraft.trim();
              if (trimmed !== (settings.ai_slm_endpoint ?? "")) {
                void updateSetting("ai_slm_endpoint", trimmed);
              }
            }}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <TextField
            label="AI Model Name"
            placeholder="qwen/qwen3.8-27b"
            value={slmModelDraft}
            onChange={(e) => setSlmModelDraft(e.target.value)}
            onBlur={() => {
              const trimmed = slmModelDraft.trim();
              setSlmModelDraft(trimmed);
              if (trimmed !== (settings.ai_slm_model ?? "")) {
                void updateSetting("ai_slm_model", trimmed);
              }
            }}
          />
        </PanelSectionRow>

        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={fetchingModels}
            onClick={async () => {
              setFetchingModels(true);
              setAiActionStatus("Fetching models from endpoint...");
              try {
                const res = await call<[string], { ok: boolean; models: string[]; error?: string }>(
                  "list_ai_models",
                  slmEndpointDraft.trim() || settings.ai_slm_endpoint || ""
                );
                if (res.ok && res.models.length > 0) {
                  setAvailableModels(res.models);
                  setAiActionStatus(`Loaded ${res.models.length} models.`);
                } else {
                  setAvailableModels([]);
                  setAiActionStatus(res.error || "No models returned by endpoint.");
                }
              } catch (e) {
                setAiActionStatus("Failed to fetch models: " + String(e));
              }
              setFetchingModels(false);
            }}
          >
            {fetchingModels ? "⏳ Fetching Models..." : "🔄 Fetch Available Models"}
          </ButtonItem>
        </PanelSectionRow>

        {availableModels.length > 0 && (
          <PanelSectionRow>
            <DropdownItem
              label="Select Fetched Model"
              rgOptions={availableModels.map((m) => ({ data: m, label: m }))}
              selectedOption={slmModelDraft || availableModels[0]}
              onChange={(opt) => {
                const chosen = String(opt.data);
                setSlmModelDraft(chosen);
                void updateSetting("ai_slm_model", chosen);
              }}
            />
          </PanelSectionRow>
        )}

        <PanelSectionRow>
          <TextField
            label={settings.ai_slm_api_key_set ? "API Key (Stored Securely)" : "API Key (Optional)"}
            description="Saved to owner-only secrets.json (0600), never in config.json"
            placeholder={settings.ai_slm_api_key_set ? "•••••••• (enter new key to replace)" : "AIza... or gsk_... or sk-or-..."}
            bIsPassword={true}
            value={slmApiKeyDraft}
            onChange={(e) => setSlmApiKeyDraft(e.target.value)}
            onBlur={() => {
              const trimmed = slmApiKeyDraft.trim();
              if (trimmed) {
                setSlmApiKeyDraft("");
                void updateSetting("ai_slm_api_key", trimmed);
                setAiActionStatus("API key saved securely.");
              }
            }}
          />
        </PanelSectionRow>

        {settings.ai_slm_api_key_set && (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              onClick={() => {
                setSlmApiKeyDraft("");
                void updateSetting("ai_slm_api_key", "");
                setAiActionStatus("Stored API key cleared.");
              }}
            >
              🗑️ Clear Stored API Key
            </ButtonItem>
          </PanelSectionRow>
        )}

        {aiActionStatus && (
          <PanelSectionRow>
            <div style={{ fontSize: "11px", opacity: 0.85, overflowWrap: "anywhere" }}>
              {aiActionStatus}
            </div>
          </PanelSectionRow>
        )}
      </PanelSection>

      {/* ── Appearance ── */}
      

      {/* ── Custom Dictionaries (Yomitan) ── */}
      <PanelSection title="📦 Yomitan Dictionaries">
        <PanelSectionRow>
          <ToggleField
            label="Prioritize Custom / Pixiv Dictionaries (1st)"
            description="Show imported dictionaries (e.g. Pixiv Encyclopedia) before JMdict"
            checked={settings.custom_dict_priority ?? true}
            onChange={(val) => updateSetting("custom_dict_priority", val)}
          />
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={handleDownloadPixivDict}
            disabled={importingDict}
          >
            {importingDict ? "⏳ Downloading / Importing..." : "⬇️ Download Pixiv Encyclopedia (Full)"}
          </ButtonItem>
        </PanelSectionRow>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            onClick={handleImportYomitanDict}
            disabled={importingDict}
          >
            {importingDict ? "⏳ Importing..." : "📁 Import Yomitan Dictionary (.zip)"}
          </ButtonItem>
        </PanelSectionRow>
        {(() => {
          const orderedDicts = getOrderedDictionaries();
          return (
            <>
              {orderedDicts.map((dict, idx) => (
                <PanelSectionRow key={dict.id}>
                  <Focusable
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      gap: "6px",
                      width: "100%",
                      padding: "4px 0",
                    }}
                    flow-children="horizontal"
                  >
                    <div style={{ flex: 1, minWidth: 0, fontSize: "12px", overflow: "hidden", textOverflow: "ellipsis" }}>
                      <strong>#{idx + 1}</strong> {dict.label}
                      {dict.terms !== null ? ` (${dict.terms.toLocaleString()})` : ""}
                    </div>
                    <DialogButton
                      style={{ minWidth: "34px", width: "34px", padding: "4px" }}
                      disabled={idx === 0 || saving}
                      onClick={() => moveDictionary(dict.id, -1)}
                    >
                      ▲
                    </DialogButton>
                    <DialogButton
                      style={{ minWidth: "34px", width: "34px", padding: "4px" }}
                      disabled={idx === orderedDicts.length - 1 || saving}
                      onClick={() => moveDictionary(dict.id, 1)}
                    >
                      ▼
                    </DialogButton>
                    {dict.isCustom && (
                      <DialogButton
                        style={{ minWidth: "34px", width: "34px", padding: "4px" }}
                        disabled={importingDict}
                        onClick={() => handleDeleteCustomDict(dict.id, dict.label)}
                      >
                        🗑️
                      </DialogButton>
                    )}
                  </Focusable>
                </PanelSectionRow>
              ))}
              {(settings.dict_priority_order?.length ?? 0) > 0 && (
                <PanelSectionRow>
                  <ButtonItem
                    layout="below"
                    disabled={saving}
                    onClick={() => updateSetting("dict_priority_order", [])}
                  >
                    ↺ Reset Dictionary Order
                  </ButtonItem>
                </PanelSectionRow>
              )}
            </>
          );
        })()}
        {importStatus && (
          <PanelSectionRow>
            <div
              style={{
                fontSize: "11px",
                padding: "6px 8px",
                background: "rgba(255, 255, 255, 0.05)",
                borderRadius: "4px",
                wordBreak: "break-all",
              }}
            >
              {importStatus}
            </div>
          </PanelSectionRow>
        )}
      </PanelSection>

      {/* ── Setup & In-UI Engine Downloader ── */}
      <DownloadManager
        engineStatus={engineStatus}
        onInstalled={onInstalled}
        onPreviewRegion={onPreviewRegion}
        onTestCapture={onTestCapture}
      />
    </>
  );
};
