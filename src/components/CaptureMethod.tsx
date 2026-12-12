import { useState } from "react";
import { ButtonItem, DropdownItem, PanelSectionRow } from "@decky/ui";
import { call } from "../utils/diagnostics";
import { captureMethod, runningAppId } from "../utils/shortcutManager";
import type { Settings } from "../utils/types";

export function CaptureMethod({ settings, onChange, disabled }: {
  settings: Settings;
  onChange: (settings: Settings) => void;
  disabled?: boolean;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const appId = runningAppId();
  const method = captureMethod(settings, appId);
  const change = async (value: string) => {
    if (!appId || saving) return;
    setSaving(true);
    setError("");
    try {
      onChange(await call<[string, string], Settings>("set_capture_method", appId, value));
    } catch (e) {
      setError("Could not change capture method. " + String(e));
    } finally {
      setSaving(false);
    }
  };
  return <>
    <PanelSectionRow>
      <DropdownItem
        label="Capture method"
        description={appId
          ? "Saved for Read and the shortcut. Live starts a listener and can install a Ren’Py adapter. Attach Proton hooks in Settings."
          : "Start a game to choose its capture method."}
        disabled={!appId || saving || disabled}
        selectedOption={method}
        rgOptions={[{label: "Screen OCR", data: "ocr"}, {label: "Live Dialogue", data: "live"}]}
        onChange={opt => void change(opt.data)}
      />
    </PanelSectionRow>
    {method === "live" && settings.live_dialogue_app_id !== appId && (
      <PanelSectionRow>
        <ButtonItem layout="below" disabled={saving || disabled} onClick={() => change("live")}>
          Start live listener for this game
        </ButtonItem>
      </PanelSectionRow>
    )}
    {error && <PanelSectionRow><small role="alert">{error}</small></PanelSectionRow>}
  </>;
}
