import { useState, FC } from "react";
import { PanelSection, PanelSectionRow, ToggleField, SliderField, DropdownItem, ButtonItem } from "@decky/ui";
import { call } from "../utils/diagnostics";
import { toaster } from "@decky/api";
import { shortcutManager, resolveRegionBox } from "../utils/shortcutManager";
import type { Settings } from "../utils/types";
import type { SettingsSectionProps } from "./SettingsPanel";

interface OcrSettingsProps extends SettingsSectionProps {
  pinPreview: boolean;
  setPinPreview: (value: boolean) => void;
  updateSettingsBatch: (patch: Partial<Settings>) => Promise<void>;
  setImportStatus: (message: string | null) => void;
}

export const OcrSettings: FC<OcrSettingsProps> = ({
  settings, updateSetting, pinPreview, setPinPreview, updateSettingsBatch, setImportStatus,
}) => {
  const [detectingRegion, setDetectingRegion] = useState(false);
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

  return (
    <>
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
            description="Auto mode learns where dialogue appears in each game. Turn off if text moves."
            checked={!!settings.enable_roi_cache}
            onChange={(v) => updateSetting("enable_roi_cache", v)}
          />
        </PanelSectionRow>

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

    </>
  );
};
