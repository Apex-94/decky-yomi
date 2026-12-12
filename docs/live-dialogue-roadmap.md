# Live dialogue improvements for PR #11

This proposal starts from [PR #11](https://github.com/Apex-94/decky-yomi/pull/11) at `1a57410`. The shortcut tries a fresh snapshot for the running game, then falls back to OCR. Explicit OCR and live reads have separate entry points. Ren'Py, local adapters and a manually attached Proton host can supply dialogue. The receiver retains up to 50 entries per game.

## First priority — reach more games with live capture

The first new producer targets standard desktop RPG Maker MV/MZ games. Previously detection offered a bridge with no built-in producer. The [adapter](../backend/DeckyYomi.js) follows the [MV message window lifecycle](https://raw.githubusercontent.com/rpgtkoolmv/corescript/master/js/rpg_windows/Window_Message.js). At pauses and page completion it reads only the consumed text of the current page. It retains a speaker when available, refreshes a visible page once per second and clears the snapshot on termination. Custom message windows, packed projects and environments without Node HTTP can still require OCR. Installation and removal are separate Settings actions. See the [user instructions](../README.md#live-dialogue-and-study).

The managed Ren'Py adapter also recognizes native `lib/py3-linux-*` launchers. It uses the [character callback segment end](https://www.renpy.org/doc/html/character_callbacks.html) before stripping tags, preventing future text after a pause from appearing early when offsets are supplied. The network worker sends the latest state without waiting on the game thread. Both managed HTTP senders check the engine route and active app ID before sending text. The legacy generic bridge remains available.

Local verification used simulated message windows in Node, temporary MV and MZ layouts, the HTTP bridge and the Unix receiver. Both layouts delivered two pages in order, cleared the last line and restored the original registry bytes on removal. The next compatibility check needs actual games, including plugin-heavy builds, fast skipping and suspend/resume. Track the fraction of visible lines available to the shortcut, stale or premature lines and OCR fallback rate separately.

## Expanding compatibility

Choose the closest available source to the rendered sentence. A game can keep a backlog, translated strings and future script pages in memory together. The current message window or a subtitle event gives stronger evidence of what the player can see. Record provenance for each observation and fall back to OCR when uncertain.

| Priority | Experiment | First check |
| --- | --- | --- |
| 1 | Read explicitly selected Unity TextMeshPro and Godot Label or RichTextLabel components in cooperating projects or mods. Check visibility, typewriter progress and a short settling interval. | Load a complete future line into the component, reveal only part and verify that the unrevealed text never reaches history. |
| 2 | Learn which widget carries the dialogue. A cooperating adapter compares several candidate labels with two user-confirmed screens locally. Remember the winning scene and node path per build. | Replace the scene or move the label. Require fresh agreement before using a replacement. |
| 3 | Resolve a displayed line ID against a local, user-supplied subtitle or localization table. Trigger only on a show event and invalidate on hide, locale change or build change. | Load ten IDs ahead of time. Only the visible ID should be looked up. Decline unresolved placeholders. |
| 4 | Offer a shortcut to identify the dialogue box on screen. For already verified text sources, compare a tiny local image fingerprint of that box on advance. | If the box changes while the source repeats an old line, withhold it. Ignore moving portraits outside the box. |
| 5 | Use a second source as a cross-check when a game switches from a textbox to voiced cutscenes. Keep a short per-scene record of which source agreed with the player. | Switch from dialogue to subtitles and back. Count wrong-speaker, stale and missing lines separately. |

Measure fresh correct lines per shortcut, unwanted future text, setup steps, added frame time and OCR fallback rate per title and build. A successful connection alone does not establish compatibility.

## OCR comparison with [PR #9](https://github.com/Apex-94/decky-yomi/pull/9)

I ran the same 20 local screenshots through each branch using its defaults, Auto mode and installed models offline. The score averages one minus character edit distance divided by reference length, floored at zero, after PR #9's normalization. Exact matches use the same normalized dialogue. The set was used to tune the [layout rules](../backend/ocr_layout.py), so these figures measure development progress only.

| Pipeline | Mean score | Exact matches |
| --- | ---: | ---: |
| PR #11 working branch, layout rules off | 86.85% | 7/20 |
| PR #11 with speaker separation | 92.88% | 14/20 |
| PR #11 with speaker separation, menu groups and cursor check | 98.85% | 16/20 |
| PR #9 at `8cee5eb`, local baseline | 93.00% | 9/20 |
| PR #9 with speaker separation in an isolated run | 99.02% | 18/20 |

For PR #9 the experiment called `split_nameplate(results, self._result_box_bounds, img_h)` immediately before `join_ocr_lines_with_chars` and passed only the body boxes to the join. Nine imperfect outputs contained the full dialogue plus a speaker. No screenshot regressed on either branch. The two remaining PR #9 errors involve an undetected short reply and a vertical text fallback. PR #11 also misses two voicing marks. The working branch carries the possible speaker with the individual OCR response so that a later capture cannot overwrite it.

PR #9 at `bc13bdc` reproduced the 99.02% result with the integrated layout changes. It keeps character evidence and image corrections on the private frame inside the worker, returns compact geometry and retries the full screen after an empty cached crop. When combining the branches, retain that request handling alongside PR #11's live evidence checks. Test unseen games with short unquoted first lines, names within dialogue, vertical text, menus and no dialogue. Count dropped characters as well as substitutions.

## Findings from the review

| Priority | Observation | Desired behaviour |
| --- | --- | --- |
| P0 | OCR gave a speaker name and the full line a containment score of 1.0. Discovery order determined the saved selection. | Require independent evidence before remembering a source. |
| P0 | After WebSocket disconnect the bridge replayed its last line beyond 3.5 seconds. Clearing history allowed it to return. | Track producer activity separately from transport heartbeats. Invalidate disconnected snapshots and suppress cleared repeats. |
| P0 | Explaining B in A → B → C supplied A and C. Unrelated manual input also received live context. | Identify the selected occurrence and use only earlier lines in its game and session. |
| P0 | A partial profile save after a build change restored an old hook code. | Discard stale build fields and require explicit selection on unknown builds. Verify downloaded helpers against trusted release digests. |
| P1 | Four progressive prefixes produced four history rows for one burst. | Assemble one completed utterance while retaining genuine repeats. |
| P1 | Settings checks the legacy engine label even when Unity, RPG Maker or Godot exposes a compatible provider. | Render available capabilities and retain explicit user control. |
| P1 | Raw previews reach logs and the bridge uses prefix checks for origins. | Keep dialogue private by default and compare parsed local hostnames exactly. |

The release workflow distributes CLI executables separately from the plugin ZIP. The original PR description should reflect that packaging.

## Ten proposals

### 1. Temporal dialogue consensus

Compare candidate threads across distinct OCR observations. Score both the full line and the characters that change between frames. Use controller timing and repeated idle text as supporting evidence. Normalize only for comparison and preserve the game text for display.

Start uncertain and use OCR. A single unambiguous match can support one lookup. Confirm a source only after it wins across distinct lines by a clear margin. Demote it when the current screen contradicts it. A manual selection takes precedence. During calibration, prevent unverified candidates from entering history or masking OCR fallback.

The offline prototype used sets of adjacent character pairs after folding dakuten and removing punctuation. It weighted Dice similarity of the complete sets at 70% and newly observed pairs at 30%. A candidate needed three shared pairs on at least two distinct screens, a mean score of 0.60 and a lead of 0.15. The guarded version checked current agreement again and allowed a unique normalized full match for one read. These are initial parameters.

| Synthetic experiment | Correct | Wrong | Abstained |
| --- | ---: | ---: | ---: |
| PR #11 first lock | 12 | 10 | 2 |
| Multiple observations | 10 | 2 | 12 |
| Multiple observations with current screen check | 12 | 0 | 12 |

Each of 12 scenarios ran in both discovery orders with three frames. Cases included speaker names, static UI, preloads, a disappearing body, short answers, repeated frames and cropped OCR. The comparison scored the selected thread at the last frame. Abstention meant no OCR lock. The existing runner could still publish an automatic choice. The prototype was tuned on these cases, so measure coverage and wrong selections independently on unseen games.

### 2. Detect early and late dialogue

Compare a thread's previous emission against the newly visible screen and its current emission against the previous screen. Repeated stronger matches at an offset suggest preload or backlog. Use only observations already displayed. Withhold speculative text from the overlay, history and AI.

### 3. Learn from verified OCR pairs

Pair an independently verified line with a user capture from the same game and moment. Count recurring OCR confusions and learn likely dialogue regions locally. Exclude ambiguous matches and avoid using a correction as its own label. Keep screenshot retention opt-in. Measure changes on separate captures before applying any correction.

### 4. Prepare dictionary results in advance

On a stable line, run local segmentation and dictionary lookup once. Bound the cache, discard superseded work during skips and invalidate on settings or dictionary changes. Keep AI calls user initiated. Start live lookup immediately and reserve the 90 ms overlay delay for screenshot capture. Proposed Deck targets are under 30 ms cached, under 100 ms uncached and under 10 MB additional cache memory.

### 5. Keep a timeline without spoilers

Give each completed line an app, session, occurrence ID, timestamp, source and optional speaker. Update pending typewriter text in place. Distinguish redraws from repeated lines after a clear or advance. Pin the selected occurrence during study. Scope the previous four lines to that occurrence and reset context at session boundaries.

### 6. Adapt reading assistance

Use local encounter, lookup and saved vocabulary counts to offer optional hints. Immersion keeps on-demand lookup. Assisted reading highlights unfamiliar terms. Study shows selected readings. Review marks saved words encountered again. Treat counts as hints and avoid assuming mastery.

### 7. Add context to Anki mining

Save the original selected sentence with optional speaker, preceding line, game, reading, encounter count and a user-requested screenshot. Offer later examples of a saved word for review. Preserve the original card and keep exports under user control.

### 8. Preserve game readings

Extract ruby spans before removing markup. Keep the written form, offset and reading together, for example 微風(そよかぜ). Prefer the game reading on exact span matches and retain dictionary alternatives.

### 9. Explain source health and recovery

Show the source, selection state, last update, verification count and fallback count. Provide controls to verify the current screen, reset automatic selection or use OCR temporarily. Avoid displaying uncalibrated probabilities.

### 10. Replay dialogue deterministically

Replay timestamped advances, candidate text and OCR observations offline. Include rapid skips, rollback, menus, repeated utterances, disconnects and suspend. Compare algorithms on identical sequences in both discovery orders. Record wrong lines, coverage, abstentions and recovery time.

## Delivery and evaluation

Keep transport, utterance assembly, ranking, timeline and dictionary caching separate. Address stale data and context isolation first. Then introduce replay, consensus and caching, followed by readings, calibration and study features. Preserve manual controls and OCR throughout.

At the reviewed revision 74 Python tests and the TypeScript check passed. The simulator passed via FFmpeg after PipeWire failed. Those checks predate implementation of these proposals. Verify end-to-end alignment, latency, memory and frame time on physical hardware before publishing performance claims.

## Implementation notes

The first implementation uses [a four-observation window](../backend/dialogue.py) and checks the fraction of the candidate supported by the current frame. A probable match can supply the current line. An automatic thread needs repeated agreement to publish subsequent lines. Automatic choices expire with the runner. Explicit manual preferences can be restored for a matching build. Legacy codes without a matching fingerprint require manual confirmation. An observed advance clears the previous snapshot. The helper renews a probable line for up to three seconds and other lines for up to thirty seconds after its last publication. The receiver allows up to three seconds after the final renewal. These limits trade some coverage on long pauses for recovery when the stream stops changing.

A Unix socket producer sends increasing sequence numbers and complete snapshots. The bridge forwards producer updates and closes its socket when the active WebSocket disconnects. HTTP and WebSocket producers should repeat a still-visible snapshot every second and send a cleared event when the box closes. Both transports accept optional speaker and utterance strings. A distinct utterance ID preserves consecutive identical sentences. The Unix protocol also accepts ruby spans with zero-based Unicode character offsets and an exclusive end. The Proton adapter extracts simple HTML and inline ruby. Reading overrides require exact token boundaries.

The [study layer](../backend/live_study.py) keeps encounter counts, dictionary detail views and confirmed OCR statistics in memory for the listener. Changing games, disabling the listener or clearing history resets these statistics. Confirmed single-character substitutions are diagnostic. The user can apply a suggested region to the global custom crop. The regular OCR path still publishes its latest capture for diagnostics. Additional mining screenshots require a separate request. Saved examples and screenshots live in the vocabulary database until their vocabulary entry is deleted. Removing an entry leaves previously exported files in place.

Tagged release packages include the helper tag and SHA-256 manifest. Source deployments without packaged checksums require local compilers or local prebuilt helpers. The manifest covers the two project CLI executables. It does not cover third-party DLLs.

### Run the offline replay

From the repository root, run `python3 scripts/replay_dialogue.py` to compare the original first-match policy with the current selector. The built-in scenarios score the last screen in both discovery orders. Coverage counts correct choices divided by observations with a visible target. Review wrong choices and abstentions alongside coverage. A synthetic result cannot establish real-game reliability.

Pass a local JSONL file as the first argument to replay another sequence. Each observation has a millisecond timestamp, recognized screen text and a mapping from stable thread IDs to candidate strings. Omit `expected` on unscored observations. Set it to null when no source is suitable.

```jsonl
{"ms":0,"screen":"今日はもう帰りましょう。","candidates":{"body":"今日はもう帰りましょう。","menu":"設定"},"expected":"body"}
{"ms":800,"event":"advance"}
{"ms":920,"screen":"駅の前で待っているよ。","candidates":{"body":"駅の前で待っているよ。","menu":"設定"},"expected":"body"}
{"ms":1200,"event":"disconnect"}
```

Use `visible` with a text field, `partial` and `cleared` to exercise the timeline directly. The replay treats `reset`, `disconnect`, `rollback` and `suspend` as session boundaries. It simulates chronological observations and history assembly. Hardware input, real OCR latency, transport timing and game-specific behaviour require separate measurements.
