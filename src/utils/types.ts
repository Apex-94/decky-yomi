// ─────────────────────────────────────────────────────────────
// Shared TypeScript types for Decky Yomi
// ─────────────────────────────────────────────────────────────

/** A single morpheme/word from MeCab segmentation */
export interface WordInfo {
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

/** Tier-1 applied fix or Tier-2 borderline soft-hint from post-OCR pipeline */
export interface OcrHint {
  start: number;
  end: number;
  original: string;
  replacement: string;
  tier: "auto" | "hint";
  reason: string;
  score_delta: number;
}

/** Full pipeline result from capture_and_analyze */
export interface AnalysisResult {
  ocr_speaker?: string;
  ocr_speaker_original?: string;
  ocr_speaker_suggestion?: string;
  ocr_speaker_candidate?: string;
  raw_text: string;
  words: WordResult[];
  image_path: string;
  timestamp: string;
  error?: string;
  ocr_fixes?: OcrHint[];
  soft_hints?: OcrHint[];
}

/** Plugin settings */
export interface Settings {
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
  enable_hud_filter?: boolean;
  enable_roi_cache?: boolean;
  enable_vocr6_retry?: boolean;
  enable_textspot_names?: boolean;
  enable_hybrid_speakers?: boolean;
  enable_yolox_speakers?: boolean;
  enable_mecab_dakuten_fix?: boolean;
  enable_native_2x_dakuten?: boolean;
  enable_kenlm_rerank?: boolean;
  kenlm_model_path?: string;
  enable_dakuten_cnn?: boolean;
  dakuten_cnn_model_path?: string;
  enable_faint_clahe?: boolean;
  enable_lazy_vertical_manga_ocr?: boolean;
  enable_soft_hints?: boolean;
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
  yolox_model?: boolean;
  loading?: boolean;
  loading_component?: string | null;
}

/** Verified YOLOX speaker detector asset status */
export interface YoloxStatus {
  model: string;
  version: string;
  latest_version?: string;
  installed: boolean;
  verified: boolean;
  update_available?: boolean;
  size: number;
  sha256: string;
  installing?: boolean;
  percent?: number;
  error?: string;
  install_error?: string;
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

/** Post-OCR model status (4-gram dialogue LM + Dakuten Micro-CNN) */
export interface PostOcrModelsStatus {
  ready: boolean;
  lm_ready: boolean;
  cnn_ready: boolean;
  lm_path: string;
  cnn_path: string;
  can_build: boolean;
  can_build_lm: boolean;
  can_build_cnn: boolean;
}

/** Overall download/component status */
export interface ComponentsStatus {
  components: ComponentInfo[];
  all_installed: boolean;
  post_ocr_models?: PostOcrModelsStatus;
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
