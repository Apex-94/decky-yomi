import ast
import tempfile
import textwrap
import unittest
from unittest.mock import patch
from pathlib import Path

from backend.engine_detector import (
    HOOK_FILENAME,
    MANAGED_HOOK_MARKER,
    RENPY_HOOK_SOURCE,
    detect_game_engine,
    install_renpy_hook,
    uninstall_renpy_hook,
)


def _make_proc_entry(proc_root: Path, pid: int, ppid: int, cmdline: list[str]) -> None:
    pdir = proc_root / str(pid)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "cmdline").write_bytes(b"\x00".join(s.encode("utf-8") for s in cmdline) + b"\x00")
    (pdir / "stat").write_text(f"{pid} (proc) S {ppid} 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0 0\n")


class EngineDetectorTest(unittest.TestCase):
    def test_detects_renpy_and_manages_hook_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            game = root / "Game"
            (game / "renpy").mkdir(parents=True)
            (game / "game").mkdir(parents=True)
            launcher = game / "Game.py"
            launcher.write_text("# renpy launcher")
            exe = game / "lib" / "linux-x86_64" / "Game"
            exe.parent.mkdir(parents=True)
            exe.write_text("")

            _make_proc_entry(proc, 100, 1, ["/bin/reaper", "SteamLaunch", "AppId=3068300", "--", str(launcher)])
            _make_proc_entry(proc, 101, 100, [str(exe), "-EO", str(launcher)])

            info = detect_game_engine("3068300", proc_root=proc)
            self.assertTrue(info.running)
            self.assertEqual(info.engine, "renpy")
            self.assertTrue(info.hook_supported)
            self.assertFalse(info.hook_installed)
            self.assertEqual(info.game_pid, 101)
            self.assertEqual(info.game_dir, str(game))

            installed, path = install_renpy_hook(info.game_dir, "3068300", "/tmp/3068300.sock", bridge_port=8767)
            self.assertTrue(installed)
            hook_file = Path(path)
            self.assertTrue(hook_file.exists())
            content = hook_file.read_text(encoding="utf-8")
            self.assertIn(MANAGED_HOOK_MARKER, content)

            # Extract the `init -999 python:` block and ensure valid Python syntax
            py_block = textwrap.dedent(content.split("init -999 python:\n", 1)[1])
            ast.parse(py_block)

            # Simulate Ren'Py 6.16 where config.character_callbacks raises Exception
            class _LegacyConfig:
                say_menu_text_filter = None
                all_character_callbacks = []

                def __getattr__(self, name):
                    raise Exception(f"config.{name} is not a known configuration variable.")

            class _RenpyMod:
                class store:
                    pass

            cfg = _LegacyConfig()
            ns = {"config": cfg, "renpy": _RenpyMod()}
            exec(compile(py_block, "yomi_live_hook.rpy", "exec"), ns)
            self.assertEqual(len(cfg.all_character_callbacks), 1)
            self.assertIsNotNone(cfg.say_menu_text_filter)
            callback = cfg.all_character_callbacks[0]
            updates = []
            ns["_yomi_pub"].publish = lambda *args: updates.append(args)
            callback("show", what="先に{w}続き", end=2)
            cfg.say_menu_text_filter("別の選択肢")
            callback("slow_done")
            callback("end")
            callback("slow_done")
            self.assertEqual(updates, [("partial",), ("visible", "先に"), ("cleared",)])

            # Uninstall removes managed file and stale .rpyc
            rpyc = hook_file.with_suffix(".rpyc")
            rpyc.write_bytes(b"bytecode")
            self.assertTrue(uninstall_renpy_hook(info.game_dir))
            self.assertFalse(hook_file.exists())
            self.assertFalse(rpyc.exists())

            # Non-managed file must never be overwritten or deleted
            hook_file.write_text("# user custom file\n")
            ok2, _ = install_renpy_hook(info.game_dir, "3068300", "/tmp/3068300.sock")
            self.assertFalse(ok2)
            self.assertFalse(uninstall_renpy_hook(info.game_dir))
            self.assertTrue(hook_file.exists())

    def test_desktop_rpgmaker_install_remove_and_conflicts(self):
        from backend import rpgmaker

        for layout, windows in (("www", "rpg_windows.js"), ("", "rmmz_windows.js")):
            with self.subTest(layout=layout), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                base = root / layout
                (base / "data").mkdir(parents=True)
                (base / "data/System.json").write_text("{}")
                js = base / "js"
                (js / "plugins").mkdir(parents=True)
                (js / windows).touch()
                registry = js / "plugins.js"
                before = b"var $plugins = [];\r\n"
                registry.write_bytes(before)
                target = js / "plugins/DeckyYomi.js"
                rpgmaker.update_adapter(root, "42", True)
                rpgmaker.update_adapter(root, "42", True)
                self.assertTrue(rpgmaker.installed(js, "42"))
                self.assertEqual(registry.read_bytes(), before + rpgmaker.REGISTRATION)
                rpgmaker.update_adapter(root, "42", False)
                self.assertEqual(registry.read_bytes(), before)
                self.assertFalse(target.exists())
                target.write_text("// custom")
                for enable in (True, False):
                    with self.assertRaises(ValueError):
                        rpgmaker.update_adapter(root, "42", enable)
                self.assertEqual(target.read_text(), "// custom")

    def test_detects_unity_rpgmaker_and_proton_engines(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"

            # Unity
            unity_dir = root / "UnityGame"
            unity_dir.mkdir()
            (unity_dir / "GameAssembly.so").write_text("")
            u_exe = unity_dir / "Game.x86_64"
            u_exe.write_text("")
            _make_proc_entry(proc, 200, 1, ["/bin/reaper", "SteamLaunch", "AppId=101", "--", str(u_exe)])
            _make_proc_entry(proc, 201, 200, [str(u_exe)])
            u_info = detect_game_engine("101", proc_root=proc)
            self.assertEqual(u_info.engine, "unity")
            self.assertIn("IL2CPP", u_info.engine_detail)

            # RPG Maker MV/MZ
            rm_dir = root / "RpgMakerGame"
            (rm_dir / "www" / "data").mkdir(parents=True)
            rm_exe = rm_dir / "nw"
            rm_exe.write_text("")
            _make_proc_entry(proc, 300, 1, ["/bin/reaper", "SteamLaunch", "AppId=102", "--", str(rm_exe)])
            _make_proc_entry(proc, 301, 300, [str(rm_exe)])
            rm_info = detect_game_engine("102", proc_root=proc)
            self.assertEqual(rm_info.engine, "rpgmaker")

            # Proton / Wine
            win_dir = root / "ProtonGame"
            win_dir.mkdir()
            win_exe = win_dir / "VisualNovel.exe"
            win_exe.write_text("")
            _make_proc_entry(proc, 400, 1, ["/bin/reaper", "SteamLaunch", "AppId=103", "--", "proton", "run", str(win_exe)])
            _make_proc_entry(proc, 401, 400, ["wine64-preloader", str(win_exe)])
            p_info = detect_game_engine("103", proc_root=proc)
            self.assertEqual(p_info.engine, "proton_win32")
            self.assertTrue(p_info.running)

            # Custom Proton dist/bin/wine layout & Proton exiting state (only reaper/steam.exe remain)
            ge_dir = root / "GE-Proton"
            (ge_dir / "dist" / "bin").mkdir(parents=True)
            ge_proton = ge_dir / "proton"
            ge_proton.write_text("#!/bin/sh\n")
            ge_wine = ge_dir / "dist" / "bin" / "wine"
            ge_wine.write_text("")
            ex_dir = root / "ExitingGame"
            ex_dir.mkdir()
            ex_exe = ex_dir / "Game.exe"
            ex_exe.write_text("")
            _make_proc_entry(proc, 500, 1, ["/bin/reaper", "SteamLaunch", "AppId=104", "--", str(ge_proton), "waitforexitandrun", str(ex_exe)])
            _make_proc_entry(proc, 501, 500, ["c:\\windows\\system32\\steam.exe", str(ex_exe)])
            ex_info = detect_game_engine("104", proc_root=proc)
            self.assertFalse(ex_info.running)
            self.assertFalse(ex_info.hook_supported)
            self.assertEqual(ex_info.proton_wine_bin, str(ge_wine))

            # Anti-cheat detection disables process hooking
            (ex_dir / "EasyAntiCheat").mkdir()
            _make_proc_entry(proc, 502, 501, ["D:\\ExitingGame\\Game.exe"])
            ac_info = detect_game_engine("104", proc_root=proc)
            self.assertTrue(ac_info.running)
            self.assertEqual(ac_info.anti_cheat_detected, "EasyAntiCheat")
            self.assertFalse(ac_info.hook_supported)

            # ARM64 Ren'Py layout (DroidDeck / aarch64)
            arm_renpy = root / "ArmRenpy"
            (arm_renpy / "renpy").mkdir(parents=True)
            (arm_renpy / "game").mkdir(parents=True)
            arm_exe = arm_renpy / "lib" / "linux-aarch64" / "ArmGame"
            arm_exe.parent.mkdir(parents=True)
            arm_exe.write_text("")
            _make_proc_entry(proc, 600, 1, ["/bin/reaper", "SteamLaunch", "AppId=105", "--", str(arm_exe)])
            _make_proc_entry(proc, 601, 600, [str(arm_exe)])
            arm_info = detect_game_engine("105", proc_root=proc)
            self.assertEqual(arm_info.engine, "renpy")
            self.assertEqual(arm_info.game_dir, str(arm_renpy))

            # ARM64 FEXInterpreter wrapper without a live game .exe does not report running
            _make_proc_entry(proc, 700, 1, ["/bin/reaper", "SteamLaunch", "AppId=106", "--", "FEXInterpreter", str(ge_wine), str(ex_exe)])
            fex_exit = detect_game_engine("106", proc_root=proc)
            self.assertFalse(fex_exit.running)
            self.assertFalse(fex_exit.hook_supported)

            # Bootstrapper Launcher.exe spawning real game binary (e.g. Launcher.exe -> DR1_us.exe)
            dr_dir = root / "DRGame"
            dr_dir.mkdir()
            launcher_exe = dr_dir / "Launcher.exe"
            real_exe = dr_dir / "DR1_us.exe"
            launcher_exe.write_text("")
            real_exe.write_text("")
            _make_proc_entry(proc, 800, 1, ["/bin/reaper", "SteamLaunch", "AppId=413410", "--", str(ge_proton), "waitforexitandrun", str(launcher_exe)])
            _make_proc_entry(proc, 801, 800, ["D:\\DRGame\\DR1_us.exe", "-ss", "-d3d"])
            dr_info = detect_game_engine("413410", proc_root=proc)
            self.assertTrue(dr_info.running)
            self.assertEqual(dr_info.exe_path, str(real_exe))



    def test_proton_unity_is_not_shadowed_and_gets_lunahook_and_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc_root = root / "proc"
            proton_dir = root / "Proton"
            wine_bin = proton_dir / "files" / "bin" / "wine64"
            wine_bin.parent.mkdir(parents=True)
            wine_bin.write_bytes(b"#!/bin/sh\n")

            game_dir = root / "UnityVN"
            game_dir.mkdir(parents=True)
            exe_path = game_dir / "UnityVN.exe"
            # Minimal valid PE x64 header so _detect_pe_arch returns "x64"
            pe = bytearray(256)
            pe[0:2] = b"MZ"
            pe[60:64] = (64).to_bytes(4, "little")
            pe[64:68] = b"PE\x00\x00"
            pe[68:70] = (0x8664).to_bytes(2, "little")
            exe_path.write_bytes(bytes(pe))
            (game_dir / "UnityPlayer.dll").write_bytes(b"dll")
            (game_dir / "GameAssembly.dll").write_bytes(b"il2cpp")

            compat_dir = root / "compatdata" / "999999"
            (compat_dir / "pfx").mkdir(parents=True)

            # Build fake /proc tree: reaper (100) -> proton (101) -> UnityVN.exe (102)
            def mkproc(pid, ppid, cmd, env=None):
                p = proc_root / str(pid)
                p.mkdir(parents=True)
                (p / "cmdline").write_bytes(b"\x00".join(c.encode() for c in cmd) + b"\x00")
                (p / "stat").write_text(f"{pid} (proc) S {ppid} 1 1 0\n", encoding="utf-8")
                if env:
                    (p / "environ").write_bytes(
                        b"\x00".join(f"{k}={v}".encode() for k, v in env.items()) + b"\x00"
                    )

            mkproc(100, 1, ["/usr/bin/reaper", "SteamLaunch", "AppId=999999", "--"])
            mkproc(101, 100, ["python3", str(proton_dir / "proton"), "waitforexitandrun", str(exe_path)])
            mkproc(
                102,
                101,
                [f"Z:\\UnityVN\\UnityVN.exe"],
                env={"STEAM_COMPAT_DATA_PATH": str(compat_dir)},
            )

            with patch("backend.engine_detector._read_proc_environ", return_value={"STEAM_COMPAT_DATA_PATH": str(compat_dir)}):
                info = detect_game_engine("999999", proc_root=proc_root)

            self.assertTrue(info.running)
            self.assertEqual(info.engine, "unity")
            self.assertEqual(info.runtime, "proton_x64")
            self.assertEqual(info.framework, "unity_il2cpp")
            self.assertTrue(info.hook_supported)
            self.assertIn("lunahook", info.providers)
            self.assertIn("loopback_bridge", info.providers)
            self.assertTrue(info.exe_fingerprint.startswith("256:"))


if __name__ == "__main__":
    unittest.main()
