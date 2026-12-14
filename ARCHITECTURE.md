# Decky Yomi Architecture (HLD & LLD)

This document covers the high-level system architecture and low-level module design of Decky Yomi.

---

## 1. High-Level Design (HLD)

Decky Yomi runs across three isolated execution boundaries on SteamOS (`x86_64`) and Linux ARM64 (`aarch64`):

1. **Steam CEF UI (`src/`)**: TypeScript/React bundle loaded by Decky Loader inside Steam's Chromium Embedded Framework (`SP` / Quick Access Menu). It renders the QAM tabs (`Read`, `Vocab`, `Settings`, `Setup`) and the global `DeckyYomiOverlay` modal.
2. **Decky Plugin Backend (`main.py`)**: Python async backend hosted inside Decky's frozen `PluginLoader` process (PyInstaller). Handles configuration and secret storage, SQLite persistence, screen capture, hardware/shared-memory controller polling, optional AI contextual explanations, and dependency management.
3. **Standalone Engine Worker (`backend/engine_worker.py`)**: A separate `/usr/bin/python3 -I` child process that isolates heavy ML/NLP dependencies (`meikiocr`, `onnxruntime`, `manga-ocr`, `torch`, `fugashi`, `unidic-lite`, `jamdict`) installed in `~/homebrew/settings/decky-yomi/py_modules` from Decky's frozen runtime.

```mermaid
flowchart TD
    Game["Game / Visual Novel (Gamescope)"]
    HW["Controller Input (/dev/hidraw* or DroidDeck RBIF)"]
    UI["Steam CEF Frontend (React / @decky/ui)"]
    Backend["Decky Backend (main.py in PluginLoader)"]
    Worker["Engine Worker (standalone python3 -I)"]
    AI["Optional AI Endpoint (Ollama / OpenAI-compatible)"]
    Store["Local Storage (settings/decky-yomi/)"]

    HW -->|"HID packets / RBIF ring"| Backend
    UI -->|"Decky RPC (call)"| Backend
    Game -->|"PipeWire / ffmpeg / grim / spectacle"| Backend
    Backend -->|"newline JSON stdin/stdout"| Worker
    Backend -->|"HTTPS / local HTTP"| AI
    Worker -->|"py_modules, OCR models, LM/CNN models, roi_cache.json"| Store
    Backend -->|"config.json, secrets.json, vocab.db, custom_dicts.db, diagnostics.jsonl"| Store
```

### Key Design Decisions

- **Worker isolation (`backend/engine_worker.py`)**: Decky's `PluginLoader` runs as a frozen binary whose `sys.executable` points to `PluginLoader` rather than system Python. Running `MeikiOCR`, `MangaOcr`, `fugashi`, `jamdict`, and post-OCR models inside a dedicated `/usr/bin/python3 -I` subprocess avoids ABI/library collisions and keeps `PluginLoader` startup fast.
- **Lazy heavy-model lifecycle**: `MeikiOCR` (ONNX) is loaded eagerly, whereas `MangaOcr` (PyTorch ViT) is deferred when `ocr_engine == "meikiocr"` and only lazy-loaded on explicit fallback or vertical low-confidence escalation, then automatically unloaded after `ai_idle_unload_seconds` (`120s` default) to conserve Steam Deck unified RAM.
- **Zero-compile post-OCR recovery (`backend/post_ocr.py`, `backend/ngram_lm.py`, `backend/dakuten_cnn.py`)**: Combines per-game persistent dialogue & speaker ROI caching (`DialogueROICache v2`), HUD/UI box filtering, native-resolution 2× Lanczos dakuten re-reads, deterministic MeCab span-merging (`MeCabDakutenCorrector`), a read-only SQLite 4-gram Stupid-Backoff / optional KenLM reranker (`DialogueNgramLM`), and a 32×32 pure-NumPy / ONNX `DakutenMicroCNN` classifier—avoiding C++ build toolchains on SteamOS while surfacing uncertain edits as non-destructive `soft_hints`.
- **Optional speaker detection and recovery** starts with layout rules in `backend/ocr_layout.py`. TextSpot8 and VOCR6 can propose or check a name. In Bottom 40%, Auto, and Fullscreen, the optional classifier and Speaker Lite detector can examine unresolved frames (slicing a compact dialogue subband when full-frame via `_detector_subband`). The v4 scorer reuses the detector output, and the per-game ROI cache stores geometry plus a bounded `confirmed_names` roster. All experimental models default to off. See [speaker recovery and evaluation](#reproducing-the-v4-speaker-scorer).
- **Private installer environment**: Dependency installation bootstraps a private `venv` (`installer-venv`, falling back to `--without-pip` + hash-verified `get-pip.py` when `ensurepip` is missing) using `/usr/bin/python3 -I` with `TMPDIR` inside `~/homebrew/settings/decky-yomi/installer-tmp` and hash-pinned CPU PyTorch wheels (`x86_64` and `aarch64`), preventing RAM-backed `/tmp` exhaustion.
- **Hardware HID & RBIF shortcut polling**: Steam consumes controller events before browser listeners see them during gameplay, so `ControllerButtonMonitor` reads raw HID packets from `/dev/hidraw*` (`:1.2` interface) on Steam Deck or DroidDeck's `RBIF`/`IMU1` shared-memory input ring on ARM64 to detect rear grip holds (`L4`/`R4`/`L5`/`R5`).
- **Native modal input trapping**: When the interactive overlay opens, `InGameOverlay` opens a native Steam `showModal` (`ModalRoot` + `Focusable`) on `GamepadUI_Full_Root` (`SP`), keeping `ABXY` and D-Pad presses inside the overlay rather than forwarding them to the game underneath.
- **Secret isolation**: API keys for optional AI dialogue explanations are stored exclusively via `DECKY_YOMI_API_KEY` or owner-only `0600` `secrets.json`, never persisted in `config.json` or returned in `get_settings()`.

---

## 2. Low-Level Design (LLD)

### 2.1 Capture, OCR, Post-OCR, and Lookup Sequence

```mermaid
sequenceDiagram
    participant User as "Player (L4 / D-Pad)"
    participant CM as "ControllerButtonMonitor"
    participant SM as "ShortcutManager"
    participant UI as "InGameOverlay (showModal)"
    participant PY as "Plugin (main.py)"
    participant EW as "engine_worker.py"

    User->>CM: "Hold L4 >= 380ms"
    SM->>PY: "get_hidraw_button_state() every 80ms"
    PY-->>SM: "{ success: true, buttons: ['L4'] }"
    SM->>SM: "Hide badge/guide, wait 90ms for clean frame"
    SM->>PY: "capture_and_analyze(region, app_id)"
    PY->>PY: "Optional DialogueROICache v2 (dialogue + speaker_region) + _capture_stable_frame()"
    Note over SM,UI: "Loading modal shown at 450ms if still running"
    PY->>EW: "_analyze_frame(capture-<uuid>.png, policy, speaker_roi?, confirmed_names?)"
    EW->>EW: "MeikiOCR + HUD filter + optional split_nameplate / TextSpot8 / LogReg / YOLOX-Nano / VOCR6"
    EW-->>PY: "Recognized dialogue + optional speaker & source tag"
    PY->>EW: "analyze_text(raw_text, capture.png)"
    EW->>EW: "apply_post_ocr_corrections() -> segment_text() -> JapaneseLookup + grammar"
    EW-->>PY: "AnalysisResult (words, grammar, ocr_fixes, soft_hints)"
    PY-->>SM: "AnalysisResult"
    SM->>UI: "showModal(OverlayModalHost)"
    User->>SM: "D-Pad / L1 / R1 / A / X / Y / B"
    SM->>UI: "OverlayAction events (+ optional explain_grammar_ai)"
```

### 2.2 Frontend Components & Utilities (`src/`)

| File | Responsibility |
| --- | --- |
| `src/index.tsx` | Registers QAM panel (`MainPanel` inside `DiagnosticBoundary`), global overlay (`routerHook.addGlobalComponent("DeckyYomiOverlay", InGameOverlay)`), `alwaysRender: true`, diagnostics, and `shortcutManager.start()`. |
| `src/utils/shortcutManager.ts` | Polls `get_hidraw_button_state` every `80ms`; resolves active `app_id` and capture region presets (`resolveRegionBox`); manages `L4`/`R4`/`L5`/`R5`/`SELECT` hold trigger (`380ms`), `regionPreview` timer (`4.5s` or pinned), inactivity auto-dismiss (`30s` overlay / `120s` Details), and edge-triggered/repeat `OverlayAction` dispatch (`prev_word`, `next_word`, `prev_defined`, `next_defined`, `prev_entry`, `next_entry`, `save_word`, `toggle_details`, `back`, `recapture`, `dismiss`). |
| `src/components/InGameOverlay.tsx` | Renders `#decky-yomi-region-guide` (`UIComposition.Notification`) and the holding badge; opens Steam's `showModal` (`ModalRoot` + `Focusable`) when `state.visible` is true; handles word/sense navigation, saving, interactive `soft_hints` toggling, kanji/component details, and `GrammarDetail`. |
| `src/components/MainPanel.tsx` | 4-tab QAM navigation (`Read`, `Vocab`, `Settings`, `Setup`), engine readiness polling (`700ms` while loading), auto-routing to `Setup` when core components are missing, and quick-result toast notifications. |
| `src/components/OCRPanel.tsx` | Region preset dropdown, manual capture trigger, preview guide trigger, and editable Japanese text lookup (`analyze_text`). |
| `src/components/DictionaryResults.tsx` | Word-by-word cards inside QAM with surface readings, POS badges, interactive `soft_hints` swapping, `KanjiDetail`, `GrammarDetail`, error recovery actions (`classifyAnalysisError`), and deduplicated sense saving. |
| `src/components/GrammarDetail.tsx` | Renders deterministic morphology/grammar notes and triggers on-demand contextual `explain_grammar_ai` explanations (word or full-sentence mode) inside Details or QAM. |
| `src/components/KanjiDetail.tsx` | Displays per-kanji character breakdown (onyomi, kunyomi, stroke count, meanings). |
| `src/components/VocabList.tsx` | Paginated (`50` per page) vocabulary browser with delete and `.tsv` export. |
| `src/components/SettingsPanel.tsx` | Configures `ocr_engine` (`meikiocr` / `manga_ocr`), `hotkey_trigger`, region presets, custom box sliders (`X`, `Y`, `W`, `H`) + auto-detect region (`detect_dialogue_region`) + trackpad drag selection, post-OCR flags (`enable_hud_filter`, `enable_roi_cache` + `reset_game_roi`, `enable_vocr6_retry`, `enable_textspot_names`, `enable_hybrid_speakers`, `enable_yolox_speakers`, `enable_mecab_dakuten_fix`, `enable_native_2x_dakuten`, `enable_kenlm_rerank`, `enable_dakuten_cnn`, `enable_faint_clahe`, `enable_lazy_vertical_manga_ocr`, `enable_soft_hints`), Yomitan `.zip` import, one-click Pixiv download (`download_pixiv_dict`), custom dictionary priority ordering, and AI endpoint/model configuration (`list_ai_models`, masked API key input). |
| `src/components/DownloadManager.tsx` | Polls `get_components_status` (`1.5s` interval while installing), shows progress/logs for core packages and optional post-OCR models, and triggers `start_install` (`all`, individual components, or `post_ocr_models`) / `cancel_install`. |
| `src/components/DiagnosticBoundary.tsx` | React error boundary wrapping `MainPanel` and reporting uncaught UI errors to diagnostics. |
| `src/utils/diagnostics.ts` | Wraps `@decky/api` `call` with timed RPC tracing, localStorage breadcrumb buffer (`max 100`), error/rejection listeners, and batched `log_frontend` flushing every `2s`. |
| `src/utils/readings.ts` | Computes display surface readings (`surfaceReading`), stripping redundant katakana/hiragana matches. |
| `src/utils/vocabulary.ts` | Shared `entryChoices`, `senseChoices`, `senseSaveKey`, and `saveSenseChoice` / `saveUnknownWord` helpers used by both QAM and the in-game overlay. |
| `src/utils/errors.ts` | Classifies analysis/capture errors (`classifyAnalysisError`) into `missing_engine`, `empty_text`, `ocr_failed`, or `capture_failed` for actionable UI recovery. |
| `src/utils/types.ts` | Shared TypeScript interfaces (`AnalysisResult`, `OcrHint`, `WordResult`, `GrammarInfo`, `Settings`, `AIStatus`, `EngineStatus`, `ComponentsStatus`, etc.). |

### 2.3 Backend Modules (`main.py` & `backend/`)

#### Screen Capture & Frame Lifecycle (`main.py`)
`capture_and_analyze(region, app_id)` resolves `region` from `DialogueROICache` when `enable_roi_cache` is enabled and `ocr_mode == "auto"` (or falls back to `get_configured_region()`), then calls `_capture_stable_frame(region)`:
- When `stable_capture` is enabled, polls up to 2 extra frames (`0.09s` apart) until `160x90` grayscale mean absolute difference (`_frame_mad`) drops to `<= 1.2`.
- Each capture writes to a request-private `capture-<uuid>.png` file (later atomically published via `os.replace` to `capture.png` for diagnostics and cleaned up in `finally`), preventing concurrent capture races.
- Capture providers are tried in order:
  1. `_capture_pipewire`: `gst-launch-1.0 -e pipewiresrc do-timestamp=true num-buffers=5 ! videoconvert ! pngenc snapshot=true ! filesink location=...` (with `runuser -u deck --` when UID is `0` and the `deck` user exists, plus `XDG_RUNTIME_DIR=/run/user/1000`).
  2. `_capture_ffmpeg`: iterates `_get_candidate_displays()` (`:1` first for game display, then `:2..:5`, then `:0`).
  3. `_capture_grim` and `_capture_spectacle` fallbacks.
- `_crop_image(path, region)` converts percentage (`0..100`) or pixel coordinates to clamped `(x, y, w, h)` bounds and saves in-place via Pillow.

#### OCR Dispatch & Splitting (`main.py`, `backend/engine_worker.py`)
`engine_worker.py` communicates over newline-delimited JSON on `stdin`/`stdout` (redirecting `stdout` to `stderr` so library logs never corrupt protocol JSON). Allowed worker methods: `_init_engines`, `get_engine_status`, `run_ocr`, `_analyze_frame`, `segment_text`, `analyze_text`, `lookup_word`, `detect_dialogue_region`, `get_ai_status`, `download_ai_reranker`, `unload_ai_models`. Per-capture `speaker_roi` coordinates and per-game `confirmed_names` rosters are validated (`_normalize_speaker_roi`, `_normalize_confirmed_names`) and passed explicitly as per-request `_analyze_frame` arguments rather than shared instance state.

- **Primary (`meikiocr`)**: `_run_meiki_detailed` converts the cropped image to BGR (`numpy`) and invokes:
  1. `run_meiki_with_topk` (`backend/post_ocr.py`): runs `meikiocr` detection + recognition while retaining pre-NMS overlapping top-3 character candidates (`top_k`) per slot for downstream confusion gating.
  2. `_filter_background_noise` and `filter_hud_and_ui_boxes` (`enable_hud_filter`): strips low-Japanese-ratio labels, numeric stat counters (`HP`/`MP`/`Lv`), VN menu strings (`UI_LABEL_STOPLIST`), and isolated top/right RPG sidebar fragments.
  3. `recover_dakuten_2x` (`enable_native_2x_dakuten`): re-reads horizontal lines with dakuten-uncertain characters (`top_k` margin `< 0.70` or low conf) on a `2x` Lanczos-upscaled crop and accepts dakuten-only substitutions with higher confidence.
  4. In `ocr_mode == "auto"`, `select_dialogue_region` (`backend/local_ai.py`) clusters detected text boxes to isolate the active dialogue window, followed by `_filter_furigana_boxes` and `_order_vertical_boxes` (right-to-left for vertical columns).
  5. **Faint-line CLAHE retry (`enable_faint_clahe`)**: if `mean_conf < 0.75`, `_run_meiki_clahe_retry` enhances luminance via `enhance_faint_line_clahe` (LAB-space CLAHE `clipLimit=2.5`) and adopts the retry if `mean_conf` improves by `> 0.03`.
- **Lazy / Fallback (`manga_ocr`)**:
  - Triggered when `ocr_engine == "manga_ocr"`, `meiki_ocr_engine is None`, `auto_ocr_fallback` triggers (`mean_conf < 0.55` or empty text), or `enable_lazy_vertical_manga_ocr` triggers on vertical frames (`is_vertical_layout` and `mean_conf < 0.65`).
  - `_run_manga_on_boxes` crops detected vertical boxes directly (`boxes_to_ocr_crops`); `_run_manga_ocr_sync` uses `_split_ocr_regions` (`_detect_text_boxes_2d` on frames `h > 360` or stroke-transition splitting + column-valley slicing on wide strips `w > h * 3.8`) before `1.3x` contrast enhancement and `_merge_ocr_chunks` overlap stitching.
  - `_maybe_unload_idle_ai()` releases `manga_ocr_engine` after `ai_idle_unload_seconds` when `ocr_engine != "manga_ocr"`.

#### Post-OCR Caching & Correction Pipeline (`backend/post_ocr.py`, `backend/ngram_lm.py`, `backend/dakuten_cnn.py`)
`analyze_text` runs `apply_post_ocr_corrections` prior to final segmentation and dictionary lookup:
1. **`DialogueROICache` (`roi_cache.json`, `layout_version = 2`)**: Learns per-`app_id` dialogue coordinates in `ocr_mode == "auto"` (and speaker coordinates in `auto`/`bottom_40` when `enable_roi_cache` is enabled) by comparing quantized (`2%` grid) box signatures across captures. Keeps wide horizontal dialogue spans, vertical speaker headroom, a separate `speaker_region` (`get_speaker_region()`), and up to `32` `confirmed_names` per game (`record_confirmed_name()` / `get_confirmed_names()`), while refusing to lock oversized `>55%` UI scatter regions.
2. **Speaker Nameplate Splitting & Optional Detectors (`backend/ocr_layout.py`, `backend/speaker_candidates.py`, `backend/speaker_ocr.py`, `backend/speaker_classifier.py`, `backend/speaker_yolox.py`, `backend/speaker_workflow.py`)**:
   - `split_nameplate` (`ocr_layout.py`) separates confident above/left nameplates from dialogue (including ASCII/bracketed labels and quoted ellipsis replies) while keeping restoration controls intact.
   - `retry_name` (`speaker_ocr.py`, `enable_vocr6_retry`) re-reads low-confidence / narrow-margin speaker crops using SHA-256-verified `VOCR6.2_L_fast.onnx` (`2.5 MB`) and surfaces disagreements as `ocr_speaker_suggestion`. With Speaker Lite enabled, `verify_split_correction` checks for misread borders, overlapping glyphs or a close alternate character. Two extra distinct crops must agree before a correction becomes the primary reading. The worker returns the MeikiOCR line as the alternative and `ocr_speaker_original` for restoration. Inline tags bypass correction.
   - `suggest_name` (`speaker_candidates.py`, `enable_textspot_names`) scores `textspot8_int8.onnx` proposals and inline/beside labels (`ocr_speaker_candidate`). Non-backlog dialogue sentences filtered by menu/status heuristics can still enter conditional `YOLOX`. In Bottom 40%, Auto, and Fullscreen (via `_detector_subband` on uncropped frames), opt-in `enable_hybrid_speakers` runs the SHA-256-verified 26-feature logistic fallback (`defaults/speaker-v1.json`, `threshold >= 0.60, gap >= 0.20`), and opt-in `enable_yolox_speakers` runs Decky Yomi Speaker Detector Lite (`yolox_nano_960x256_v5_lite.onnx`, `v5-lite`, derived from Apache-2.0 `YOLOX-Nano`, `3.48 MB`, 3 threads, installed & SHA-256-verified via `install_yolox` / `get_yolox_status`) with edge/disagreement-triggered adaptive `VOCR6` crop expansion, quoted-dialogue rejection, confirmed-name near-miss resolution (`_match_confirmed_name`), and two suggestion-only fallbacks when no speaker clears the normal detection threshold.
   - **Speaker memory** uses the last eight measured boxes. The latest box must overlap a second box on the same row. Vertical padding scales with glyph height, keeping the next dialogue line out of the reader. Bottom 40% maps the stored screen percentages into crop coordinates and sends only the clipped rectangle to the worker. A fresh reading yields `memory_suggested`. Capture diagnostics report `roi_enabled` and `speaker_roi` separately from Auto's `cached` flag.
   - **Proposal rescoring** (`backend/speaker_rescore.py`) groups up to 64 raw YOLOX anchors near a detected dialogue row. For quoted dialogue, the SHA-256-verified `defaults/speaker-v4.json` logistic model ranks clusters by class scores, objectness, agreement and geometry. Only the top proposal can yield `rescored_suggested`. The detector filters speaker boxes that overlap a quoted dialogue row before deciding whether to rank weaker boxes. This reuses the same ONNX pass and keeps the normal detection thresholds intact. Both fallbacks check nearby dialogue and UI overlap. Without matching MeikiOCR evidence, VOCR6 must agree across crop views including a horizontal expansion. When most views recover a clipped name, that expansion keeps a small vertical margin bounded by the next dialogue row. Neither fallback exports a training box to the ROI cache.
   - **Post-YOLOX workflow diversion (`backend/speaker_workflow.py`)**: Legacy rules and heuristics stay untouched for non-YOLOX runs. When `enable_yolox_speakers` is enabled, `apply_yolox_post_ocr` reuses the `YOLOX` pass (`dets_out`) to filter `choice_or_ui` rows (`>= 0.45`) that do not overlap `dialogue_text` (`>= 0.25`)—clearing compact UI menus (`<= 10` chars) while preserving standalone multi-word choices—and promotes verified unsplit `row[0]` speaker headers out of `raw_text` with `ocr_speaker_original` kept restorable. `pure_ui` detections also suppress `DialogueROICache.update_from_capture` writes and skip `auto_ocr_fallback` (`should_skip_manga_fallback`) on non-vertical UI screens.
3. **`MeCabDakutenCorrector` (`enable_mecab_dakuten_fix`)**: Scans unknown kana tokens (`>= 2` chars) and adjacent short hiragana pairs (`<= 3` chars each, total `>= 3` chars) and tests single-character dakuten/handakuten flips that merge into a single known non-proper-noun UniDic content word (`動詞`, `形容詞`, `形状詞`, `副詞`, `名詞`) present in JMDict with improved Viterbi cost (`tier="auto"`, `reason="mecab_span_merge"`).
4. **`KenLMJointReranker` + `DialogueNgramLM` (`enable_kenlm_rerank`)**: Inspects slots flagged by `extract_uncertain_dakuten_positions` (top-K margin `< 0.70` or `conf < 0.85`) plus declarative `Noun + か + 無い/ない/ある/いる/でき/出来` patterns. Scores candidates with:
   $$\text{Score} = \log_{10}(p_{\text{ocr}}) + \lambda_{\text{pix}} \cdot \text{pixel\_log\_prob} + \lambda_{\text{lm}} \cdot \text{LM}(\text{tokens})$$
   using either a compiled `kenlm` model (`.klm`) or `DialogueNgramLM` against a read-only SQLite 4-gram Stupid-Backoff table (`ja_dialogue_lm.db`, `alpha=0.4`, `8,192`-entry LRU cache).
5. **`DakutenMicroCNN` (`enable_dakuten_cnn`)**: 32×32 3-class CNN (`none`, `dakuten`, `handakuten`) with `Conv2d(1→16, 3×3) → MaxPool → Conv2d(16→24, 3×3) → MaxPool → Conv2d(24→32, 3×3) → QuadAvgPool(2×2) → Linear(128→3)` executed via pure NumPy (`.npz`) or ONNX Runtime (`.onnx`). Supplies `pixel_log_probs` for cropped character bounding boxes during `KenLMJointReranker.rerank`.
6. **Two-tier policy**: Proposals with `score_delta >= 1.5` (or deterministic `mecab_span_merge`) are applied silently as `ocr_fixes` (`tier="auto"`). Proposals with `0.5 <= score_delta < 1.5` are returned as `soft_hints` (`tier="hint"`) for one-click user confirmation without mutating the sentence.

#### Morphology, Grammar, and Dictionary Lookup (`backend/japanese.py`, `backend/grammar.py`)
- `segment_text` tokenizes text with `fugashi` + `unidic-lite`, recording `surface`, `reading`, `lemma`, `base`, `base_reading`, `pos`, and character offsets.
- `JapaneseLookup` (`backend/japanese.py`) matches contiguous UniDic spans (idioms/expressions like `気をつけて` and inflections like `行った` / `帰っちゃった`), guarded by `_syntactic_allows_phrase` and `_entry_supports_phrase` to prevent false particle merges. Queries both JMDict/KANJIDIC2 (`jamdict`) and SQLite custom dictionaries (`custom_dicts.db`), ranking entries by exact match, reading alignment, and `dict_priority_order`.
- **Bounded LRU caches (`_LRUCache`)**: `10,000` entries each for JMDict and KANJIDIC2 per dictionary instance, `2,048` entries for custom dictionary lookups, and `64` entries for custom table schema metadata.
- `explain_word_grammar` (`backend/grammar.py`) generates deterministic explanations for particles (`PARTICLE_ROLES`), verb/adjective inflections, spoken contractions (`ちゃう` / `ちゃった`), and passive/potential ambiguity (`られる`).

#### Optional AI Contextual Explainer (`backend/local_ai.py`)
- `LocalSlmExplainer` validates endpoints via `_validate_endpoint` (allowing `https://` or `http://` restricted to loopback, `.local`, and RFC1918 private LAN addresses) and verifies TLS using `find_ca_bundle()` (`SSL_CERT_FILE`, `certifi`, or system CA bundles).
- Supports Ollama (`/api/generate`, `/api/tags`) and OpenAI-compatible (`/v1/chat/completions`, `/v1/models`) APIs using `DECKY_YOMI_API_KEY` or `0600 secrets.json`.
- `build_prompt` grounds explanations in the current sentence, up to 4 previous sentences from `dialogue_history`, UniDic morphology, and verified dictionary glosses for either `mode="word"` or `mode="sentence"` breakdowns, enforcing Japanese script with parenthetical furigana and no romaji.

#### Controller Input (`backend/controller_monitor.py`)
`ControllerButtonMonitor` supports two backends:
1. **Steam Deck HID (`/dev/hidraw*`)**: Scans `/sys/class/hidraw/hidraw*/device/uevent` for Valve VID `0x28DE` and PID `0x1205` (Steam Deck) or `0x12FB` (InputPlumber), preferring `:1.2`. Sends `CLEAR_DIGITAL_MAPPINGS` (`0x81` via `HIDIOCSFEATURE`), then reads 64-byte packets:
   - `ButtonsL` (`data[8:12]`, uint32 LE): `DPAD_*`, `A/B/X/Y`, `L1/R1`, `L2/R2`, `L3/R3`, `L5/R5`, `SELECT/START/STEAM`, pad touches.
   - `ButtonsH` (`data[12:16]`, uint32 LE): `L4` (`0x0200`), `R4` (`0x0400`), `QAM` (`0x00040000`).
2. **DroidDeck Shared-Memory Ring (`RBIF` / `IMU1`)**: When no matching `/dev/hidraw*` device exists, locates `fakeinput-rings/ring0` (`/dev/shm` or `/run`), performs seqlock reads over the `RBIF` header (`+0x28`) and `IMU1` tail (`+0x18068`) for `A/B/X/Y`, `L1/R1`, `L3/R3`, `L4/R4`, `L5/R5`, `SELECT`, `START`, `STEAM`, `QAM`, and pad touches.

#### Persistence & Diagnostics (`~/homebrew/settings/decky-yomi/`)
- **`config.json`**: Merged on startup with `defaults/config.json`; any legacy `ai_slm_api_key` field is automatically migrated to `secrets.json` and stripped.
- **`secrets.json`**: `0600` owner-only JSON storing `ai_slm_api_key`.
- **`roi_cache.json`**: Per-Steam-`app_id` learned or manually locked dialogue ROI rectangles.
- **`models/`**: Optional local model assets (`ja_dialogue_lm.db` / `ja_dialogue.klm`, `dakuten_cnn.npz` / `dakuten_cnn.onnx`).
- **`vocab.db`**:
  - `vocabulary(id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT NOT NULL, reading TEXT, meaning TEXT, pos TEXT, context_sentence TEXT, game_name TEXT, created_at TEXT, review_count INTEGER, last_reviewed TEXT)` with `idx_vocab_word`.
  - Deduplicated in `save_word` on `(word, reading, meaning)`; exported to `vocab_export.tsv` or formula-escaped `vocab_export_safe.tsv` (`spreadsheet_safe_export`).
- **`custom_dicts.db`**: Each imported Yomitan `.zip` (enforcing `512 MiB` archive, `1,000` entry, `32 MiB` member, `4 GiB` total, and `1,500,000` term limits) creates table `dict_<safe_name>(expression, reading, tags, rules, score, glossary, sequence, extra)` indexed on `expression` and `reading`. Also populated via one-click `download_pixiv_dict`.
- **`diagnostics.jsonl`**: `RotatingFileHandler` (`2 MB`, `3` backups) recording backend `@traced` spans, worker stderr, and batched frontend breadcrumbs. `get_hidraw_button_state` is intentionally untraced to prevent poll log rotation, and OCR text snippets are omitted unless `log_ocr_text` or `DECKY_YOMI_LOG_OCR_TEXT=1` is set.

### 2.4 Backend RPC Surface (`Plugin` in `main.py`)

| Category | Methods |
| --- | --- |
| Capture & OCR | `capture_screen`, `run_ocr`, `detect_dialogue_region`, `get_cached_game_roi`, `reset_game_roi` |
| Analysis & Lookup | `segment_text`, `lookup_word`, `capture_and_analyze`, `analyze_text`, `get_latest_result` |
| AI & Memory | `get_ai_status`, `unload_ai_models`, `explain_grammar_ai`, `list_ai_models` |
| Input | `get_hidraw_button_state`, `start_trackpad_selection` |
| Vocabulary | `save_word`, `get_vocab_list`, `get_vocab_count`, `delete_word`, `export_vocab_csv` |
| Dictionaries | `import_yomitan_dict`, `lookup_custom_dict`, `download_pixiv_dict`, `get_custom_dicts`, `delete_custom_dict` |
| Setup & Config | `get_engine_status`, `get_yolox_status`, `get_components_status`, `start_install`, `get_install_progress`, `cancel_install`, `install_vocr6`, `install_yolox`, `get_settings`, `update_settings`, `log_frontend` |

### 2.5 Simulator, Training, and Evaluation Tooling (`simulator/`, `scripts/`)

- **Desktop Gaming Mode Simulator (`simulator/`)**: `simulator/run.mjs` builds and watches the Rollup plugin bundle and spawns `simulator/server.py` (loopback HTTP/RPC bridge + screenshot-backed capture shims in `simulator/bin/`). `simulator/decky.js`, `simulator/screen.js`, and `simulator/host.js` emulate Decky Loader's plugin lifecycle, `alwaysRender`, `UIComposition`, `showModal`, game/overlay input focus, and keyboard/gamepad triggers, with an automated WebKit regression suite (`simulator/smoke.py`, `simulator/smoke.js`, invoked via `npm run sim:test`).
- **Offline Model & Evaluation Scripts (`scripts/`, `backend/model_builder.py`)**:
  - `backend/model_builder.py` (shared with `scripts/train_dakuten_cnn.py` and `scripts/train_ngram_lm.py`, also invoked in-UI during Setup via `start_install("all" | "post_ocr_models")`): Builds `dakuten_cnn.npz` (synthetic font renders) and `ja_dialogue_lm.db` (pruned 4-gram SQLite LM from Tatoeba) atomically into `<data_dir>/models/`.
  - `scripts/eval_ocr_accuracy.py`, `scripts/eval_post_ocr.py`, `scripts/bench_neural_ceiling.py`: Benchmark OCR character recall, Dakuten Error Rate (DER), False-Positive Rewrite Rate (FPRR), latency, and peak RSS across post-OCR configurations.
  - `scripts/yolox_nano.py`, `scripts/train_yolox_vn.py`, `scripts/train_v4_end2end.py`, `scripts/eval_yolox_vn.py`, `scripts/eval_task32_pipeline.py`, `scripts/benchmark_hybrid_worker.py`, `scripts/train_speaker_ranker.py`, `scripts/train_quality_classifier.py`, `scripts/train_speaker_rescore.py`, `scripts/validate_speakers.py`, `scripts/build_5k_manifest.py`, `scripts/build_vn_yolo_dev.py`, `scripts/synth_vn.py`, `scripts/pseudo_label_5k.py`, `scripts/run_task5_4_and_v2.py`: Train, calibrate, and evaluate the speaker ranker, `YOLOX-Nano 960×256` layout detector, quality classifier, and sequential worker memory against canonical game-grouped splits.

#### Speaker Lite v5

The installer pins the epoch 24 FP32 export and keeps the previous detector under its original filename. `detector_path` selects v3 only when v5 is absent. The status check and inference use the same path. Enabling the option explicitly installs v5 after verifying its size and SHA-256. Both versions run on CPU. Neither weights file is bundled with the plugin.

The training split contained 1,845 frames, including 796 manual reviews, 558 pseudo-labels, 241 development frames and 250 synthetic views. The separate validation fold contained 46 frames. Of the 414 training frames with a dialogue box and no speaker box, 357 were real and 57 synthetic. The last four of 24 epochs excluded synthetic views. A tall, colored initial can extend beyond both line readers' boxes. For high scoring detections with matching text, the plugin checks a connected component at the left edge and requires two identical isolated kanji readings before restoring the initial.

Bottom 40% replay used MeikiOCR, retries, TextSpot8, the extra ranker and Speaker Lite without any saved game memory. Counts use the primary split or the first suggestion. Alternatives receive no credit.

| Frames | Previous code with v3 | Previous code with v5 | Revised code with v5 | Revised false suggestions |
| --- | ---: | ---: | ---: | ---: |
| Clean subset of 220 | 92/100 | 92/100 | 95/100 | 0/92 |
| Full 220 | 107/115 | 107/115 | 110/115 | 0/105 |
| TASK-41, one unknown excluded | 22/25 | 23/25 | 25/25 | 0/34 |
| Additional reviewed test split | 26/33 | 26/33 | 26/33 | 0/14 |
| Translucent stress set, seed 931 | 295/360 | 299/360 | 307/360 | 1/60 |

The full and TASK-41 sets informed the fixes. Treat those as regression results. The extra ranker recovers one TASK-41 name on v3, explaining the earlier 21/25 result with the ranker disabled. The 47 additional test frames stayed separate from the 198 additional validation frames. The stress set uses 240 background draws with 180 faded variants. The plugin recovered the saved bright name with an empty cache.

#### Reproducing the v4 speaker scorer

Use the game-grouped manifest from `scripts/build_5k_manifest.py`, the installed MeikiOCR dependencies, Noto CJK fonts and verified v3-lite and VOCR6 files in `~/.cache/decky-yomi-bench/{yolox,vocr6}`.

```bash
export PYTHONPATH="$HOME/homebrew/settings/decky-yomi/py_modules"
export HF_HOME="$HOME/homebrew/settings/decky-yomi/models"
manifest="$HOME/Decky_yomi/test_runs/task5_4/split_manifest.json"
work="$HOME/.cache/decky-yomi-bench/rescore"
/usr/bin/python3 scripts/pseudo_label_5k.py --manifest "$manifest" --out "$work/pseudo.json"
/usr/bin/python3 scripts/train_speaker_rescore.py "$manifest" "$work/pseudo.json" "$work"
```

The first pass processes all training frames by default. It uses MeikiOCR, v3-lite and VOCR6 to filter pseudo-labels. VOCR6 also helps exclude uncertain negative examples. This provenance applies to the separate v4 scorer in `defaults/speaker-v4.json`. The second fits a logistic classifier on weak proposals from those frames and from outlined names over detailed scenery. Faded variants stay in the same split as their backgrounds. Validation and test reports distinguish box overlap from exact VOCR6 readings using known dialogue geometry. The script writes the candidate model and prints its digest. Evaluate it with the full OCR pipeline before replacing the bundled JSON and digest.

The bundled v4 fit used 234 weak proposals (108 positive, 126 negative). The real-data pass retained 1,519 of 1,833 training screenshots across 336 series groups. Synthetic training added 720 base scenes and 540 lower-opacity variants. A teacher miss with a plausible VOCR6 reading was excluded from the negative examples.

On 192 labeled game frames with Bottom 40% and the optional speaker detectors enabled, rescoring left all results unchanged. There were 86 exact readings, 12 misses, two incorrect readings and 92 correct abstentions. In the 420-view synthetic test split, four additional names were read correctly with known dialogue geometry, but the full pipeline gained no additional exact readings. A separate bright-background regression frame recovered the correct name both with an empty cache and after three synthetic warm-up captures. Sixty synthetic speaker-free controls produced zero memory suggestions.

To compare a refit on v5, supply a converted review list in place of the pseudo-label file, use `--reviewed` and pass the pinned v5 file with `--detector`. The script intersects reviews with training paths and series, checks hashes and rejects duplicates. Use a separate output directory. This experiment used 617 matching reviews and the synthetic training split. Only 20 of 109 weak proposals were positive. It recovered two overlapping boxes on the 420-view synthetic test split versus six with the bundled scorer, so both detectors retain the v4 scorer.

#### Checking a capture

Inspect the `ocr.capture` event in `diagnostics.jsonl` under the plugin settings directory. Bottom 40% can use a speaker rectangle even when the Auto crop flag `cached` is false.

| Field or detector result | Interpretation |
| --- | --- |
| `roi_enabled` | A game ID and a supported capture mode allowed the per-game cache on this request. |
| `speaker_roi` | A learned speaker rectangle intersected the capture and was forwarded to the worker. |
| `memory_suggested` | VOCR6 read the current frame at the remembered position. |
| `rescored_suggested` | The v4 scorer selected a weak proposal and the current readings supported it. |
| `abstained` | Evidence was insufficient to suggest a name. |

On the regression frame, 20 warm calls per path gave median times of 36 ms for detector inference and decoding, 38 ms including proposal collection, 50 ms including rescoring and reading, and 55 ms for detection with memory recovery. These measurements exclude capture, earlier OCR stages, dictionary lookup and rendering.
