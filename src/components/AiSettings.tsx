import { FC, useEffect, useState } from "react";
import {
  PanelSection,
  PanelSectionRow,
  SliderField,
  DropdownItem,
  ButtonItem,
  TextField,
} from "@decky/ui";
import { call } from "../utils/diagnostics";
import type { AIStatus, Settings } from "../utils/types";

interface AiSettingsProps {
  settings: Settings;
  aiStatus: AIStatus | null;
  onRefreshAiStatus: () => void;
  onUpdateSetting: (key: keyof Settings, value: any) => Promise<void> | void;
}

export const AiSettings: FC<AiSettingsProps> = ({
  settings,
  aiStatus,
  onRefreshAiStatus,
  onUpdateSetting,
}) => {
  const [aiActionStatus, setAiActionStatus] = useState<string | null>(null);
  const [slmEndpointDraft, setSlmEndpointDraft] = useState(settings.ai_slm_endpoint ?? "");
  const [slmModelDraft, setSlmModelDraft] = useState(settings.ai_slm_model ?? "");
  const [slmApiKeyDraft, setSlmApiKeyDraft] = useState("");
  const [availableModels, setAvailableModels] = useState<string[]>([]);
  const [fetchingModels, setFetchingModels] = useState(false);

  useEffect(() => {
    setSlmEndpointDraft(settings.ai_slm_endpoint ?? "");
    setSlmModelDraft(settings.ai_slm_model ?? "");
  }, [settings.ai_slm_endpoint, settings.ai_slm_model]);

  return (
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
          onChange={(v) => onUpdateSetting("ai_cpu_threads", v)}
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
          onChange={(v) => onUpdateSetting("ai_idle_unload_seconds", v)}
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
              onRefreshAiStatus();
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
              void onUpdateSetting("ai_slm_endpoint", trimmed);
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
              void onUpdateSetting("ai_slm_model", trimmed);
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
              void onUpdateSetting("ai_slm_model", chosen);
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
              void onUpdateSetting("ai_slm_api_key", trimmed);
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
              void onUpdateSetting("ai_slm_api_key", "");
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
  );
};
