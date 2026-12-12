# Decky Yomi

[![GitHub Release](https://img.shields.io/github/v/release/Apex-94/decky-yomi?style=flat-square)](https://github.com/Apex-94/decky-yomi/releases)
[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg?style=flat-square)](LICENSE)
[![Platform](https://img.shields.io/badge/Platform-SteamOS%20(x86__64)%20%7C%20Linux%20ARM64-informational?style=flat-square)](#requirements)
[![Decky Loader](https://img.shields.io/badge/Decky%20Loader-Plugin-purple?style=flat-square)](https://github.com/SteamDeckHomebrew/decky-loader)

**In-game Japanese OCR, pop-up dictionary, and Anki vocabulary miner for Steam Deck Gaming Mode.**

Decky Yomi is a [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin for reading Japanese text in visual novels, JRPGs, emulated games, and manga-style text directly on your Steam Deck without leaving Gaming Mode. Hold `L4` (or another mapped button) to capture the screen, run local OCR, segment the sentence into words, inspect furigana and dictionary definitions in a controller-friendly overlay, get optional AI dialogue breakdowns, and save words to export to Anki.

## Screenshots

| In-Game Overlay (Katawa Shoujo) | Dialogue Region Capture |
| --- | --- |
| ![In-Game Overlay](docs/screenshots/in-game-overlay.png) | ![Katawa Shoujo Dialogue Capture](docs/screenshots/katawa-dialogue.png) |

## Why Decky Yomi?

- **Built for Gaming Mode**: No desktop mode, Alt-Tabbing, or external capture cards required.
- **Controller-first UX**: Trigger with a rear grip (`L4`/`R4`/`L5`/`R5`) or `Select` and navigate words, dictionary senses, kanji details, and Anki saves with the D-Pad and face buttons.
- **Offline-first OCR & Dictionaries**: Runs local OCR ([MeikiOCR](https://github.com/rtr46/meikiocr) / [manga-ocr](https://github.com/kha-white/manga-ocr)) and local dictionaries (JMDict, KANJIDIC2, Yomitan `.zip`, Pixiv) right on the Deck.

## Features

- **Local Japanese OCR**: Uses [MeikiOCR](https://github.com/rtr46/meikiocr) (ONNX) by default for fast game and visual novel text recognition (horizontal and vertical), with [manga-ocr](https://github.com/kha-white/manga-ocr) available as a fallback option for vertical manga-style text.
- **In-game modal overlay**: Displays the recognized sentence, furigana readings, grammar/component breakdowns, and dictionary definitions over the game so button presses stay in the overlay until you close it.
- **Controller shortcut and navigation**: Hold `L4` (configurable to `R4`, `L5`, `R5`, or `Select`) to read the current screen, then use the D-Pad (`Left`/`Right` for words, `Up`/`Down` for dictionary entries), `L1`/`R1` to jump between defined words, `A` to save a word, `X` for details, `Y` to re-read, and `B` to close.
- **Region presets and visual guide**: Pick `Bottom 30%`, `Bottom 40%`, `Center`, `Full Screen`, or dial in a `Custom Region` with percentage sliders and on-screen alignment guide lines.
- **Word segmentation and Yomitan dictionaries**: Uses MeCab (`fugashi` + `unidic-lite`) with `jamdict` (JMDict + KANJIDIC2), supports importing custom **Yomitan `.zip` dictionaries** (with dictionary priority ordering, frequency, and pitch accent display), and includes one-click **Pixiv dictionary** download.
- **Optional AI dialogue breakdown**: Connect a local SLM (such as Ollama or LM Studio) or an OpenAI-compatible API endpoint to explain nuance, grammar, and slang in the context of the current sentence and recent dialogue history. API keys are stored locally with `0600` permissions.
- **Vocabulary mining & Anki export**: Save words with readings, parts of speech, definitions, and the original game sentence to a local SQLite database and export them as `.tsv` for Anki.

## Requirements

- Steam Deck running SteamOS (`x86_64`) or ARM64 Linux (`aarch64`, tested on DroidDeck / Ubuntu 26.04) with [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader)
- `gst-launch-1.0` (PipeWire) and `ffmpeg` (included on SteamOS)

<details>
<summary>ARM64 / DroidDeck Support details</summary>

Decky Yomi also supports ARM64 Linux devices such as DroidDeck:

- **PyTorch & dependencies**: The installer automatically picks CPU-only `aarch64` PyTorch wheels, falls back to `venv --without-pip` + `get-pip.py` when `ensurepip` is unavailable, and skips optional `evdev` if `gcc`/`linux/input.h` are not installed.
- **Controller input**: When no `/dev/hidraw*` Steam Deck device is present, the controller monitor reads DroidDeck's `RBIF`/`IMU1` shared-memory input ring for `L4`/`R4` and D-Pad shortcuts.
- **Paths & permissions**: Helper scripts resolve `~/homebrew` dynamically and only wrap capture commands with `runuser -u deck` when the `deck` user exists.

</details>

## Installation

### From a release ZIP (Recommended)

1. Download the latest `decky-yomi-*.zip` from the [Releases page](https://github.com/Apex-94/decky-yomi/releases).
2. In Gaming Mode, open **Decky -> Settings -> Developer** and enable **Developer Mode** if needed.
3. Choose **Install Plugin from ZIP** and select the downloaded archive.
4. Open **Decky Yomi -> Setup** in the Quick Access Menu and run the one-click downloader to install the Python packages and OCR models into `~/homebrew/settings/decky-yomi/`.

### From source

```bash
npm install
npm run build
./scripts/deploy.sh
sudo systemctl restart plugin_loader
```

If you want to pre-install Python dependencies manually before deploying, run `./backend/install_deps.sh`.

## Live dialogue and study

Choose **Capture method** in **Read** or **Settings** while the game is running. The shortcut and Read use the same choice for that game.

- **Screen OCR** captures the configured screen region. Ordinary captures leave hook selection alone.
- **Live Dialogue** reads text from a game adapter or hook. It works without an OCR engine. If no line is available, Yomi explains what to check and leaves the screen untouched. Only explicit verification or screenshot mining takes a screenshot in Live mode.

Choosing Live starts a local listener. One game can use the listener at a time. When returning to a previously configured game, use **Start live listener for this game** if prompted. Switching that game to Screen OCR stops its listener. For Proton games, attach the hook manually in Settings each session.

Auto can show the first line before confirming a thread when a single Unity display hook and its substring helper agree. If the line is missing, leave it on screen and select its preview under **Settings → Dialogue thread**. Yomi buffers up to six settled lines per candidate during detection, including the current line. Only the selected thread’s buffered text goes into history. Auto ranks changing Japanese text, dialogue timing after button presses and display hooks. The selected thread and detection state appear in Settings. If several threads look equally likely, choose a preview under **Dialogue thread** or optionally use **Verify dialogue with screen OCR** in Read. Resetting a selection clears the saved preference. A matching game build can reuse a thread preference after fresh dialogue arrives.

For **RPG Maker MV/MZ**, start the game, enable the stream, choose **Install RPG Maker dialogue plugin** and restart the game. The button appears for recognized unpacked desktop layouts. The game must allow NW.js to use Node HTTP and use standard message windows. Installation writes `js/plugins/DeckyYomi.js` and appends a registration to `js/plugins.js` under the game root or `www/`. Use **Remove RPG Maker dialogue plugin** while the game is running and restart to undo it. Disabling the listener leaves the plugin installed. The plugin checks for the matching game on the local bridge before sending text.

For **Godot 4 and Unity TextMeshPro**, the [source adapters](scripts/adapters/README.md) let a cooperating game or mod send the selected dialogue widget to the listener. These require integration in the game project or a supported mod. Engine detection alone cannot enable them.

**Auto** OCR can separate a likely speaker name from the sentence and exclude groups of small menu labels. The overlay and Read tab show the possible speaker. If it belongs in the sentence, use **Include … in editable text** and **Look up text**. Manual crops bypass these layout rules.

- **Settings** shows source status when opened or refreshed. Reset a mistaken selection, choose a thread manually, or change the capture method.
- **Read** keeps up to 50 occurrences per game on disk and lists the latest 30. Selecting one pins its sentence. AI explanations can use the preceding four entries from that session. Clear History removes the backlog. Saved vocabulary and exports have their own copies.
- **Reading assistance** defaults to Immersion. Assisted flags new and revisited terms, Study shows recent encounter counts, and Review highlights saved vocabulary. Counts cover up to 50 locally analyzed lines.
- **Verify dialogue with screen OCR** can also compare a live line with a full screen capture. Confirm a pair only when the game line matches the visible dialogue. Settings shows session statistics and offers a custom crop after multiple samples. Confirmations never rewrite a sentence.

To keep additional examples, enable **Save dialogue examples**. Each time you save a sense on a different live line, the plugin keeps a separate example with its preceding line, speaker if available, game and encounter count. **Read dialogue with screenshot for mining** optionally captures the configured region. Save the word before requesting another screenshot. The last requested frame stays in memory until replaced, history is cleared or the listener stops.

**Vocab → Export dialogue examples for Anki** creates a separate TSV in the plugin settings directory under `dialogue-export/`. Use a note type with Example ID as its first field, then Word, Reading, Meaning, Sentence, Speaker, Previous, Game, Encounters and Image. Display Word on the card front. Copy any exported PNGs to Anki’s `collection.media` folder. The regular vocabulary TSV keeps its existing columns.

## Controls in Overlay

- **D-Pad Left / Right**: Move between words
- **L1 / R1**: Jump to previous / next word with a dictionary match
- **D-Pad Up / Down**: Browse dictionary senses for the selected expression and its word parts
- **A**: Save the displayed dictionary headword, reading, part of speech, and sense with the original sentence
- **X**: Open **Details** for alternate senses, word components, and kanji (`B` returns to the same word and sense)
- **Y**: Re-capture and re-read
- **B** (or hold `L4`): Close overlay

The overlay groups expressions such as 気をつけて and inflections such as 行った. The reading above each group follows the text on screen. Its dictionary entry shows the base form, such as 行く【いく】, with one sense displayed at a time. To fix a recognition error, open the **Read** tab, edit the captured text, and choose **Look up text**.

Yomitan imports support term banks with plain or structured definitions. Structured definitions are displayed and exported as text. The import result lists skipped bank types, including frequency and pitch metadata.

## Development and Testing

### Desktop Gaming Mode simulator

Run `npm run sim` from the repository after installing the JavaScript dependencies. Open the printed address, normally [the local simulator](http://127.0.0.1:5174). The bundled Katawa Shoujo dialogue is ready to capture. Drop a set of PNG, JPEG, or WebP screenshots onto the display to turn them into successive dialogue scenes.

<details>
<summary>Simulator controls, architecture notes, and automated regression tests</summary>

| Try this | What to look for |
| --- | --- |
| Press **Q**, select **Decky Yomi**, then **Preview Capture Box** | The real Read panel opens. Its region guide appears over the 1280 × 800 game surface. |
| Click **Capture & Analyze** with the menu open | Yomi crops the game pixels using the active preset and runs local OCR and dictionary lookup. **Session trace → View last OCR crop** shows the pixels sent to OCR. |
| Click **Read dialogue**, or hold **R** for half a second | The configured rear-button shortcut goes through Yomi's normal polling loop and opens its in-game overlay. |
| Use **← / →**, **↑ / ↓**, **[ / ]**, **A**, **X**, **Y**, and **B** | Browse words, senses, and defined words, save, inspect details, re-read, and go back. Once back in the game, **A** or **→** advances the screenshot. |
| Edit a plugin component or a Python backend method | The frontend rebuilds or the backend restarts. The browser reloads the plugin with the same screenshot selected. The trace records focus changes, button events, RPC timing and reloads. |

The runner loads the compiled plugin factory, its Quick Access content and registered global components. It honors `alwaysRender` for the active panel and calls `onDismount` on reload. The host supplies browser versions of the Decky controls and a modal that owns input. Passive region guides can appear while the game keeps focus. These behaviors follow the loader and compositor code. [Decky plugin lifecycle](https://github.com/SteamDeckHomebrew/decky-loader/blob/main/frontend/src/plugin-loader.tsx) · [Decky panel visibility](https://github.com/SteamDeckHomebrew/decky-loader/blob/main/frontend/src/components/PluginView.tsx) · [Gamescope overlay and input focus](https://github.com/ValveSoftware/gamescope/blob/master/src/steamcompmgr.cpp)

The Python backend uses the local OCR and dictionary packages. On a configured Deck it reads `py_modules/` and cached OCR models from `~/homebrew/settings/decky-yomi/`. Set `YOMI_RUNTIME` to use a different runtime directory and `YOMI_PYTHON` to select a compatible interpreter. Missing engines appear in Yomi's Setup tab. Install the engines through the normal plugin setup or supply an existing runtime. Simulator settings, vocabulary, exports and capture files live in `.test_data/simulator/data/`.

Standard browser gamepads support face buttons, D-pad and shoulders when the simulated display has focus. **Start** opens Quick Access. Set Yomi's trigger to **Select** to test a hold on a standard pad. Physical rear paddles, Steam Input mappings, trackpad selection, Steam's native focus navigation and Gamescope/PipeWire capture still need a Gaming Mode check. Package installation and dictionary imports also use the installed plugin.

Run `npm run sim:test` for the automated desktop regression. It builds a separate bundle, starts a temporary backend and drives the panel and overlay in offscreen WebKit. It checks real OCR, modal input ownership, vocabulary persistence, a blank scene, screenshot import and reload. It requires the OCR/dictionary runtime, a Linux display (or Xvfb), PyGObject, GTK 3 and WebKitGTK 4.1. Interactive use works in a desktop browser.

</details>

### Other development tools

- `scripts/deploy.sh` builds `dist/` and copies runtime files straight into `~/homebrew/plugins/decky-yomi/`.
- `scripts/test_ocr.py` tests OCR against a saved screenshot (defaults to `~/homebrew/settings/decky-yomi/capture.png`).
- `scripts/gamemode_e2e.py` captures and logs a test run under `test_runs/` while in Gaming Mode.
- Run backend unit tests with:

```bash
PYTHONPATH="tests:$HOME/homebrew/settings/decky-yomi/py_modules" /usr/bin/python3 -m unittest discover -s tests -q
```

## Architecture

See [ARCHITECTURE.md](ARCHITECTURE.md) for the high-level system diagram, capture/OCR sequence flow, frontend/backend module breakdown, HID protocol details, and SQLite schemas.

## Third-Party Models & Dictionaries

- **OCR Models & Runtimes:** [MeikiOCR](https://github.com/rtr46/meikiocr) ([ONNX Runtime](https://onnxruntime.ai/)), [manga-ocr](https://github.com/kha-white/manga-ocr) ([PyTorch](https://pytorch.org/) / [Transformers](https://huggingface.co/docs/transformers))
- **Japanese NLP & Dictionaries:** [fugashi](https://github.com/polm/fugashi) + [unidic-lite](https://github.com/polm/unidic-lite) (MeCab), [jamdict](https://github.com/neocl/jamdict) ([JMDict](https://www.edrdg.org/wiki/index.php/JMdict-EDICT_Dictionary_Project) + [KANJIDIC2](https://www.edrdg.org/wiki/index.php/KANJIDIC_Project)), Yomitan `.zip` & Pixiv dictionary formats

## License

[GPL-3.0](LICENSE)
