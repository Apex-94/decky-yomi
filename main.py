"""Decky Yomi — Japanese Learning Plugin Backend."""
import asyncio
from datetime import datetime
import functools
import gc
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback
from typing import Optional
import urllib.request
import uuid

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

from backend import capture as _capture
from backend import installer as _installer
from backend import ocr_pipeline as _ocr_pipeline
from backend import trackpad as _trackpad
from backend import vocab_store as _vocab_store
from backend import yomitan_import as _yomitan
from backend.installer import COMPONENTS, GET_PIP_SHA256, GET_PIP_URL, TORCH_CPU_WHEELS  # noqa: F401
from backend.yomitan_import import (  # noqa: F401
    PIXIV_YOMITAN_RELEASE_API,
    YOMITAN_MAX_ARCHIVE_BYTES,
    YOMITAN_MAX_ENTRY_BYTES,
    YOMITAN_MAX_FIELD_CHARS,
    YOMITAN_MAX_GLOSSARY_CHARS,
    YOMITAN_MAX_INDEX_BYTES,
    YOMITAN_MAX_TERMS,
    YOMITAN_MAX_TOTAL_BYTES,
    YOMITAN_MAX_ZIP_ENTRIES,
)
from backend.japanese import JapaneseLookup, custom_dictionaries
from backend.local_ai import (
    LocalSlmExplainer,
    clamp_threads,
    load_secret_api_key,
    save_secret_api_key,
    select_dialogue_region,
)
from backend.post_ocr import DakutenMicroCNN, DialogueROICache, KenLMJointReranker, apply_post_ocr_corrections

try:
    from backend.controller_monitor import ControllerButtonMonitor
except ImportError:
    try:
        from controller_monitor import ControllerButtonMonitor
    except ImportError:
        ControllerButtonMonitor = None

try:
    import decky  # type: ignore
except ImportError:
    class MockDeckyLogger:
        @staticmethod
        def info(msg): print(f"[DeckyYomi:INFO] {msg}")
        @staticmethod
        def warning(msg): print(f"[DeckyYomi:WARN] {msg}")
        @staticmethod
        def error(msg): print(f"[DeckyYomi:ERR] {msg}")

    class MockDecky:
        DECKY_PLUGIN_SETTINGS_DIR = os.path.join(PLUGIN_DIR, ".test_data")
        DECKY_PLUGIN_DIR = PLUGIN_DIR
        logger = MockDeckyLogger()

    decky = MockDecky()  # type: ignore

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


def _normalize_arch(machine=None):
    return _installer.normalize_arch(machine)


def _torch_requirement(machine=None, py_version=None):
    return _installer.torch_requirement(machine, py_version)


def _sanitize_tsv_cell(value) -> str:
    return _vocab_store.sanitize_tsv_cell(value)


def _read_zip_entry_limited(zf, info, max_bytes: int) -> bytes:
    return _yomitan.read_zip_entry_limited(zf, info, max_bytes)


def traced(method):
    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        request = uuid.uuid4().hex[:8]
        started = time.monotonic()
        self._diagnostic("start", method.__name__, request)
        try:
            result = await method(self, *args, **kwargs)
            status = "error_response" if isinstance(result, dict) and result.get("error") else "end"
            err_msg = str(result.get("error", ""))[:2000] if isinstance(result, dict) else ""
            self._diagnostic(
                status,
                method.__name__,
                request,
                elapsed_ms=round((time.monotonic() - started) * 1000),
                error=err_msg,
            )
            return result
        except BaseException:
            self._diagnostic("exception", method.__name__, request, traceback=traceback.format_exc()[-6000:])
            raise
    return wrapper


class Plugin:
    """Decky Yomi — Japanese Learning Plugin Backend"""

    def __init__(self):
        self.config: dict = {}
        self.config_path: str = ""
        self.vocab_db_path: str = ""
        self.data_dir: str = ""
        self.py_modules_dir: str = ""
        self.trackpad_task = None
        self.install_process = None
        self.install_state: dict = {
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
            payload = {
                "time": datetime.now().astimezone().isoformat(),
                "pid": os.getpid(),
                "event": event,
                "operation": operation,
                "request": request,
                **fields,
            }
            logger.info(json.dumps(payload, ensure_ascii=False))

    async def log_frontend(self, lines: list):
        for line in lines[:25]:
            self._diagnostic("frontend", "browser", message=str(line)[:6000])

    @traced
    async def _main(self):
        """Initialize plugin backend."""
        decky.logger.info("Decky Yomi: Initializing...")

        self.data_dir = decky.DECKY_PLUGIN_SETTINGS_DIR
        os.makedirs(self.data_dir, exist_ok=True)
        self.diagnostic_logger = logging.getLogger("decky_yomi.diagnostics")
        self.diagnostic_logger.setLevel(logging.INFO)
        self.diagnostic_logger.propagate = False
        for handler in self.diagnostic_logger.handlers[:]:
            handler.close()
            self.diagnostic_logger.removeHandler(handler)
        handler = RotatingFileHandler(
            os.path.join(self.data_dir, "diagnostics.jsonl"),
            maxBytes=2_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        self.diagnostic_logger.addHandler(handler)
        self._diagnostic("startup", "backend", version="2.3", python=sys.version)

        self.config_path = os.path.join(self.data_dir, "config.json")
        self.vocab_db_path = os.path.join(self.data_dir, "vocab.db")
        self.py_modules_dir = os.path.join(self.data_dir, "py_modules")
        os.makedirs(self.py_modules_dir, exist_ok=True)

        if self.py_modules_dir not in sys.path:
            sys.path.insert(0, self.py_modules_dir)

        self._load_config()
        self._init_vocab_db()
        asyncio.get_running_loop().create_task(self._init_engines())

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
    #  ENGINE INITIALIZATION & WORKER BRIDGE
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
        global manga_ocr_deferred

        threads = clamp_threads(self.config.get("ai_cpu_threads", 2))
        os.environ["OMP_NUM_THREADS"] = str(threads)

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

        preferred_ocr = self.config.get("ocr_engine", "meikiocr")
        if preferred_ocr == "manga_ocr" or meiki_ocr_engine is None:
            manga_ocr_deferred = False
            self._load_manga_ocr_sync(threads=threads)
        else:
            manga_ocr_deferred = self._is_module_available("manga_ocr")
            decky.logger.info(f"Decky Yomi: manga-ocr deferred (lazy-load={manga_ocr_deferred}) to conserve RAM")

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
                "manga-ocr not available — OCR will be disabled. Run backend/install_deps.sh to install."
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
        if (
            manga_ocr_engine is not None
            and self.config.get("ocr_engine", "meikiocr") != "manga_ocr"
            and last_manga_ocr_used > 0
            and (time.monotonic() - last_manga_ocr_used) >= idle_s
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
            return {
                **getattr(self, "worker_status", self._empty_engine_status()),
                "loading": loading,
                "loading_component": loading_component,
            }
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

    # ════════════════════════════════════════════════════════════
    #  IN-UI DOWNLOAD & DEPENDENCY INSTALLER
    # ════════════════════════════════════════════════════════════

    def _is_module_available(self, module_name: str) -> bool:
        return _installer.is_module_available(module_name)

    def _can_build_evdev(self) -> bool:
        return _installer.can_build_evdev()

    def _resolve_model_asset(self, config_key: str, candidates: tuple[str, ...]) -> str:
        return _installer.resolve_model_asset(self.data_dir, self.config, config_key, candidates)

    def _post_ocr_models_status(self) -> dict:
        return _installer.post_ocr_models_status(self.data_dir, self.config, module_available_fn=self._is_module_available)

    def _begin_install_state(self, component_id: str, step: str, logs: list[str]) -> None:
        self.install_state = {
            "status": "installing",
            "component": component_id,
            "current_step": step,
            "percent": 5,
            "logs": logs,
            "error": None,
        }

    @traced
    async def get_components_status(self) -> dict:
        """Return detailed status for all downloadable components."""
        components_list = []
        readiness = await self.get_engine_status()
        all_installed = True
        can_build_evdev = self._can_build_evdev()

        for c_id, c in COMPONENTS.items():
            installed = readiness.get(c_id, self._is_module_available(c["check_module"]))
            if not installed and (c_id != "input" or can_build_evdev):
                all_installed = False
            components_list.append({
                "id": c["id"],
                "name": c["name"],
                "desc": c["desc"],
                "installed": installed,
                "size": c["size"],
                "packages": c["packages"],
            })

        return {
            "components": components_list,
            "all_installed": all_installed,
            "post_ocr_models": self._post_ocr_models_status(),
            "install_dir": self.py_modules_dir,
            "installing": self.install_state["status"] == "installing",
            "install_progress": self.install_state,
        }

    @traced
    async def start_install(self, component_id: str = "all") -> dict:
        """Trigger package download & installation directly from the UI."""
        if self.install_state["status"] == "installing":
            return {"started": False, "error": "Installation already in progress"}

        post_status = self._post_ocr_models_status()
        if component_id == "post_ocr_models":
            if not post_status["can_build"]:
                return {
                    "started": False,
                    "error": "Install Tokenizer (MeCab) and Japanese OCR Engines first before building post-OCR models.",
                }
            self._begin_install_state(
                "post_ocr_models",
                "Preparing post-OCR model builder...",
                [f"Target: {os.path.join(self.data_dir, 'models')}"],
            )
            asyncio.create_task(self._run_post_ocr_build_task(force=bool(post_status["ready"])))
            return {"started": True, "component": "post_ocr_models"}

        selected_ids, packages, skipped_notes = [], [], []
        if component_id == "all":
            for c_id, c in COMPONENTS.items():
                if self._is_module_available(c["check_module"]):
                    continue
                if c_id == "input" and not self._can_build_evdev():
                    skipped_notes.append(
                        "Skipping optional 'input' (evdev): C compiler and /usr/include/linux/input.h are unavailable."
                    )
                    continue
                selected_ids.append(c_id)
                packages.extend(c["packages"])
            if not packages:
                if not post_status["ready"] and post_status["can_build"]:
                    self._begin_install_state(
                        "post_ocr_models",
                        "Building post-OCR dakuten models...",
                        [f"Target: {os.path.join(self.data_dir, 'models')}"],
                    )
                    asyncio.create_task(self._run_post_ocr_build_task(force=False))
                    return {"started": True, "component": "post_ocr_models"}
                return {"started": False, "error": "All components are already installed!"}
        elif component_id in COMPONENTS:
            if component_id == "input" and not self._can_build_evdev():
                return {
                    "started": False,
                    "error": "Cannot build evdev: install gcc and linux-libc-dev (/usr/include/linux/input.h). Preset capture works without it.",
                }
            selected_ids = [component_id]
            packages = COMPONENTS[component_id]["packages"]
        else:
            return {"started": False, "error": f"Unknown component: {component_id}"}

        self._begin_install_state(
            component_id,
            "Starting package download...",
            [f"Target: {self.py_modules_dir}", f"Packages: {', '.join(packages)}", *skipped_notes],
        )
        asyncio.create_task(self._run_install_task(packages, component_id, selected_ids))
        return {"started": True, "component": component_id}

    def _installer_runtime(self):
        return _installer.installer_runtime()

    async def _run_tracked_subprocess(self, cmd: list, env: dict, timeout: float):
        return await _installer.run_tracked_subprocess(self, cmd, env, timeout)

    async def _is_venv_ready(self, venv_python: str, env: dict) -> bool:
        if not os.path.isfile(venv_python):
            return False
        try:
            await self._verify_installer_runtime(venv_python, env)
            return True
        except Exception:
            return False

    @staticmethod
    def _download_get_pip(dest_path: str):
        _installer.download_get_pip(dest_path, expected_sha256=GET_PIP_SHA256, urlopen_fn=urllib.request.urlopen)

    @staticmethod
    def _parse_lockfile_blocks(lock_path: str) -> list:
        return _installer.parse_lockfile_blocks(lock_path)

    def _write_locked_requirements(self, selected_ids: list, dest_path: str) -> str:
        return _installer.write_locked_requirements(BACKEND_DIR, selected_ids, dest_path)

    @traced
    async def _prepare_installer_runtime(self):
        return await _installer.prepare_installer_runtime(self)

    @traced
    async def _verify_installer_runtime(self, python, env):
        return await _installer.verify_installer_runtime(self, python, env)

    @traced
    async def _run_install_task(self, packages: list, component_id: str, selected_ids: list | None = None):
        await _installer.run_pip_install_task(
            self, BACKEND_DIR, packages, component_id, selected_ids, logger=decky.logger
        )

    async def _run_post_ocr_build_subprocess(self, force: bool = False, base_pct: int = 10, max_pct: int = 96):
        return await _installer.run_post_ocr_build_subprocess(self, BACKEND_DIR, force=force, base_pct=base_pct, max_pct=max_pct)

    @traced
    async def _run_post_ocr_build_task(self, force: bool = False):
        await _installer.run_post_ocr_build_task(self, force=force, logger=decky.logger)

    @traced
    async def get_install_progress(self) -> dict:
        return self.install_state

    @traced
    async def cancel_install(self) -> dict:
        if self.install_process:
            try:
                self.install_process.terminate()
                self.install_state["status"] = "error"
                self.install_state["error"] = "Cancelled by user"
                self.install_state["current_step"] = "Download cancelled"
                return {"cancelled": True}
            except Exception as e:
                return {"cancelled": False, "error": str(e)}
        return {"cancelled": False, "error": "No installation running"}

    # ════════════════════════════════════════════════════════════
    #  SCREEN CAPTURE
    # ════════════════════════════════════════════════════════════

    def _get_x11_display(self) -> str:
        return _capture.get_x11_display()

    def _get_candidate_displays(self) -> list:
        return _capture.get_candidate_displays()

    def get_configured_region(self) -> Optional[dict]:
        return _capture.resolve_configured_region(self.config)

    def _crop_image(self, path: str, region: dict):
        _capture.crop_image(path, region, logger=decky.logger)

    def _session_cmd_and_env(self, cmd: list, display: str = None) -> tuple:
        return _capture.session_cmd_and_env(cmd, display=display, geteuid_fn=os.geteuid, which_fn=shutil.which)

    async def _capture_pipewire(self, output_path: str, region: dict = None) -> bool:
        return await _capture.run_pipewire_capture(
            output_path, region, cmd_env_fn=self._session_cmd_and_env, logger=decky.logger
        )

    @staticmethod
    def _cleanup_file(path: str):
        _capture.cleanup_file(path)

    def _publish_latest_capture(self, source_path: str) -> str:
        return _capture.publish_latest_capture(self.data_dir, source_path, logger=decky.logger)

    @traced
    async def capture_screen(self, region: dict = None) -> str:
        """Capture the screen (or a region) using PipeWire, ffmpeg, grim, or spectacle."""
        os.makedirs(self.data_dir, exist_ok=True)
        output_path = os.path.join(self.data_dir, f"capture-{uuid.uuid4().hex}.png")
        if region is None:
            region = self.get_configured_region()

        providers = (
            ("gst-launch-1.0", self._capture_pipewire, ""),
            ("ffmpeg", self._capture_ffmpeg, f"Screen captured via ffmpeg → {output_path}"),
            ("grim", self._capture_grim, f"Screen captured via grim → {output_path}"),
            ("spectacle", self._capture_spectacle, f"Screen captured via spectacle → {output_path}"),
        )
        for binary, fn, log_msg in providers:
            if shutil.which(binary):
                if await fn(output_path, region):
                    if log_msg:
                        decky.logger.info(log_msg)
                    return output_path
                self._cleanup_file(output_path)

        return (
            "ERROR: Capture failed: No working screenshot tool found. Checked GStreamer PipeWire, ffmpeg, grim, and spectacle. "
            "Please ensure gst-launch-1.0 or ffmpeg is present on SteamOS."
        )

    async def _capture_once(self, region: dict = None) -> str:
        return await self.capture_screen(region)

    @staticmethod
    def _frame_mad(path_a: str, path_b: str) -> float:
        return _capture.frame_mad(path_a, path_b)

    async def _capture_stable_frame(self, region: dict = None) -> str:
        """Capture and wait briefly for typewriter dialogue animation to settle if enabled."""
        first = await self._capture_once(region)
        if not self.config.get("stable_capture", False) or first.startswith("ERROR"):
            return first
        current = first
        for _ in range(2):
            await asyncio.sleep(0.09)
            nxt = await self._capture_once(region)
            if nxt.startswith("ERROR"):
                return current
            try:
                diff = self._frame_mad(current, nxt)
            except Exception:
                diff = 0.0
            self._cleanup_file(current)
            current = nxt
            if diff <= 1.2:
                break
        return current

    async def _capture_ffmpeg(self, output_path: str, region: dict = None) -> bool:
        return await _capture.run_ffmpeg_capture(
            output_path, region, candidate_displays=self._get_candidate_displays(),
            cmd_env_fn=self._session_cmd_and_env, logger=decky.logger,
        )

    async def _capture_grim(self, output_path: str, region: dict = None) -> bool:
        return await _capture.run_grim_capture(output_path, region, logger=decky.logger)

    async def _capture_spectacle(self, output_path: str, region: dict = None) -> bool:
        return await _capture.run_spectacle_capture(
            output_path, region, display=self._get_x11_display(),
            cmd_env_fn=self._session_cmd_and_env, logger=decky.logger,
        )

    # ════════════════════════════════════════════════════════════
    #  OCR PROCESSING
    # ════════════════════════════════════════════════════════════

    def _detect_text_boxes_2d(self, img):
        return _ocr_pipeline.detect_text_boxes_2d(img)

    def _split_ocr_regions(self, img):
        return _ocr_pipeline.split_ocr_regions(img, meiki_engine=meiki_ocr_engine)

    @staticmethod
    def _merge_ocr_chunks(chunks: list) -> str:
        return _ocr_pipeline.merge_ocr_chunks(chunks)

    @staticmethod
    def _has_japanese_chars(text: str) -> bool:
        return _ocr_pipeline.has_japanese_chars(text)

    @classmethod
    def _filter_background_noise(cls, results: list) -> list:
        return _ocr_pipeline.filter_background_noise(results)

    @staticmethod
    def _is_kana_only(text: str) -> bool:
        return _ocr_pipeline.is_kana_only(text)

    @classmethod
    def _filter_furigana_boxes(cls, results: list) -> list:
        return _ocr_pipeline.filter_furigana_boxes(results)

    @staticmethod
    def _order_vertical_boxes(results):
        return _ocr_pipeline.order_vertical_boxes(results)

    @staticmethod
    def _result_box_bounds(item: dict) -> list[int] | None:
        return _ocr_pipeline.box_bounds(item)

    def _run_meiki_detailed(self, image_path: str, with_layout: bool = False) -> dict:
        bgr = _ocr_pipeline.load_bgr_image(image_path)
        return _ocr_pipeline.run_meiki_on_bgr(meiki_ocr_engine, bgr, self.config, with_layout=with_layout)

    def _run_meiki_sync(self, image_path: str) -> str:
        return self._run_meiki_detailed(image_path)["text"]

    def _run_meiki_clahe_retry(self, image_path: str, with_layout: bool = False, bgr=None) -> Optional[dict]:
        try:
            target_bgr = bgr if bgr is not None else _ocr_pipeline.load_bgr_image(image_path)
            return _ocr_pipeline.run_meiki_clahe_retry_bgr(
                meiki_ocr_engine, target_bgr, self.config, with_layout=with_layout
            )
        except Exception as e:
            decky.logger.warning(f"CLAHE retry skipped: {e}")
            return None

    def _get_roi_cache(self) -> DialogueROICache:
        cache = getattr(self, "_roi_cache", None)
        if cache is None:
            cache = DialogueROICache(Path(self.data_dir, "roi_cache.json"))
            self._roi_cache = cache
        return cache

    async def get_cached_game_roi(self, app_id: str) -> Optional[dict]:
        return self._get_roi_cache().get_roi(app_id)

    async def reset_game_roi(self, app_id: str) -> dict:
        return {"reset": self._get_roi_cache().reset_roi(app_id)}

    def _should_log_ocr_text(self) -> bool:
        return bool(self.config.get("log_ocr_text", False)) or os.environ.get("DECKY_YOMI_LOG_OCR_TEXT") == "1"

    def _log_ocr_result(self, prefix: str, text: str, regions: int | None = None):
        meta = f"{len(text)} chars" if regions is None else f"{len(text)} chars, {regions} regions"
        if self._should_log_ocr_text():
            decky.logger.info(f"{prefix} ({meta}): {text[:80]}")
        else:
            decky.logger.info(f"{prefix} ({meta})")

    def _copy_to_clipboard(self, text: str) -> None:
        if self.config.get("auto_copy_clipboard", False) and text:
            try:
                subprocess.run(["wl-copy", text], check=False)
            except Exception:
                pass

    def _run_manga_ocr_sync(self, image_path: str, engine=None) -> tuple[str, int]:
        global last_manga_ocr_used
        last_manga_ocr_used = time.monotonic()
        return _ocr_pipeline.run_manga_ocr_sync(
            image_path, engine or manga_ocr_engine, self.config, split_fn=self._split_ocr_regions
        )

    def _run_manga_on_boxes(self, image_path: str, boxes: list[dict], engine=None) -> tuple[str, int]:
        global last_manga_ocr_used
        last_manga_ocr_used = time.monotonic()
        return _ocr_pipeline.run_manga_on_boxes(image_path, boxes, engine or manga_ocr_engine, self.config)

    @traced
    async def run_ocr(self, image_path: str) -> str:
        """Run Japanese OCR on an image. Returns recognized text."""
        if getattr(sys, "frozen", False):
            return await self._worker_call("run_ocr", image_path)
        text, _ = await self._read_frame(image_path)
        return text

    async def _read_frame(self, image_path: str, with_layout: bool = False):
        """Keep character scores and boxes paired with the selected OCR result."""
        if meiki_ocr_engine is None and manga_ocr_engine is None and not manga_ocr_deferred:
            return "ERROR: OCR engine not loaded", {}

        preferred = self.config.get("ocr_engine", "meikiocr")
        loop = asyncio.get_running_loop()

        if preferred == "meikiocr" and meiki_ocr_engine is not None:
            try:
                details = await loop.run_in_executor(None, self._run_meiki_detailed, image_path, with_layout)
                text = details["text"]

                if (
                    self.config.get("enable_faint_clahe", True)
                    and details["box_count"] > 0
                    and details["mean_conf"] < 0.75
                ):
                    clahe_details = await loop.run_in_executor(
                        None, self._run_meiki_clahe_retry, image_path, with_layout, details.get("bgr")
                    )
                    if clahe_details and clahe_details["text"] and clahe_details["mean_conf"] > details["mean_conf"] + 0.03:
                        details = clahe_details
                        text = details["text"]

                vertical_escalate = (
                    self.config.get("enable_lazy_vertical_manga_ocr", True)
                    and details.get("is_vertical", False)
                    and details["mean_conf"] < 0.85
                )
                has_replacement = "\ufffd" in text
                low_conf = details["box_count"] > 0 and (not text or details["mean_conf"] < 0.55)
                if (low_conf or vertical_escalate or has_replacement) and self.config.get("auto_ocr_fallback", True):
                    fallback_engine = await loop.run_in_executor(None, self._load_manga_ocr_sync)
                    if fallback_engine is not None:
                        v_boxes = [r for r in (details.get("results") or []) if r.get("is_vertical")]
                        if vertical_escalate and v_boxes:
                            fb_text, fb_regions = await loop.run_in_executor(
                                None, self._run_manga_on_boxes, image_path, details["results"], fallback_engine
                            )
                        else:
                            fb_text, fb_regions = await loop.run_in_executor(
                                None, self._run_manga_ocr_sync, image_path, fallback_engine
                            )
                        if fb_text and fb_text.strip():
                            decky.logger.info(
                                f"Low MeikiOCR confidence ({details['mean_conf']}); escalated to manga-ocr ({fb_regions} regions)"
                            )
                            text = fb_text
                            details = {"speaker": details.get("speaker", "")}
                self._copy_to_clipboard(text)
                self._log_ocr_result("MeikiOCR result", text)
                return text, details
            except Exception as e:
                decky.logger.warning(f"MeikiOCR failed ({e}); falling back to manga-ocr")
                if manga_ocr_engine is None:
                    await loop.run_in_executor(None, self._load_manga_ocr_sync)
                if manga_ocr_engine is None:
                    return f"ERROR: OCR failed: {str(e)}", {}

        if manga_ocr_engine is None:
            await loop.run_in_executor(None, self._load_manga_ocr_sync)
        if manga_ocr_engine is None:
            return "ERROR: OCR engine not loaded", {}

        try:
            text, region_count = await loop.run_in_executor(None, self._run_manga_ocr_sync, image_path)
            self._copy_to_clipboard(text)
            self._log_ocr_result("OCR result", text, regions=region_count)
            return text, {}
        except Exception as e:
            decky.logger.error(f"OCR failed: {e}")
            return f"ERROR: OCR failed: {str(e)}", {}

    @traced
    async def detect_dialogue_region(self, image_path: str = "") -> dict:
        """Detect the active dialogue bounding box using meiki.text.detect."""
        cleanup_path = ""
        target_path = image_path
        if not target_path:
            target_path = await self.capture_screen(region=None)
            if isinstance(target_path, str) and target_path.startswith("ERROR"):
                return {"success": False, "error": target_path}
            cleanup_path = target_path
        try:
            if getattr(sys, "frozen", False):
                return await self._worker_call("detect_dialogue_region", target_path)
            if meiki_ocr_engine is None or not hasattr(meiki_ocr_engine, "run_detection"):
                return {"success": False, "error": "MeikiOCR text detector not loaded"}

            def _detect():
                bgr = _ocr_pipeline.load_bgr_image(target_path)
                h, w = bgr.shape[:2]
                boxes = meiki_ocr_engine.run_detection(bgr, conf_threshold=0.45) or []
                region = select_dialogue_region(boxes, w, h)
                return {"success": region is not None, "region": region, "box_count": len(boxes)}

            res = await asyncio.get_running_loop().run_in_executor(None, _detect)
            if not res.get("success"):
                res["error"] = "No dialogue text boxes detected on screen"
            return res
        finally:
            self._cleanup_file(cleanup_path)

    # ════════════════════════════════════════════════════════════
    #  MORPHOLOGICAL ANALYSIS & LOOKUP
    # ════════════════════════════════════════════════════════════

    @traced
    async def segment_text(self, text: str) -> list:
        """Segment Japanese text into morphemes."""
        if getattr(sys, "frozen", False):
            return await self._worker_call("segment_text", text)
        if morphological_tagger is None:
            return [{"surface": text, "reading": "", "lemma": text, "pos": "unknown"}]

        words = []
        cursor = 0
        for word in morphological_tagger(text):
            start = text.index(word.surface, cursor)
            cursor = start + len(word.surface)
            feat = word.feature
            reading = (getattr(feat, "kana", None) or getattr(feat, "pron", None) or "") if feat else ""
            lemma = (getattr(feat, "lemma", None) or word.surface) if feat else word.surface
            words.append({
                "surface": word.surface,
                "start": start,
                "end": cursor,
                "pos": str(word.pos) if word.pos else "unknown",
                "reading": reading,
                "lemma": lemma,
                "base": getattr(feat, "orthBase", None) or word.surface,
                "base_reading": getattr(feat, "kanaBase", None) or reading,
            })
        return words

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
        """Captures screen → OCR → segments → looks up every word."""
        auto = region is None and self.config.get("ocr_mode") == "auto"
        cache = self._get_roi_cache() if auto and app_id and self.config.get("enable_roi_cache") else None
        cached = cache.get_roi(app_id) if cache else None
        if region is None:
            region = self.get_configured_region()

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
        result = await self._analyze_text_impl(
            text, image_path, details.get("chars"), correct_ocr=True, bgr_img=details.get("bgr")
        )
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
            monitor = self.controller_monitor
            return {
                "success": True,
                "buttons": list(monitor.get_pressed_buttons()),
                "evdev_fallback": monitor.evdev_thread is not None and not monitor.inputplumber_active,
            }
        return {"success": False, "buttons": []}

    @traced
    async def get_latest_result(self) -> dict:
        return getattr(self, "latest_result", None) or {"raw_text": "", "words": []}

    @traced
    async def analyze_text(self, raw_text: str, image_path: str = "", chars=None, correct_ocr: bool = True) -> dict:
        return await self._analyze_text_impl(raw_text, image_path, chars, correct_ocr=correct_ocr)

    async def _analyze_text_impl(
        self, raw_text: str, image_path: str = "", chars=None, correct_ocr: bool = True, bgr_img=None
    ) -> dict:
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
            if (
                bgr_img is None
                and self.config.get("enable_dakuten_cnn", False)
                and dakuten_micro_cnn is not None
                and dakuten_micro_cnn.available
                and image_path
                and os.path.exists(image_path)
            ):
                try:
                    bgr_img = _ocr_pipeline.load_bgr_image(image_path)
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

        words = (
            await self.segment_text(raw_text)
            if self.config.get("auto_segment", True)
            else [{"surface": raw_text, "reading": "", "lemma": raw_text, "pos": "unknown"}]
        )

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
        global slm_explainer
        if slm_explainer is None:
            slm_explainer = LocalSlmExplainer()
        endpoint = self.config.get("ai_slm_endpoint", "")
        history = [h for h in getattr(self, "dialogue_history", []) if h != sentence][-4:]
        try:
            return await asyncio.to_thread(
                slm_explainer.explain,
                sentence, surface, reading, headword, glosses or [], grammar,
                endpoint, self.config.get("ai_slm_model", ""),
                25.0 if mode == "sentence" else 12.0,
                self._get_api_key(), history, mode,
            )
        except ValueError as e:
            return {"explained": False, "text": "", "source": "error", "error": str(e)}

    @traced
    async def list_ai_models(self, endpoint: str = "") -> dict:
        global slm_explainer
        if slm_explainer is None:
            slm_explainer = LocalSlmExplainer()
        target_endpoint = (endpoint or self.config.get("ai_slm_endpoint", "")).strip()
        return await asyncio.to_thread(slm_explainer.list_models, target_endpoint, self._get_api_key())

    # ════════════════════════════════════════════════════════════
    #  TRACKPAD REGION SELECTION (evdev)
    # ════════════════════════════════════════════════════════════

    @traced
    async def start_trackpad_selection(self) -> dict:
        return await _trackpad.select_region_from_trackpad(self.get_configured_region, logger=decky.logger)

    async def _read_trackpad_events(self, device):
        async for item in _trackpad.read_trackpad_events(device):
            yield item

    # ════════════════════════════════════════════════════════════
    #  VOCABULARY STORAGE (SQLite)
    # ════════════════════════════════════════════════════════════

    def _init_vocab_db(self):
        _vocab_store.init_vocab_db(self.vocab_db_path, logger=decky.logger)

    @traced
    async def save_word(
        self, word: str, reading: str = "", meaning: str = "",
        pos: str = "", context: str = "", game_name: str = "",
    ) -> dict:
        return await asyncio.to_thread(
            _vocab_store.save_word, self.vocab_db_path, word, reading, meaning, pos, context, game_name, decky.logger
        )

    @traced
    async def get_vocab_list(self, limit: int = 50, offset: int = 0) -> list:
        return await asyncio.to_thread(_vocab_store.get_vocab_list, self.vocab_db_path, limit, offset)

    @traced
    async def get_vocab_count(self) -> int:
        return await asyncio.to_thread(_vocab_store.get_vocab_count, self.vocab_db_path)

    @traced
    async def delete_word(self, word_id: int) -> dict:
        return await asyncio.to_thread(_vocab_store.delete_word, self.vocab_db_path, word_id)

    @traced
    async def export_vocab_csv(self, spreadsheet_safe: bool | None = None) -> str:
        safe = bool(self.config.get("spreadsheet_safe_export", False)) if spreadsheet_safe is None else bool(spreadsheet_safe)
        return await asyncio.to_thread(
            _vocab_store.export_vocab_tsv, self.vocab_db_path, self.data_dir, safe, decky.logger
        )

    # ════════════════════════════════════════════════════════════
    #  YOMITAN DICTIONARY IMPORT
    # ════════════════════════════════════════════════════════════

    def _import_yomitan_dict_sync(self, zip_path: str) -> dict:
        return _yomitan.import_yomitan_dict_sync(self.data_dir, zip_path, logger=decky.logger)

    @traced
    async def import_yomitan_dict(self, zip_path: str) -> dict:
        try:
            return await asyncio.to_thread(self._import_yomitan_dict_sync, zip_path)
        except Exception as e:
            decky.logger.error(f"Yomitan import failed: {e}")
            return {"imported": False, "error": str(e)}

    @traced
    async def lookup_custom_dict(self, word: str) -> list:
        with custom_dictionaries(Path(self.data_dir, "custom_dicts.db")) as lookup:
            return lookup(word, limit=5)

    @staticmethod
    def _select_pixiv_asset(assets: list, variant: str = "full") -> dict | None:
        return _yomitan.select_pixiv_asset(assets, variant=variant)

    def _download_pixiv_dict_sync(self, variant: str = "full") -> dict:
        return _yomitan.download_pixiv_dict_sync(self.data_dir, variant=variant, logger=decky.logger)

    @traced
    async def download_pixiv_dict(self, variant: str = "full") -> dict:
        try:
            return await asyncio.to_thread(self._download_pixiv_dict_sync, variant)
        except Exception as e:
            decky.logger.error(f"Pixiv dictionary download failed: {e}")
            return {"imported": False, "error": str(e)}

    @traced
    async def get_custom_dicts(self) -> list:
        return await asyncio.to_thread(_yomitan.list_custom_dicts, self.data_dir)

    @traced
    async def delete_custom_dict(self, table: str) -> dict:
        return await asyncio.to_thread(_yomitan.delete_custom_dict, self.data_dir, table)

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
        return {**self.config, "ai_slm_api_key_set": bool(self._get_api_key())}

    @traced
    async def update_settings(self, settings: dict) -> dict:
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
