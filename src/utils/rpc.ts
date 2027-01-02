// Single compile-time contract between src/ and public async methods on Plugin (main.py).
// Verified against main.py by scripts/check-invariants.mjs.
import type {
  AIStatus,
  AnalysisResult,
  ComponentsStatus,
  CustomDictInfo,
  EngineStatus,
  GrammarInfo,
  Region,
  Settings,
  VocabEntry,
} from "./types";

export interface ExplainResponse {
  explained: boolean;
  text: string;
  source: "slm" | "deterministic" | "error";
  error?: string;
}

export interface DictImportResult {
  imported: boolean;
  title?: string;
  terms?: number;
  ignored_banks?: string[];
  error?: string;
}

export interface RegionDetectResult {
  success: boolean;
  region?: { x: number; y: number; w: number; h: number };
  box_count?: number;
  error?: string;
}

export type AnalysisResponse =
  | (AnalysisResult & { error?: undefined })
  | {
      error: string;
      raw_text?: never;
      words?: never;
      image_path?: never;
      timestamp?: never;
    };

export interface ControllerStatus {
  running: boolean;
  pressed: string[];
  primary: {
    path: string | null;
    kind: string | null;
  };
  steam_controllers: {
    opened: string[];
    active: string[];
    errors: number;
  };
  evdev: string[];
  ring_active: boolean;
}

export interface BackendRPC {
  log_frontend: { args: [lines: string[]]; returns: void };
  unload_ai_models: { args: []; returns: { unloaded: boolean } };
  get_engine_status: { args: []; returns: EngineStatus };
  get_components_status: { args: []; returns: ComponentsStatus };
  start_install: { args: [componentId?: string]; returns: { started: boolean; error?: string } };
  cancel_install: { args: []; returns: { cancelled?: boolean } };
  detect_dialogue_region: { args: [imagePath?: string]; returns: RegionDetectResult };
  capture_and_analyze: {
    args: [region?: Region | null, appId?: string];
    returns: AnalysisResponse;
  };
  get_hidraw_button_state: {
    args: [];
    returns: {
      success: boolean;
      buttons: string[];
      evdev_fallback?: boolean;
      sample_ms?: number;
      changes?: { at: number; buttons: string[] }[];
    };
  };
  get_controller_status: {
    args: [];
    returns: { success: boolean; status: ControllerStatus };
  };
  analyze_text: {
    args: [rawText: string, imagePath?: string, chars?: unknown, correctOcr?: boolean];
    returns: AnalysisResponse;
  };
  get_ai_status: { args: []; returns: AIStatus };
  explain_grammar_ai: {
    args: [
      sentence: string,
      surface: string,
      reading?: string,
      headword?: string,
      glosses?: string[],
      grammar?: GrammarInfo,
      mode?: "word" | "sentence",
    ];
    returns: ExplainResponse;
  };
  list_ai_models: {
    args: [endpoint?: string];
    returns: { ok: boolean; models: string[]; error?: string };
  };
  save_word: {
    args: [
      word: string,
      reading?: string,
      meaning?: string,
      pos?: string,
      context?: string,
      gameName?: string,
    ];
    returns: { saved: boolean; error?: string };
  };
  get_vocab_list: { args: [limit?: number, offset?: number]; returns: VocabEntry[] };
  get_vocab_count: { args: []; returns: number };
  delete_word: { args: [wordId: number]; returns: { deleted?: boolean } };
  export_vocab_csv: { args: [spreadsheetSafe?: boolean]; returns: string };
  import_yomitan_dict: { args: [zipPath: string]; returns: DictImportResult };
  download_pixiv_dict: { args: [variant?: string]; returns: DictImportResult };
  get_custom_dicts: { args: []; returns: CustomDictInfo[] };
  delete_custom_dict: { args: [table: string]; returns: { deleted: boolean; error?: string } };
  get_settings: { args: []; returns: Settings };
  update_settings: { args: [settings: Partial<Settings>]; returns: Settings };
}

export type BackendRoute = keyof BackendRPC;
