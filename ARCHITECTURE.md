# Decky Yomi Architecture (HLD & LLD)

This document covers the high-level system architecture and low-level module design of Decky Yomi.

---

## 1. High-Level Design (HLD)

Decky Yomi runs across three isolated execution boundaries on SteamOS:

1. **Steam CEF UI (`src/`)**: TypeScript/React bundle loaded by Decky Loader inside Steam's Chromium Embedded Framework (`SP` / QAM). It renders both the Quick Access Menu panel and the global in-game overlay.
2. **Decky Plugin Backend (`main.py`)**: Python async backend hosted inside Decky's frozen `PluginLoader` process (PyInstaller). Handles configuration, SQLite persistence, screen capture, hardware button polling, and dependency management.
3. **Standalone Engine Worker (`backend/engine_worker.py`)**: A separate `/usr/bin/python3 -I` child process that isolates heavy ML/NLP dependencies (`meikiocr`, `onnxruntime`, `manga-ocr`, `torch`, `fugashi`, `jamdict`) installed in `~/homebrew/settings/decky-yomi/py_modules` from Decky's frozen runtime.

```mermaid
flowchart TD
    Game["Game / Visual Novel (Gamescope)"]
    HW["Steam Deck Controller (/dev/hidraw*)"]
    UI["Steam CEF Frontend (React / @decky/ui)"]
    Backend["Decky Backend (main.py in PluginLoader)"]
    LiveAdapters["Live Dialogue (text_source.py, engine_detector.py, proton_textractor.py)"]
    Worker["Engine Worker (standalone python3 -I)"]
    Store["Local Storage (settings/decky-yomi/)"]

    HW -->|"64-byte HID packets"| Backend
    UI -->|"Decky RPC (call)"| Backend
    Game -->|"PipeWire / ffmpeg x11grab"| Backend
    Game -.->|"Unix sock / :8767 bridge / Manual LunaHook"| LiveAdapters
    LiveAdapters <-->|"in-proc snapshots & 0600 history"| Backend
    Backend -->|"newline JSON stdin/stdout"| Worker
    Worker -->|"py_modules + HF models"| Store
    Backend -->|"config.json, vocab.db, custom_dicts.db, live-dialogue/, diagnostics.jsonl"| Store
```

### Key Design Decisions

- **Worker isolation (`engine_worker.py`)**: Decky's `PluginLoader` runs as a frozen binary whose `sys.executable` points to `PluginLoader` rather than system Python. Running `MeikiOCR`, `MangaOcr`, `fugashi`, and `jamdict` inside a dedicated `/usr/bin/python3 -I` subprocess avoids ABI/library collisions and keeps `PluginLoader` startup fast.
- **Separated live-dialogue vs. OCR paths (`capture_live_dialogue` vs. `capture_and_analyze`)**: When `live_dialogue_app_id` is enabled for the focused game, `ShortcutManager` and `MainPanel` try `capture_live_dialogue(app_id)` first for local lookup with a one-line cache and fall back cleanly to screenshot OCR (`capture_and_analyze`) if no fresh line (`3s` `CLOCK_BOOTTIME` TTL) is active.
- **Anti-cheat-safe manual Proton hooking & zero-binary packaging**: Game process attachment is never automatic—it requires an explicit UI click in Settings, refuses EasyAntiCheat/BattlEye/XIGNCODE/GameGuard/Vanguard games, compiles `LunaCLI{32,64}.exe` solely via `backend/lunahook_cli.c` (or CI Release assets downloaded only after explicit user confirmation), and includes no `.exe` files in Git or `decky-yomi-*.zip`.
- **Private installer environment**: Dependency installation bootstraps a private `venv`/`ensurepip` (`installer-venv`) using `/usr/bin/python3 -I` with `TMPDIR` inside `~/homebrew/settings/decky-yomi/installer-tmp`, preventing RAM-backed `/tmp` exhaustion.
- **Hardware HID shortcut polling**: Steam consumes controller events before browser listeners see them during gameplay, so `ControllerButtonMonitor` reads raw HID packets directly from `/dev/hidraw*` (`:1.2` interface) to detect rear grip holds (`L4`/`R4`/`L5`/`R5`).
- **Native modal input trapping**: When the interactive overlay opens, `InGameOverlay` opens a native Steam `showModal` (`ModalRoot` + `Focusable`) on `GamepadUI_Full_Root` (`SP`), keeping `ABXY` and D-Pad presses inside the overlay rather than forwarding them to the game underneath.

---

## 2. Low-Level Design (LLD)

### 2.1 Capture, OCR, and Lookup Sequence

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
    SM->>PY: "capture_and_analyze(null)"
    PY->>PY: "capture_screen() -> PipeWire / ffmpeg -> _crop_image()"
    Note over SM,UI: "Loading modal shown at 450ms if still running"
    PY->>EW: "run_ocr(capture.png)"
    EW-->>PY: "Recognized Japanese string"
    PY->>EW: "analyze_text(raw_text, image_path)"
    EW-->>PY: "Expression spans, components, and ranked dictionary entries"
    PY-->>SM: "AnalysisResult"
    SM->>UI: "showModal(OverlayModalHost)"
    User->>SM: "D-Pad / L1 / R1 / A / Y / B"
    SM->>UI: "OverlayAction events"
```

### 2.2 Frontend Components (`src/`)

| File | Responsibility |
| --- | --- |
| `src/index.tsx` | Registers QAM panel (`MainPanel`), global overlay (`routerHook.addGlobalComponent("DeckyYomiOverlay", InGameOverlay)`), diagnostics, and `shortcutManager.start()`. |
| `src/utils/shortcutManager.ts` | Polls `get_hidraw_button_state` every `80ms`; manages `L4` hold trigger (`380ms`), tries `capture_live_dialogue(appId)` before `capture_and_analyze`, `regionPreview` timer (`4.5s` or pinned), `30s` inactivity auto-dismiss, and edge-triggered/repeat `OverlayAction` dispatch (`prev_word`, `next_word`, `prev_defined`, `next_defined`, `prev_entry`, `next_entry`, `save_word`, `recapture`, `dismiss`). |
| `src/components/InGameOverlay.tsx` | Renders `#decky-yomi-region-guide` (`UIComposition.Notification`) and the holding badge; opens Steam's `showModal` (`ModalRoot` + `Focusable`) with `OverlayResultsCard` when `state.visible` is true and tags live results. |
| `src/components/MainPanel.tsx` | 2-column QAM navigation (`Read`, `Vocab`, `Settings`, `Setup`), live-first vs. OCR capture routing, engine readiness banner, and toast notifications. |
| `src/components/OCRPanel.tsx` | Region preset dropdown, `Capture & Analyze` (OCR) trigger, `Read Live Dialogue` trigger, `Dialogue History` line selector/clear control, preview guide trigger, and manual Japanese text lookup (`analyze_text`). |
| `src/components/SettingsPanel.tsx` | Configures `ocr_engine`, `hotkey_trigger`, region presets, custom box sliders (`X`, `Y`, `W`, `H`), Yomitan `.zip` import, plus Live Dialogue controls (engine detection, explicit download confirmation for LunaHook/CI assets, manual Attach/Detach, custom H-code, and thread selector). |
| `src/components/DictionaryResults.tsx` | Word-by-word cards inside QAM with readings, POS badges, `KanjiDetail`, and deduplicated `save_word`. |
| `src/components/VocabList.tsx` | Paginated (`50` per page) vocabulary browser with delete and `.tsv` export. |
| `src/components/DownloadManager.tsx` | Polls `get_components_status` (`1.5s` interval while installing), shows progress/logs, and triggers `start_install` / `cancel_install`. |
| `src/utils/diagnostics.ts` | Wraps `@decky/api` `call` with timed RPC tracing, localStorage breadcrumb buffer (`max 100`), error/rejection listeners, and batched `log_frontend` flushing every `2s`. |

### 2.3 Backend Modules (`main.py` & `backend/`)

#### Screen Capture (`main.py`)
`capture_screen(region)` resolves `region` from `get_configured_region()` if `None`, then tries capture providers in order:
1. `_capture_pipewire`: `gst-launch-1.0 -e pipewiresrc do-timestamp=true num-buffers=5 ! videoconvert ! pngenc snapshot=true ! filesink location=...` (with `runuser -u deck --` when UID is `0` and `XDG_RUNTIME_DIR=/run/user/1000`).
2. `_capture_ffmpeg`: iterates `_get_candidate_displays()` (`:1` first for game display, then `:2..:5`, then `:0`).
3. `_capture_grim` and `_capture_spectacle` fallbacks.

`_crop_image(path, region)` converts percentage (`0..100`) or pixel coordinates to clamped `(x, y, w, h)` bounds and saves in-place via Pillow.

#### OCR Dispatch & Splitting (`main.py`, `backend/engine_worker.py`)
`engine_worker.py` communicates over newline-delimited JSON on `stdin`/`stdout` (redirecting `stdout` to `stderr` so library logs never corrupt protocol JSON). Allowed methods: `_init_engines`, `get_engine_status`, `run_ocr`, `analyze_text`, `segment_text`, `lookup_word`. Sentence analysis uses `backend/japanese.py` to match contiguous UniDic spans and rank dictionary entries inside the worker.

- **Primary (`meikiocr`)**: `_run_meiki_sync` converts the cropped image to BGR (`numpy`) and calls `MeikiOCR(provider="CPUExecutionProvider").run_ocr(bgr)`. It runs text detection (`meiki.text.detect.v0.1.960x544.onnx`) and horizontal/vertical recognition (`meiki.text.rec.v0.960x32.onnx` / `vertical.32x480.onnx`) directly without manual chunking.
- **Fallback (`manga_ocr`)**: If `ocr_engine == "manga_ocr"` (or `meiki_ocr_engine is None`), `_split_ocr_regions` adapts wide/fullscreen crops for `manga-ocr`'s `224x224` ViT input:
  - Tall frames (`h > 360`): `_detect_text_boxes_2d` locates text blocks via gradient (`gx`/`gy > 18`), `MaxFilter(9)`, and 4x downsampled horizontal dilation connected components.
  - Dialogue strips: counts crisp horizontal stroke transitions (`gx >= 38`, `row_trans >= 16`, merge gap `<= 2px`), trims columns (`gx >= 38`), and slices wide lines (`w > h * 3.8`) at column-energy valleys before `1.3x` contrast enhancement and `_merge_ocr_chunks` overlap stitching.

#### Controller HID Protocol (`backend/controller_monitor.py`)
`ControllerButtonMonitor` scans `/sys/class/hidraw/hidraw*/device/uevent` for Valve VID `0x28DE` and PID `0x1205` (Steam Deck) or `0x12FB` (InputPlumber), preferring interface `:1.2`. On start it sends `CLEAR_DIGITAL_MAPPINGS` (`0x81` via `HIDIOCSFEATURE`), then reads 64-byte packets in a daemon thread:
- `ButtonsL` (`data[8:12]`, uint32 LE): `DPAD_*`, `A/B/X/Y`, `L1/R1`, `L2/R2`, `L3/R3`, `L5/R5`, `SELECT/START/STEAM`, pad touches.
- `ButtonsH` (`data[12:16]`, uint32 LE): `L4` (`0x0200`), `R4` (`0x0400`), `QAM` (`0x00040000`).

#### Dialogue selection and study

The [design and replay notes](docs/live-dialogue-roadmap.md) cover selection thresholds, trade-offs and the offline recording format. `backend/dialogue.py` compares up to four distinct OCR observations. `backend/live_study.py` schedules local analysis after a 300 ms pause, retains one result, and decorates it with reading and vocabulary hints at lookup time. Each producer connection starts a new session. An occurrence ID links history, explanations and mined examples. The optional `dialogue_examples` table associates a vocabulary ID and occurrence with the original sentence, speaker, previous line, game, count and optional PNG.

#### Live Dialogue Capture & Engine Adaptation (`backend/text_source.py`, `backend/live_adapters.py`, `backend/engine_detector.py`, `backend/proton_textractor.py`, `backend/lunahook_cli.c`)
- **Socket Receiver & Rolling History (`backend/text_source.py`)**: `DialogueSource` binds a user-private (`0700`) Unix stream socket at `~/homebrew/settings/decky-yomi/live-dialogue/<app_id>.sock` accepting monotonic JSONL state events (`visible`, `partial`, `cleared`) with a `3s` `CLOCK_BOOTTIME` snapshot TTL. Unique visible lines are deduplicated across `1s` heartbeats and persisted atomically (`0600`) to `live-dialogue/<app_id>.history.json` (up to `50` lines), powering both Read-tab recall and AI grammar story context.
- **Universal Adapters & Loopback Bridge (`backend/live_adapters.py`, `scripts/live_dialogue_bridge.py`)**: Provides `ProcessMemoryReader` (Linux `process_vm_readv` with odd/even revision torn-read protection), `RetroArchMemoryClient` (`READ_CORE_MEMORY` UDP), reconnect-retrying `SocketPublisher`, and localhost-only `LoopbackHookBridge` (`127.0.0.1:8767` `/push` & `/ws` with `Host`/`Origin` enforcement; idles without claiming the socket until pushed to).
- **Engine Detector (`backend/engine_detector.py`)**: Inspects `/proc` trees for `SteamLaunch AppId=<id>` to identify `renpy` (including ARM64 `linux-aarch64` / `linux-arm64` and reversible `yomi_live_hook.rpy` injection), `retroarch`, `unity`, `rpgmaker`, `godot`, and `proton_win32` (resolving `files/bin/wine`, `dist/bin/wine`, legacy `wine64`, and FEX/Box64 wrappers). `_has_live_proton_game_process()` treats wrapper-only shutdown trees as exited, and `_detect_anti_cheat()` blocks process hooking when EasyAntiCheat, BattlEye, XIGNCODE, nProtect GameGuard, or Vanguard markers are found.
- **LunaHook / Textractor Proton Host (`backend/proton_textractor.py`, `backend/lunahook_cli.c`)**:
  - `get_lunahook_install_plan()` / `install_lunahook(confirm_download)` requires explicit user disclosure and consent before fetching upstream `LunaHost`/`LunaHook` DLLs (`LunaTranslator` `x64_win7` / `x86_winxp` static-CRT builds via HTTP Range requests) or CI-built `LunaCLI{32,64}.exe` release assets (`<= 512 KB`, PE header and packaged SHA-256 digest verified) when `mingw-w64` is absent locally.
  - `ProtonTextractorRunner` resolves the Wine prefix owner's UID dynamically (supporting non-`deck` usernames on DroidDeck/Ubuntu), strips inline ruby/bytecode tags (`_clean_extracted_text`), and suppresses doubled-character / progressive typewriter stutter threads (`_has_hook_stutter`, e.g., KiriKiriZ glyph hooks).
  - `lunahook_cli.c` embeds a `WaitForSingleObject(OpenProcess(SYNCHRONIZE, ...))` watchdog and `on_disconnect` exit handler so `LunaCLI` terminates promptly when the game closes, avoiding `wineserver -w` hangs in Gaming Mode.

#### Persistence & Diagnostics (`~/homebrew/settings/decky-yomi/`)
- **`config.json`**: Merged on startup with `defaults/config.json`.
- **`live-dialogue/`**: `0700` directory holding active `<app_id>.sock` streams and `0600` `<app_id>.history.json` rolling backlogs; `tools/lunahook/` stores user-installed hook DLLs/CLI helpers outside the plugin package.
- **`vocab.db`**:
  - `vocabulary(id INTEGER PRIMARY KEY AUTOINCREMENT, word TEXT NOT NULL, reading TEXT, meaning TEXT, pos TEXT, context_sentence TEXT, game_name TEXT, created_at TEXT, review_count INTEGER, last_reviewed TEXT)` with `idx_vocab_word`.
  - Deduplicated in `save_word` on `(word, reading, meaning)`; exported to `vocab_export.tsv` (tab-delimited).
- **`custom_dicts.db`**: Each imported Yomitan `.zip` creates table `dict_<safe_name>(expression, reading, tags, rules, score, glossary, sequence, extra)` indexed on `expression` and `reading`.
- **`diagnostics.jsonl`**: `RotatingFileHandler` (`2 MB`, `3` backups) recording backend `@traced` spans, worker stderr, and batched frontend breadcrumbs. `get_hidraw_button_state` is intentionally untraced to prevent poll log rotation.

### 2.4 Backend RPC Surface (`Plugin` in `main.py`)

| Category | Methods |
| --- | --- |
| Pipeline | `capture_screen`, `run_ocr`, `segment_text`, `lookup_word`, `capture_and_analyze`, `capture_live_dialogue`, `analyze_text`, `get_latest_result`, `explain_grammar_ai` |
| Live Dialogue & Hooks | `get_live_dialogue_status`, `set_session_ocr`, `confirm_ocr_pair`, `analyze_history_line`, `record_live_lookup`, `export_dialogue_examples`, `get_live_dialogue_history`, `clear_live_dialogue_history`, `detect_running_engine`, `get_lunahook_install_plan`, `install_lunahook`, `install_textractor`, `attach_proton_hook`, `detach_proton_hook`, `send_textractor_hook`, `select_textractor_thread` |
| Input | `get_hidraw_button_state`, `start_trackpad_selection` |
| Vocabulary | `save_word`, `get_vocab_list`, `get_vocab_count`, `delete_word`, `export_vocab_csv` |
| Dictionaries | `import_yomitan_dict`, `lookup_custom_dict` |
| Setup & Config | `get_engine_status`, `get_components_status`, `start_install`, `get_install_progress`, `cancel_install`, `get_settings`, `update_settings`, `log_frontend` |
