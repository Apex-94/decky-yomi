import asyncio
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import main
from backend.local_ai import (
    LocalSlmExplainer,
    boxes_to_ocr_crops,
    build_ssl_context,
    find_ca_bundle,
    select_dialogue_region,
)


class FakeTokenizer:
    def encode_batch(self, texts: list[str]):
        # Encode first char / keyword cue into fixed token ids so fake session can score cleanly
        res = []
        for t in texts:
            if "次の行に進む" in t:
                ids = [10, 1]
            elif "次の行" in t:
                ids = [10, 2]
            elif "学校へ行く" in t:
                ids = [20, 1]
            elif "row" in t or "line" in t:
                ids = [10, 1]
            elif "ambiguous_a" in t:
                ids = [30, 1]
            elif "ambiguous_b" in t:
                ids = [31, 1]
            else:
                ids = [20, 1]
            res.append(SimpleNamespace(ids=ids, attention_mask=[1, 1]))
        return res


class FakeSession:
    def get_inputs(self):
        return [SimpleNamespace(name="input_ids"), SimpleNamespace(name="attention_mask")]

    def run(self, _output_names, feed):
        ids = feed["input_ids"]
        out = []
        for row in ids:
            lead = int(row[0])
            if lead == 10:
                out.append([1.0, 0.0, 0.0])
            elif lead == 20:
                out.append([0.0, 1.0, 0.0])
            elif lead == 30:
                out.append([0.70, 0.71, 0.0])
            elif lead == 31:
                out.append([0.71, 0.70, 0.0])
            else:
                out.append([0.0, 0.0, 1.0])
        return [np.array(out, dtype=np.float32)]


class LocalAITests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="decky_yomi_ai_test_")
        self.addCleanup(lambda: shutil.rmtree(self.tmpdir, ignore_errors=True))
        self.plugin = main.Plugin()
        self.plugin.data_dir = self.tmpdir
        self.plugin.config_path = os.path.join(self.tmpdir, "config.json")
        self.plugin._load_config()
        self.plugin.vocab_db_path = os.path.join(self.tmpdir, "vocab.db")
        self.plugin._init_vocab_db()

    def test_select_dialogue_region_clusters_dialogue_and_drops_corner_hud(self):
        boxes = [
            # Top-left HUD badge
            {"bbox": [16, 16, 120, 32], "conf": 0.9},
            # Top-right FPS/status fragment
            {"bbox": [1140, 18, 1255, 34], "conf": 0.9},
            # Lower-band multi-line dialogue box
            {"bbox": [180, 560, 1080, 610], "conf": 0.95},
            {"bbox": [180, 620, 960, 670], "conf": 0.95},
        ]
        region = select_dialogue_region(boxes, 1280, 800)
        self.assertIsNotNone(region)
        self.assertEqual(region["unit"], "percent")
        self.assertGreater(region["y"], 60.0)
        self.assertLess(region["y"], 72.0)
        self.assertGreater(region["w"], 70.0)
        self.assertLess(region["h"], 22.0)

        self.assertIsNone(select_dialogue_region([], 1280, 800))

    def test_boxes_to_ocr_crops_orders_vertical_rtl_and_splits_wide_lines(self):
        img = Image.new("RGB", (1280, 800), (255, 255, 255))
        vert_boxes = [
            {"bbox": [800, 100, 845, 420]},
            {"bbox": [900, 100, 945, 420]},
        ]
        crops = boxes_to_ocr_crops(img, vert_boxes)
        self.assertEqual(len(crops), 2)
        # Rightmost column should come first, so verify height > width on both vertical strips
        self.assertGreater(crops[0].size[1], crops[0].size[0])
        self.assertGreater(crops[1].size[1], crops[1].size[0])

        wide_boxes = [{"bbox": [100, 600, 1060, 640]}]
        wide_crops = boxes_to_ocr_crops(img, wide_boxes)
        self.assertGreaterEqual(len(wide_crops), 3)

    def test_configured_region_auto_mode(self):
        self.plugin.config["ocr_mode"] = "auto"
        self.assertIsNone(self.plugin.get_configured_region())

    def test_confidence_gated_fallback_and_detect_dialogue_region_rpc(self):
        img_path = os.path.join(self.tmpdir, "screen.png")
        Image.new("RGB", (1280, 800), (10, 10, 10)).save(img_path)

        class FakeMeiki:
            def __init__(self, conf):
                self.conf = conf

            def run_ocr(self, _bgr):
                return [{"text": "メキ認識", "chars": [{"conf": self.conf}, {"conf": self.conf}]}]

            def run_detection(self, _bgr, conf_threshold=0.45):
                return [
                    {"bbox": [200, 560, 1080, 620], "conf": 0.9},
                    {"bbox": [20, 15, 110, 30], "conf": 0.8},
                ]

        self.plugin.config["ocr_engine"] = "meikiocr"
        self.plugin.config["auto_ocr_fallback"] = True
        self.plugin.config["ocr_mode"] = "auto"

        fallback_calls = []

        def fake_manga(_crop):
            fallback_calls.append(True)
            return "正しい台詞"

        # 1) High-confidence MeikiOCR skips MangaOCR lazy loader
        with patch.object(main, "meiki_ocr_engine", FakeMeiki(0.92)), \
             patch.object(main, "manga_ocr_engine", None), \
             patch.object(self.plugin, "_load_manga_ocr_sync", return_value=fake_manga) as loader:
            text_hi = asyncio.run(self.plugin.run_ocr(img_path))
        self.assertEqual(text_hi, "メキ認識")
        self.assertEqual(loader.call_count, 0)
        self.assertEqual(len(fallback_calls), 0)

        # 2) Low-confidence MeikiOCR escalates to lazy MangaOCR
        crop_path = os.path.join(self.tmpdir, "crop.png")
        Image.new("RGB", (320, 60), (10, 10, 10)).save(crop_path)
        with patch.object(main, "meiki_ocr_engine", FakeMeiki(0.25)), \
             patch.object(main, "manga_ocr_engine", None), \
             patch.object(self.plugin, "_load_manga_ocr_sync", return_value=fake_manga) as loader:
            text_lo = asyncio.run(self.plugin.run_ocr(crop_path))
        self.assertEqual(text_lo, "正しい台詞")
        self.assertEqual(loader.call_count, 1)
        self.assertGreaterEqual(len(fallback_calls), 1)

        # 3) detect_dialogue_region RPC returns clustered box percentages
        with patch.object(main, "meiki_ocr_engine", FakeMeiki(0.92)):
            det = asyncio.run(self.plugin.detect_dialogue_region(img_path))
        self.assertTrue(det["success"])
        self.assertEqual(det["box_count"], 2)
        self.assertGreater(det["region"]["y"], 60.0)

    def test_stable_capture_waits_for_twin_frames_and_cleans_intermediate(self):
        p1 = os.path.join(self.tmpdir, "f1.png")
        p2 = os.path.join(self.tmpdir, "f2.png")
        p3 = os.path.join(self.tmpdir, "f3.png")
        Image.new("RGB", (64, 32), (0, 0, 0)).save(p1)
        Image.new("RGB", (64, 32), (240, 240, 240)).save(p2)
        Image.new("RGB", (64, 32), (240, 240, 240)).save(p3)

        self.plugin.config["stable_capture"] = True
        seq = [p1, p2, p3]

        async def fake_capture(_region=None, _out=None):
            return seq.pop(0)

        async def fast_sleep(_delay):
            return None

        with patch.object(self.plugin, "_capture_once", side_effect=fake_capture), \
             patch.object(main.asyncio, "sleep", side_effect=fast_sleep):
            settled = asyncio.run(self.plugin._capture_stable_frame(None))

        self.assertEqual(settled, p3)
        self.assertFalse(os.path.exists(p1))
        self.assertFalse(os.path.exists(p2))
        self.assertTrue(os.path.exists(p3))

    def test_idle_unload_and_ai_status_rpcs(self):
        self.plugin.config["ocr_engine"] = "meikiocr"
        self.plugin.config["ai_idle_unload_seconds"] = 120

        with patch.object(main, "manga_ocr_engine", object()), \
             patch.object(main, "last_manga_ocr_used", 100.0), \
             patch.object(main, "manga_ocr_deferred", False), \
             patch("main.time.monotonic", return_value=400.0):
            self.plugin._maybe_unload_idle_ai()
            self.assertIsNone(main.manga_ocr_engine)
            self.assertTrue(main.manga_ocr_deferred)

        status = asyncio.run(self.plugin.get_ai_status())
        self.assertIn("manga_ocr_loaded", status)
        self.assertIn("slm_endpoint", status)

    def test_local_slm_explainer_endpoint_security_and_http(self):
        explainer = LocalSlmExplainer()
        with self.assertRaises(ValueError):
            explainer._validate_endpoint("http://remote.example.com/v1")
        self.assertTrue(explainer._validate_endpoint("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions").startswith("https://"))
        self.assertTrue(explainer._validate_endpoint("http://192.168.1.50:11434").startswith("http://"))

        bad_res = asyncio.run(
            self.plugin.explain_grammar_ai("帰っちゃった", "帰っちゃった")
        )
        self.assertEqual(bad_res["source"], "deterministic")

        self.plugin.config["ai_slm_endpoint"] = "http://remote.example.com/v1"
        err_res = asyncio.run(
            self.plugin.explain_grammar_ai("帰っちゃった", "帰っちゃった")
        )
        self.assertFalse(err_res["explained"])
        self.assertEqual(err_res["source"], "error")

        captured = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                captured["get_path"] = self.path
                captured["get_auth"] = self.headers.get("Authorization", "")
                if self.path == "/api/tags":
                    body_out = {"models": [{"name": "qwen3:8b"}]}
                else:
                    body_out = {"data": [{"id": "qwen/qwen3.8-27b"}, {"id": "openai/gpt-oss-120b"}]}
                payload = json.dumps(body_out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                captured["path"] = self.path
                captured["auth"] = self.headers.get("Authorization", "")
                captured["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/v1/chat/completions":
                    body_out = {"choices": [{"message": {"content": "OpenAI compat note."}}]}
                else:
                    body_out = {"response": "Shows completed return home."}
                payload = json.dumps(body_out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        server = HTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        res = explainer.explain(
            sentence="もう帰っちゃった",
            surface="帰っちゃった",
            reading="かえっちゃった",
            headword="帰る",
            glosses=["to go home"],
            grammar={"summary": "帰る → 帰ってしまった → 帰っちゃった", "notes": ["Contracts てしまった."]},
            endpoint=f"http://127.0.0.1:{port}/api/generate",
            model_name="qwen3:0.6b",
        )
        self.assertTrue(res["explained"])
        self.assertEqual(res["source"], "slm")
        self.assertIn("completed return home", res["text"])
        self.assertEqual(captured["path"], "/api/generate")
        self.assertTrue(captured["body"]["prompt"].startswith("/no_think"))
        self.assertIs(captured["body"]["think"], False)

        res_openai = explainer.explain(
            sentence="もう帰っちゃった",
            surface="帰っちゃった",
            endpoint=f"http://127.0.0.1:{port}",
            model_name="gemini-2.5-flash",
            api_key="test-key",
            history=["どこ行ったの？"],
            mode="sentence",
        )
        self.assertTrue(res_openai["explained"])
        self.assertEqual(res_openai["text"], "OpenAI compat note.")
        self.assertEqual(captured["path"], "/v1/chat/completions")
        self.assertEqual(captured["auth"], "Bearer test-key")
        user_prompt = captured["body"]["messages"][1]["content"]
        self.assertIn("どこ行ったの？", user_prompt)
        self.assertIn("from the beginning to the end of the sentence", user_prompt)
        self.assertIn("Never use romaji", user_prompt)
        self.assertEqual(captured["body"]["max_tokens"], 900)

        models_openai = explainer.list_models(f"http://127.0.0.1:{port}/v1/chat/completions", api_key="test-key")
        self.assertTrue(models_openai["ok"])
        self.assertEqual(models_openai["models"], ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"])
        self.assertEqual(captured["get_path"], "/v1/models")
        self.assertEqual(captured["get_auth"], "Bearer test-key")

        models_ollama = explainer.list_models(f"http://127.0.0.1:{port}/api/generate")
        self.assertTrue(models_ollama["ok"])
        self.assertEqual(models_ollama["models"], ["qwen3:8b"])
        self.assertEqual(captured["get_path"], "/api/tags")

    def test_secret_api_key_storage_and_migration(self):
        # Saving key via update_settings stores it in 0600 secrets.json, never config.json or get_settings()
        updated = asyncio.run(self.plugin.update_settings({"ai_slm_api_key": "secret-123"}))
        self.assertTrue(updated["ai_slm_api_key_set"])
        self.assertNotIn("ai_slm_api_key", updated)
        cfg_text = Path(self.plugin.config_path).read_text(encoding="utf-8")
        self.assertNotIn("secret-123", cfg_text)
        secret_path = Path(self.plugin.data_dir) / "secrets.json"
        self.assertTrue(secret_path.is_file())
        self.assertEqual(secret_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.plugin._get_api_key(), "secret-123")

        # Clearing key removes secrets.json
        cleared = asyncio.run(self.plugin.update_settings({"ai_slm_api_key": ""}))
        self.assertFalse(cleared["ai_slm_api_key_set"])
        self.assertFalse(secret_path.exists())

    def test_main_and_local_ai_import_with_stdlib_only(self):
        # Decky Loader imports main.py in a sandboxed environment before py_modules is added.
        repo_root = str(Path(__file__).resolve().parent.parent)
        probe = (
            "import sys; sys.path.insert(0, %r); "
            "import backend.local_ai, backend.grammar, backend.japanese, main; "
            "print('stdlib-import-ok')"
        ) % repo_root
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        proc = subprocess.run(
            [sys.executable, "-I", "-c", probe],
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("stdlib-import-ok", proc.stdout)

    def test_ssl_context_fallback(self):
        import backend.local_ai as local_ai

        fake_ca = Path(self.tmpdir, "ca.pem")
        fake_ca.write_text("dummy", encoding="utf-8")

        with patch.dict(os.environ, {"SSL_CERT_FILE": "/nonexistent/ca.pem"}, clear=False), \
             patch.dict(sys.modules, {"certifi": None}), \
             patch.object(local_ai, "_SYSTEM_CA_BUNDLES", (str(fake_ca),)):
            self.assertEqual(find_ca_bundle(), str(fake_ca))

        ctx = build_ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)

    def test_filter_background_noise_drops_photo_signs_and_keeps_dialogue(self):
        def make_box(text, y, h, conf):
            return {
                "text": text,
                "is_vertical": False,
                "chars": [
                    {"bbox": [100 + i * 20, y, 118 + i * 20, y + h], "conf": conf}
                    for i in range(max(1, len(text)))
                ],
            }

        boxes = [
            make_box("SOUEN", 20, 28, 0.43),
            make_box("渋谷のスクランブル交差点は、今日も切れ目の", 71, 57, 0.91),
            make_box("ない雑踏で覆いつくされている。", 152, 56, 0.95),
            make_box("しかし、道行く人々の誰もが気づいてはいなかっ", 230, 61, 0.91),
            make_box("た。", 316, 49, 0.90),
            make_box("サロンバプ", 332, 19, 0.75),
            make_box("AYA", 450, 10, 0.88),
            make_box("GRRAK", 481, 12, 0.39),
        ]
        filtered = self.plugin._filter_background_noise(boxes)
        self.assertEqual(
            [b["text"] for b in filtered],
            [
                "渋谷のスクランブル交差点は、今日も切れ目の",
                "ない雑踏で覆いつくされている。",
                "しかし、道行く人々の誰もが気づいてはいなかっ",
                "た。",
            ],
        )

        # English-only frames are preserved untouched
        english_only = [make_box("START", 100, 30, 0.9), make_box("OPTIONS", 150, 30, 0.9)]
        self.assertEqual(len(self.plugin._filter_background_noise(english_only)), 2)

    def test_explain_grammar_ai_uses_explicit_prior_history_without_future_leak(self):
        captured_histories = []

        class StubExplainer:
            def explain(
                self,
                sentence,
                surface,
                reading="",
                headword="",
                glosses=None,
                grammar=None,
                endpoint="",
                model_name="",
                timeout_s=12.0,
                api_key="",
                history=None,
                mode="word",
            ):
                captured_histories.append((sentence, list(history or [])))
                return {"explained": True, "text": "ok", "source": "slm"}

        import main as plugin_main

        orig = plugin_main.slm_explainer
        plugin_main.slm_explainer = StubExplainer()
        self.addCleanup(setattr, plugin_main, "slm_explainer", orig)

        self.plugin.dialogue_history = ["line 1", "line 2", "line 3"]
        # Explicit empty history for historical capture #1 must not leak lines 2 and 3.
        asyncio.run(self.plugin.explain_grammar_ai("line 1", "line 1", history=[]))
        # Explicit history for capture #2 keeps only prior lines.
        asyncio.run(self.plugin.explain_grammar_ai("line 2", "line 2", history=["line 1"]))
        # Repeating the same sentence should not echo itself in prior history.
        asyncio.run(self.plugin.explain_grammar_ai("line 2", "line 2", history=["line 1", "line 2"]))
        self.assertEqual(
            captured_histories,
            [
                ("line 1", []),
                ("line 2", ["line 1"]),
                ("line 2", ["line 1"]),
            ],
        )


if __name__ == "__main__":
    unittest.main()
