import { CaptureMethod } from "./CaptureMethod";
import { useEffect, useState, FC } from "react";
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
import { openFilePicker, FileSelectionType, toaster } from "@decky/api";
import { DownloadManager } from "./DownloadManager";
import { shortcutManager, resolveRegionBox, runningAppId } from "../utils/shortcutManager";
import type {
  AIStatus,
  CustomDictInfo,
  EngineStatus,
  LiveDialogueStatus,
  LunaHookInstallPlan,
  Settings,
} from "../utils/types";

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

  const refreshCustomDicts = () => {
    call<[], CustomDictInfo[]>("get_custom_dicts")
      .then(setCustomDicts)
      .catch(() => {});
  };

  const [liveStatus, setLiveStatus] = useState<LiveDialogueStatus | null>(null);
  const [installingTextractor, setInstallingTextractor] = useState(false);
  const [pendingLunaPlan, setPendingLunaPlan] = useState<LunaHookInstallPlan | null>(null);
  const [attachingHook, setAttachingHook] = useState(false);
  const [adapterMessage, setAdapterMessage] = useState("");
  const [changingAdapter, setChangingAdapter] = useState(false);
  const [hookCodeDraft, setHookCodeDraft] = useState("");

  const refreshLiveStatus = async () => {
    try {
      const status = await call<[appId: string], LiveDialogueStatus>(
        "get_live_dialogue_status",
        runningAppId()
      );
      setLiveStatus(status);
    } catch {
      // ignore
    }
  };

  const handleRequestLunaHookPlan = async () => {
    try {
      const plan = await call<[], LunaHookInstallPlan>("get_lunahook_install_plan");
      if (plan.needs_cli_download && plan.has_checksums === false) {
        setImportStatus("This build lacks helper checksums. Install the release ZIP or use local mingw-w64 compilers.");
        return;
      }
      setPendingLunaPlan(plan);
    } catch (e) {
      setImportStatus("Failed to inspect LunaHook install plan: " + String(e));
    }
  };

  const handleConfirmInstallLunaHook = async () => {
    setInstallingTextractor(true);
    try {
      const res = await call<[confirmDownload: boolean], { installed?: boolean; requires_confirmation?: boolean; warning?: string }>(
        "install_lunahook",
        true
      );
      if (res?.warning) {
        setImportStatus("LunaHook installed with warning: " + res.warning);
      } else if (res?.installed) {
        setPendingLunaPlan(null);
        setImportStatus("✅ LunaHook installed. Use Attach Hook when ready on single-player Proton games.");
      }
      await refreshLiveStatus();
    } catch (e) {
      setImportStatus("Failed to install LunaHook: " + String(e));
    }
    setInstallingTextractor(false);
  };

  const handleAttachProtonHook = async () => {
    setAttachingHook(true);
    try {
      const res = await call<[appId: string], { ok?: boolean; error?: string }>(
        "attach_proton_hook",
        runningAppId()
      );
      if (res?.ok) {
        setImportStatus("🪝 Attached Proton hook to game process.");
      } else if (res?.error) {
        setImportStatus("⚠️ " + res.error);
      }
      await refreshLiveStatus();
    } catch (e) {
      setImportStatus("Failed to attach Proton hook: " + String(e));
    }
    setAttachingHook(false);
  };

  const handleDetachProtonHook = async () => {
    setAttachingHook(true);
    try {
      await call<[], { ok?: boolean }>("detach_proton_hook");
      setImportStatus("🔌 Detached Proton hook from game process.");
      await refreshLiveStatus();
    } catch (e) {
      setImportStatus("Failed to detach Proton hook: " + String(e));
    }
    setAttachingHook(false);
  };

  const refreshAiStatus = () => {
    call<[], AIStatus>("get_ai_status")
      .then(setAiStatus)
      .catch(() => {});
    refreshCustomDicts();
    refreshLiveStatus();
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
        const currentApp = runningAppId();
        setHookCodeDraft((loaded.textractor_hook_codes && currentApp && loaded.textractor_hook_codes[currentApp]) || "");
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
      shortcutManager.showRegionPreview(resolveRegionBox(optimistic), pinPreview);
    }
    setSaving(true);
    try {
      const updated = await call<[dict: Record<string, any>], Settings>(
        "update_settings",
        patch as Record<string, any>
      );
      setSettings(updated);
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

  const appId = runningAppId();
  const engine = liveStatus?.engine_info;
  const canUseProton = !!appId && engine?.app_id === appId && !engine.anti_cheat_detected &&
    (engine.providers?.includes("lunahook") ?? engine.engine === "proton_win32");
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
            onChange={(opt) => {
              updateSetting("hotkey_trigger", opt.data);
              shortcutManager.refreshSettings();
            }}
          />
        </PanelSectionRow>
      </PanelSection>

      <PanelSection title="Live dialogue">
        <CaptureMethod settings={settings} disabled={saving} onChange={updated => {
          setSettings(updated);
          void refreshLiveStatus();
        }} />
        {engine?.app_id === appId && engine?.providers?.includes("rpgmaker_plugin") && (
          <>
            <PanelSectionRow>
              <ButtonItem layout="below"
                description={engine.hook_installed
                  ? "Removes the Yomi plugin and its registration. Restart the game to finish."
                  : "Adds DeckyYomi.js and registers it in the game’s js/plugins.js. Restart to send visible messages to Yomi. Remove it here before disabling the stream."}
                disabled={changingAdapter || (!engine.hook_installed && (!liveStatus?.enabled || liveStatus.bridge_port !== 8767))}
                onClick={async () => {
                  setChangingAdapter(true);
                  const install = !engine.hook_installed;
                  try {
                    const result = await call<[string, boolean], {ok: boolean; error?: string}>(
                      "set_rpgmaker_adapter", appId, install);
                    setAdapterMessage(result.ok ? (install ? "Installed. Restart the game to begin." : "Removed. Restart the game to finish.") : result.error || "Could not update adapter.");
                    await refreshLiveStatus();
                  } catch (error) { setAdapterMessage(String(error)); }
                  finally { setChangingAdapter(false); }
                }}>
                {engine.hook_installed ? "Remove RPG Maker dialogue plugin" : "Install RPG Maker dialogue plugin"}
              </ButtonItem>
            </PanelSectionRow>
            {adapterMessage && <PanelSectionRow><small>{adapterMessage}</small></PanelSectionRow>}
          </>
        )}
        {liveStatus?.enabled && (
          <>
            <PanelSectionRow>
              <DropdownItem label="Reading assistance"
                description="Hints use your last 50 prepared lines and saved vocabulary."
                rgOptions={[
                  { label: "Immersion", data: "immersion" },
                  { label: "Assisted · new and revisited words", data: "assisted" },
                  { label: "Study · encounter counts", data: "study" },
                  { label: "Review · saved vocabulary", data: "review" },
                ]}
                selectedOption={settings.live_reading_mode || "immersion"}
                onChange={(opt) => updateSetting("live_reading_mode", opt.data)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <ToggleField label="Save dialogue examples"
                description="Keep the speaker, previous line and encounter count when saving a word. Save the same word again to add another example. Screenshots require a separate read."
                checked={!!settings.live_mining_context}
                onChange={(value) => updateSetting("live_mining_context", value)} />
            </PanelSectionRow>
            <PanelSectionRow>
              <div style={{fontSize: "12px", lineHeight: 1.5}}>
                {liveStatus.source || "Waiting for live dialogue"}
                {liveStatus.age != null && <div>Line changed {liveStatus.age}s ago at refresh</div>}
                {liveStatus.proton_status && <>
                  <div>Selection · {liveStatus.proton_status.selection} · {liveStatus.proton_status.verified || 0} OCR matches</div>
                  {liveStatus.proton_status.last_verification && (
                    <div>Last OCR check · {liveStatus.proton_status.last_verification}</div>
                  )}
                  {liveStatus.proton_status.active_label && <div>
                    Thread {liveStatus.proton_status.active_label} · {liveStatus.proton_status.selection === "manual"
                      ? "chosen manually" : liveStatus.proton_status.confidence}
                  </div>}
                  {!liveStatus.proton_status.active_label && (
                    <div>For the current sentence, choose the matching text under Dialogue thread.</div>
                  )}
                </>}
                {!!liveStatus.calibration?.samples && <div>
                  {liveStatus.calibration.samples} confirmed pairs · {liveStatus.calibration.confusions.map(([pair,n]) => pair + " ×" + n).join(", ")}
                  {liveStatus.calibration.region && <div>Frequent region (x, y, width, height) · {liveStatus.calibration.region.join(", ")}%</div>}
                </div>}
              </div>
            </PanelSectionRow>
          </>
        )}
        {liveStatus?.calibration?.region && liveStatus.calibration.samples >= 2 && (
          <PanelSectionRow>
            <ButtonItem layout="below" description="Replaces your custom OCR crop for all games."
              onClick={() => {
                const [x,y,w,h] = liveStatus.calibration!.region!;
                return updateSettingsBatch({ocr_mode: "custom", custom_region_x: Math.max(0, Math.min(x,100-w)),
                  custom_region_y: Math.max(0, Math.min(y,100-h)), custom_region_w: w, custom_region_h: h});
              }}>
              Use suggested region as custom crop
            </ButtonItem>
          </PanelSectionRow>
        )}
        {liveStatus?.engine_info?.running && (
          <PanelSectionRow>
            <div style={{ fontSize: "11px", color: "#8ab4f8", lineHeight: 1.4, padding: "2px 0" }}>
              🎮 Engine: <strong>{liveStatus.engine_info.engine_detail}</strong>
              {liveStatus.engine_info.game_pid > 0 && ` (PID ${liveStatus.engine_info.game_pid})`}
            </div>
          </PanelSectionRow>
        )}
        {liveStatus?.enabled && (
          <PanelSectionRow>
            <div style={{ fontSize: "11px", color: "#9aa0a6", lineHeight: 1.45, padding: "4px 0" }}>
              <div>
                {liveStatus.connected
                  ? liveStatus.has_line
                    ? `🟢 Adapter connected (App ${liveStatus.app_id}) — line ready`
                    : `🟡 Adapter connected (App ${liveStatus.app_id}) — waiting for line`
                  : `⚪ Waiting for adapter (App ${liveStatus.app_id})`}
              </div>
              {liveStatus.engine_info?.engine === "renpy" && liveStatus.engine_info.hook_installed && (
                <div>
                  {liveStatus.needs_restart
                    ? "🔁 Ren'Py hook installed — restart game (or Shift+R) once to load it"
                    : "✅ Ren'Py hook installed"}
                </div>
              )}
              {liveStatus.proton_status && (() => {
                const hookName = liveStatus.proton_status.backend === "lunahook" ? "LunaHook" : "Textractor";
                const engSuffix = liveStatus.proton_status.detected_engine ? ` (${liveStatus.proton_status.detected_engine})` : "";
                return (
                  <div>
                    {liveStatus.proton_status.running
                      ? liveStatus.proton_status.threads.length > 0
                        ? `🪝 ${hookName}${engSuffix} attached (Win PID ${liveStatus.proton_status.win_pid ?? "?"}) — ${liveStatus.proton_status.threads.length} thread(s)`
                        : `🪝 ${hookName}${engSuffix} attached (Win PID ${liveStatus.proton_status.win_pid ?? "?"}) — 0 text threads yet (advance dialogue, add H-code, or use OCR)`
                      : `⚠️ ${hookName} stopped${liveStatus.proton_status.last_error ? `: ${liveStatus.proton_status.last_error}` : ""}`}
                  </div>
                );
              })()}
              {liveStatus.bridge_port > 0 && (
                <div>Bridge: <code>http://127.0.0.1:{liveStatus.bridge_port}/push</code> / <code>/ws</code></div>
              )}
              <div>Socket: <code>{liveStatus.socket_path}</code></div>
            </div>
          </PanelSectionRow>
        )}
        {liveStatus?.engine_info?.anti_cheat_detected && (
          <PanelSectionRow>
            <div style={{ fontSize: "11px", color: "#ff9b9b", lineHeight: 1.4, padding: "2px 0" }}>
              🛡️ {liveStatus.engine_info.anti_cheat_detected} detected — process hooking is disabled to protect your account. Use OCR instead.
            </div>
          </PanelSectionRow>
        )}
        {liveStatus && canUseProton && !liveStatus.lunahook_installed && !pendingLunaPlan && (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              onClick={handleRequestLunaHookPlan}
              disabled={installingTextractor}
            >
              {installingTextractor
                ? "⏳ Downloading LunaHook..."
                : liveStatus.textractor_installed
                  ? "⬆️ Upgrade Proton Hook to LunaHook (250+ engines)"
                  : "⬇️ Install LunaHook Proton Hook (~5 MB)"}
            </ButtonItem>
          </PanelSectionRow>
        )}
        {pendingLunaPlan && (
          <>
            <PanelSectionRow>
              <div
                style={{
                  fontSize: "11px",
                  lineHeight: 1.45,
                  padding: "8px 10px",
                  borderRadius: "6px",
                  background: "rgba(255, 255, 255, 0.06)",
                  border: pendingLunaPlan.needs_cli_download
                    ? "1px solid rgba(255, 193, 7, 0.55)"
                    : "1px solid rgba(88, 166, 255, 0.45)",
                }}
              >
                <div style={{ fontWeight: "bold", marginBottom: "4px" }}>
                  📦 Confirm LunaHook External Downloads
                </div>
                <div>
                  • DLLs (<code>LunaHost/LunaHook x86 &amp; x64</code>) from{" "}
                  <code>github.com/HIllya51/LunaTranslator</code>
                </div>
                {pendingLunaPlan.needs_cli_download ? (
                  <div style={{ color: "#ffd166", marginTop: "4px" }}>
                    ⚠️ No local <code>mingw-w64</code> compiler found. Prebuilt CI binaries{" "}
                    (<code>{pendingLunaPlan.cli_files.join(", ")}</code>) will also be downloaded from{" "}
                    <code>github.com/Apex-94/decky-yomi/releases</code>.
                  </div>
                ) : (
                  <div style={{ marginTop: "4px" }}>
                    • CLI helpers (<code>{pendingLunaPlan.cli_files.join(", ")}</code>) will be built locally from{" "}
                    <code>backend/lunahook_cli.c</code>.
                  </div>
                )}
                <div style={{ marginTop: "4px", color: "#9aa0a6" }}>
                  Target: <code>{pendingLunaPlan.dest_dir}</code>
                </div>
              </div>
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                onClick={handleConfirmInstallLunaHook}
                disabled={installingTextractor}
              >
                {installingTextractor ? "⏳ Downloading & staging..." : "✅ Agree & Download Files"}
              </ButtonItem>
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                onClick={() => setPendingLunaPlan(null)}
                disabled={installingTextractor}
              >
                ✕ Cancel
              </ButtonItem>
            </PanelSectionRow>
          </>
        )}
        {liveStatus?.enabled &&
          canUseProton &&
          (liveStatus.lunahook_installed || liveStatus.textractor_installed) &&
          !liveStatus.engine_info?.anti_cheat_detected && (
            <PanelSectionRow>
              {liveStatus.proton_status?.running ? (
                <ButtonItem
                  layout="below"
                  onClick={handleDetachProtonHook}
                  disabled={attachingHook}
                >
                  {attachingHook ? "⏳ Detaching..." : "🔌 Detach Hook from Process"}
                </ButtonItem>
              ) : (
                <ButtonItem
                  layout="below"
                  description="Manual only (never auto-attaches). Avoid attaching to online/anti-cheat games."
                  onClick={handleAttachProtonHook}
                  disabled={attachingHook || !liveStatus.engine_info?.hook_supported}
                >
                  {attachingHook ? "⏳ Attaching hook..." : "🪝 Attach Hook to Game Process (Manual)"}
                </ButtonItem>
              )}
            </PanelSectionRow>
          )}
        {liveStatus?.enabled && canUseProton && (
          <>
            <PanelSectionRow>
              <TextField
                label="Custom Textractor H-Code (optional)"
                description="For custom-rendered Proton engines where auto-hooks find 0 threads"
                value={hookCodeDraft}
                onChange={(e) => setHookCodeDraft(e.target.value)}
              />
            </PanelSectionRow>
            <PanelSectionRow>
              <ButtonItem
                layout="below"
                onClick={async () => {
                  await call<[appId: string, hookCode: string], any>(
                    "send_textractor_hook",
                    liveStatus.app_id,
                    hookCodeDraft
                  );
                  await refreshLiveStatus();
                }}
              >
                🪝 Apply H-Code
              </ButtonItem>
            </PanelSectionRow>
          </>
        )}
        {liveStatus?.proton_status && liveStatus.proton_status.threads.length > 0 && (
          <PanelSectionRow>
            <DropdownItem
              label="Dialogue thread"
              description="Likely dialogue appears first. Optional OCR checks show screen similarity."
              rgOptions={[
                { label: "Auto (Best Japanese)", data: "" },
                ...liveStatus.proton_status.threads.slice()
                  .sort((a, b) => (b.rank ?? 0) - (a.rank ?? 0) || (b.screen_similarity ?? -1) - (a.screen_similarity ?? -1))
                  .map((th) => ({
                    label: [
                      th.screen_similarity != null ? `${th.screen_similarity}%` : "",
                      th.label, th.hook_name, liveStatus.proton_status?.offsets?.[th.thread_id],
                      th.preview || "(empty)",
                    ].filter(Boolean).join(" · "),
                    data: th.thread_id,
                  })),
              ]}
              selectedOption={liveStatus.proton_status.selected_thread_id || ""}
              onChange={async (opt) => {
                await call<[threadId: string], any>("select_textractor_thread", opt.data);
                await refreshLiveStatus();
              }}
            />
          </PanelSectionRow>
        )}
        {liveStatus?.proton_status && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={async () => {
              await call<[string], unknown>("select_textractor_thread", "");
              await refreshLiveStatus();
            }}>Reset dialogue selection</ButtonItem>
          </PanelSectionRow>
        )}
        {liveStatus?.enabled && (
          <PanelSectionRow>
            <ButtonItem layout="below" onClick={refreshLiveStatus}>
              🔄 Refresh Live Status
            </ButtonItem>
          </PanelSectionRow>
        )}
        {!appId && settings.live_dialogue_app_id && (
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              onClick={async () => {
                await updateSetting("live_dialogue_app_id", "");
                await refreshLiveStatus();
              }}
            >
              🛑 Disable Live Stream (App {settings.live_dialogue_app_id})
            </ButtonItem>
          </PanelSectionRow>
        )}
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
          <ToggleField
            label="Retry low-confidence OCR with MangaOCR"
            description="Start fast with MeikiOCR and lazily escalate low-confidence crops to MangaOCR"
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
