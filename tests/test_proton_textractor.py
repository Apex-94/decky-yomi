import asyncio
import struct
import tempfile
import unittest
from unittest.mock import Mock
from pathlib import Path

from backend.engine_detector import _detect_pe_arch
from backend.proton_textractor import (
    LUNAHOOK_X64_DLLS,
    LUNAHOOK_X86_DLLS,
    ProtonTextractorRunner,
    install_lunahook_sync,
    is_lunahook_installed,
    parse_tasklist_csv,
    parse_textractor_line,
    resolve_proton_hook_cli,
)
from backend.text_source import DialogueSource


class ProtonTextractorTest(unittest.TestCase):
    def test_parse_textractor_line_and_tasklist_csv(self):
        # Console / status lines must be ignored
        self.assertIsNone(
            parse_textractor_line(
                "[0:0:FFFFFFFFFFFFFFFF:FFFFFFFFFFFFFFFF:FFFFFFFFFFFFFFFF:Console:HB0@0] Textractor: pipe connected"
            )
        )
        # Valid extracted dialogue line
        parsed = parse_textractor_line("[1:148:00412340:0:0:DrawTextW:GDIFont] 次の選択肢を選ぶ。")
        self.assertIsNotNone(parsed)
        thread_id, hook_name, text = parsed
        self.assertEqual(hook_name, "DrawTextW")
        self.assertEqual(text, "次の選択肢を選ぶ。")
        self.assertIn("00412340", thread_id)

        # CSV tasklist parsing for long exe name
        csv_out = (
            '"steam.exe","32","Console","1","60,024 K"\r\n'
            '"428 Shibuya Scramble.exe","328","Console","1","353,760 K"\r\n'
        )
        self.assertEqual(parse_tasklist_csv(csv_out, "428 Shibuya Scramble.exe"), 328)
        self.assertIsNone(parse_tasklist_csv(csv_out, "missing.exe"))

    def make_unity_runner(self, **options):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        runner = ProtonTextractorRunner(
            tools_dir=Path(tmp.name), socket_path=Path(tmp.name) / "123.sock",
            wine_bin="wine", compat_data_path=tmp.name, exe_path="Test.exe",
            require_verification=True, **options,
        )
        runner.publisher = Mock()
        runner.publisher.publish.return_value = True
        return runner

    def test_unity_exact_line_beats_name_and_preload_after_stutter(self):
        runner = self.make_unity_runner()
        body = "2C7BA20:70EEC:0:Text:set_text:JIT:UNITY"
        runner._on_parsed_line(body, "JIT", "今今日日はは良良いい天天気気")
        self.assertNotIn(body, runner.candidates())
        line = "明日は駅前で会いましょう"
        runner._on_parsed_line(body, "JIT", line)
        runner._on_parsed_line("2C7BA20:19617:0", "JIT", "駅前")
        runner._on_parsed_line("2C7BA20:70F2A:0", "JIT", line + "次の電車に乗ろう")
        with self.assertLogs(runner.log, level="INFO") as logs:
            self.assertEqual(runner.match_thread_with_ocr(line, runner.candidates()), body)
        self.assertIn("2C7BA20/70EEC=100%", logs.output[0])
        self.assertNotIn(line, logs.output[0])
        self.assertEqual(runner.publisher.publish.call_args.args, ("visible", line))
        self.assertEqual(runner.consensus.state, "probable")
        self.assertEqual(runner.status()["threads"][0]["screen_similarity"], 100)
        runner._on_parsed_line(body, "JIT", "Main Menu")
        self.assertNotIn(body, runner.candidates())
        self.assertIsNone(runner.status()["threads"][0]["screen_similarity"])

    def test_unity_duplicate_lines_wait_for_distinct_evidence(self):
        for order in (("a", "b"), ("b", "a")):
            runner = self.make_unity_runner(selected_thread_id="old", preferred_hook_name="JIT")
            line = "もうすぐ日が暮れるよ"
            for key in order:
                runner._on_parsed_line(key, "JIT", line)
            self.assertFalse(runner.selected_thread_id)
            for _ in range(2):
                self.assertIsNone(runner.match_thread_with_ocr(line, runner.candidates()))
                self.assertIn("Multiple threads", runner.status()["last_verification"])
            runner.publisher.publish.assert_not_called()
            next_line = "明日の朝に出発する"
            runner._on_parsed_line("b", "JIT", next_line)
            self.assertEqual(runner.match_thread_with_ocr(next_line, runner.candidates()), "b")
            self.assertEqual(runner.consensus.state, "confirmed")
            self.assertEqual(runner.publisher.publish.call_args.args, ("visible", next_line))
            runner.publisher.publish.reset_mock()
            runner._on_parsed_line("a", "JIT", "設定画面を開く")
            runner.publisher.publish.assert_not_called()
            runner._on_parsed_line("b", "JIT", "忘れ物はないかな")
            self.assertEqual(runner.publisher.publish.call_args.args, ("visible", "忘れ物はないかな"))

    def test_unity_display_beats_identical_substring_only(self):
        display = "2C7BA20:19617:0:EXHMF2@UnityEngine.UI:UnityEngine.UI:Text:set_text:1:JIT:UNITY"
        helper = "2C8FEA0:1B1D8:0:HQXF1@mscorlib:System:String:Substring:2:JIT:UNITY"
        for order in ((display, helper), (helper, display)):
            runner = self.make_unity_runner()
            for line in ("明日また会おうね", "明日また会おうね", "次の電車に乗ろう"):
                for key in order:
                    runner._on_parsed_line(key, "JIT", line)
                self.assertEqual(runner.match_thread_with_ocr(line, runner.candidates()), display)
                self.assertEqual(runner.consensus.confirmed, display if line.startswith("次") else "")
                self.assertEqual(runner.publisher.publish.call_args.args, ("visible", line))
            runner.publisher.publish.reset_mock()
            runner._on_parsed_line(helper, "JIT", "次の話を先に読む")
            runner.publisher.publish.assert_not_called()
            runner._on_parsed_line(display, "JIT", "駅に着いたよ")
            self.assertEqual(runner.publisher.publish.call_args.args, ("visible", "駅に着いたよ"))

        for other, text in ((display.replace("19617", "70EEC"), "明日また会おうね"),
                            (helper, "明日また会おうね！")):
            runner = self.make_unity_runner()
            runner._on_parsed_line(display, "JIT", "明日また会おうね")
            runner._on_parsed_line(other, "JIT", text)
            self.assertIsNone(runner.match_thread_with_ocr("明日また会おうね", runner.candidates()))
            runner.publisher.publish.assert_not_called()

    def test_live_detection_without_ocr(self):
        display = "2C7BA20:19617:0:UI:Text:set_text:1:JIT:UNITY"
        helper = "2C8FEA0:1B1D8:0:System:String:Substring:2:JIT:UNITY"

        async def run():
            remember = Mock()
            runner = self.make_unity_runner(remember_thread=remember)
            runner._running = True
            for text in ("今日はとても良い天気だ", "明日は何をしようかな"):
                runner._on_parsed_line(helper, "JIT", text)
                runner._on_parsed_line(display, "JIT", text[:4])
                runner._on_parsed_line(display, "JIT", text)
                runner._on_parsed_line("hud", "JIT", "現在地")
                await asyncio.sleep(0.32)
                if text.startswith("今日"):
                    self.assertEqual(runner.status()["selection"], "preview")
                    self.assertEqual(runner.publisher.publish.call_args.args, ("visible", text))
                    remember.assert_not_called()
                    runner.record_advance_event()
                    self.assertFalse(runner.has_selection())
                    self.assertEqual(runner.publisher.publish.call_args.args, ("cleared",))
            self.assertEqual(runner.detected, display)
            self.assertEqual(runner.publisher.publish.call_args.args, ("visible", text))
            self.assertEqual(runner.consensus.verified, 0)
            remember.assert_called_once_with(runner.threads[display])
            runner.record_advance_event()
            runner._on_parsed_line(display, "JIT", "はい")
            self.assertEqual(runner.publisher.publish.call_args.args, ("visible", "はい"))
            restored = self.make_unity_runner(saved_thread=display)
            restored._running = True
            shifted = display.replace("2C7BA20", "1234")
            restored._on_parsed_line(shifted, "JIT", "次の電車はいつですか")
            await asyncio.sleep(0.32)
            self.assertEqual(restored.detected, shifted)

        asyncio.run(run())

    def test_live_ties_wait_for_user_and_ignore_stale_advances(self):
        async def run():
            runner = self.make_unity_runner()
            runner._running = True
            for text in ("明日はどこへ行こうか", "今日もいい天気だね"):
                for key in ("1:A:Text:set_text:1", "1:B:Text:set_text:1"):
                    runner._on_parsed_line(key, "JIT", text)
                await asyncio.sleep(0.32)
            runner.publisher.publish.assert_not_called()
            runner.select_thread("1:B:Text:set_text:1")
            self.assertEqual(runner.publisher.publish.call_args.args, ("visible", text))
            runner.select_thread("")
            runner._on_parsed_line("1:B:Text:set_text:1", "JIT", "明日の朝に会おう")
            runner.record_advance_event()
            await asyncio.sleep(0.32)
            self.assertFalse(runner.has_selection())
        asyncio.run(run())

    def test_unity_changed_snapshot_does_not_credit_new_text(self):
        runner = self.make_unity_runner()
        runner._on_parsed_line("a", "JIT", "次の電車は何時ですか")
        snapshot = runner.candidates()
        line = "そろそろ家に帰ろう"
        runner._on_parsed_line("a", "JIT", line)
        self.assertIsNone(runner.match_thread_with_ocr(line, snapshot))
        self.assertIn("changed", runner.status()["last_verification"])
        self.assertIsNone(runner.match_thread_with_ocr(line, {}))
        self.assertIn("No eligible", runner.status()["last_verification"])

    def test_detect_pe_arch_x86_and_x64(self):
        with tempfile.TemporaryDirectory() as tmp:
            for arch, machine in (("x86", 0x014C), ("x64", 0x8664)):
                p = Path(tmp) / f"{arch}.exe"
                buf = bytearray(128)
                buf[0:2] = b"MZ"
                buf[60:64] = struct.pack("<I", 64)
                buf[64:70] = b"PE\x00\x00" + struct.pack("<H", machine)
                p.write_bytes(bytes(buf))
                self.assertEqual(_detect_pe_arch(str(p)), arch)

    def test_runner_auto_selects_japanese_thread_and_publishes(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                sock_dir = Path(tmp) / "live-dialogue"
                source = DialogueSource(sock_dir, "648580")
                await source.start()
                runner = ProtonTextractorRunner(
                    tools_dir=Path(tmp) / "tools",
                    socket_path=source.path,
                    wine_bin="/bin/false",
                    compat_data_path=tmp,
                    exe_path="/tmp/Game.exe",
                    pe_arch="x86",
                )
                try:
                    # Non-Japanese ASCII noise should not publish
                    runner._on_parsed_line("t_ascii", "TextOutA", "FPS: 60")
                    await asyncio.sleep(0.03)
                    self.assertIsNone(source.current())

                    # Japanese thread auto-selected and published
                    runner._on_parsed_line("t_jp", "ExtTextOutW", "渋谷スクランブル交差点。")
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "渋谷スクランブル交差点。")

                    # Manual thread override works
                    runner._on_parsed_line("t_alt", "DrawTextW", "別のスレッドの台詞。")
                    runner.select_thread("t_alt")
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "別のスレッドの台詞。")

                    # Inline ruby/control bytes (428: Shibuya Scramble style) clean cleanly,
                    # and post-ruby suffix chunks on the same thread do not overwrite the line.
                    raw_ruby = (
                        "知らず知らず眉間に深い\x02\x1c\x01しわ\x02\x1d\x01皺\x02\x01が刻まれる。\x02\x1b"
                    )
                    runner._on_parsed_line("t_alt", "UserHook2", raw_ruby)
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "知らず知らず眉間に深い皺が刻まれる。")
                    runner._on_parsed_line("t_alt", "UserHook2", "皺\x02\x01が刻まれる。\x02\x1b")
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "知らず知らず眉間に深い皺が刻まれる。")

                    # Trailing 0x02 0x25 (%) opcode should be stripped cleanly
                    runner._on_parsed_line("t_alt", "UserHook2", "\x03\x01あと２分。\x02%")
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "あと２分。")

                    # LunaHook console lines are ignored while multiline U+2028 text restores cleanly
                    self.assertIsNone(
                        parse_textractor_line(
                            "[0:F0:FFFFFFFFFFFFFFFF:FFFFFFFFFFFFFFFF:FFFFFFFFFFFFFFFF:Console:HB0@0] LunaHook: pipe connected"
                        )
                    )
                    runner._on_parsed_line("t_alt", "Unity", "一行目\u2028二行目")
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "一行目\n二行目")

                    # KiriKiriZ doubled/typewriter-stutter glyph hooks must never hijack a clean thread
                    runner.selected_thread_id = ""
                    runner.active_thread_id = ""
                    runner.threads.clear()
                    runner._on_parsed_line("t_render", "TextRender", "今日も空気が乾いていた。")
                    await asyncio.sleep(0.03)
                    self.assertEqual(source.current(), "今日も空気が乾いていた。")
                    runner._on_parsed_line(
                        "t_stutter",
                        "KiriKiriZ",
                        "今今日日もも空空気気がが乾乾いいてていいたた。。今今日日もも空空気気がが乾乾いいてていいたた。。",
                    )
                    runner._on_parsed_line(
                        "t_prog",
                        "KiriKiriZ",
                        "昨昨昨昨昨日昨日昨日も昨日も昨日も、昨日も、昨日も、そ昨日も、そ昨日も、その昨日も、その昨日も、",
                    )
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "今日も空気が乾いていた。")
                    self.assertEqual(runner.active_thread_id, "t_render")
                finally:
                    await runner.stop()
                    await source.stop()

        asyncio.run(run())

    def test_plugin_never_auto_attaches_and_requires_manual_attach(self):
        from unittest.mock import patch
        import main
        from backend.engine_detector import DetectedGameEngine

        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                plugin = main.Plugin()
                plugin.data_dir = tmp
                plugin.config_path = str(Path(tmp, "config.json"))
                plugin._load_config()

                safe_running = DetectedGameEngine(
                    app_id="648580",
                    engine="proton_win32",
                    pe_arch="x86",
                    hook_supported=True,
                    running=True,
                    proton_wine_bin="/bin/true",
                    compat_data_path=tmp,
                    exe_path="/tmp/428.exe",
                )
                eac_running = DetectedGameEngine(
                    app_id="999",
                    engine="proton_win32",
                    pe_arch="x64",
                    hook_supported=False,
                    running=True,
                    anti_cheat_detected="EasyAntiCheat",
                    proton_wine_bin="/bin/true",
                    compat_data_path=tmp,
                    exe_path="/tmp/ac.exe",
                )

                class FakeRunner:
                    def __init__(self, **_kwargs):
                        self.win_pid = 328
                        self.backend_name = "lunahook"
                        self._active = True

                    async def start(self):
                        return True

                    async def stop(self):
                        self._active = False

                    def status(self):
                        return {
                            "running": self._active,
                            "backend": self.backend_name,
                            "win_pid": self.win_pid,
                            "threads": [],
                        }

                with (
                    patch("main.is_proton_hooker_installed", return_value=True),
                    patch("main.is_lunahook_installed", return_value=True),
                    patch("main.ProtonTextractorRunner", side_effect=lambda **kw: FakeRunner(**kw)),
                    patch("main.detect_game_engine", return_value=safe_running) as mock_det,
                ):
                    await plugin.update_settings({"live_dialogue_app_id": "648580"})
                    self.assertIsNone(plugin.proton_runner)

                    status = await plugin.get_live_dialogue_status("648580")
                    self.assertIsNone(plugin.proton_runner)
                    self.assertIsNone(status["proton_status"])

                    miss = await plugin.capture_live_dialogue("648580")
                    self.assertFalse(miss["available"])
                    self.assertIsNone(plugin.proton_runner)

                    mock_det.return_value = eac_running
                    blocked = await plugin.attach_proton_hook("999")
                    self.assertFalse(blocked["ok"])
                    self.assertIn("EasyAntiCheat", blocked["error"])
                    self.assertIsNone(plugin.proton_runner)

                    mock_det.return_value = safe_running
                    attached = await plugin.attach_proton_hook("648580")
                    self.assertTrue(attached["ok"])
                    self.assertIsNotNone(plugin.proton_runner)
                    self.assertTrue(attached["status"]["running"])
                    self.assertEqual(attached["status"]["backend"], "lunahook")

                    detached = await plugin.detach_proton_hook()
                    self.assertTrue(detached["ok"])
                    self.assertIsNone(plugin.proton_runner)

                await plugin._set_dialogue_source("", cleanup_hook=False)

        asyncio.run(run())

    def test_resolve_prefers_lunahook_and_installs_from_zip(self):
        import zipfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            tools_dir = Path(tmp) / "tools"
            x64_zip = Path(tmp) / "x64.zip"
            x86_zip = Path(tmp) / "x86.zip"

            with zipfile.ZipFile(x64_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for name in LUNAHOOK_X64_DLLS:
                    zf.writestr(f"LunaTranslator_x64/files/LunaHook/{name}", f"dummy-{name}".encode())
            with zipfile.ZipFile(x86_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for name in LUNAHOOK_X86_DLLS:
                    zf.writestr(f"LunaTranslator_x86/files/LunaHook/{name}", f"dummy-{name}".encode())

            def fake_range_fails(*_args, **_kwargs):
                raise ValueError("force full fallback")

            def fake_full(url, wanted, dest_dir, _ctx, marker="/LunaHook/"):
                src = x64_zip if "x64" in url else x86_zip
                got = {}
                with zipfile.ZipFile(src, "r") as zf:
                    for info in zf.infolist():
                        base = Path(info.filename).name
                        if base in wanted and marker in info.filename:
                            data = zf.read(info)
                            (dest_dir / base).write_bytes(data)
                            got[base] = len(data)
                return got

            def fake_install_cli(dest_dir, ctx=None, release_base="", allow_release_download=False):
                for name in ("LunaCLI32.exe", "LunaCLI64.exe"):
                    (dest_dir / name).write_bytes(b"MZ" + b"\x00" * 64)

            with (
                patch("backend.proton_textractor._fetch_zip_entries_range", side_effect=fake_range_fails),
                patch("backend.proton_textractor._fetch_zip_entries_full", side_effect=fake_full),
                patch("backend.proton_textractor._install_lunahook_cli_helpers", side_effect=fake_install_cli),
            ):
                res = install_lunahook_sync(tools_dir, x64_url="https://example.com/x64.zip", x86_url="https://example.com/x86.zip", allow_cli_download=True)
                self.assertTrue(res["installed"])
                self.assertTrue(is_lunahook_installed(tools_dir))
                cli32, backend32 = resolve_proton_hook_cli(tools_dir, "x86")
                cli64, backend64 = resolve_proton_hook_cli(tools_dir, "x64")
                self.assertEqual(backend32, "lunahook")
                self.assertEqual(backend64, "lunahook")
                self.assertEqual(cli32.name, "LunaCLI32.exe")
                self.assertEqual(cli64.name, "LunaCLI64.exe")

    def test_lunahook_cli_download_fallback_requires_consent_and_validates_pe(self):
        from unittest.mock import patch
        from backend.proton_textractor import (
            _download_lunahook_cli_asset,
            _install_lunahook_cli_helpers,
            get_lunahook_install_plan,
        )

        with tempfile.TemporaryDirectory() as tmp:
            tools_dir = Path(tmp) / "tools"
            dest = tools_dir / "lunahook"
            dest.mkdir(parents=True)

            def fake_dl(_url, target, _ctx):
                target.write_bytes(b"MZ" + b"\x00" * 62)

            with (
                patch("backend.proton_textractor.shutil.which", return_value=None),
                patch("backend.proton_textractor._download_lunahook_cli_asset", side_effect=fake_dl),
            ):
                plan = get_lunahook_install_plan(tools_dir)
                self.assertEqual(plan["cli_source"], "github_release_asset")
                self.assertTrue(plan["needs_cli_download"])

                # Without explicit confirmation, neither sync installer nor CLI helper downloads anything
                gated = install_lunahook_sync(tools_dir, allow_cli_download=False)
                self.assertFalse(gated["installed"])
                self.assertTrue(gated["requires_confirmation"])
                with self.assertRaises(PermissionError):
                    _install_lunahook_cli_helpers(dest, allow_release_download=False)

                # Explicit consent allows validated download
                _install_lunahook_cli_helpers(dest, allow_release_download=True)
                self.assertTrue((dest / "LunaCLI32.exe").read_bytes().startswith(b"MZ"))
                self.assertTrue((dest / "LunaCLI64.exe").read_bytes().startswith(b"MZ"))

            class _BadResp:
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
                def read(self, _n=-1):
                    return b"not-a-pe-executable"

            with patch("backend.proton_textractor.urllib.request.urlopen", return_value=_BadResp()):
                with self.assertRaises(ValueError):
                    _download_lunahook_cli_asset("https://example.com/LunaCLI32.exe", dest / "bad.exe", None)



    def test_universal_causal_correlator_speaker_pairing_fuzzy_ocr_and_profiles(self):
        from backend.proton_textractor import (
            HookProfileStore,
            _clean_extracted_text,
            dakuten_folded_bigram_containment,
        )

        # 1. Generic tag cleaner strips Danganronpa <CLT 4>/<CLT>, Unity <color>, and <rt> ruby
        self.assertEqual(
            _clean_extracted_text("<CLT 4>モノパッドは壊したらいけない\u2028<CLT>"),
            "モノパッドは壊したらいけない",
        )
        self.assertEqual(
            _clean_extracted_text("<color=#fff>「<ruby>時間<rt>じかん</rt></ruby>が無い」</color>"),
            "「時間が無い」",
        )

        # 2. Dakuten-folded fuzzy containment handles OCR dakuten drop (時間か無い vs 時間が無い)
        self.assertEqual(
            dakuten_folded_bigram_containment("ほらほら、時間か無いんだからっ！", "ほらほら、時間が無いんだからっ！"),
            1.0,
        )
        self.assertLess(
            dakuten_folded_bigram_containment("ほらほら、時間か無いんだからっ！", "システムメニュー設定"),
            0.1,
        )

        # 3. Causal button-advance correlation defeats HUD spammer & pairs speaker nameplate
        with tempfile.TemporaryDirectory() as tmp:
            runner = ProtonTextractorRunner(
                tools_dir=Path(tmp) / "tools",
                socket_path=Path(tmp) / "123.sock",
                wine_bin="/usr/bin/wine",
                compat_data_path=tmp,
                exe_path="/game/Test.exe",
                exe_fingerprint="1024:aaaa",
            )
            # HUD thread spams identical Japanese text while idle (outside advance windows)
            for t in (1.0, 1.5, 2.0, 2.5, 3.0):
                runner._on_parsed_line("hud_tid", "TextOutW", "現在地：学園前広場", now=t)

            # Player presses A at t=10.0 and t=15.0; speaker + dialogue threads fire causally
            runner.record_advance_event(ts=10.0)
            runner._on_parsed_line("spk_tid", "SpeakerHook", "黒沢みさき", now=10.08)
            runner._on_parsed_line("dlg_tid", "DialogueHook", "ほらほら、時間が無いんだからっ！", now=10.12)

            runner.record_advance_event(ts=15.0)
            runner._on_parsed_line("spk_tid", "SpeakerHook", "黒沢みさき", now=15.07)
            runner._on_parsed_line("dlg_tid", "DialogueHook", "はやく勉強教えてよ、もう遅れちゃうよ！", now=15.11)

            self.assertEqual(runner.active_thread_id, "dlg_tid")
            self.assertEqual(runner.speaker_thread_id, "spk_tid")

            # 4. Fuzzy OCR tie-breaker locks exact dialogue thread despite OCR dakuten error
            matched = runner.match_thread_with_ocr("はやく勉強教えてよ、もう遅れちゃうよ")
            self.assertEqual(matched, "dlg_tid")

            # 5. ASLR-resilient restore: new launch with shifted thread address still locks by hook_name
            runner2 = ProtonTextractorRunner(
                tools_dir=Path(tmp) / "tools",
                socket_path=Path(tmp) / "123.sock",
                wine_bin="/usr/bin/wine",
                compat_data_path=tmp,
                exe_path="/game/Test.exe",
                selected_thread_id="old_aslr_addr:0:0",
                preferred_hook_name="DialogueHook",
            )
            runner2._on_parsed_line("new_aslr_addr:0:0", "DialogueHook", "次のシーンが始まった。", now=20.0)
            self.assertEqual(runner2.selected_thread_id, "new_aslr_addr:0:0")

            # 6. HookProfileStore preserves omitted fields (no clobbering) & invalidates on patch
            store = HookProfileStore(Path(tmp) / "hook_profiles.json")
            store.save(
                "648580",
                exe_fingerprint="1024:aaaa",
                thread_id="dlg_tid",
                hook_name="DialogueHook",
                speaker_thread_id="spk_tid",
            )
            # Partial update (e.g. saving a hook_code) must NOT clobber speaker_thread_id or fingerprint
            store.save("648580", hook_code="/HVFN-C*14@52E865")
            loaded = store.get("648580", exe_fingerprint="1024:aaaa")
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded["speaker_thread_id"], "spk_tid")
            self.assertEqual(loaded["hook_code"], "/HVFN-C*14@52E865")
            self.assertIsNone(store.get("648580", exe_fingerprint="2048:bbbb"))


if __name__ == "__main__":
    unittest.main()
