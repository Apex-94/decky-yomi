// ─────────────────────────────────────────────────────────────
// Shared TypeScript types for Decky Yomi
// ─────────────────────────────────────────────────────────────

/** A single morpheme/word from MeCab segmentation */
export interface WordInfo {
  hint?: string;
  encounters?: number;
  game_reading?: string;
  surface: string;
  reading: string;
  lemma: string;
  pos: string;
  start?: number;
  end?: number;
  base?: string;
  base_reading?: string;
}

/** A single dictionary sense (meaning + POS) */
export interface DictSense {
  glosses: string[];
  pos: string[];
}

/** A dictionary entry for a word */
export interface DictEntry {
  headword?: string;
  reading?: string;
  kanji: string[];
  kana: string[];
  senses: DictSense[];
  id: number | null;
}

/** Kanji character details from KANJIDIC2 */
export interface KanjiInfo {
  character: string;
  meanings: string[];
  on_readings: string[];
  kun_readings: string[];
}

/** Result of looking up a single word */
export interface LookupResult {
  query: string;
  entries: DictEntry[];
  kanji: KanjiInfo[];
  error?: string;
}

/** Deterministic grammar & particle explanation attached to a token */
export interface GrammarInfo {
  summary: string;
  steps: string[];
  notes: string[];
  ambiguity?: string;
}

/** A word in the analysis results (word + its lookup) */
export interface WordResult {
  components?: WordResult[];
  word: WordInfo;
  lookup: LookupResult | null;
  skipped: boolean;
  grammar?: GrammarInfo;
}

export interface DialogueContext {
  app_id: string;
  id: string;
  speaker: string;
  previous: string;
  source: string;
  mine: boolean;
  frame?: boolean;
  game?: string;
  encounters?: number;
}

/** Full pipeline result from capture_and_analyze */
export interface AnalysisResult {
  available?: boolean;
  dialogue?: DialogueContext;
  pair?: { id: string; app_id: string; expected: string };
  text_source?: "live";
  ocr_speaker?: string;
  raw_text: string;
  words: WordResult[];
  image_path: string;
  timestamp: string;
  error?: string;
}

export interface DetectedGameEngine {
  app_id: string;
  running: boolean;
  engine: string;
  engine_detail: string;
  providers?: string[];
  game_pid: number;
  game_dir: string;
  exe_path: string;
  compat_data_path: string;
  hook_supported: boolean;
  hook_installed: boolean;
  hook_path: string;
  needs_restart: boolean;
  anti_cheat_detected?: string;
}

export interface TextractorThreadInfo {
  thread_id: string;
  hook_name: string;
  preview: string;
  jp_hits: number;
  label?: string;
  screen_similarity?: number | null;
  rank?: number;
}

export interface ProtonHookStatus {
  running: boolean;
  backend?: string;
  detected_engine?: string;
  win_pid: number | null;
  active_thread_id: string;
  active_label?: string;
  confidence?: string;
  selection?: string;
  verified?: number;
  last_verification?: string;
  offsets?: Record<string, string>;
  selected_thread_id: string;
  last_error: string;
  threads: TextractorThreadInfo[];
}

export interface LunaHookInstallPlan {
  dest_dir: string;
  cli_source: "local_compile" | "local_prebuilt" | "github_release_asset";
  needs_cli_download: boolean;
  has_checksums?: boolean;
  dll_files: string[];
  dll_urls: string[];
  cli_files: string[];
  cli_urls: string[];
}

export interface LiveDialogueStatus {
  enabled: boolean;
  app_id: string;
  connected: boolean;
  has_line: boolean;
  source?: string;
  age?: number | null;
  calibration?: { samples: number; confusions: [string,number][]; region: number[] | null };
  socket_path: string;
  bridge_port: number;
  needs_restart?: boolean;
  textractor_installed?: boolean;
  lunahook_installed?: boolean;
  proton_status?: ProtonHookStatus | null;
  engine_info?: DetectedGameEngine | null;
}

export interface LiveDialogueHistoryItem {
  id?: string;
  speaker?: string;
  text: string;
  ts: number;
}

export interface LiveDialogueHistoryResponse {
  app_id: string;
  lines: LiveDialogueHistoryItem[];
}

/** Plugin settings */
export interface Settings {
  live_dialogue_app_id?: string;
  live_capture_apps?: string[];
  live_reading_mode?: "immersion" | "assisted" | "study" | "review";
  live_mining_context?: boolean;
  textractor_hook_codes?: Record<string, string>;
  ocr_mode: "fullscreen" | "bottom_30" | "bottom_40" | "center" | "custom" | "region" | "auto";
  custom_region_x?: number;
  custom_region_y?: number;
  custom_region_w?: number;
  custom_region_h?: number;
  ocr_engine: "manga_ocr" | "meikiocr";
  ocr_orientation: "auto" | "horizontal" | "vertical";
  ocr_preprocess: boolean;
  hotkey_trigger: "L4" | "R4" | "L5" | "R5" | "select" | "none";
  trackpad_haptics: boolean;
  auto_segment: boolean;
  show_readings: boolean;
  show_pos: boolean;
  show_kanji_detail: boolean;
  show_frequency: boolean;
  show_pitch_accent: boolean;
  auto_copy_clipboard: boolean;
  toast_quick_result: boolean;
  toast_duration: number;
  toast_detail: "compact" | "full";
  max_results: number;
  skip_particles: boolean;
  custom_dict_priority?: boolean;
  dict_priority_order?: string[];
  anki_deck_name: string;
  tag_game_name: boolean;
  theme: "dark" | "light";
  font_size: "small" | "medium" | "large";
  log_ocr_text?: boolean;
  spreadsheet_safe_export?: boolean;
  auto_ocr_fallback?: boolean;
  stable_capture?: boolean;
  ai_idle_unload_seconds?: number;
  ai_cpu_threads?: number;
  ai_slm_endpoint?: string;
  ai_slm_model?: string;
  ai_slm_api_key?: string;
  ai_slm_api_key_set?: boolean;
}

/** Local AI model & memory runtime status */
export interface AIStatus {
  manga_ocr_loaded: boolean;
  manga_ocr_deferred: boolean;
  slm_endpoint: string;
  slm_model?: string;
}

/** Imported custom Yomitan dictionary metadata */
export interface CustomDictInfo {
  table: string;
  name: string;
  terms: number;
}

/** Saved vocabulary entry */
export interface VocabEntry {
  id: number;
  word: string;
  reading: string;
  meaning: string;
  pos: string;
  context_sentence: string;
  game_name: string;
  created_at: string;
  review_count: number;
  last_reviewed: string | null;
}

/** Engine status from backend */
export interface EngineStatus {
  ocr: boolean;
  segmentation: boolean;
  dictionary: boolean;
  loading?: boolean;
  loading_component?: string | null;
}

/** Region coordinates for selection */
export interface Region {
  x: number;
  y: number;
  w: number;
  h: number;
  unit?: "percent" | "pixel";
  error?: string;
}

/** Custom Yomitan dictionary lookup result */
export interface CustomDictResult {
  dict: string;
  expression: string;
  reading: string;
  glossary: string[];
  score: number;
}

/** Component information for in-UI downloader */
export interface ComponentInfo {
  id: string;
  name: string;
  desc: string;
  installed: boolean;
  size: string;
  packages: string[];
}

/** Overall download/component status */
export interface ComponentsStatus {
  components: ComponentInfo[];
  all_installed: boolean;
  install_dir: string;
  installing: boolean;
  install_progress: InstallProgress;
}

/** Live progress of an installation */
export interface InstallProgress {
  status: "idle" | "installing" | "completed" | "error";
  component: string | null;
  current_step: string;
  percent: number;
  logs: string[];
  error: string | null;
}
