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

## Legion Go shortcuts on SteamOS

When InputPlumber exposes a readable virtual Deck controller, choose the shortcut in **Settings → In-Game Shortcut Button**. The default [InputPlumber mappings](https://github.com/ShadowBlip/InputPlumber/blob/1b56e81b22df93d3b43959cf782389355f43002e/src/input/target/steam_deck_uhid.rs#L198-L205) use the following buttons.

| Handheld | L4 | R4 | L5 | R5 |
| --- | --- | --- | --- | --- |
| [Legion Go S](https://github.com/ShadowBlip/InputPlumber/blob/1b56e81b22df93d3b43959cf782389355f43002e/src/input/source/hidraw/legion_go_s/mod.rs#L138-L152) | Y1 | Y2 | — | — |
| [Legion Go and Go 2](https://github.com/ShadowBlip/InputPlumber/blob/1b56e81b22df93d3b43959cf782389355f43002e/src/input/source/hidraw/legion_go/mod.rs#L146-L154) | Y1 | Y3 | Y2 | M3 |

Look for `Using InputPlumber Deck reports` in the plugin log. If only an Xbox pad is available, try **Select / View**. A paddle mapped to A or X on that pad is indistinguishable from the face button. Leave InputPlumber's device permissions in place.

## Controls in Overlay

- **D-Pad Left / Right**: Move between words
- **L1 / R1**: Jump to previous / next word with a dictionary match
- **D-Pad Up / Down**: Browse dictionary senses for the selected expression and its word parts
- **A**: Save the displayed dictionary headword, reading, part of speech, and sense with the original sentence
- **X**: Open **Details** for alternate senses, word components, and kanji (`B` returns to the same word and sense)
- **Y**: Re-capture and re-read
- **B** (or hold `L4`): Close overlay

## Speaker names

Auto, Fullscreen and both bottom presets can separate a speaker name from dialogue. Try **Bottom 40%** if a smaller crop cuts off the name. Manual selections keep their original boundaries.

### Recovering faint names

1. Choose **Bottom 40%**, **Auto**, or **Full Screen** and open **OCR Accuracy**.
2. Enable **Suggest Missed Speakers**, then **Try Visual Layout Detector (Speaker Lite)**. The first setup downloads TextSpot8 and VOCR6 Large (2.6 MB combined, [non-commercial use](https://github.com/bee-san/vita-vn-ocr/releases/tag/v0.5.1-onnx.2)) and [Speaker Detector Lite](https://github.com/Apex-94/decky-yomi/releases/tag/yolox-models) (3.48 MB). The plugin verifies the files with SHA-256 and runs them locally.
3. If the name stays in one place, enable **Remember Dialogue Area**. Capture at least three changing lines in the same game, including two with a name in the same spot. VOCR6 can then reread that position on the current frame. Bottom 40% keeps its full capture area. Auto can also learn a narrower dialogue area.

**Upgrading Speaker Lite** — New installs get `v5-lite`. If Settings shows `v3-lite`, you can keep using it offline or select **Upgrade Speaker Lite to v5-lite** in **OCR Accuracy** (offline fallback stays active if the download fails). Both versions use the bundled v4 scorer to recover faint names above quoted dialogue, even before the game has a saved position.

Suggestions leave dialogue text, word lookup and restoration controls unchanged. If the image is too ambiguous, the plugin leaves the speaker blank. Turn off **Remember Dialogue Area** if the game's layout moves often.

### Other optional checks

- **Retry Uncertain Speaker Names** asks VOCR6 Large to check a name that MeikiOCR already separated. With Speaker Lite on, two additional matching crops can correct a weak character or remove a misread decoration. Both readings stay visible. **Include … in editable text** always restores the original line.
- **Try Extra Speaker Suggestions** uses a bundled 26-feature classifier to rank unresolved names in Bottom 40%, Auto, and Full Screen. Enabling name retries also triggers a second read when the top two character scores are close.

## Reading and dictionary lookup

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

- **OCR Models & Runtimes:** [MeikiOCR](https://github.com/rtr46/meikiocr) ([ONNX Runtime](https://onnxruntime.ai/)), [manga-ocr](https://github.com/kha-white/manga-ocr) ([PyTorch](https://pytorch.org/) / [Transformers](https://huggingface.co/docs/transformers)), optional [YOLOX-Nano](https://github.com/Megvii-BaseDetection/YOLOX) (Apache-2.0), optional [VOCR6 Large & TextSpot8](https://github.com/bee-san/vita-vn-ocr) (non-commercial)
- **Japanese NLP & Dictionaries:** [fugashi](https://github.com/polm/fugashi) + [unidic-lite](https://github.com/polm/unidic-lite) (MeCab), [jamdict](https://github.com/neocl/jamdict) ([JMDict](https://www.edrdg.org/wiki/index.php/JMdict-EDICT_Dictionary_Project) + [KANJIDIC2](https://www.edrdg.org/wiki/index.php/KANJIDIC_Project)), Yomitan `.zip` & Pixiv dictionary formats

## License

[GPL-3.0](LICENSE)

### Automatic dialogue layout

With **Auto-Detect Dialogue Box** selected, full-screen MeikiOCR can separate a short nameplate above the sentence. Read and the overlay show it as a possible speaker. Use **Include … in editable text** and **Look up text** to restore a misclassified first line. Manual crops bypass this step. An empty cached crop triggers one full-screen attempt. Only automatically learned regions are invalidated.

Character scores and image-based corrections use the same private frame, including in the packaged worker. The evaluation script uses the same evidence as the capture pipeline. On the 20 local development screenshots with Auto mode, branch defaults and installed models, mean normalized dialogue accuracy rose from 93.00% to 99.02% and normalized exact matches rose from 9 to 18. These screenshots informed the layout rules. Performance on unseen games remains unmeasured.
