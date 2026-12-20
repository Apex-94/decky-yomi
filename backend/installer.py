import os
import sys
import asyncio
import shutil
import platform
from backend.local_ai import clamp_threads
from backend.plugin_runtime import BACKEND_DIR, decky, traced


TORCH_CPU_WHEELS = {
    ("3.14", "x86_64"): "torch @ https://download.pytorch.org/whl/cpu/torch-2.9.1%2Bcpu-cp314-cp314-manylinux_2_28_x86_64.whl#sha256=88adf5157db5da1d54b1c9fe4a6c1d20ceef00e75d854e206a87dbf69e3037dc",
    ("3.14", "aarch64"): "torch @ https://download.pytorch.org/whl/cpu/torch-2.9.1%2Bcpu-cp314-cp314-manylinux_2_28_aarch64.whl#sha256=65010ab4aacce6c9a1ddfc935f986c003ca8638ded04348fd326c3e74346237c",
}


def _normalize_arch(machine=None):
    """Normalize platform.machine() values to wheel arch names."""
    arch = (machine or platform.machine() or "").lower()
    if arch in ("amd64", "x86_64"):
        return "x86_64"
    if arch in ("arm64", "aarch64"):
        return "aarch64"
    return arch


def _torch_requirement(machine=None, py_version=None):
    """Return (requirement_spec, extra_pip_args) for a hash-pinned CPU PyTorch wheel."""
    arch = _normalize_arch(machine)
    ver = py_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    pinned = TORCH_CPU_WHEELS.get((ver, arch))
    if not pinned:
        raise RuntimeError(
            f"Unsupported Python/architecture for verified dependency install: Python {ver} on {arch}. "
            "Supported targets: Python 3.14 on x86_64 or aarch64."
        )
    return pinned, []


_UI_TORCH_SPEC = TORCH_CPU_WHEELS.get((f"{sys.version_info.major}.{sys.version_info.minor}", _normalize_arch()), TORCH_CPU_WHEELS[("3.14", "x86_64")])

COMPONENT_LOCK_NAMES = {
    "dictionary": {"jamdict", "jamdict-data", "chirptext", "puchikarui"},
    "segmentation": {"fugashi", "unidic-lite"},
    "ocr": {
        "torch", "meikiocr", "manga-ocr", "onnxruntime", "opencv-python-headless",
        "huggingface-hub", "transformers", "pillow", "numpy", "certifi",
        "charset-normalizer", "filelock", "fire", "flatbuffers", "fsspec",
        "hf-xet", "idna", "jaconv", "jinja2", "loguru", "markupsafe",
        "mpmath", "networkx", "packaging", "protobuf", "pyperclip", "pyyaml",
        "regex", "requests", "safetensors", "setuptools", "sympy", "termcolor",
        "tokenizers", "tqdm", "typing-extensions", "urllib3",
    },
    "input": {"evdev"},
}

COMPONENTS = {
    "dictionary": {
        "id": "dictionary",
        "name": "JMDict + KANJIDIC2",
        "desc": "Japanese-English definitions (~200k words) & kanji details",
        "packages": ["jamdict==0.1a11.post2", "jamdict-data==1.5"],
        "check_module": "jamdict",
        "size": "~35 MB",
    },
    "segmentation": {
        "id": "segmentation",
        "name": "MeCab + UniDic (Tokenizer)",
        "desc": "Breaks sentences into words & kana readings",
        "packages": ["fugashi==1.5.2", "unidic-lite==1.0.8"],
        "check_module": "fugashi",
        "size": "~55 MB",
    },
    "ocr": {
        "id": "ocr",
        "name": "Japanese OCR Engines (MeikiOCR + Manga-OCR)",
        "desc": "Fast game/VN ONNX OCR (MeikiOCR) & manga fallback (Manga-OCR)",
        "packages": [_UI_TORCH_SPEC, "manga-ocr==0.1.16", "meikiocr==0.3.5", "onnxruntime==1.32.0", "opencv-python-headless==5.1.0.95", "huggingface-hub==0.36.2", "transformers==4.57.6", "pillow==13.0.0"],
        "check_module": "meikiocr",
        "size": "CPU runtime + ONNX/PyTorch models",
    },
    "input": {
        "id": "input",
        "name": "Trackpad Controller (evdev)",
        "desc": "Trackpad drag-to-select regions via evdev",
        "packages": ["evdev==2.0.0"],
        "check_module": "evdev",
        "size": "<1 MB",
    },
}


class InstallerMixin:
    # ════════════════════════════════════════════════════════════
    #  IN-UI DOWNLOAD & DEPENDENCY INSTALLER
    # ════════════════════════════════════════════════════════════

    def _is_module_available(self, module_name: str) -> bool:
        """Check if a python module is importable."""
        try:
            import importlib
            importlib.invalidate_caches()
            import importlib.util
            spec = importlib.util.find_spec(module_name)
            return spec is not None
        except Exception:
            return False

    def _can_build_evdev(self) -> bool:
        """Return True if evdev is importable or a C compiler and kernel input headers exist."""
        if self._is_module_available("evdev"):
            return True
        has_cc = bool(shutil.which("gcc") or shutil.which("cc"))
        return has_cc and os.path.exists("/usr/include/linux/input.h")

    def _resolve_model_asset(self, config_key: str, candidates: tuple[str, ...]) -> str:
        explicit = (self.config.get(config_key, "") or "").strip()
        if explicit and os.path.exists(explicit):
            return explicit
        for cand in candidates:
            p_cand = os.path.join(self.data_dir, "models", cand)
            if os.path.exists(p_cand):
                return p_cand
        return ""

    def _post_ocr_models_status(self) -> dict:
        lm_path = self._resolve_model_asset("kenlm_model_path", ("ja_dialogue.klm", "ja_dialogue_lm.db"))
        cnn_path = self._resolve_model_asset("dakuten_cnn_model_path", ("dakuten_cnn.onnx", "dakuten_cnn.npz"))
        lm_ready = bool(lm_path)
        cnn_ready = bool(cnn_path)
        can_build_lm = self._is_module_available("fugashi") and self._is_module_available("unidic_lite")
        can_build_cnn = (
            self._is_module_available("torch")
            and self._is_module_available("numpy")
            and self._is_module_available("PIL")
        )
        return {
            "ready": lm_ready and cnn_ready,
            "lm_ready": lm_ready,
            "cnn_ready": cnn_ready,
            "lm_path": lm_path,
            "cnn_path": cnn_path,
            "can_build": can_build_lm and can_build_cnn,
            "can_build_lm": can_build_lm,
            "can_build_cnn": can_build_cnn,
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
        """
        Trigger package download & installation directly from the UI.
        component_id can be 'all', 'post_ocr_models', or one of 'dictionary', 'segmentation', 'ocr', 'input'.
        """
        if self.install_state["status"] == "installing":
            return {"started": False, "error": "Installation already in progress"}

        post_status = self._post_ocr_models_status()
        if component_id == "post_ocr_models":
            if not post_status["can_build"]:
                return {
                    "started": False,
                    "error": "Install Tokenizer (MeCab) and Japanese OCR Engines first before building post-OCR models.",
                }
            self.install_state = {
                "status": "installing",
                "component": "post_ocr_models",
                "current_step": "Preparing post-OCR model builder...",
                "percent": 5,
                "logs": [f"Target: {os.path.join(self.data_dir, 'models')}"],
                "error": None,
            }
            asyncio.create_task(self._run_post_ocr_build_task(force=bool(post_status["ready"])))
            return {"started": True, "component": "post_ocr_models"}

        selected_ids = []
        packages = []
        skipped_notes = []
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
                    self.install_state = {
                        "status": "installing",
                        "component": "post_ocr_models",
                        "current_step": "Building post-OCR dakuten models...",
                        "percent": 5,
                        "logs": [f"Target: {os.path.join(self.data_dir, 'models')}"],
                        "error": None,
                    }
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

        self.install_state = {
            "status": "installing",
            "component": component_id,
            "current_step": "Starting package download...",
            "percent": 5,
            "logs": [
                f"Target: {self.py_modules_dir}",
                f"Packages: {', '.join(packages)}",
                *skipped_notes,
            ],
            "error": None,
        }

        asyncio.create_task(self._run_install_task(packages, component_id, selected_ids))
        return {"started": True, "component": component_id}

    def _installer_runtime(self):
        # sys.executable is PluginLoader in Decky's frozen runtime, NOT Python.
        python = "/usr/bin/python3"
        if not os.path.isfile(python):
            raise RuntimeError("Standalone /usr/bin/python3 is required for dependency installation.")
        env = os.environ.copy()
        for key in ("PYTHONHOME", "PYTHONPATH"):
            env.pop(key, None)
        original = env.pop("LD_LIBRARY_PATH_ORIG", None)
        env.pop("LD_LIBRARY_PATH", None)
        if original:
            env["LD_LIBRARY_PATH"] = original
        return python, env

    async def _run_tracked_subprocess(self, cmd: list, env: dict, timeout: float):
        """Run a subprocess while tracking it for cancellation, returning (returncode, combined_output)."""
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        self.install_process = proc
        try:
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise
        finally:
            self.install_process = None
        return proc.returncode, stdout.decode(errors="replace")

    async def _is_venv_ready(self, venv_python: str, env: dict) -> bool:
        """Return True if an existing private venv matches our Python minor version and has pip."""
        if not os.path.isfile(venv_python):
            return False
        try:
            await self._verify_installer_runtime(venv_python, env)
            return True
        except Exception:
            return False

    @staticmethod
    def _parse_lockfile_blocks(lock_path: str) -> list:
        """Return [(normalized_pkg_name, raw_block_text), ...] from a hash-pinned lockfile."""
        if not os.path.exists(lock_path):
            return []
        blocks = []
        current = []
        with open(lock_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                stripped = raw_line.strip()
                if not current and (not stripped or stripped.startswith("#")):
                    continue
                if stripped.endswith("\\"):
                    current.append(raw_line.rstrip("\n"))
                    continue
                current.append(raw_line.rstrip("\n"))
                block_text = "\n".join(current)
                first = current[0].strip()
                pkg_name = (
                    first.split("==")[0]
                    .split(" @ ")[0]
                    .split(";")[0]
                    .strip()
                    .lower()
                    .replace("_", "-")
                )
                blocks.append((pkg_name, block_text))
                current = []
        return blocks

    def _write_locked_requirements(self, selected_ids: list, dest_path: str) -> str:
        """Write a subset of hash-pinned entries from backend/requirements*.txt for selected components."""
        wanted = set()
        for cid in selected_ids:
            wanted.update(COMPONENT_LOCK_NAMES.get(cid, set()))
        if "ocr" in selected_ids:
            # Verify Python/arch support cleanly instead of falling back to unpinned indexes
            _torch_requirement()

        lock_paths = [os.path.join(BACKEND_DIR, "requirements.txt")]
        if "input" in selected_ids:
            lock_paths.append(os.path.join(BACKEND_DIR, "requirements-input.txt"))

        kept = []
        for path in lock_paths:
            for pkg_name, block_text in self._parse_lockfile_blocks(path):
                if pkg_name in wanted:
                    kept.append(block_text)
        if not kept:
            raise RuntimeError(f"No hash-pinned requirements matched components: {selected_ids}")
        with open(dest_path, "w", encoding="utf-8") as f:
            f.write("\n".join(kept) + "\n")
        return dest_path

    @traced
    async def _prepare_installer_runtime(self):
        python, env = self._installer_runtime()
        temp_dir = os.path.join(self.data_dir, "installer-tmp")
        os.makedirs(temp_dir, exist_ok=True)
        env["TMPDIR"] = temp_dir
        runtime_dir = os.path.join(self.data_dir, "installer-venv")
        venv_python = os.path.join(runtime_dir, "bin", "python")

        if await self._is_venv_ready(venv_python, env):
            return venv_python, env

        # Clear any half-created venv first, then fall back to get-pip.py when python3-venv isn't installed.
        self.install_state["current_step"] = "Preparing private Python environment and pip..."
        rc, out = await self._run_tracked_subprocess([python, "-I", "-m", "venv", "--clear", runtime_dir], env, 120)
        if rc != 0:
            rc2, out2 = await self._run_tracked_subprocess(
                [python, "-I", "-m", "venv", "--clear", "--without-pip", runtime_dir], env, 120
            )
            if rc2 != 0:
                combined = (out + "\n" + out2).strip()[-2000:]
                raise RuntimeError("Could not prepare private pip environment: " + combined)
            self.install_state["current_step"] = "Bootstrapping pip into private environment..."
            get_pip_path = os.path.join(temp_dir, "get-pip.py")
            try:
                await asyncio.to_thread(self._download_get_pip, get_pip_path)
            except Exception as e:
                hint = " (or install python3-venv)" if "ensurepip" in out else ""
                raise RuntimeError(f"Could not download pip bootstrapper{hint}: {e}") from e
            rc3, out3 = await self._run_tracked_subprocess(
                [venv_python, "-I", get_pip_path, "--no-cache-dir"], env, 180
            )
            if rc3 != 0:
                raise RuntimeError("Could not bootstrap pip into private environment: " + out3.strip()[-2000:])

        await self._verify_installer_runtime(venv_python, env)
        return venv_python, env

    @traced
    async def _verify_installer_runtime(self, python, env):
        proc = await asyncio.create_subprocess_exec(
            python, "-I", "-c", "import sys, pip; print('%d.%d' % sys.version_info[:2])",
            env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), 15)
        except BaseException:
            if proc.returncode is None:
                proc.kill()
            await proc.wait()
            raise
        expected = "%d.%d" % sys.version_info[:2]
        out_str = stdout.decode(errors="replace").strip()
        err_str = stderr.decode(errors="replace").strip()
        if proc.returncode or out_str != expected:
            detail = (err_str or out_str)[-1000:]
            raise RuntimeError("Dependency setup requires standalone Python " + expected + " with pip. " + detail)
        self._diagnostic("installer.runtime", "pip", executable=python, python=expected)

    @traced
    async def _run_install_task(self, packages: list, component_id: str, selected_ids: list | None = None):
        """Background worker that runs pip install --target --require-hashes and streams progress."""
        try:
            decky.logger.info(f"Decky Yomi: Starting in-UI download for: {packages}")
            os.makedirs(self.py_modules_dir, exist_ok=True)

            python, env = await self._prepare_installer_runtime()
            temp_dir = os.path.join(self.data_dir, "installer-tmp")
            os.makedirs(temp_dir, exist_ok=True)
            ids = selected_ids or ([c for c in COMPONENTS if c != "input" or self._can_build_evdev()] if component_id == "all" else [component_id])
            req_path = os.path.join(temp_dir, f"locked-{component_id}.txt")
            self._write_locked_requirements(ids, req_path)
            cmd = [
                python,
                "-I",
                "-m",
                "pip",
                "install",
                f"--target={self.py_modules_dir}",
                "--no-cache-dir",
                "--upgrade",
                "--require-hashes",
                "--no-deps",
                "-r",
                req_path,
            ]

            self.install_state["logs"].append(f"Command: {' '.join(cmd)}")
            self.install_state["current_step"] = "Downloading packages from PyPI..."
            self.install_state["percent"] = 15

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            self.install_process = proc

            total_pkgs = len(packages)
            current_pkg_idx = 0

            # Stream pip output in real time
            while True:
                line_bytes = await proc.stdout.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").strip()
                if line:
                    self._diagnostic("installer.output", "pip", message=line[:4000])
                    self.install_state["logs"].append(line)
                    if len(self.install_state["logs"]) > 50:
                        self.install_state["logs"].pop(0)

                    # Dynamic progress detection
                    if "Collecting " in line:
                        pkg_name = line.split("Collecting ")[-1].split(" ")[0]
                        current_pkg_idx += 1
                        pct = min(85, int(15 + (current_pkg_idx / (total_pkgs + 1)) * 60))
                        self.install_state["percent"] = pct
                        self.install_state["current_step"] = f"Collecting {pkg_name}..."
                    elif "Downloading " in line:
                        short_dl = line.split("/")[-1] if "/" in line else line
                        self.install_state["current_step"] = f"Downloading: {short_dl[:50]}"
                    elif "Installing collected packages:" in line:
                        self.install_state["percent"] = 88
                        self.install_state["current_step"] = "Unpacking & installing into py_modules..."
                    elif "Successfully installed" in line:
                        self.install_state["percent"] = 94
                        self.install_state["current_step"] = "Installation successful!"

            await proc.wait()
            self.install_process = None

            if proc.returncode == 0:
                self.install_state["percent"] = 82 if component_id == "all" else 96
                self.install_state["current_step"] = "Reloading engines into memory..."
                decky.logger.info("Decky Yomi: Pip completed. Reloading engines...")

                # Invalidate import caches and reload engines
                if self.py_modules_dir not in sys.path:
                    sys.path.insert(0, self.py_modules_dir)
                import importlib
                importlib.invalidate_caches()

                await self._init_engines()

                readiness = await self.get_engine_status()
                required = ("ocr", "segmentation", "dictionary") if component_id == "all" else (component_id,)
                failed = [key for key in required if key in readiness and not readiness[key]]
                if failed:
                    raise RuntimeError("Installed packages but engines failed to load: " + ", ".join(failed))

                if component_id == "all":
                    post_status = self._post_ocr_models_status()
                    if not post_status["ready"] and post_status["can_build"]:
                        ok, err_msg = await self._run_post_ocr_build_subprocess(
                            force=False, base_pct=84, max_pct=98
                        )
                        if ok:
                            await self.unload_ai_models()
                        elif self.install_state.get("error") == "Cancelled by user":
                            return
                        else:
                            warn = f"Warning: Post-OCR model build skipped ({err_msg}); core OCR is ready."
                            self.install_state["logs"].append(warn)
                            decky.logger.warning(f"Decky Yomi: {warn}")

                self.install_state["percent"] = 100
                self.install_state["status"] = "completed"
                self.install_state["current_step"] = "All components ready to use!"
                decky.logger.info("Decky Yomi: In-UI download completed successfully!")
            else:
                if self.install_state.get("error") != "Cancelled by user":
                    self.install_state["status"] = "error"
                    self.install_state["error"] = f"pip exited with code {proc.returncode}"
                    self.install_state["current_step"] = "Installation failed. Check logs."
                    decky.logger.error(f"Decky Yomi: pip failed with rc={proc.returncode}")

        except Exception as e:
            if self.install_state.get("error") != "Cancelled by user":
                self.install_state["status"] = "error"
                self.install_state["error"] = str(e)
                self.install_state["current_step"] = f"Error: {e}"
                decky.logger.error(f"Decky Yomi: In-UI install exception: {e}")

    async def _run_post_ocr_build_subprocess(
        self,
        force: bool = False,
        base_pct: int = 10,
        max_pct: int = 96,
    ) -> tuple[bool, str]:
        """Run backend/model_builder.py in isolated system Python and stream progress."""
        python, env = self._installer_runtime()
        builder_script = os.path.join(BACKEND_DIR, "model_builder.py")
        threads = clamp_threads(self.config.get("ai_cpu_threads", 2))
        cmd = [
            python,
            "-I",
            builder_script,
            "--py-modules", self.py_modules_dir,
            "--data-dir", self.data_dir,
            "--build", "all",
            "--threads", str(threads),
        ]
        if force:
            cmd.append("--force")

        self.install_state["current_step"] = "Building post-OCR dakuten models..."
        self.install_state["percent"] = base_pct
        self.install_state["logs"].append(f"Command: {' '.join(cmd)}")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        self.install_process = proc
        span = max(1, max_pct - base_pct)
        mid_pct = base_pct + span // 2

        while True:
            line_bytes = await proc.stdout.readline()
            if not line_bytes:
                break
            line = line_bytes.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            self._diagnostic("installer.output", "model_builder", message=line[:4000])
            self.install_state["logs"].append(line)
            if len(self.install_state["logs"]) > 50:
                self.install_state["logs"].pop(0)
            if "Downloading Tatoeba" in line:
                self.install_state["current_step"] = "Downloading Tatoeba corpus (3.4 MB)..."
                self.install_state["percent"] = base_pct + max(1, span // 10)
            elif "Tokenizing" in line:
                self.install_state["current_step"] = "Building 4-gram dialogue LM..."
                self.install_state["percent"] = base_pct + max(2, span // 4)
            elif "Trained LM" in line:
                self.install_state["current_step"] = "4-gram LM ready! Preparing Micro-CNN..."
                self.install_state["percent"] = mid_pct
            elif "Epoch " in line:
                ep_label = line.split(":", 1)[0].strip()
                self.install_state["current_step"] = f"Training Dakuten Micro-CNN ({ep_label})..."
                try:
                    ep_num = int(ep_label.replace("Epoch", "").strip().split("/")[0])
                    ep_tot = max(1, int(ep_label.split("/")[1]))
                    self.install_state["percent"] = min(
                        max_pct - 1, mid_pct + int(((ep_num / ep_tot) * (max_pct - mid_pct)))
                    )
                except Exception:
                    pass
            elif "Saved Dakuten Micro-CNN" in line:
                self.install_state["current_step"] = "Dakuten Micro-CNN saved!"
                self.install_state["percent"] = max_pct

        await proc.wait()
        self.install_process = None
        if proc.returncode == 0:
            return True, ""
        tail = self.install_state["logs"][-1] if self.install_state["logs"] else f"rc={proc.returncode}"
        return False, f"model_builder exited with code {proc.returncode}: {tail}"

    @traced
    async def _run_post_ocr_build_task(self, force: bool = False):
        """Background task for building post-OCR LM and Dakuten Micro-CNN models."""
        try:
            ok, err_msg = await self._run_post_ocr_build_subprocess(force=force, base_pct=10, max_pct=96)
            if ok:
                await self.unload_ai_models()
                self.install_state["percent"] = 100
                self.install_state["status"] = "completed"
                self.install_state["current_step"] = "Post-OCR models built and ready!"
                decky.logger.info("Decky Yomi: Post-OCR models built successfully!")
            elif self.install_state.get("error") != "Cancelled by user":
                self.install_state["status"] = "error"
                self.install_state["error"] = err_msg
                self.install_state["current_step"] = "Model build failed. Check logs."
                decky.logger.error(f"Decky Yomi: Post-OCR model build failed: {err_msg}")
        except Exception as e:
            if self.install_state.get("error") != "Cancelled by user":
                self.install_state["status"] = "error"
                self.install_state["error"] = str(e)
                self.install_state["current_step"] = f"Error: {e}"
                decky.logger.error(f"Decky Yomi: Post-OCR model build exception: {e}")

    @traced
    async def get_install_progress(self) -> dict:
        """Return the current install progress dictionary."""
        return self.install_state

    @traced
    async def cancel_install(self) -> dict:
        """Cancel an ongoing download / install process."""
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
