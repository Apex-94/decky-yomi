import asyncio
import struct
import tempfile
import unittest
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

            with (
                patch("backend.proton_textractor._fetch_zip_entries_range", side_effect=fake_range_fails),
                patch("backend.proton_textractor._fetch_zip_entries_full", side_effect=fake_full),
            ):
                res = install_lunahook_sync(tools_dir, x64_url="https://example.com/x64.zip", x86_url="https://example.com/x86.zip")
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


if __name__ == "__main__":
    unittest.main()
