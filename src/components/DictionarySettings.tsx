import { useState, FC } from "react";
import { PanelSection, PanelSectionRow, ToggleField, ButtonItem, DialogButton, Focusable } from "@decky/ui";
import { call } from "../utils/diagnostics";
import { openFilePicker, FileSelectionType, toaster } from "@decky/api";
import type { CustomDictInfo } from "../utils/types";
import type { SettingsSectionProps } from "./SettingsPanel";

interface DictionarySettingsProps extends SettingsSectionProps {
  customDicts: CustomDictInfo[];
  refreshCustomDicts: () => void;
  saving: boolean;
  importStatus: string | null;
  setImportStatus: (message: string | null) => void;
}

export const DictionarySettings: FC<DictionarySettingsProps> = ({
  settings, updateSetting, customDicts, refreshCustomDicts, saving, importStatus, setImportStatus,
}) => {
  const [importingDict, setImportingDict] = useState(false);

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

  return (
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
  );
};
