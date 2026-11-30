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
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import main
from backend.local_ai import (
    DEFAULT_RERANKER_REPO,
    LocalSlmExplainer,
    OllamaManager,
    OnnxSenseReranker,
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
        fake_reranker = OnnxSenseReranker(Path(self.tmpdir, "models"))
        fake_reranker.session = object()
        fake_reranker.last_used = time.monotonic() - 300.0

        self.plugin.config["ocr_engine"] = "meikiocr"
        self.plugin.config["ai_idle_unload_seconds"] = 120

        with patch.object(main, "manga_ocr_engine", object()), \
             patch.object(main, "last_manga_ocr_used", time.monotonic() - 300.0), \
             patch.object(main, "manga_ocr_deferred", False), \
             patch.object(main, "sense_reranker", fake_reranker):
            self.plugin._maybe_unload_idle_ai()
            self.assertIsNone(main.manga_ocr_engine)
            self.assertTrue(main.manga_ocr_deferred)
            self.assertIsNone(fake_reranker.session)

        status = asyncio.run(self.plugin.get_ai_status())
        self.assertEqual(status["reranker_model"], DEFAULT_RERANKER_REPO)
        self.assertFalse(status["reranker_loaded"])

    def test_onnx_sense_reranker_promotes_and_abstains(self):
        reranker = OnnxSenseReranker(Path(self.tmpdir, "models"))
        reranker.session = FakeSession()
        reranker.tokenizer = FakeTokenizer()
        reranker.model_id = DEFAULT_RERANKER_REPO

        entry_go = {"headword": "行く", "reading": "いく", "senses": [{"pos": ["v5k"], "glosses": ["to go"]}]}
        entry_line = {"headword": "行", "reading": "ぎょう", "senses": [{"pos": ["n"], "glosses": ["row", "line"]}]}

        reordered, meta = reranker.rerank_entries("次の行に進む", "行", [entry_go, entry_line], min_margin=0.03)
        self.assertTrue(meta["reranked"])
        self.assertFalse(meta["abstained"])
        self.assertEqual(reordered[0]["headword"], "行")

        # Near-tie scores must abstain and preserve original ranking
        amb_a = {"headword": "A", "reading": "えー", "senses": [{"pos": ["n"], "glosses": ["ambiguous_a"]}]}
        amb_b = {"headword": "B", "reading": "びー", "senses": [{"pos": ["n"], "glosses": ["ambiguous_b"]}]}
        kept, meta_tie = reranker.rerank_entries("次の行に進む", "X", [amb_a, amb_b], min_margin=0.05)
        self.assertFalse(meta_tie["reranked"])
        self.assertTrue(meta_tie["abstained"])
        self.assertEqual([e["headword"] for e in kept], ["A", "B"])

        # End-to-end analyze_text attaches ai_reranked & ai_margin when enabled
        class FakeLookupEngine:
            def __init__(self, *_args, **_kwargs):
                pass

            def analyze(self, words, _skip):
                return [
                    {
                        "word": words[0],
                        "lookup": {"entries": [dict(entry_go), dict(entry_line)], "kanji": []},
                        "skipped": False,
                    }
                ]

        async def fake_segment(_text):
            return [{"surface": "行", "base": "行", "pos": "名詞,普通名詞", "reading": "ギョウ"}]

        self.plugin.config["ai_sense_rerank"] = True
        with patch.object(main, "JapaneseLookup", FakeLookupEngine), \
             patch.object(main, "sense_reranker", reranker), \
             patch.object(self.plugin, "_ensure_sense_reranker", return_value=reranker), \
             patch.object(self.plugin, "segment_text", side_effect=fake_segment):
            result_dict = asyncio.run(self.plugin.analyze_text("次の行に進む"))
        analyzed = result_dict["words"]
        self.assertEqual(len(analyzed), 1)
        self.assertTrue(analyzed[0].get("ai_reranked"))
        self.assertGreater(analyzed[0].get("ai_margin", 0), 0.5)
        self.assertEqual(analyzed[0]["lookup"]["entries"][0]["headword"], "行")

    def test_local_slm_explainer_loopback_security_and_http(self):
        explainer = LocalSlmExplainer()
        with self.assertRaises(ValueError):
            explainer._validate_loopback_endpoint("https://remote.example.com/v1")

        # RPC wraps invalid non-loopback endpoint gracefully
        with patch.object(main.OllamaManager, "is_running", return_value=False):
            bad_res = asyncio.run(
                self.plugin.explain_grammar_ai("帰っちゃった", "帰っちゃった")
            )
        self.assertEqual(bad_res["source"], "deterministic")

        self.plugin.config["ai_slm_endpoint"] = "https://remote.example.com/v1"
        err_res = asyncio.run(
            self.plugin.explain_grammar_ai("帰っちゃった", "帰っちゃった")
        )
        self.assertFalse(err_res["explained"])
        self.assertEqual(err_res["source"], "error")

        captured = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                captured["path"] = self.path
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
            model_name="qwen3-0.6b",
        )
        self.assertTrue(res_openai["explained"])
        self.assertEqual(res_openai["text"], "OpenAI compat note.")
        self.assertEqual(captured["path"], "/v1/chat/completions")
        self.assertTrue(captured["body"]["messages"][0]["content"].startswith("/no_think"))

    def test_ollama_manager_install_runtime_skips_gpu_dirs(self):
        from compression import zstd
        import io
        import tarfile

        archive = Path(self.tmpdir, "fake-ollama.tar.zst")
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tf:
            for name, content in (
                ("bin/ollama", b"#!/bin/sh\necho ok\n"),
                ("lib/ollama/libcpu.so", b"cpu"),
                ("lib/ollama/cuda_v12/libcudart.so", b"cuda"),
                ("lib/ollama/rocm/libamd.so", b"rocm"),
            ):
                info = tarfile.TarInfo(name=name)
                info.size = len(content)
                info.mode = 0o755 if name == "bin/ollama" else 0o644
                tf.addfile(info, io.BytesIO(content))
        with zstd.open(archive, "wb") as zf:
            zf.write(tar_buf.getvalue())

        mgr = OllamaManager(Path(self.tmpdir, "settings"))
        res = mgr.install_runtime(arch="x86_64", download_url=archive.as_uri())
        self.assertTrue(res["installed"])
        bin_path = Path(self.tmpdir, "settings", "ollama", "bin", "ollama")
        self.assertTrue(bin_path.is_file())
        self.assertTrue(os.access(bin_path, os.X_OK))
        self.assertTrue(Path(self.tmpdir, "settings", "ollama", "lib", "ollama", "libcpu.so").is_file())
        self.assertFalse(Path(self.tmpdir, "settings", "ollama", "lib", "ollama", "cuda_v12").exists())
        self.assertFalse(Path(self.tmpdir, "settings", "ollama", "lib", "ollama", "rocm").exists())

    def test_ollama_manager_start_pull_load_and_plugin_rpcs(self):
        state = {"pulled": [], "loaded": [], "requests": []}

        class OllamaHandler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):
                if self.path == "/api/tags":
                    body = {"models": [{"name": m} for m in state["pulled"]]}
                elif self.path == "/api/ps":
                    body = {"models": [{"name": m} for m in state["loaded"]]}
                else:
                    body = {}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                req_body = json.loads(self.rfile.read(length).decode("utf-8"))
                state["requests"].append((self.path, req_body))
                if self.path == "/api/pull":
                    m = req_body["model"]
                    if m not in state["pulled"]:
                        state["pulled"].append(m)
                    body = {"status": "success"}
                elif self.path == "/api/generate":
                    m = req_body.get("model", "qwen3:0.6b")
                    if req_body.get("keep_alive") == 0:
                        if m in state["loaded"]:
                            state["loaded"].remove(m)
                        body = {"done": True}
                    else:
                        if m not in state["loaded"]:
                            state["loaded"].append(m)
                        body = {"response": "Loaded contextual reply."}
                else:
                    body = {}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        server = HTTPServer(("127.0.0.1", 0), OllamaHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        self.addCleanup(server.server_close)

        mgr = OllamaManager(self.tmpdir, endpoint=f"http://127.0.0.1:{port}")
        with patch.object(main, "ollama_manager", mgr):
            self.plugin.config["ai_slm_endpoint"] = ""
            loaded = asyncio.run(self.plugin.start_and_load_ollama("qwen3:0.6b"))
            self.assertTrue(loaded["success"])
            self.assertIn("qwen3:0.6b", loaded["loaded_models"])
            self.assertEqual(self.plugin.config["ai_slm_endpoint"], f"http://127.0.0.1:{port}/api/generate")

            # explain_grammar_ai uses auto-persisted local endpoint immediately
            explained = asyncio.run(self.plugin.explain_grammar_ai("帰っちゃった", "帰っちゃった"))
            self.assertTrue(explained["explained"])
            self.assertEqual(explained["source"], "slm")

            stopped = asyncio.run(self.plugin.stop_ollama())
            self.assertTrue(stopped["stopped"])
            self.assertEqual(stopped["loaded_models"], [])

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

    def test_ssl_context_fallback_and_https_ollama_download(self):
        from compression import zstd
        import io
        import tarfile
        import backend.local_ai as local_ai

        fake_ca = Path(self.tmpdir, "ca.pem")
        fake_ca.write_text("dummy", encoding="utf-8")

        with patch.dict(os.environ, {"SSL_CERT_FILE": "/nonexistent/ca.pem"}, clear=False), \
             patch.dict(sys.modules, {"certifi": None}), \
             patch.object(local_ai, "_SYSTEM_CA_BUNDLES", (str(fake_ca),)):
            self.assertEqual(find_ca_bundle(), str(fake_ca))

        ctx = build_ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)

        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tf:
            content = b"#!/bin/sh\necho ok\n"
            info = tarfile.TarInfo(name="bin/ollama")
            info.size = len(content)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(content))
        zst_buf = io.BytesIO()
        with zstd.open(zst_buf, "wb") as zf:
            zf.write(tar_buf.getvalue())
        zst_bytes = zst_buf.getvalue()

        seen_kwargs = {}

        def fake_urlopen(_req, **kwargs):
            seen_kwargs.update(kwargs)
            return io.BytesIO(zst_bytes)

        mgr = OllamaManager(Path(self.tmpdir, "settings"))
        with patch("backend.local_ai.urllib.request.urlopen", side_effect=fake_urlopen):
            res = mgr.install_runtime(
                arch="x86_64",
                download_url="https://github.com/ollama/ollama/releases/latest/download/ollama-linux-amd64.tar.zst",
            )
        self.assertTrue(res["installed"], msg=res)
        self.assertIsInstance(seen_kwargs.get("context"), ssl.SSLContext)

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


if __name__ == "__main__":
    unittest.main()
