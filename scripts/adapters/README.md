# Live dialogue from game UI components

These two adapters are source files for game developers and mod authors. They need a project or a supported mod that can reference the dialogue widget. They are available in the repository separately from the Decky release ZIP. Copy only the file for your engine. Neither adapter installs itself into a game.

## Set up one source

1. In Decky Yomi, enable **Settings → Live dialogue** for the game. Check the numeric Steam app ID and local bridge port 8767. Use one producer for this game at a time.
2. Connect a persistent object that outlives the dialogue box. Set its app ID and point it at the **sentence** widget. Leave the speaker, backlog, choices and menus unassigned.
3. Reassign the reference if the game replaces the widget during a scene change. Hide or clear the widget when the dialogue closes. Keep the adapter running so it can send the clear.
4. Open **Read → Read Live Dialogue** on a complete line. Then try a typewriter reveal, a scene change and a closed box. An incomplete or absent line should leave automatic shortcuts free to use OCR.

| Engine | Integration |
| --- | --- |
| Godot 4 | Attach [DeckyYomi.gd](DeckyYomi.gd) to a persistent Node. Set `steam_app_id` and assign a Label or [RichTextLabel](https://docs.godotengine.org/en/4.4/classes/class_richtextlabel.html) to `dialogue`. Rich text uses the parsed content. A plain Label must contain the final displayed language. |
| Unity with TextMeshPro 3.x | Add [DeckyYomi.cs](DeckyYomi.cs) to the project. Add its component to a persistent GameObject. Set `steamAppId` and assign a [TMP_Text](https://docs.unity3d.com/Packages/com.unity.textmeshpro@3.0/api/TMPro.TMP_Text.html) to `dialogue`. The component checks text layout and visibility limits before using parsed text. The player must permit local HTTP. |

## Behaviour and limits

The adapters sample one widget at up to 20 Hz. They wait 160 ms for a stable value, check the matching local engine and game route, then send the sentence. They refresh visible text about once per second. The receiver expires a silent producer after three seconds. A loopback response identifies the protocol and active game. It does not authenticate local software.

Use these adapters for a single dialogue box whose visibility is controlled by its node and standard text limits. Shader masks, parent fades, scrolling pages and custom reveal effects may hide text that the component considers ready. For those cases, connect the game's explicit page-complete and close events instead. For repeated identical lines, expose an empty or hidden interval between lines long enough for a sample.

The Godot check used a headless Godot 4.4.1 project, the local HTTP bridge and the Unix receiver. It covered incomplete text, full reveal, hiding, a rich-text replacement and widget removal. The Unity check compiled against test doubles and exercised the state transitions and listener check. A Unity player and commercial titles still need validation.
