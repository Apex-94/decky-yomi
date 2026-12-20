import os
import sys
import json
import asyncio
import logging
from logging.handlers import RotatingFileHandler
import time
import traceback
from pathlib import Path
from datetime import datetime
import shutil
import urllib.request
import hashlib
import gc

# Add plugin directory and vendored modules to path before importing submodules
PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
if PLUGIN_DIR not in sys.path:
    sys.path.insert(0, PLUGIN_DIR)
BACKEND_DIR = os.path.join(PLUGIN_DIR, "backend")
if os.path.exists(BACKEND_DIR) and BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)
PY_MODULES = os.path.join(PLUGIN_DIR, "py_modules")
if os.path.exists(PY_MODULES) and PY_MODULES not in sys.path:
    sys.path.insert(0, PY_MODULES)

from backend.japanese import JapaneseLookup, custom_dictionaries
from backend.local_ai import (
    LocalSlmExplainer,
    build_ssl_context,
    clamp_threads,
    load_secret_api_key,
    save_secret_api_key,
)
from backend.post_ocr import DakutenMicroCNN, KenLMJointReranker, apply_post_ocr_corrections
from backend.plugin_runtime import decky, traced
from backend.installer import InstallerMixin, _torch_requirement
from backend.screen_capture import ScreenCaptureMixin
from backend.ocr_regions import OcrRegionsMixin
from backend.ocr_reader import OcrReaderMixin
from backend.trackpad import TrackpadMixin
from backend.vocabulary import VocabularyMixin
from backend.dictionaries import DictionariesMixin, YOMITAN_MAX_ZIP_ENTRIES

try:
    from backend.controller_monitor import ControllerButtonMonitor
except ImportError:
    try:
        from controller_monitor import ControllerButtonMonitor
    except ImportError:
        ControllerButtonMonitor = None

# ─── Lazy-loaded heavy modules ─────────────────────────────────
manga_ocr_engine = None
meiki_ocr_engine = None
morphological_tagger = None
dictionary_engine = None
slm_explainer = None
last_manga_ocr_used = 0.0
manga_ocr_deferred = False
kenlm_reranker = None
dakuten_micro_cnn = None

GET_PIP_URL = "https://raw.githubusercontent.com/pypa/get-pip/8c427468071b5d15717839ffd76c53a96df8b703/public/get-pip.py"
GET_PIP_SHA256 = "356e0d0de21cdc348c3394084d90939b85e4246c4d14c76aee6ca4f46646ea98"


class Plugin(
    InstallerMixin,
    ScreenCaptureMixin,
    OcrRegionsMixin,
    OcrReaderMixin,
    TrackpadMixin,
    VocabularyMixin,
    DictionariesMixin,
):
    """Decky Yomi — Japanese Learning Plugin Backend"""

    # ─── State ───────────────────────────────────────────────────
    config: dict = {}
    config_path: str = ""
    vocab_db_path: str = ""
    data_dir: str = ""
    py_modules_dir: str = ""
    trackpad_task = None
    install_process = None
    install_state: dict = {
        "status": "idle",
        "component": None,
        "current_step": "",
        "percent": 0,
        "logs": [],
        "error": None,
    }

    # ════════════════════════════════════════════════════════════
    #  LIFECYCLE
    # ════════════════════════════════════════════════════════════

    def _diagnostic(self, event, operation, request="", **fields):
        logger = getattr(self, "diagnostic_logger", None)
        if logger:
            logger.info(json.dumps({"time": datetime.now().astimezone().isoformat(), "pid": os.getpid(), "event": event, "operation": operation, "request": request, **fields}, ensure_ascii=False))

    async def log_frontend(self, lines: list):
        for line in lines[:25]:
            self._diagnostic("frontend", "browser", message=str(line)[:6000])

    @traced
    async def _main(self):
        """Initialize plugin backend."""
        decky.logger.info("Decky Yomi: Initializing...")

        # Set up paths — DECKY_PLUGIN_SETTINGS_DIR persists across updates
        self.data_dir = decky.DECKY_PLUGIN_SETTINGS_DIR
        os.makedirs(self.data_dir, exist_ok=True)
        self.diagnostic_logger = logging.getLogger("decky_yomi.diagnostics")
        self.diagnostic_logger.setLevel(logging.INFO)
        self.diagnostic_logger.propagate = False
        for handler in self.diagnostic_logger.handlers[:]:
            handler.close()
            self.diagnostic_logger.removeHandler(handler)
        handler = RotatingFileHandler(os.path.join(self.data_dir, "diagnostics.jsonl"), maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        self.diagnostic_logger.addHandler(handler)
        self._diagnostic("startup", "backend", version="2.3", python=sys.version)

        self.config_path = os.path.join(self.data_dir, "config.json")
        self.vocab_db_path = os.path.join(self.data_dir, "vocab.db")
        self.py_modules_dir = os.path.join(self.data_dir, "py_modules")
        os.makedirs(self.py_modules_dir, exist_ok=True)

        if self.py_modules_dir not in sys.path:
            sys.path.insert(0, self.py_modules_dir)

        # Load config
        self._load_config()

        # Initialize vocabulary database
        self._init_vocab_db()

        # Lazy-load OCR and dictionary engines in background
        asyncio.get_event_loop().create_task(self._init_engines())

        # Start controller button monitor for low-level shortcut detection (L4/R4/etc.)
        if ControllerButtonMonitor:
            self.controller_monitor = ControllerButtonMonitor(logger=decky.logger)
            started = self.controller_monitor.start()
            decky.logger.info(f"Decky Yomi: Controller button monitor started={started}")
        else:
            decky.logger.warning("Decky Yomi: ControllerButtonMonitor class not available")

        decky.logger.info("Decky Yomi: Backend ready!")

    @traced
    async def _unload(self):
        """Clean up on plugin unload."""
        decky.logger.info("Decky Yomi: Unloading...")
        if getattr(self, "controller_monitor", None):
            self.controller_monitor.stop()
        proc = getattr(self, "engine_process", None)
        if proc and proc.returncode is None:
            proc.kill()
            await proc.wait()
        if self.trackpad_task and not self.trackpad_task.done():
            self.trackpad_task.cancel()
        if self.install_process:
            try:
                self.install_process.terminate()
            except Exception:
                pass

    # ════════════════════════════════════════════════════════════
    #  ENGINE INITIALIZATION
    # ════════════════════════════════════════════════════════════

    @staticmethod
    def _empty_engine_status() -> dict:
        return {
            "ocr": False,
            "meikiocr": False,
            "manga_ocr": False,
            "segmentation": False,
            "dictionary": False,
        }

    def _clear_worker_state(self, proc=None):
        """Clear worker process handle and engine readiness when a worker exits or fails."""
        current = getattr(self, "engine_process", None)
        if proc is None or current is proc:
            self.engine_process = None
            self.worker_status = self._empty_engine_status()
            self.engines_loading = False
            self.loading_component = None

    async def _send_worker_request(self, proc, method, *args):
        proc.stdin.write((json.dumps({"method": method, "args": args, "config": self.config}) + "\n").encode())
        await proc.stdin.drain()
        line = await asyncio.wait_for(proc.stdout.readline(), 600)
        if not line:
            raise RuntimeError("Engine worker stopped; see diagnostics for details")
        response = json.loads(line)
        if response.get("error"):
            raise RuntimeError(response["error"])
        return response["result"]

    async def _worker_call(self, method, *args):
        if not hasattr(self, "worker_lock"):
            self.worker_lock = asyncio.Lock()
        async with self.worker_lock:
            proc = getattr(self, "engine_process", None)
            if proc is None or proc.returncode is not None:
                self._clear_worker_state()
                python, env = self._installer_runtime()
                env["HF_HOME"] = os.path.join(self.data_dir, "models")
                proc = await asyncio.create_subprocess_exec(
                    python, "-I", os.path.join(PLUGIN_DIR, "backend", "engine_worker.py"),
                    PLUGIN_DIR, self.data_dir, env=env,
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, limit=4 * 1024 * 1024,
                )
                self.engine_process = proc
                self.worker_log_task = asyncio.create_task(self._worker_logs(proc))
                try:
                    if method != "_init_engines":
                        self.engines_loading = True
                        self.loading_component = "ocr"
                        try:
                            self.worker_status = dict(await self._send_worker_request(proc, "_init_engines"))
                        finally:
                            self.engines_loading = False
                            self.loading_component = None
                except BaseException:
                    if proc.returncode is None:
                        proc.kill()
                    await proc.wait()
                    self._clear_worker_state(proc)
                    raise
            try:
                if method == "_init_engines":
                    self.engines_loading = True
                    self.loading_component = "ocr"
                try:
                    result = await self._send_worker_request(proc, method, *args)
                finally:
                    if method == "_init_engines":
                        self.engines_loading = False
                        self.loading_component = None
                if method == "_init_engines":
                    self.worker_status = dict(result)
                return result
            except BaseException:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
                self._clear_worker_state(proc)
                raise

    async def _worker_logs(self, proc):
        try:
            while line := await proc.stderr.readline():
                text = line.decode(errors="replace")[:6000]
                if "Loading meikiocr" in text or "Loading manga-ocr" in text:
                    self.loading_component = "ocr"
                elif "Loading MeCab" in text:
                    self.loading_component = "segmentation"
                elif "Loading JMDict" in text:
                    self.loading_component = "dictionary"
                self._diagnostic("engine.worker", "stderr", message=text)
        finally:
            try:
                await proc.wait()
            except Exception:
                pass
            self._clear_worker_state(proc)

    @traced
    async def _init_engines(self):
        """Initialize OCR, morphological analyzer, and dictionary."""
        if getattr(sys, "frozen", False):
            if not hasattr(self, "worker_lock"):
                self.worker_lock = asyncio.Lock()
            async with self.worker_lock:
                proc = getattr(self, "engine_process", None)
                if proc is not None and proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                self._clear_worker_state()
            self.worker_status = await self._worker_call("_init_engines")
            return
        global manga_ocr_engine, meiki_ocr_engine, morphological_tagger, dictionary_engine
        global manga_ocr_deferred, last_manga_ocr_used

        threads = clamp_threads(self.config.get("ai_cpu_threads", 2))
        os.environ["OMP_NUM_THREADS"] = str(threads)

        # --- OCR Engine 1: MeikiOCR (Fast Game/VN ONNX) ---
        try:
            self.engines_loading = True
            self.loading_component = "ocr"
            decky.logger.info("Decky Yomi: Loading meikiocr...")
            self._diagnostic("engine.begin", "meikiocr")
            from meikiocr import MeikiOCR
            meiki_ocr_engine = MeikiOCR(provider="CPUExecutionProvider")
            decky.logger.info("Decky Yomi: meikiocr loaded")
        except ImportError:
            decky.logger.info("meikiocr not installed — using manga-ocr")
        except Exception as e:
            decky.logger.error(traceback.format_exc())
            decky.logger.error(f"Failed to load meikiocr engine: {e}")

        # --- OCR Engine 2: manga-ocr (Lazy-loaded unless selected or MeikiOCR unavailable) ---
        preferred_ocr = self.config.get("ocr_engine", "meikiocr")
        if preferred_ocr == "manga_ocr" or meiki_ocr_engine is None:
            manga_ocr_deferred = False
            self._load_manga_ocr_sync(threads=threads)
        else:
            manga_ocr_deferred = self._is_module_available("manga_ocr")
            decky.logger.info(
                f"Decky Yomi: manga-ocr deferred (lazy-load={manga_ocr_deferred}) to conserve RAM"
            )

        # --- Morphological Analyzer (fugashi / MeCab) ---
        try:
            self.loading_component = "segmentation"
            decky.logger.info("Decky Yomi: Loading MeCab/fugashi...")
            self._diagnostic("engine.begin", "tokenizer")
            from fugashi import Tagger
            morphological_tagger = Tagger()
            decky.logger.info("Decky Yomi: MeCab/fugashi loaded")
        except ImportError:
            decky.logger.error(traceback.format_exc())
            decky.logger.warning("fugashi not available — word segmentation disabled")
        except Exception as e:
            decky.logger.error(traceback.format_exc())
            decky.logger.error(f"Failed to load MeCab: {e}")

        # --- Dictionary (jamdict → JMDict + KANJIDIC2) ---
        try:
            self.loading_component = "dictionary"
            decky.logger.info("Decky Yomi: Loading JMDict/KANJIDIC2...")
            self._diagnostic("engine.begin", "dictionary")
            from jamdict import Jamdict
            dictionary_engine = Jamdict()
            decky.logger.info("Decky Yomi: JMDict/KANJIDIC2 loaded")
        except ImportError:
            decky.logger.error(traceback.format_exc())
            decky.logger.warning("jamdict not available — dictionary disabled")
        except Exception as e:
            decky.logger.error(traceback.format_exc())
            decky.logger.error(f"Failed to load dictionary: {e}")
        finally:
            self.engines_loading = False
            self.loading_component = None

    def _load_manga_ocr_sync(self, threads: int | None = None):
        """Synchronously load MangaOcr with bounded CPU threads."""
        global manga_ocr_engine, manga_ocr_deferred, last_manga_ocr_used
        if manga_ocr_engine is not None:
            last_manga_ocr_used = time.monotonic()
            return manga_ocr_engine
        try:
            self.loading_component = "ocr"
            decky.logger.info("Decky Yomi: Loading manga-ocr...")
            self._diagnostic("engine.begin", "ocr")
            try:
                import torch
                torch.set_num_threads(threads or clamp_threads(self.config.get("ai_cpu_threads", 2)))
            except Exception:
                pass
            from manga_ocr import MangaOcr
            manga_ocr_engine = MangaOcr(force_cpu=True)
            manga_ocr_deferred = False
            last_manga_ocr_used = time.monotonic()
            decky.logger.info("Decky Yomi: manga-ocr loaded")
        except ImportError:
            decky.logger.error(traceback.format_exc())
            decky.logger.warning(
                "manga-ocr not available — OCR will be disabled. "
                "Run backend/install_deps.sh to install."
            )
        except Exception as e:
            decky.logger.error(traceback.format_exc())
            decky.logger.error(f"Failed to load OCR engine: {e}")
        finally:
            if not getattr(self, "engines_loading", False) and getattr(self, "loading_component", None) == "ocr":
                self.loading_component = None
        return manga_ocr_engine

    def _maybe_unload_idle_ai(self):
        """Release optional heavy models after idle timeout to save Steam Deck unified RAM."""
        global manga_ocr_engine, manga_ocr_deferred
        idle_s = float(self.config.get("ai_idle_unload_seconds", 120) or 0)
        if idle_s <= 0:
            return
        now = time.monotonic()
        if (
            manga_ocr_engine is not None
            and self.config.get("ocr_engine", "meikiocr") != "manga_ocr"
            and last_manga_ocr_used > 0
            and (now - last_manga_ocr_used) >= idle_s
        ):
            manga_ocr_engine = None
            manga_ocr_deferred = True
            decky.logger.info("Decky Yomi: Unloaded idle manga-ocr engine to free RAM")
            gc.collect()

    @traced
    async def unload_ai_models(self) -> dict:
        """Explicitly free optional heavy models (lazy MangaOcr & cached post-OCR models)."""
        global manga_ocr_engine, manga_ocr_deferred, kenlm_reranker, dakuten_micro_cnn
        if getattr(sys, "frozen", False):
            return await self._worker_call("unload_ai_models")
        if manga_ocr_engine is not None and self.config.get("ocr_engine", "meikiocr") != "manga_ocr":
            manga_ocr_engine = None
            manga_ocr_deferred = self._is_module_available("manga_ocr")
        if kenlm_reranker is not None:
            if getattr(kenlm_reranker, "_ngram_lm", None) is not None:
                kenlm_reranker._ngram_lm.close()
            kenlm_reranker = None
        dakuten_micro_cnn = None
        gc.collect()
        return {"unloaded": True}

    @traced
    async def get_engine_status(self) -> dict:
        """Return which engines are currently loaded."""
        loading = bool(getattr(self, "engines_loading", False))
        loading_component = getattr(self, "loading_component", None) if loading else None
        if getattr(sys, "frozen", False):
            proc = getattr(self, "engine_process", None)
            if proc is None or proc.returncode is not None:
                self._clear_worker_state(proc)
                return {**self._empty_engine_status(), "loading": loading, "loading_component": loading_component}
            return {**getattr(self, "worker_status", self._empty_engine_status()), "loading": loading, "loading_component": loading_component}
        return {
            "ocr": (meiki_ocr_engine is not None) or (manga_ocr_engine is not None),
            "meikiocr": meiki_ocr_engine is not None,
            "manga_ocr": manga_ocr_engine is not None,
            "manga_ocr_deferred": bool(manga_ocr_deferred),
            "segmentation": morphological_tagger is not None,
            "dictionary": dictionary_engine is not None,
            "loading": loading,
            "loading_component": loading_component,
        }


    @property
    def _meiki_ocr_engine(self):
        return meiki_ocr_engine

    @property
    def _manga_ocr_engine(self):
        return manga_ocr_engine

    @property
    def _manga_ocr_deferred(self):
        return manga_ocr_deferred

    def _mark_manga_used(self):
        global last_manga_ocr_used
        last_manga_ocr_used = time.monotonic()

    @staticmethod
    def _download_get_pip(dest_path: str):
        with urllib.request.urlopen(GET_PIP_URL, timeout=60, context=build_ssl_context()) as resp:
            data = resp.read()
        digest = hashlib.sha256(data).hexdigest()
        if digest != GET_PIP_SHA256:
            raise ValueError(
                f"get-pip.py SHA-256 verification failed: expected {GET_PIP_SHA256}, got {digest}"
            )
        with open(dest_path, "wb") as f:
            f.write(data)

    # ════════════════════════════════════════════════════════════
    #  MORPHOLOGICAL ANALYSIS
    # ════════════════════════════════════════════════════════════

    @traced
    async def segment_text(self, text: str) -> list:
        """
        Segment Japanese text into morphemes.
        Returns list of dicts: {surface, reading, lemma, pos}
        """
        if getattr(sys, "frozen", False):
            return await self._worker_call("segment_text", text)
        if morphological_tagger is None:
            # Fallback: return the whole string as one "word"
            return [{"surface": text, "reading": "", "lemma": text, "pos": "unknown"}]

        words = []
        cursor = 0
        for word in morphological_tagger(text):
            start = text.index(word.surface, cursor)
            cursor = start + len(word.surface)
            entry = {
                "surface": word.surface,
                "start": start, "end": cursor,
                "pos": str(word.pos) if word.pos else "unknown",
                "reading": "",
                "lemma": word.surface,
            }
            feat = word.feature
            if hasattr(feat, "kana") and feat.kana:
                entry["reading"] = feat.kana
            elif hasattr(feat, "pron") and feat.pron:
                entry["reading"] = feat.pron
            if hasattr(feat, "lemma") and feat.lemma:
                entry["lemma"] = feat.lemma
            entry["base"] = getattr(feat, "orthBase", None) or word.surface
            entry["base_reading"] = getattr(feat, "kanaBase", None) or entry["reading"]
            words.append(entry)

        return words

    # ════════════════════════════════════════════════════════════
    #  DICTIONARY LOOKUP
    # ════════════════════════════════════════════════════════════

    @traced
    async def lookup_word(self, word: str) -> dict:
        """Look up a word in JMDict + KANJIDIC2 and imported custom dictionaries."""
        if getattr(sys, "frozen", False):
            return await self._worker_call("lookup_word", word)
        with custom_dictionaries(Path(self.data_dir, "custom_dicts.db")) as custom_lookup:
            engine = JapaneseLookup(dictionary_engine, custom_lookup, self.config)
            return engine.lookup({"surface": word, "lemma": word, "reading": "", "pos": "unknown"})

    # ════════════════════════════════════════════════════════════
    #  FULL PIPELINE: CAPTURE → OCR → SEGMENT → LOOKUP
    # ════════════════════════════════════════════════════════════

    @traced
    async def capture_and_analyze(self, region: dict = None, app_id: str = "") -> dict:
        """
        The main entry point called from the frontend.
        Captures screen → OCR → segments → looks up every word.
        """
        auto = region is None and self.config.get("ocr_mode") == "auto"
        cache = self._get_roi_cache() if auto and app_id and self.config.get("enable_roi_cache") else None
        cached = cache.get_roi(app_id) if cache else None
        if region is None:
            region = self.get_configured_region()
        # Retry an empty cached crop once on the full screen. Manual crops are independent.
        for crop in ([cached, region] if cached else [region]):
            image_path = await self._capture_stable_frame(crop)
            if image_path.startswith("ERROR"):
                return {"error": image_path}
            try:
                using_cache = cached is not None and crop is cached
                result, boxes, width, height = await self._analyze_frame(image_path, auto and not using_cache)
                if using_cache and not result.get("raw_text") and not result.get("error", "").startswith("ERROR"):
                    cache.reset_automatic_roi(app_id)
                    continue
                if cache and not using_cache and boxes:
                    cache.update_from_capture(app_id, boxes, width, height)
                published = self._publish_latest_capture(image_path)
                if "image_path" in result:
                    result["image_path"] = published
                self.latest_result = result
                return result
            finally:
                self._cleanup_file(image_path)

    async def _analyze_frame(self, image_path: str, with_layout: bool):
        """Keep full OCR evidence in the worker. Only compact geometry crosses the pipe."""
        if getattr(sys, "frozen", False):
            return await self._worker_call("_analyze_frame", image_path, with_layout)
        text, details = await self._read_frame(image_path, with_layout)
        if text.startswith("ERROR"):
            return {"error": text}, [], 0, 0
        result = await self.analyze_text(text, image_path, details.get("chars"))
        if details.get("speaker"):
            result["ocr_speaker"] = details["speaker"]
        boxes = []
        if with_layout:
            for line in details.get("results", []):
                bounds = self._result_box_bounds(line)
                if bounds:
                    boxes.append({"text": line.get("text", ""), "bbox": list(map(int, bounds))})
        return result, boxes, details.get("img_w", 0), details.get("img_h", 0)

    async def get_hidraw_button_state(self) -> dict:
        """Return currently pressed controller buttons (including L4/R4/L5/R5)."""
        if getattr(self, "controller_monitor", None) and self.controller_monitor.running:
            buttons = list(self.controller_monitor.get_pressed_buttons())
            return {"success": True, "buttons": buttons}
        return {"success": False, "buttons": []}

    @traced
    async def get_latest_result(self) -> dict:
        """Return the most recent analysis result."""
        return getattr(self, "latest_result", None) or {"raw_text": "", "words": []}

    @traced
    async def analyze_text(self, raw_text: str, image_path: str = "", chars=None, correct_ocr: bool = True) -> dict:
        raw_text = raw_text.strip()
        if not raw_text:
            return {"error": "No text detected. Try a smaller region or enter text manually."}
        if getattr(sys, "frozen", False):
            return await self._worker_call("analyze_text", raw_text, image_path, None, correct_ocr)

        ocr_fixes = []
        soft_hints = []
        if correct_ocr and (self.config.get("enable_mecab_dakuten_fix", True) or self.config.get("enable_kenlm_rerank", False)):
            global kenlm_reranker, dakuten_micro_cnn
            klm_path = self._resolve_model_asset("kenlm_model_path", ("ja_dialogue.klm", "ja_dialogue_lm.db"))
            if self.config.get("enable_kenlm_rerank", False) and klm_path:
                if kenlm_reranker is None or kenlm_reranker.model_path != klm_path:
                    kenlm_reranker = KenLMJointReranker(model_path=klm_path, tagger=morphological_tagger)
            cnn_path = self._resolve_model_asset("dakuten_cnn_model_path", ("dakuten_cnn.onnx", "dakuten_cnn.npz"))
            if self.config.get("enable_dakuten_cnn", False) and cnn_path:
                if dakuten_micro_cnn is None or dakuten_micro_cnn.onnx_path != cnn_path:
                    dakuten_micro_cnn = DakutenMicroCNN(onnx_path=cnn_path)
            bgr_img = None
            if (
                self.config.get("enable_dakuten_cnn", False)
                and dakuten_micro_cnn is not None
                and dakuten_micro_cnn.available
                and image_path
                and os.path.exists(image_path)
            ):
                try:
                    import numpy as np
                    from PIL import Image
                    with Image.open(image_path) as im:
                        bgr_img = np.array(im.convert("RGB"))[:, :, ::-1].copy()
                except Exception:
                    bgr_img = None
            dict_exists = None
            if dictionary_engine is not None:
                def _dict_exists(term: str) -> bool:
                    try:
                        return bool(dictionary_engine.lookup(term, lookup_chars=False, lookup_ne=False).entries)
                    except Exception:
                        return False
                dict_exists = _dict_exists
            post = apply_post_ocr_corrections(
                raw_text,
                tagger=morphological_tagger,
                chars=chars,
                bgr_image=bgr_img,
                dictionary_exists=dict_exists,
                kenlm_reranker=kenlm_reranker if self.config.get("enable_kenlm_rerank", False) else None,
                dakuten_cnn=dakuten_micro_cnn if self.config.get("enable_dakuten_cnn", False) else None,
                enable_mecab_fix=bool(self.config.get("enable_mecab_dakuten_fix", True)),
                enable_soft_hints=bool(self.config.get("enable_soft_hints", True)),
            )
            raw_text = post["text"]
            ocr_fixes = post["applied_fixes"]
            soft_hints = post["soft_hints"]

        words = (await self.segment_text(raw_text) if self.config.get("auto_segment", True)
                 else [{"surface": raw_text, "reading": "", "lemma": raw_text, "pos": "unknown"}])

        with custom_dictionaries(Path(self.data_dir, "custom_dicts.db")) as custom_lookup:
            engine = JapaneseLookup(dictionary_engine, custom_lookup, self.config)
            results = engine.analyze(words, self.config.get("skip_particles", True))

        self._maybe_unload_idle_ai()

        history = getattr(self, "dialogue_history", None)
        if history is None:
            history = []
            self.dialogue_history = history
        if not history or history[-1] != raw_text:
            history.append(raw_text)
            if len(history) > 5:
                del history[:-5]

        payload = {
            "raw_text": raw_text,
            "words": results,
            "image_path": image_path,
            "timestamp": datetime.now().isoformat(),
        }
        if ocr_fixes:
            payload["ocr_fixes"] = ocr_fixes
        if soft_hints:
            payload["soft_hints"] = soft_hints
        return payload

    @traced
    async def get_ai_status(self) -> dict:
        """Return availability and resident state of optional AI helpers."""
        if getattr(sys, "frozen", False):
            return await self._worker_call("get_ai_status")
        return {
            "manga_ocr_loaded": manga_ocr_engine is not None,
            "manga_ocr_deferred": bool(manga_ocr_deferred),
            "slm_endpoint": self.config.get("ai_slm_endpoint", ""),
            "slm_model": self.config.get("ai_slm_model", ""),
        }

    @traced
    async def explain_grammar_ai(
        self,
        sentence: str,
        surface: str,
        reading: str = "",
        headword: str = "",
        glosses: list | None = None,
        grammar: dict | None = None,
        mode: str = "word",
    ) -> dict:
        """Explain grammar & nuance in context via configured AI endpoint or deterministic notes."""
        global slm_explainer
        if slm_explainer is None:
            slm_explainer = LocalSlmExplainer()
        endpoint = self.config.get("ai_slm_endpoint", "")
        history = [h for h in getattr(self, "dialogue_history", []) if h != sentence][-4:]
        try:
            return await asyncio.to_thread(
                slm_explainer.explain,
                sentence,
                surface,
                reading,
                headword,
                glosses or [],
                grammar,
                endpoint,
                self.config.get("ai_slm_model", ""),
                25.0 if mode == "sentence" else 12.0,
                self._get_api_key(),
                history,
                mode,
            )
        except ValueError as e:
            return {"explained": False, "text": "", "source": "error", "error": str(e)}

    @traced
    async def list_ai_models(self, endpoint: str = "") -> dict:
        """Fetch available model IDs from the configured AI endpoint."""
        global slm_explainer
        if slm_explainer is None:
            slm_explainer = LocalSlmExplainer()
        target_endpoint = (endpoint or self.config.get("ai_slm_endpoint", "")).strip()
        return await asyncio.to_thread(
            slm_explainer.list_models,
            target_endpoint,
            self._get_api_key(),
        )

    # ════════════════════════════════════════════════════════════
    #  SETTINGS
    # ════════════════════════════════════════════════════════════

    def _secret_dir(self) -> str:
        return getattr(self, "data_dir", "") or os.path.dirname(getattr(self, "config_path", "") or "")

    def _get_api_key(self) -> str:
        return load_secret_api_key(self._secret_dir())

    def _load_config(self):
        """Load settings from config.json, migrating any plaintext API key to 0600 secrets.json."""
        defaults_path = os.path.join(PLUGIN_DIR, "defaults", "config.json")
        defaults = {}
        if os.path.exists(defaults_path):
            with open(defaults_path, "r") as f:
                defaults = json.load(f)

        migrated = False
        if os.path.exists(self.config_path):
            try:
                with open(self.config_path, "r") as f:
                    saved = json.load(f)
                legacy_key = str(saved.pop("ai_slm_api_key", "") or "").strip()
                if legacy_key:
                    save_secret_api_key(self._secret_dir(), legacy_key)
                    migrated = True
                elif "ai_slm_api_key" in defaults:
                    migrated = True
                defaults.update(saved)
            except Exception as e:
                decky.logger.error(f"Failed to load config: {e}")

        defaults.pop("ai_slm_api_key", None)
        self.config = defaults
        if migrated:
            try:
                with open(self.config_path, "w") as f:
                    json.dump(self.config, f, indent=2)
            except Exception as e:
                decky.logger.warning(f"Failed to strip legacy key from config.json: {e}")
        decky.logger.info(f"Config loaded: {len(self.config)} keys")

    @traced
    async def get_settings(self) -> dict:
        """Return current settings without exposing stored API secrets."""
        return {**self.config, "ai_slm_api_key_set": bool(self._get_api_key())}

    @traced
    async def update_settings(self, settings: dict) -> dict:
        """Update and persist settings, storing any API key in 0600 secrets.json."""
        cleaned = dict(settings)
        if "ai_slm_api_key" in cleaned:
            save_secret_api_key(self._secret_dir(), str(cleaned.pop("ai_slm_api_key") or ""))
        cleaned.pop("ai_slm_api_key_set", None)
        self.config.update(cleaned)
        try:
            with open(self.config_path, "w") as f:
                json.dump(self.config, f, indent=2)
        except Exception as e:
            decky.logger.error(f"Failed to save config: {e}")
            raise
        return {**self.config, "ai_slm_api_key_set": bool(self._get_api_key())}
