"""
Automated unit tests for Decky Yomi backend (Plugin class).
Tests lifecycle, settings, vocabulary database, export, and custom dictionary logic.
"""
import asyncio
import os
import shutil
import tempfile
import unittest
import zipfile
import json
from main import Plugin, PLUGIN_DIR

class TestDeckyYomiBackend(unittest.TestCase):
    def setUp(self):
        self.plugin = Plugin()
        # Set a temporary directory for test isolated state
        self.test_dir = tempfile.mkdtemp(prefix="decky_yomi_test_")
        self.plugin.data_dir = self.test_dir
        self.plugin.config_path = os.path.join(self.test_dir, "config.json")
        self.plugin.vocab_db_path = os.path.join(self.test_dir, "vocab.db")
        self.plugin._load_config()
        self.plugin._init_vocab_db()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_duplicate_save_is_idempotent(self):
        async def run():
            first = await self.plugin.save_word("猫", "ねこ", "cat")
            second = await self.plugin.save_word("猫", "ねこ", "cat")
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(await self.plugin.get_vocab_count(), 1)
        asyncio.run(run())

    def test_manual_analysis_and_segmentation_setting(self):
        async def run():
            self.assertIn("error", await self.plugin.analyze_text("   "))
            self.plugin.config["auto_segment"] = False
            result = await self.plugin.analyze_text(" 日本語 ")
            self.assertEqual(result["raw_text"], "日本語")
            self.assertEqual(len(result["words"]), 1)
        asyncio.run(run())

    def test_diagnostics_record_calls_and_bound_frontend_batches(self):
        from unittest.mock import Mock
        logger = Mock()
        self.plugin.diagnostic_logger = logger
        asyncio.run(self.plugin.get_settings())
        events = [json.loads(call.args[0]) for call in logger.info.call_args_list]
        self.assertEqual([e["event"] for e in events], ["start", "end"])
        self.assertEqual(events[0]["request"], events[1]["request"])
        logger.reset_mock()
        asyncio.run(self.plugin.log_frontend(["x" * 7000] * 30))
        self.assertEqual(logger.info.call_count, 25)
        self.assertEqual(len(json.loads(logger.info.call_args.args[0])["message"]), 6000)

    def test_installer_never_reexecutes_frozen_loader(self):
        from unittest.mock import patch
        with patch("main.sys.executable", "/home/deck/homebrew/services/PluginLoader"), patch.dict(os.environ, {"PYTHONHOME": "/tmp/frozen", "LD_LIBRARY_PATH": "/tmp/frozen", "LD_LIBRARY_PATH_ORIG": "/usr/lib"}):
            python, env = asyncio.run(self.plugin._installer_runtime())
        self.assertEqual(python, "/usr/bin/python3")
        self.assertNotIn("PYTHONHOME", env)
        self.assertEqual(env["LD_LIBRARY_PATH"], "/usr/lib")

    def test_private_installer_bootstraps_pip(self):
        async def run():
            self.plugin.install_state = {}
            python, env = await self.plugin._prepare_installer_runtime()
            self.assertTrue(python.startswith(self.test_dir))
            self.assertEqual(env["TMPDIR"], os.path.join(self.test_dir, "installer-tmp"))
            self.assertTrue(os.path.isdir(env["TMPDIR"]))
            self.assertTrue(os.path.isfile(python))
            await self.plugin._verify_installer_runtime(python, env)
        asyncio.run(run())

    def test_settings_load_and_update(self):
        loop = asyncio.new_event_loop()
        settings = loop.run_until_complete(self.plugin.get_settings())
        self.assertIn("ocr_engine", settings)
        self.assertIn("auto_segment", settings)
        self.assertEqual(settings.get("ocr_engine"), "meikiocr")

        # Update settings
        updated = loop.run_until_complete(self.plugin.update_settings({
            "ocr_engine": "manga_ocr",
            "max_results": 8
        }))
        self.assertEqual(updated["ocr_engine"], "manga_ocr")
        self.assertEqual(updated["max_results"], 8)

        # Verify persisted on disk
        with open(self.plugin.config_path, "r") as f:
            disk_data = json.load(f)
        self.assertEqual(disk_data["ocr_engine"], "manga_ocr")
        self.assertEqual(disk_data["max_results"], 8)
        loop.close()

    def test_vocab_crud_and_export(self):
        loop = asyncio.new_event_loop()

        # Check initial count is 0
        count0 = loop.run_until_complete(self.plugin.get_vocab_count())
        self.assertEqual(count0, 0)

        # Save word 1
        res1 = loop.run_until_complete(self.plugin.save_word(
            word="食べる",
            reading="たべる",
            meaning="to eat",
            pos="動詞",
            context="リンゴを食べる。",
            game_name="Persona 4 Golden"
        ))
        self.assertTrue(res1.get("saved"))
        word1_id = res1["id"]

        # Save word 2
        res2 = loop.run_until_complete(self.plugin.save_word(
            word="冒険",
            reading="ぼうけん",
            meaning="adventure",
            pos="名詞",
            context="冒険が始まる！",
            game_name="Dragon Quest XI"
        ))
        self.assertTrue(res2.get("saved"))

        # Check count is 2
        count2 = loop.run_until_complete(self.plugin.get_vocab_count())
        self.assertEqual(count2, 2)

        # Check list retrieval
        vocab_list = loop.run_until_complete(self.plugin.get_vocab_list(limit=10))
        self.assertEqual(len(vocab_list), 2)
        self.assertEqual(vocab_list[0]["word"], "冒険") # order by created_at desc
        self.assertEqual(vocab_list[1]["word"], "食べる")

        # Export to CSV / TSV
        csv_path = loop.run_until_complete(self.plugin.export_vocab_csv())
        self.assertTrue(os.path.exists(csv_path))
        with open(csv_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        self.assertEqual(len(lines), 3) # Header + 2 rows
        self.assertIn("食べる", lines[1])
        self.assertIn("冒険", lines[2])

        # Delete word
        del_res = loop.run_until_complete(self.plugin.delete_word(word1_id))
        self.assertTrue(del_res.get("deleted"))

        count_after = loop.run_until_complete(self.plugin.get_vocab_count())
        self.assertEqual(count_after, 1)

        loop.close()

    def test_yomitan_dictionary_import(self):
        loop = asyncio.new_event_loop()

        # Create a mock Yomitan zip dictionary in memory
        zip_path = os.path.join(self.test_dir, "test_dict.zip")
        index_data = {
            "title": "Test J-E Dict",
            "revision": "1.0",
            "format": 3,
            "author": "Tester",
            "description": "Test dictionary for Decky Yomi"
        }
        term_bank = [
            ["日本語", "にほんご", "n", "", 10, ["Japanese language"], 100, ""],
            ["勉強", "べんきょう", "vs n", "", 9, ["study", "diligence"], 101, ""]
        ]

        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("index.json", json.dumps(index_data))
            zf.writestr("term_bank_1.json", json.dumps(term_bank))

        # Import the zip
        import_res = loop.run_until_complete(self.plugin.import_yomitan_dict(zip_path))
        self.assertTrue(import_res.get("imported"))
        self.assertEqual(import_res.get("terms"), 2)

        # Lookup from imported dict via direct helper
        lookup_res = loop.run_until_complete(self.plugin.lookup_custom_dict("日本語"))
        self.assertEqual(len(lookup_res), 1)
        self.assertEqual(lookup_res[0]["expression"], "日本語")
        self.assertEqual(lookup_res[0]["reading"], "にほんご")
        self.assertIn("Japanese language", lookup_res[0]["glossary"])

        # Lookup from imported dict through main lookup_word pipeline
        word_lookup = loop.run_until_complete(self.plugin.lookup_word("日本語"))
        self.assertEqual(word_lookup["query"], "日本語")
        self.assertGreaterEqual(len(word_lookup["entries"]), 1)
        self.assertEqual(word_lookup["entries"][0]["kanji"], ["日本語"])
        self.assertEqual(word_lookup["entries"][0]["kana"], ["にほんご"])

        loop.close()

    def test_pipeline_fallbacks_without_engines(self):
        """Test that methods return graceful fallbacks when heavy external ML/C libraries aren't loaded."""
        loop = asyncio.new_event_loop()

        # Engine status
        status = loop.run_until_complete(self.plugin.get_engine_status())
        self.assertIn("ocr", status)
        self.assertIn("segmentation", status)
        self.assertIn("dictionary", status)

        # Segmentation fallback
        segmented = loop.run_until_complete(self.plugin.segment_text("日本語"))
        self.assertEqual(len(segmented), 1)
        self.assertEqual(segmented[0]["surface"], "日本語")

        # Dictionary lookup fallback
        lookup = loop.run_until_complete(self.plugin.lookup_word("猫"))
        self.assertEqual(lookup["query"], "猫")
        self.assertIn("error", lookup)

        # OCR fallback
        ocr_res = loop.run_until_complete(self.plugin.run_ocr("/dummy/path.png"))
        self.assertTrue(ocr_res.startswith("ERROR:"))

        loop.close()

    def test_in_ui_component_status_and_installer_structure(self):
        """Test the in-UI component status, packaging definitions, and install state tracking."""
        loop = asyncio.new_event_loop()

        # Check components status
        comp_status = loop.run_until_complete(self.plugin.get_components_status())
        self.assertIn("components", comp_status)
        self.assertIn("all_installed", comp_status)
        self.assertIn("installing", comp_status)
        self.assertEqual(len(comp_status["components"]), 4)

        # Check component IDs
        comp_ids = [c["id"] for c in comp_status["components"]]
        self.assertIn("dictionary", comp_ids)
        self.assertIn("segmentation", comp_ids)
        self.assertIn("ocr", comp_ids)
        self.assertIn("input", comp_ids)

        # Verify initial progress state
        progress = loop.run_until_complete(self.plugin.get_install_progress())
        self.assertEqual(progress["status"], "idle")
        self.assertEqual(progress["percent"], 0)

        # Verify cancel when none running
        cancel_res = loop.run_until_complete(self.plugin.cancel_install())
        self.assertFalse(cancel_res["cancelled"])

        loop.close()

    def test_torch_requirement_arch_selection(self):
        from main import _torch_requirement
        x86_spec, x86_extra = _torch_requirement("x86_64", "3.14")
        self.assertIn("manylinux_2_28_x86_64.whl", x86_spec)
        self.assertEqual(x86_extra, [])

        arm_spec, arm_extra = _torch_requirement("aarch64", "3.14")
        self.assertIn("manylinux_2_28_aarch64.whl", arm_spec)
        self.assertEqual(arm_extra, [])

        mac_arm_spec, _ = _torch_requirement("arm64", "3.14")
        self.assertEqual(mac_arm_spec, arm_spec)

        fb_spec = None
        with self.assertRaises(RuntimeError):
            _torch_requirement("aarch64", "3.12")
        self.assertIsNone(fb_spec)

    def test_get_pip_checksum_verification_and_locked_requirements(self):
        import io
        from unittest.mock import patch
        import main

        good = b"print('ok')"
        bad_resp = io.BytesIO(b"tampered")
        dest = os.path.join(self.test_dir, "get-pip.py")
        with patch("main.urllib.request.urlopen", return_value=bad_resp):
            with self.assertRaises(ValueError):
                self.plugin._download_get_pip(dest)
        self.assertFalse(os.path.exists(dest))

        good_digest = main.hashlib.sha256(good).hexdigest()
        with patch("main.GET_PIP_SHA256", good_digest), \
             patch("main.urllib.request.urlopen", return_value=io.BytesIO(good)) as mock_urlopen:
            self.plugin._download_get_pip(dest)
        self.assertTrue(os.path.exists(dest))
        import ssl
        self.assertIsInstance(mock_urlopen.call_args.kwargs.get("context"), ssl.SSLContext)

        locked_out = os.path.join(self.test_dir, "locked.txt")
        self.plugin._write_locked_requirements(["dictionary"], locked_out)
        with open(locked_out, "r", encoding="utf-8") as f:
            txt = f.read()
        self.assertIn("jamdict==0.1a11.post2", txt)
        self.assertIn("--hash=sha256:", txt)
        self.assertNotIn("--extra-index-url", txt)

    def test_find_compatible_python_314_and_portable_download(self):
        import io
        import tarfile
        from unittest.mock import patch
        import main

        async def run():
            with patch.object(self.plugin, "_candidate_python_paths", return_value=["/usr/bin/python3", "/opt/py314/bin/python3.14"]):
                async def fake_probe(path, env):
                    return "3.11" if path == "/usr/bin/python3" else "3.14"

                with patch.object(self.plugin, "_probe_python_version", side_effect=fake_probe):
                    found = await self.plugin._find_compatible_python_314({})
                self.assertEqual(found, "/opt/py314/bin/python3.14")

        asyncio.run(run())

        dest = os.path.join(self.test_dir, "portable-python")
        with self.assertRaises(RuntimeError):
            self.plugin._download_portable_python(dest, arch="x86_64", py_version="3.11")

        # Tampered archive must be rejected and leave no destination dir
        with patch("main.urllib.request.urlopen", return_value=io.BytesIO(b"tampered")):
            with self.assertRaises(ValueError):
                self.plugin._download_portable_python(dest, arch="x86_64", py_version="3.14")
        self.assertFalse(os.path.exists(dest))

        # Valid archive extracts python/bin/python3
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            payload = b"#!/bin/sh\n"
            info = tarfile.TarInfo("python/bin/python3")
            info.size = len(payload)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(payload))
        archive_bytes = buf.getvalue()
        digest = main.hashlib.sha256(archive_bytes).hexdigest()
        fake_meta = {("3.14", "x86_64"): {"url": "https://example.test/py.tar.gz", "sha256": digest}}
        with patch.dict(main.PORTABLE_PYTHON_ARCHIVES, fake_meta, clear=True), \
             patch("main.urllib.request.urlopen", return_value=io.BytesIO(archive_bytes)):
            exe = self.plugin._download_portable_python(dest, arch="x86_64", py_version="3.14")
        self.assertEqual(exe, os.path.join(dest, "bin", "python3"))
        self.assertTrue(os.path.isfile(exe))

    def test_runtime_rechecks_default_python_after_restart(self):
        from unittest.mock import patch, AsyncMock
        import sys

        async def run():
            old, compatible = "/usr/bin/python3", "/usr/bin/python3.14"
            for plugin in (self.plugin, Plugin()):
                with patch.object(plugin, "_candidate_python_paths", return_value=[old, compatible]), \
                     patch.object(plugin, "_probe_python_version", side_effect=["3.11", "3.14"]), \
                     patch.object(plugin, "_download_portable_python") as download:
                    python, _ = await plugin._installer_runtime()
                    self.assertEqual(python, compatible)
                    self.assertEqual(plugin._standalone_python, compatible)
                    download.assert_not_called()

            # With no compatible runtime, startup must wait for explicit setup.
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(self.plugin, "_probe_python_version", new=AsyncMock(return_value="3.11")), \
                 patch.object(self.plugin, "_download_portable_python") as download, \
                 patch("main.asyncio.create_subprocess_exec") as spawn:
                await self.plugin._init_engines()
                download.assert_not_called()
                spawn.assert_not_called()
                self.assertFalse((await self.plugin.get_engine_status())["ocr"])

        asyncio.run(run())

    def test_setup_with_preinstalled_packages_repairs_missing_runtime_without_pip(self):
        from unittest.mock import patch
        import sys
        plugin = self.plugin
        ready = {"ocr": True, "segmentation": True, "dictionary": True}

        async def run():
            # Capture only the setup coroutine so the test can await it directly.
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(plugin, "_is_module_available", return_value=True), \
                 patch.object(plugin, "_post_ocr_models_status", return_value={"ready": True}), \
                 patch.object(plugin, "get_engine_status", side_effect=[{}, ready, ready]), \
                 patch.object(plugin, "_candidate_python_paths", return_value=["/old"]), \
                 patch.object(plugin, "_probe_python_version", side_effect=["3.11", "3.14"]), \
                 patch.object(plugin, "_download_portable_python", return_value="/private/python3") as download, \
                 patch.object(plugin, "_install_packages") as pip, \
                 patch.object(plugin, "_init_engines") as reload_engines:
                with patch("main.asyncio.create_task") as schedule:
                    self.assertTrue((await plugin.start_install("all"))["started"])
                await schedule.call_args.args[0]
                download.assert_called_once()
                self.assertEqual(plugin._standalone_python, "/private/python3")
                pip.assert_not_awaited()
                reload_engines.assert_awaited_once()
                self.assertEqual(plugin.install_state["status"], "completed")
                self.assertFalse((await plugin.start_install("all"))["started"])

        asyncio.run(run())

    def test_cancel_portable_download_while_socket_is_blocked(self):
        import io
        import threading
        from pathlib import Path
        from unittest.mock import patch

        plugin = self.plugin
        plugin.py_modules_dir = os.path.join(self.test_dir, "py_modules")
        plugin.install_state = {"status": "installing", "logs": []}
        reading, release = threading.Event(), threading.Event()

        class SlowResponse(io.BytesIO):
            def read1(self, size):
                reading.set()
                release.wait(5)
                return super().read1(size)

        async def run():
            with patch.object(plugin, "_find_compatible_python_314", return_value=""), \
                 patch("main.urllib.request.urlopen", return_value=SlowResponse(b"partial")), \
                 patch.object(plugin, "_run_tracked_subprocess") as venv:
                task = asyncio.create_task(plugin._run_install_task(["fugashi"], "segmentation", ["segmentation"]))
                try:
                    self.assertTrue(await asyncio.to_thread(reading.wait, 5))
                    self.assertTrue((await plugin.cancel_install())["cancelled"])
                    self.assertFalse((await plugin.start_install("all"))["started"])
                    await asyncio.wait_for(task, timeout=1)
                finally:
                    release.set()
                self.assertEqual(plugin.install_state["error"], "Cancelled by user")
                self.assertEqual(plugin.install_state["status"], "error")
                self.assertIsNone(plugin._python_download_cancel)
                self.assertFalse(list(Path(self.test_dir).glob("*.part")))
                self.assertFalse(Path(plugin._portable_python_dir()).exists())
                venv.assert_not_awaited()

        asyncio.run(run())

    def test_frozen_native_helpers_delegate_to_worker(self):
        import sys
        from unittest.mock import patch

        async def run():
            worker_calls = []

            async def fake_worker(method, *args):
                worker_calls.append((method, args))
                if method == "_frame_mad_worker":
                    return 2.5
                return {"ok": True}

            region = {"x": 0, "y": 70, "w": 100, "h": 30, "unit": "percent"}
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(self.plugin, "_worker_call", side_effect=fake_worker):
                await self.plugin._crop_image_async("/tmp/frame.png", region)
                mad = await self.plugin._frame_mad_async("/tmp/a.png", "/tmp/b.png")
                tp = await self.plugin.start_trackpad_selection()

            self.assertEqual(mad, 2.5)
            self.assertEqual(tp, {"ok": True})
            self.assertEqual(
                [c[0] for c in worker_calls],
                ["_crop_image_worker", "_frame_mad_worker", "start_trackpad_selection"],
            )

        asyncio.run(run())

        worker_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "backend", "engine_worker.py"
        )
        with open(worker_path, "r", encoding="utf-8") as wf:
            worker_src = wf.read()
        for name in ("_crop_image_worker", "_frame_mad_worker", "start_trackpad_selection"):
            self.assertIn(f"'{name}'", worker_src)

    def test_yomitan_import_rejects_oversized_glossary_and_zip_limits(self):
        from unittest.mock import patch
        async def run():
            # Reject a 2 MB glossary inside a tiny compressed archive
            bomb_zip = os.path.join(self.test_dir, "bomb.zip")
            with zipfile.ZipFile(bomb_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("index.json", json.dumps({"title": "Bomb Dict"}))
                zf.writestr("term_bank_1.json", json.dumps([
                    ["猫", "ねこ", "n", "", 1, ["x" * (2 * 1024 * 1024)], 1, ""]
                ]))
            res = await self.plugin.import_yomitan_dict(bomb_zip)
            self.assertFalse(res.get("imported"))
            self.assertIn("limit", res.get("error", "").lower())

            # Reject archives exceeding entry count cap
            import main
            many_zip = os.path.join(self.test_dir, "many.zip")
            with zipfile.ZipFile(many_zip, "w") as zf:
                zf.writestr("index.json", json.dumps({"title": "Many Dict"}))
                for idx in range(55):
                    zf.writestr(f"extra_{idx}.txt", "x")
            with patch.object(main, "YOMITAN_MAX_ZIP_ENTRIES", 50):
                res_many = await self.plugin.import_yomitan_dict(many_zip)
            self.assertFalse(res_many.get("imported"))
            self.assertIn("entries", res_many.get("error", "").lower())

            # Verify import runs via asyncio.to_thread (off event loop)
            good_zip = os.path.join(self.test_dir, "good.zip")
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("index.json", json.dumps({"title": "Thread Dict"}))
                zf.writestr("term_bank_1.json", json.dumps([["犬", "いぬ", "n", "", 1, ["dog"], 1, ""]]))
            calls = []
            orig_to_thread = asyncio.to_thread
            async def spy_to_thread(fn, *a, **kw):
                calls.append(fn.__name__)
                return await orig_to_thread(fn, *a, **kw)
            with patch("main.asyncio.to_thread", side_effect=spy_to_thread):
                ok = await self.plugin.import_yomitan_dict(good_zip)
            self.assertTrue(ok.get("imported"))
            self.assertEqual(calls, ["_import_yomitan_dict_sync"])

            # Support full-article glossaries (>16 KB) and manage custom dicts
            full_zip = os.path.join(self.test_dir, "pixiv_full.zip")
            with zipfile.ZipFile(full_zip, "w") as zf:
                zf.writestr("index.json", json.dumps({"title": "Pixiv Full"}))
                zf.writestr("term_bank_1.json", json.dumps([
                    ["草", "くさ", "n", "", 10, ["A" * 30000], 1, ""]
                ]))
            full_ok = await self.plugin.import_yomitan_dict(full_zip)
            self.assertTrue(full_ok.get("imported"))
            listed = await self.plugin.get_custom_dicts()
            self.assertEqual(listed[0]["name"], "pixiv_full")
            deleted = await self.plugin.delete_custom_dict("dict_pixiv_full")
            self.assertTrue(deleted.get("deleted"))

            # Select full vs light Pixiv asset
            assets = [
                {"name": "PixivLight_2026.zip", "browser_download_url": "https://example.com/light.zip"},
                {"name": "Pixiv_2026.zip", "browser_download_url": "https://example.com/full.zip"},
            ]
            self.assertEqual(self.plugin._select_pixiv_asset(assets, "full")["name"], "Pixiv_2026.zip")
            self.assertEqual(self.plugin._select_pixiv_asset(assets, "light")["name"], "PixivLight_2026.zip")
        asyncio.run(run())

    def test_yomitan_import_supports_large_dictionaries(self):
        from unittest.mock import patch
        import main

        async def run():
            # 1. >1,000 ignored media/gaiji entries (common in Daijirin/Koujien archives)
            media_zip = os.path.join(self.test_dir, "koujien_media.zip")
            with zipfile.ZipFile(media_zip, "w") as zf:
                zf.writestr("index.json", json.dumps({"title": "Koujien Media"}))
                zf.writestr("term_bank_1.json", json.dumps([
                    ["広辞苑", "こうじえん", "n", "", 100, ["国語辞典"], 1, ""]
                ]))
                for idx in range(1_200):
                    zf.writestr(f"img/gaiji_{idx}.png", b"")
            media_res = await self.plugin.import_yomitan_dict(media_zip)
            self.assertTrue(media_res.get("imported"), media_res.get("error"))
            self.assertEqual(media_res.get("terms"), 1)

            # 2. Single term_bank_*.json larger than 32 MiB uncompressed (streamed without full buffering)
            big_bank_zip = os.path.join(self.test_dir, "daijirin_big_bank.zip")
            big_payload = "[" + (" " * (33 * 1024 * 1024)) + json.dumps(
                ["大辞林", "だいじりん", "n", "", 100, ["国語辞典"], 1, ""],
                ensure_ascii=False,
            ) + "]"
            with zipfile.ZipFile(big_bank_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("index.json", json.dumps({"title": "Daijirin Big Bank"}))
                zf.writestr("term_bank_1.json", big_payload)
            big_res = await self.plugin.import_yomitan_dict(big_bank_zip)
            self.assertTrue(big_res.get("imported"), big_res.get("error"))
            self.assertEqual(big_res.get("terms"), 1)

            # 3. Large encyclopedic glossary (>128 KiB JSON, <1 MiB JSON)
            long_gloss_zip = os.path.join(self.test_dir, "daijirin_long_gloss.zip")
            long_gloss_text = "あ" * 200_000
            with zipfile.ZipFile(long_gloss_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("index.json", json.dumps({"title": "Daijirin Long Gloss"}))
                zf.writestr("term_bank_1.json", json.dumps([
                    ["日本", "にほん", "n", "", 50, [long_gloss_text], 1, ""]
                ], ensure_ascii=False))
            gloss_res = await self.plugin.import_yomitan_dict(long_gloss_zip)
            self.assertTrue(gloss_res.get("imported"), gloss_res.get("error"))

            # 4. Local archive >512 MiB (<=2 GiB) is allowed, while remote Pixiv download stays capped at 512 MiB
            local_zip = os.path.join(self.test_dir, "large_local.zip")
            with zipfile.ZipFile(local_zip, "w") as zf:
                zf.writestr("index.json", json.dumps({"title": "Large Local"}))
                zf.writestr("term_bank_1.json", json.dumps([["辞書", "じしょ", "n", "", 1, ["dictionary"], 1, ""]]))
            real_getsize = os.path.getsize
            with patch("main.os.path.getsize", side_effect=lambda p: 700 * 1024 * 1024 if p == local_zip else real_getsize(p)):
                local_res = await self.plugin.import_yomitan_dict(local_zip)
            self.assertTrue(local_res.get("imported"), local_res.get("error"))

            # Remote Pixiv download still rejects >512 MiB release archives
            import io
            class _FakeResp(io.BytesIO):
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False
            fake_release = json.dumps({
                "assets": [{
                    "name": "Pixiv_huge.zip",
                    "browser_download_url": "https://example.com/Pixiv_huge.zip",
                    "size": 700 * 1024 * 1024,
                }]
            }).encode("utf-8")
            with patch("main.urllib.request.urlopen", return_value=_FakeResp(fake_release)):
                pixiv_res = await self.plugin.download_pixiv_dict("full")
            self.assertFalse(pixiv_res.get("imported"))
            self.assertIn("512 mib", pixiv_res.get("error", "").lower())

            # 5. Excessive term_bank_*.json count is still rejected
            many_banks_zip = os.path.join(self.test_dir, "many_banks.zip")
            with zipfile.ZipFile(many_banks_zip, "w") as zf:
                zf.writestr("index.json", json.dumps({"title": "Many Banks"}))
                for idx in range(5):
                    zf.writestr(f"term_bank_{idx + 1}.json", json.dumps([["語", "ご", "", "", 0, ["word"], idx, ""]]))
            with patch.object(main, "YOMITAN_MAX_TERM_BANKS", 3):
                banks_res = await self.plugin.import_yomitan_dict(many_banks_zip)
            self.assertFalse(banks_res.get("imported"))
            self.assertIn("term bank", banks_res.get("error", "").lower())

        asyncio.run(run())

    def test_ocr_text_logging_is_opt_in(self):
        from unittest.mock import patch
        import main

        secret_text = "秘密のパスワードTEXT"
        with patch.object(main.decky.logger, "info") as mock_info:
            self.plugin.config["log_ocr_text"] = False
            self.plugin._log_ocr_result("MeikiOCR result", secret_text)
            self.plugin._log_ocr_result("OCR result", secret_text, regions=1)
            logged_default = " ".join(c.args[0] for c in mock_info.call_args_list)
            self.assertIn("chars", logged_default)
            self.assertNotIn(secret_text, logged_default)

            mock_info.reset_mock()
            self.plugin.config["log_ocr_text"] = True
            self.plugin._log_ocr_result("MeikiOCR result", secret_text)
            logged_opt_in = mock_info.call_args_list[0].args[0]
            self.assertIn(secret_text, logged_opt_in)

    def test_vocab_export_spreadsheet_safe_option(self):
        async def run():
            await self.plugin.save_word("=1+1", "+cmd", "-minus", "@pos", "=HYPERLINK()", "game")
            anki_path = await self.plugin.export_vocab_csv()
            with open(anki_path, "r", encoding="utf-8") as f:
                anki_txt = f.read()
            self.assertIn("=1+1\t+cmd\t-minus\t@pos\t=HYPERLINK()", anki_txt)

            safe_path = await self.plugin.export_vocab_csv(spreadsheet_safe=True)
            with open(safe_path, "r", encoding="utf-8") as f:
                safe_txt = f.read()
            self.assertIn("'=1+1\t'+cmd\t'-minus\t'@pos\t'=HYPERLINK()", safe_txt)
        asyncio.run(run())

    def test_session_cmd_skips_runuser_when_deck_missing(self):
        from unittest.mock import patch
        import pwd
        with patch("main.os.geteuid", return_value=0), patch("main.shutil.which", return_value="/usr/sbin/runuser"), patch.object(pwd, "getpwnam", side_effect=KeyError("deck")):
            cmd, env = self.plugin._session_cmd_and_env(["ffmpeg", "-vframes", "1"], display=":0")
        self.assertEqual(cmd, ["ffmpeg", "-vframes", "1"])
        self.assertEqual(env["DISPLAY"], ":0")

    def test_start_install_skips_unbuildable_evdev_in_all(self):
        from unittest.mock import patch
        async def run():
            with patch.object(self.plugin, "_is_module_available", return_value=False), \
                 patch.object(self.plugin, "_can_build_evdev", return_value=False), \
                 patch("main.asyncio.create_task") as mock_task:
                res = await self.plugin.start_install("all")
                self.assertTrue(res["started"])
                mock_task.assert_called_once()
                scheduled = mock_task.call_args.args[0]
                scheduled.close()
                self.assertNotIn("evdev", self.plugin.install_state["logs"][1])
                self.plugin.install_state["status"] = "idle"
                res_input = await self.plugin.start_install("input")
                self.assertFalse(res_input["started"])
                self.assertIn("evdev", res_input["error"])
        asyncio.run(run())

    def test_display_detection_and_deterministic_capture_cleanup(self):
        """Test display detection and deterministic capture fallback without requiring a live display."""
        from unittest.mock import patch

        disp = self.plugin._get_x11_display()
        self.assertTrue(disp.startswith(":"))

        async def fake_pipewire(output_path, region=None):
            with open(output_path, "wb") as f:
                f.write(b"partial")
            return False

        async def fake_ffmpeg(output_path, region=None):
            with open(output_path, "wb") as f:
                f.write(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
            return True

        async def run():
            with patch("main.shutil.which", side_effect=lambda cmd: f"/usr/bin/{cmd}" if cmd in ("gst-launch-1.0", "ffmpeg") else None), \
                 patch.object(self.plugin, "_capture_pipewire", side_effect=fake_pipewire), \
                 patch.object(self.plugin, "_capture_ffmpeg", side_effect=fake_ffmpeg):
                capture_path = await self.plugin.capture_screen()
            self.assertFalse(capture_path.startswith("ERROR:"), f"Capture returned error: {capture_path}")
            self.assertTrue(os.path.exists(capture_path))
            self.assertNotEqual(os.path.basename(capture_path), "capture.png")
            self.assertGreater(os.path.getsize(capture_path), 0)

        asyncio.run(run())

    def test_overlapping_captures_keep_isolated_images_and_clean_up(self):
        """Overlapping capture_and_analyze requests must each OCR their own image and clean up temp files."""
        from unittest.mock import patch

        async def run():
            capture_ready = asyncio.Event()
            second_captured = asyncio.Event()
            calls = []

            async def fake_capture(region=None):
                idx = len(calls) + 1
                calls.append(idx)
                path = os.path.join(self.test_dir, f"capture-req-{idx}.png")
                with open(path, "wb") as f:
                    f.write(f"PNG_PAYLOAD_{idx}".encode())
                if idx == 1:
                    capture_ready.set()
                    await second_captured.wait()
                else:
                    second_captured.set()
                return path

            async def fake_ocr(image_path, with_layout):
                with open(image_path, "rb") as f:
                    data = f.read().decode()
                word = "猫" if data == "PNG_PAYLOAD_1" else "犬"
                return word, {"chars": [{"char": word}], "speaker": word + "さん"}

            async def fake_analyze(raw_text, image_path="", chars=None):
                await asyncio.sleep(0)
                self.assertEqual(chars, [{"char": raw_text}])
                self.assertNotEqual(os.path.basename(image_path), "capture.png")
                self.assertTrue(os.path.isfile(image_path))
                return {"raw_text": raw_text, "words": [], "image_path": image_path, "timestamp": "t"}

            with patch.object(self.plugin, "capture_screen", side_effect=fake_capture), \
                 patch.object(self.plugin, "_read_frame", side_effect=fake_ocr), \
                 patch.object(self.plugin, "analyze_text", side_effect=fake_analyze):
                t1 = asyncio.create_task(self.plugin.capture_and_analyze())
                await capture_ready.wait()
                t2 = asyncio.create_task(self.plugin.capture_and_analyze())
                res1, res2 = await asyncio.gather(t1, t2)

            self.assertEqual(res1["raw_text"], "猫")
            self.assertEqual(res2["raw_text"], "犬")
            self.assertEqual(res1["ocr_speaker"], "猫さん")
            self.assertEqual(res2["ocr_speaker"], "犬さん")
            leftovers = [f for f in os.listdir(self.test_dir) if f.startswith("capture-")]
            self.assertEqual(leftovers, [])
            latest = os.path.join(self.test_dir, "capture.png")
            self.assertTrue(os.path.isfile(latest))
            with open(latest, "rb") as f:
                self.assertIn(f.read(), (b"PNG_PAYLOAD_1", b"PNG_PAYLOAD_2"))

        asyncio.run(run())

    def test_cached_crop_miss_retries_full_frame_once(self):
        from unittest.mock import patch, Mock, call

        self.plugin.config.update(ocr_mode="auto", enable_roi_cache=True)
        cache = Mock()
        crop = {"x": 10, "y": 60, "w": 80, "h": 20}
        cache.get_roi.return_value = crop
        boxes = [{"text": "帰ろう", "bbox": [14, 15, 50, 30]}]
        replies = [({"error": "No text detected"}, [], 0, 0),
                   ({"raw_text": "帰ろう"}, boxes, 1280, 800)]
        with (patch.object(self.plugin, "_get_roi_cache", return_value=cache),
              patch.object(self.plugin, "_capture_stable_frame", side_effect=["crop.png", "full.png"]) as frames,
              patch.object(self.plugin, "_analyze_frame", side_effect=replies) as analyze,
              patch.object(self.plugin, "_publish_latest_capture"),
              patch.object(self.plugin, "_cleanup_file") as cleanup):
            result = asyncio.run(self.plugin.capture_and_analyze(app_id="42"))
        self.assertEqual(result["raw_text"], "帰ろう")
        self.assertEqual(frames.await_args_list, [call(crop), call(None)])
        self.assertEqual(analyze.await_args_list, [call("crop.png", False), call("full.png", True)])
        self.assertEqual(cleanup.call_args_list, [call("crop.png"), call("full.png")])
        cache.reset_automatic_roi.assert_called_once_with("42")
        cache.update_from_capture.assert_called_once_with("42", boxes, 1280, 800)

    def test_frozen_worker_exit_clears_readiness_and_reinitializes_replacement(self):
        """Stopping the frozen worker clears readiness and re-initializes the replacement before its first request."""
        import sys
        from unittest.mock import patch

        worker_dir = os.path.join(self.test_dir, "fake_plugin")
        os.makedirs(os.path.join(worker_dir, "backend"), exist_ok=True)
        worker_script = os.path.join(worker_dir, "backend", "engine_worker.py")
        marker_file = os.path.join(self.test_dir, "worker_events.jsonl")
        with open(worker_script, "w", encoding="utf-8") as f:
            f.write(f'''import json, os, sys
marker = {marker_file!r}
pid = os.getpid()
gen_file = marker + ".gen"
with open(gen_file, "a+") as gf:
    gf.seek(0)
    gen = len(gf.read().splitlines()) + 1
    gf.write(f"{{pid}}\\n")
initialized = False
for line in sys.stdin:
    req = json.loads(line)
    m = req["method"]
    with open(marker, "a") as mf:
        mf.write(json.dumps({{"pid": pid, "gen": gen, "method": m, "initialized": initialized}}) + "\\n")
    if m == "_init_engines":
        initialized = True
        res = {{"ocr": True, "meikiocr": gen == 2, "manga_ocr": gen == 1, "segmentation": True, "dictionary": True}}
    elif not initialized:
        res = {{"error": "OCR engine not loaded"}}
    elif m == "analyze_text":
        res = {{"raw_text": req["args"][0], "words": [{{"word": {{"surface": req["args"][0], "reading": "", "lemma": req["args"][0], "pos": "unknown"}}, "skipped": False, "lookup": None}}], "image_path": "", "timestamp": "t"}}
    else:
        res = {{"ok": True}}
    sys.stdout.write(json.dumps({{"result": res}}) + "\\n")
    sys.stdout.flush()
''')

        async def run():
            with patch("main.PLUGIN_DIR", worker_dir), \
                 patch.object(sys, "frozen", True, create=True), \
                 patch.object(self.plugin, "_installer_runtime", return_value=(sys.executable, dict(os.environ))):
                await self.plugin._init_engines()
                st1 = await self.plugin.get_engine_status()
                self.assertTrue(st1["ocr"])
                self.assertTrue(st1["manga_ocr"])
                self.assertFalse(st1["meikiocr"])

                r1 = await self.plugin.analyze_text("最初")
                self.assertEqual(r1["raw_text"], "最初")

                # Kill the worker between lookups and verify readiness clears
                proc1 = self.plugin.engine_process
                proc1.kill()
                await proc1.wait()
                await asyncio.sleep(0.05)

                st_dead = await self.plugin.get_engine_status()
                for key in ("ocr", "meikiocr", "manga_ocr", "segmentation", "dictionary"):
                    self.assertFalse(st_dead[key])
                self.assertFalse(st_dead["loading"])

                # Next lookup via the same API must init replacement worker BEFORE analyze_text
                r2 = await self.plugin.analyze_text("再開")
                self.assertEqual(r2["raw_text"], "再開")
                st2 = await self.plugin.get_engine_status()
                self.assertTrue(st2["ocr"])
                self.assertTrue(st2["meikiocr"])
                self.assertFalse(st2["manga_ocr"])

                if self.plugin.engine_process and self.plugin.engine_process.returncode is None:
                    self.plugin.engine_process.kill()
                    await self.plugin.engine_process.wait()

            with open(marker_file, "r", encoding="utf-8") as mf:
                events = [json.loads(line) for line in mf]
            gen2_events = [e for e in events if e["gen"] == 2]
            self.assertEqual([e["method"] for e in gen2_events], ["_init_engines", "analyze_text"])
            self.assertTrue(gen2_events[1]["initialized"])

        asyncio.run(run())

    def test_deploy_script_copies_manifests_into_empty_dir(self):
        """scripts/deploy.sh must copy required manifests when PLUGIN_DIR starts empty."""
        import subprocess

        fake_repo = os.path.join(self.test_dir, "repo")
        fake_bin = os.path.join(self.test_dir, "bin")
        target_plugin = os.path.join(self.test_dir, "empty_plugin")
        os.makedirs(os.path.join(fake_repo, "scripts"), exist_ok=True)
        os.makedirs(os.path.join(fake_repo, "dist"), exist_ok=True)
        os.makedirs(os.path.join(fake_repo, "backend"), exist_ok=True)
        os.makedirs(os.path.join(fake_repo, "defaults"), exist_ok=True)
        os.makedirs(os.path.join(fake_repo, "assets"), exist_ok=True)
        os.makedirs(fake_bin, exist_ok=True)

        for name in ("plugin.json", "package.json", "LICENSE", "README.md", "main.py"):
            shutil.copy2(os.path.join(PLUGIN_DIR, name), os.path.join(fake_repo, name))
        shutil.copy2(os.path.join(PLUGIN_DIR, "scripts", "deploy.sh"), os.path.join(fake_repo, "scripts", "deploy.sh"))
        shutil.copy2(os.path.join(PLUGIN_DIR, "defaults", "config.json"), os.path.join(fake_repo, "defaults", "config.json"))
        shutil.copy2(os.path.join(PLUGIN_DIR, "assets", "icon.png"), os.path.join(fake_repo, "assets", "icon.png"))
        for bfile in ("__init__.py", "japanese.py", "grammar.py", "local_ai.py", "engine_worker.py", "controller_monitor.py", "install_deps.sh", "requirements.txt", "requirements-input.txt"):
            shutil.copy2(os.path.join(PLUGIN_DIR, "backend", bfile), os.path.join(fake_repo, "backend", bfile))
        with open(os.path.join(fake_repo, "dist", "index.js"), "w", encoding="utf-8") as f:
            f.write("// stub bundle\n")

        for tool in ("pnpm", "npm", "node", "curl"):
            stub = os.path.join(fake_bin, tool)
            with open(stub, "w", encoding="utf-8") as f:
                f.write("#!/usr/bin/env bash\nexit 0\n" if tool != "curl" else "#!/usr/bin/env bash\nexit 1\n")
            os.chmod(stub, 0o755)

        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
        env["PLUGIN_DIR"] = target_plugin
        res = subprocess.run(["bash", os.path.join(fake_repo, "scripts", "deploy.sh")], env=env, capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        for rel in (
            "plugin.json", "package.json", "LICENSE", "README.md", "main.py",
            "dist/index.js", "defaults/config.json", "assets/icon.png",
            "backend/japanese.py", "backend/engine_worker.py", "backend/requirements.txt", "backend/requirements-input.txt",
        ):
            self.assertTrue(os.path.isfile(os.path.join(target_plugin, rel)), f"Missing deployed file: {rel}")

        # Deploying over a read-only manifest must fail visibly instead of silently skipping
        ro_manifest = os.path.join(target_plugin, "plugin.json")
        os.chmod(ro_manifest, 0o444)
        try:
            res_fail = subprocess.run(["bash", os.path.join(fake_repo, "scripts", "deploy.sh")], env=env, capture_output=True, text=True)
            self.assertNotEqual(res_fail.returncode, 0)
            self.assertIn("ERROR:", res_fail.stderr)
        finally:
            os.chmod(ro_manifest, 0o644)

    def test_upgrade_from_v0_1_10_preserves_custom_dict_region_and_vocab_export(self):
        """Upgrading from v0.1.10 keeps custom region, imported dict, and saved vocab TSV export intact."""
        import csv
        import sqlite3

        upgrade_dir = os.path.join(self.test_dir, "v0110_data")
        os.makedirs(upgrade_dir, exist_ok=True)
        with open(os.path.join(upgrade_dir, "config.json"), "w", encoding="utf-8") as f:
            json.dump({
                "ocr_mode": "custom",
                "custom_region_x": 12,
                "custom_region_y": 68,
                "custom_region_w": 76,
                "custom_region_h": 24,
            }, f)

        vocab_db = os.path.join(upgrade_dir, "vocab.db")
        with sqlite3.connect(vocab_db) as conn:
            conn.execute("""
                CREATE TABLE vocabulary (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    word TEXT NOT NULL,
                    reading TEXT DEFAULT '',
                    meaning TEXT DEFAULT '',
                    pos TEXT DEFAULT '',
                    context_sentence TEXT DEFAULT '',
                    game_name TEXT DEFAULT '',
                    created_at TEXT DEFAULT (datetime('now')),
                    review_count INTEGER DEFAULT 0,
                    last_reviewed TEXT
                )
            """)
            conn.execute(
                "INSERT INTO vocabulary (word, reading, meaning, pos, context_sentence, game_name) VALUES (?,?,?,?,?,?)",
                ("記憶", "きおく", "memory", "名詞", "古い記憶が蘇る。", "Sample VN"),
            )

        custom_db = os.path.join(upgrade_dir, "custom_dicts.db")
        with sqlite3.connect(custom_db) as conn:
            conn.execute("""
                CREATE TABLE dict_legacy (
                    expression TEXT, reading TEXT, tags TEXT, rules TEXT,
                    score INTEGER, glossary TEXT, sequence INTEGER, extra TEXT
                )
            """)
            conn.execute("CREATE INDEX idx_legacy_expr ON dict_legacy(expression)")
            conn.execute(
                "INSERT INTO dict_legacy VALUES (?,?,?,?,?,?,?,?)",
                ("記憶", "きおく", "n", "", 10, json.dumps(["memory", "recollection"]), 1, ""),
            )

        upgraded = Plugin()
        upgraded.data_dir = upgrade_dir
        upgraded.config_path = os.path.join(upgrade_dir, "config.json")
        upgraded.vocab_db_path = vocab_db
        upgraded._load_config()
        upgraded._init_vocab_db()

        self.assertEqual(upgraded.get_configured_region(), {"x": 12.0, "y": 68.0, "w": 76.0, "h": 24.0, "unit": "percent"})

        async def run():
            hits = await upgraded.lookup_custom_dict("きおく")
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["expression"], "記憶")
            tsv_path = await upgraded.export_vocab_csv()
            with open(tsv_path, encoding="utf-8") as stream:
                rows = list(csv.DictReader(stream, delimiter="\t"))
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["word"], rows[0]["reading"], rows[0]["context"]), ("記憶", "きおく", "古い記憶が蘇る。"))

        asyncio.run(run())

    def test_controller_buffers_short_taps(self):
        from backend.controller_monitor import ControllerButtonMonitor
        from unittest.mock import patch

        mon = ControllerButtonMonitor()
        mon.running = True
        self.plugin.controller_monitor = mon
        packet = bytearray(64)
        with patch("backend.controller_monitor.time.monotonic_ns", side_effect=[
            10_000_000, 30_000_000, 80_000_000, 90_000_000, 500_000_000,
        ]):
            packet[9] = 2
            mon._process_packet(packet)
            packet[9] = 0
            mon._process_packet(packet)
            sample = asyncio.run(self.plugin.get_hidraw_button_state())
            self.assertEqual(sample["buttons"], [])
            self.assertEqual([c["buttons"] for c in sample["changes"]], [["DPAD_RIGHT"], []])
            self.assertEqual(mon.get_button_sample()["changes"], sample["changes"])
            self.assertEqual(mon.get_button_sample()["changes"], [])

    def test_controller_button_state_and_latest_result(self):
        """Test button state RPC and latest result storage."""
        loop = asyncio.new_event_loop()

        # Button state RPC
        res = loop.run_until_complete(self.plugin.get_hidraw_button_state())
        self.assertIn("success", res)
        self.assertIn("buttons", res)
        self.assertIsInstance(res["buttons"], list)

        # Latest result storage
        initial_result = loop.run_until_complete(self.plugin.get_latest_result())
        self.assertIn("raw_text", initial_result)

        loop.close()

    def test_controller_monitor_reads_droiddeck_rbif_ring(self):
        import struct
        from unittest.mock import patch
        from backend.controller_monitor import ControllerButtonMonitor, RBIF_IMU_OFFSET

        ring_path = os.path.join(self.test_dir, "ring0")
        buf = bytearray(0x18180)
        struct.pack_into("<4sIII", buf, 0, b"RBIF", 2, 24, 4096)
        struct.pack_into("<Q", buf, 0x20, 4)  # even seqlock
        # Base buttons: A (0x001) + SELECT (0x040), triggers: R2=200, L2=0, dpad: UP (-1)
        struct.pack_into("<I", buf, 0x28, 0x041)
        struct.pack_into("<4h", buf, 0x34, 200, 0, 0, -1)
        # IMU1 tail with L4 (0x01) + R5 (0x08)
        struct.pack_into("<4s4xQ", buf, RBIF_IMU_OFFSET, b"IMU1", 2)
        struct.pack_into("<I", buf, RBIF_IMU_OFFSET + 0x28, 0x09)
        with open(ring_path, "wb") as f:
            f.write(buf)

        mon = ControllerButtonMonitor()
        with patch.object(mon, "find_hidraw_device", return_value=None), \
             patch.dict(os.environ, {"FAKE_EVDEV_MEMFD_PATHS": f"0={ring_path}"}):
            started = mon.start()
            self.assertTrue(started)
            try:
                buttons = mon._sample_ring_buttons()
                self.assertEqual(buttons, {"A", "SELECT", "R2", "DPAD_UP", "L4", "R5"})
            finally:
                mon.stop()

    def test_controller_monitor_hid_ids_and_empty_start(self):
        from unittest.mock import patch
        from backend.controller_monitor import ControllerButtonMonitor

        mon = ControllerButtonMonitor()
        for pid in ("12fe", "12FF", "12FB", "12F0"):
            with self.subTest(pid=pid):
                self.assertEqual(mon._match_hidraw_protocol(f"HID_ID=0003:000028DE:0000{pid}"), "inputplumber")
        for device in ("1A86:0000E310", "1A86:0000E311", "17EF:000061EB", "045E:0000028E", "28DE:000012FD"):
            self.assertIsNone(mon._match_hidraw_protocol(
                f"HID_ID=0003:0000{device}\nHID_NAME=28DE:1205\nHID_UNIQ=12FF"
            ))

        # Hotplug watcher must start even when 0 evdev gamepads exist at startup
        with patch("glob.glob", return_value=[]):
            self.assertTrue(mon._start_evdev())
            try:
                self.assertTrue(mon.running)
                self.assertIsNotNone(mon.evdev_thread)
                self.assertTrue(mon.evdev_thread.is_alive())
            finally:
                mon.stop()
        self.assertFalse(mon.running)

    def test_evdev_rescan_keeps_the_probed_gamepad_and_closes_rejected_nodes(self):
        from unittest.mock import call, patch
        from backend.controller_monitor import ControllerButtonMonitor

        mon = ControllerButtonMonitor()
        pad, keyboard, gone = (f"/dev/input/event{i}" for i in (1, 2, 3))

        def ioctl(fd, request, buf):
            if fd == 13:
                raise OSError("disconnected during probe")
            if fd == 11 and len(buf) == 96:
                buf[0x13A // 8] |= 1 << (0x13A % 8)  # BTN_SELECT

        with patch("glob.glob", side_effect=[[keyboard, gone, pad], [pad]]), \
             patch("os.open", side_effect=[11, 12, 13]) as opened, \
             patch("fcntl.ioctl", side_effect=ioctl), patch("os.close") as closed:
            mon._refresh_evdev_devices()
            mon.evdev_states[11].add("SELECT")
            mon._refresh_evdev_devices()
            self.assertEqual(opened.call_args_list, [
                call(path, os.O_RDONLY | os.O_NONBLOCK) for path in (pad, keyboard, gone)
            ])
            self.assertEqual(mon.evdev_fd_to_path, {11: pad})
            self.assertEqual(mon.evdev_states, {11: {"SELECT"}})
            self.assertEqual(closed.call_args_list, [call(12), call(13)])
            mon.stop()
            closed.assert_called_with(11)

    def test_legion_go_virtual_reports_and_reconnect(self):
        from unittest.mock import mock_open, patch
        from backend.controller_monitor import ControllerButtonMonitor

        mon = ControllerButtonMonitor()
        path = "/dev/hidraw8"
        with patch("glob.glob", return_value=[path]), patch("os.access", return_value=True), \
             patch("builtins.open", mock_open(read_data="HID_ID=0003:000028DE:000012FF\n")), \
             patch("os.open", return_value=42) as opened, patch("fcntl.ioctl") as ioctl, \
             patch("threading.Thread"), patch("os.close"), patch("os.read") as read:
            self.assertTrue(mon.start())
            opened.assert_called_once_with(path, os.O_RDONLY | os.O_NONBLOCK)
            ioctl.assert_not_called()

            # The Xbox clone may contain A for the same physical button as L4.
            mon.evdev_states[8] = {"A"}
            mon._sync_evdev_buttons()
            for invalid in (bytes(64), bytes.fromhex("01000940") + bytes(12)):
                read.return_value = invalid
                mon._read_inputplumber()
                self.assertFalse(mon.inputplumber_active)
                self.assertEqual(mon.get_pressed_buttons(), {"A"})

            for offset, mask, button in (
                (13, 2, "L4"), (13, 4, "R4"), (9, 128, "L5"), (10, 1, "R5"),
                (8, 8, "L1"), (8, 4, "R1"), (9, 1, "DPAD_UP"), (9, 8, "DPAD_DOWN"),
                (9, 4, "DPAD_LEFT"), (9, 2, "DPAD_RIGHT"), (9, 16, "SELECT"),
            ):
                report = bytearray(64)
                report[:4] = bytes.fromhex("01000940")
                report[offset] = mask
                read.return_value = report
                mon._read_inputplumber()
                self.assertEqual(mon.get_pressed_buttons(), {button})

            read.side_effect = OSError("disconnected")
            mon._read_inputplumber()
            self.assertIsNone(mon.device_fd)
            self.assertFalse(mon.inputplumber_active)
            self.assertEqual(mon.get_pressed_buttons(), set())
            self.assertEqual(mon.find_hidraw_device(virtual_only=True), path)
            self.assertTrue(mon._open_inputplumber(path))
            read.side_effect = None
            mon._read_inputplumber()
            self.assertEqual(mon.get_pressed_buttons(), {"SELECT"})
            mon.stop()

    def test_controller_monitor_evdev_multi_device_and_fallback(self):
        from unittest.mock import patch
        from backend.controller_monitor import (
            ABS_HAT0X,
            ABS_HAT0Y,
            ABS_RZ,
            ABS_Z,
            EV_ABS,
            EV_KEY,
            ControllerButtonMonitor,
        )

        mon = ControllerButtonMonitor()
        mon.evdev_abs_ranges[10] = {ABS_Z: (0, 255), ABS_RZ: (0, 1023)}

        # Device fd 10: A, SELECT, L2 > 50%, DPAD_LEFT
        mon._process_evdev_event(10, EV_KEY, 0x130, 1)  # BTN_SOUTH -> A
        mon._process_evdev_event(10, EV_KEY, 0x13A, 1)  # BTN_SELECT -> SELECT
        mon._process_evdev_event(10, EV_ABS, ABS_Z, 200)
        mon._process_evdev_event(10, EV_ABS, ABS_RZ, 100)
        mon._process_evdev_event(10, EV_ABS, ABS_HAT0X, -1)
        # Device fd 11: Y1/L4 (BTN_TRIGGER_HAPPY1) + R4 (BTN_GRIPR) + DPAD_DOWN
        mon._process_evdev_event(11, EV_KEY, 0x2C0, 1)
        mon._process_evdev_event(11, EV_KEY, 0x225, 1)
        mon._process_evdev_event(11, EV_ABS, ABS_HAT0Y, 1)
        mon._sync_evdev_buttons()

        self.assertEqual(
            mon.get_pressed_buttons(),
            {"A", "SELECT", "L2", "DPAD_LEFT", "L4", "R4", "DPAD_DOWN"},
        )

        # Release SELECT and DPAD_LEFT
        mon._process_evdev_event(10, EV_KEY, 0x13A, 0)
        mon._process_evdev_event(10, EV_ABS, ABS_HAT0X, 0)
        mon._sync_evdev_buttons()
        self.assertEqual(
            mon.get_pressed_buttons(),
            {"A", "L2", "L4", "R4", "DPAD_DOWN"},
        )

        # Verify fallback order: hidraw None -> ring None -> evdev
        with patch.object(mon, "find_hidraw_device", return_value=None), \
             patch.object(mon, "find_fakeinput_ring", return_value=None), \
             patch.object(mon, "_start_evdev", return_value=True) as mock_evdev:
            self.assertTrue(mon.start())
            mock_evdev.assert_called_once()

    def test_controller_monitor_inputplumber_readonly_and_evdev_disconnect(self):
        from unittest.mock import patch
        from backend.controller_monitor import ControllerButtonMonitor

        mon = ControllerButtonMonitor()
        self.assertEqual(mon._match_hidraw_protocol("HID_ID=0003:000028DE:00001205"), "steam_deck")
        self.assertEqual(mon._match_hidraw_protocol("HID_ID=0003:000028DE:000012FB"), "inputplumber")

        # InputPlumber (12FB) must NEVER be opened O_RDWR or receive CLEAR_DIGITAL_MAPPINGS (0x81)
        def fake_find():
            mon.device_protocol = "inputplumber"
            mon.device_is_primary_iface = False
            return "/dev/hidraw9"

        with patch.object(mon, "find_hidraw_device", side_effect=fake_find), \
             patch("os.open", return_value=42) as mock_open, \
             patch("fcntl.ioctl") as mock_ioctl, \
             patch("threading.Thread") as mock_thread:
            mock_thread.return_value.start.return_value = None
            self.assertTrue(mon._start_hidraw())
            mock_open.assert_called_once_with("/dev/hidraw9", os.O_RDONLY | os.O_NONBLOCK)
            mock_ioctl.assert_not_called()
            mon.running = False
            mon.device_fd = None

        # Disconnecting an evdev fd must clear its stuck buttons without affecting other sources
        mon.hidraw_buttons = {"L4"}
        mon.evdev_fd_to_path = {10: "/dev/input/event18", 11: "/dev/input/event20"}
        mon.evdev_states = {10: {"SELECT"}, 11: {"A"}}
        mon._sync_evdev_buttons()
        self.assertEqual(mon.get_pressed_buttons(), {"L4", "SELECT", "A"})

        with patch("os.close"):
            mon._drop_evdev_fd(10, reason="ENODEV")
        mon._sync_evdev_buttons()
        self.assertEqual(mon.evdev_fd_to_path, {11: "/dev/input/event20"})
        self.assertEqual(mon.get_pressed_buttons(), {"L4", "A"})

    def test_controller_monitor_sc2_hid_ids_decoder_isolation_and_status(self):
        import struct
        from unittest.mock import MagicMock, patch
        from backend.controller_monitor import (
            SC2_DIAG_DELAY_SECONDS,
            SC2_STATE_PREFIX,
            ControllerButtonMonitor,
            _SteamControllerSlot,
            decode_sc2_buttons,
        )

        logger = MagicMock()
        mon = ControllerButtonMonitor(logger=logger)

        # USB (0003) and Bluetooth LE (0005) Steam Controller (2026) PIDs match; other buses/PIDs do not.
        for bus, pid in (
            ("0003", "1302"),
            ("0005", "1303"),
            ("0003", "1304"),
            ("0003", "1305"),
        ):
            with self.subTest(bus=bus, pid=pid):
                self.assertEqual(
                    mon._match_hidraw_protocol(f"HID_ID={bus}:000028DE:0000{pid}\n"),
                    "steam_controller",
                )
        self.assertIsNone(mon._match_hidraw_protocol("HID_ID=0005:000028DE:00001205\n"))
        self.assertIsNone(mon._match_hidraw_protocol("HID_ID=0003:000028DE:00001142\n"))

        # Verify packed SDL3 prefix size (30 bytes) and state report IDs 0x42, 0x45, 0x47.
        self.assertEqual(SC2_STATE_PREFIX.size, 30)
        mask = 0x00000001 | 0x00000040 | 0x00002000 | 0x00020000 | 0x00000080 | 0x02000000
        for report_id in (0x42, 0x45, 0x47):
            pkt = bytearray(54)
            pkt[0] = report_id
            pkt[1] = 0x07
            struct.pack_into("<I", pkt, 2, mask)
            self.assertEqual(
                decode_sc2_buttons(bytes(pkt)),
                {"A", "SELECT", "DPAD_UP", "L4", "R4", "LEFT_PAD_TOUCH"},
            )
        short_pkt = bytearray(SC2_STATE_PREFIX.size - 1)
        short_pkt[0] = 0x42
        struct.pack_into("<I", short_pkt, 2, mask)
        self.assertIsNone(decode_sc2_buttons(bytes(short_pkt)))
        for bad_id in (0x40, 0x41, 0x43, 0x79):
            pkt = bytearray(54)
            pkt[0] = bad_id
            struct.pack_into("<I", pkt, 2, mask)
            self.assertIsNone(decode_sc2_buttons(bytes(pkt)))

        # Per-slot isolation across two receiver slots + concurrent merge with Deck hidraw and evdev.
        mon._sc_slots = {
            20: _SteamControllerSlot(path="/dev/hidraw20"),
            21: _SteamControllerSlot(path="/dev/hidraw21"),
        }
        l4_pkt = bytearray(54)
        l4_pkt[0] = 0x42
        struct.pack_into("<I", l4_pkt, 2, 0x00020000)
        idle_pkt = bytearray(54)
        idle_pkt[0] = 0x42
        mon._handle_sc2_packet(20, bytes(l4_pkt))
        mon._handle_sc2_packet(21, bytes(idle_pkt))
        mon.hidraw_buttons = {"R1"}
        mon.evdev_buttons = {"A"}
        mon._merge_buttons()
        self.assertEqual(mon.get_pressed_buttons(), {"L4", "R1", "A"})

        status = mon.get_status()
        self.assertEqual(status["steam_controllers"]["opened"], ["/dev/hidraw20", "/dev/hidraw21"])
        self.assertEqual(status["steam_controllers"]["active"], ["/dev/hidraw20", "/dev/hidraw21"])

        with patch("os.close"):
            mon._drop_sc2_slot(20)
            mon._drop_sc2_slot(21)
        self.assertEqual(mon.get_pressed_buttons(), {"R1", "A"})

        # One-shot diagnostic when only non-state report IDs arrive past SC2_DIAG_DELAY_SECONDS.
        mon._sc_slots = {22: _SteamControllerSlot(path="/dev/hidraw22")}
        mon._sc_opened_at = 0.0
        mon._sc_unrecognized_reports.clear()
        mon._sc_diag_logged = False
        mon._handle_sc2_packet(22, bytes([0x49]) + bytes(40))
        with patch("time.monotonic", return_value=SC2_DIAG_DELAY_SECONDS + 1.0):
            mon._log_sc2_diagnostics()
            mon._log_sc2_diagnostics()
        self.assertEqual(sum("0x49:1" in str(c) for c in logger.info.call_args_list), 1)

        # start() always spawns the Steam Controller watcher concurrently alongside Deck/evdev.
        mon2 = ControllerButtonMonitor()
        with patch.object(mon2, "_start_hidraw", return_value=True), \
             patch.object(mon2, "_start_sc2_watcher") as mock_sc2:
            self.assertTrue(mon2.start())
            mock_sc2.assert_called_once()

        # get_controller_status RPC contract
        loop = asyncio.new_event_loop()
        res = loop.run_until_complete(self.plugin.get_controller_status())
        loop.close()
        self.assertIn("success", res)
        for key in ("running", "pressed", "primary", "steam_controllers", "evdev", "ring_active"):
            self.assertIn(key, res["status"])

    def test_sc2_wireless_disconnect_clears_buttons_and_keeps_receiver(self):
        import struct
        from backend.controller_monitor import ControllerButtonMonitor, _SteamControllerSlot

        mon = ControllerButtonMonitor()
        mon._sc_slots = {
            20: _SteamControllerSlot(path="/dev/hidraw20"),
            21: _SteamControllerSlot(path="/dev/hidraw21"),
        }
        l4_pkt = bytearray(54)
        l4_pkt[0] = 0x42
        struct.pack_into("<I", l4_pkt, 2, 0x00020000)  # L4
        r4_pkt = bytearray(54)
        r4_pkt[0] = 0x42
        struct.pack_into("<I", r4_pkt, 2, 0x00000080)  # R4

        for report_id in (0x46, 0x79):
            with self.subTest(report_id=hex(report_id)):
                mon._handle_sc2_packet(20, bytes(l4_pkt))
                mon._handle_sc2_packet(21, bytes(r4_pkt))
                self.assertEqual(mon.get_pressed_buttons(), {"L4", "R4"})

                # Wireless disconnect (state=1) clears only controller 1 while keeping fd 20 open.
                mon._handle_sc2_packet(20, bytes([report_id, 1]))
                self.assertEqual(mon.get_pressed_buttons(), {"R4"})
                self.assertIn(20, mon._sc_slots)
                self.assertFalse(mon._sc_slots[20].saw_state_report)

                # Connect event (state=2) is recognized without polluting unrecognized report IDs.
                mon._handle_sc2_packet(20, bytes([report_id, 2]))
                self.assertEqual(mon._sc_unrecognized_reports, {})

    def test_droiddeck_ring_and_sc2_do_not_overwrite_each_other(self):
        from backend.controller_monitor import ControllerButtonMonitor, _SteamControllerSlot

        mon = ControllerButtonMonitor()
        mon._sc_slots = {20: _SteamControllerSlot(path="/dev/hidraw20")}
        # Simulate DroidDeck ring holding L4 while Steam Controller sends an idle state report.
        mon.ring_buttons = {"L4"}
        mon._merge_buttons()
        idle_pkt = bytearray(54)
        idle_pkt[0] = 0x42
        mon._handle_sc2_packet(20, bytes(idle_pkt))
        self.assertEqual(mon.get_pressed_buttons(), {"L4"})

        # Holding R4 on Steam Controller merges with DroidDeck L4; releasing R4 keeps L4.
        r4_pkt = bytearray(54)
        r4_pkt[0] = 0x42
        r4_pkt[2] = 0x80  # R4
        mon._handle_sc2_packet(20, bytes(r4_pkt))
        self.assertEqual(mon.get_pressed_buttons(), {"L4", "R4"})
        mon._handle_sc2_packet(20, bytes(idle_pkt))
        self.assertEqual(mon.get_pressed_buttons(), {"L4"})

    def test_inputplumber_disconnect_clears_active_status(self):
        from unittest.mock import patch
        from backend.controller_monitor import ControllerButtonMonitor

        mon = ControllerButtonMonitor()
        mon.device_fd = 42
        mon.device_path = "/dev/hidraw4"
        mon.device_protocol = "inputplumber"
        mon.inputplumber_active = True

        with patch("os.read", side_effect=OSError("disconnected")), patch("os.close"):
            mon._read_inputplumber()
        status = mon.get_status()
        self.assertIsNone(status["primary"]["path"])
        self.assertIsNone(status["primary"]["kind"])

        # Even if stale metadata were left behind with device_fd=None, status stays inactive.
        mon.device_fd = None
        mon.device_path = "/dev/hidraw9"
        mon.device_protocol = "steam_deck"
        status = mon.get_status()
        self.assertIsNone(status["primary"]["path"])
        self.assertIsNone(status["primary"]["kind"])

if __name__ == "__main__":
    unittest.main()
