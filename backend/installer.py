"""In-UI dependency installer, private venv bootstrapper, and post-OCR model builder runner."""
from __future__ import annotations

import asyncio
import hashlib
import importlib
import importlib.util
import os
import platform
import shutil
import sys
import urllib.request

try:
    from backend.local_ai import build_ssl_context, clamp_threads
except ImportError:
    from local_ai import build_ssl_context, clamp_threads

GET_PIP_URL = "https://raw.githubusercontent.com/pypa/get-pip/8c427468071b5d15717839ffd76c53a96df8b703/public/get-pip.py"
GET_PIP_SHA256 = "356e0d0de21cdc348c3394084d90939b85e4246c4d14c76aee6ca4f46646ea98"

TORCH_CPU_WHEELS = {
    ("3.14", "x86_64"): "torch @ https://download.pytorch.org/whl/cpu/torch-2.9.1%2Bcpu-cp314-cp314-manylinux_2_28_x86_64.whl#sha256=88adf5157db5da1d54b1c9fe4a6c1d20ceef00e75d854e206a87dbf69e3037dc",
    ("3.14", "aarch64"): "torch @ https://download.pytorch.org/whl/cpu/torch-2.9.1%2Bcpu-cp314-cp314-manylinux_2_28_aarch64.whl#sha256=65010ab4aacce6c9a1ddfc935f986c003ca8638ded04348fd326c3e74346237c",
}


def normalize_arch(machine=None) -> str:
    """Normalize platform.machine() values to wheel arch names."""
    arch = (machine or platform.machine() or "").lower()
    if arch in ("amd64", "x86_64"):
        return "x86_64"
    if arch in ("arm64", "aarch64"):
        return "aarch64"
    return arch


def torch_requirement(machine=None, py_version=None) -> tuple[str, list]:
    """Return (requirement_spec, extra_pip_args) for a hash-pinned CPU PyTorch wheel."""
    arch = normalize_arch(machine)
    ver = py_version or f"{sys.version_info.major}.{sys.version_info.minor}"
    pinned = TORCH_CPU_WHEELS.get((ver, arch))
    if not pinned:
        raise RuntimeError(
            f"Unsupported Python/architecture for verified dependency install: Python {ver} on {arch}. "
            "Supported targets: Python 3.14 on x86_64 or aarch64."
        )
    return pinned, []


_UI_TORCH_SPEC = TORCH_CPU_WHEELS.get(
    (f"{sys.version_info.major}.{sys.version_info.minor}", normalize_arch()),
    TORCH_CPU_WHEELS[("3.14", "x86_64")],
)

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
        "packages": [
            _UI_TORCH_SPEC, "manga-ocr==0.1.16", "meikiocr==0.3.5",
            "onnxruntime==1.32.0", "opencv-python-headless==5.1.0.95",
            "huggingface-hub==0.36.2", "transformers==4.57.6", "pillow==13.0.0",
        ],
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


def is_module_available(module_name: str) -> bool:
    """Check if a python module is importable."""
    try:
        importlib.invalidate_caches()
        return importlib.util.find_spec(module_name) is not None
    except Exception:
        return False


def can_build_evdev() -> bool:
    """Return True if evdev is importable or a C compiler and kernel input headers exist."""
    if is_module_available("evdev"):
        return True
    has_cc = bool(shutil.which("gcc") or shutil.which("cc"))
    return has_cc and os.path.exists("/usr/include/linux/input.h")


def installer_runtime() -> tuple[str, dict]:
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


def download_get_pip(dest_path: str, expected_sha256: str = GET_PIP_SHA256, urlopen_fn=None) -> None:
    opener = urlopen_fn or urllib.request.urlopen
    with opener(GET_PIP_URL, timeout=60, context=build_ssl_context()) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ValueError(f"get-pip.py SHA-256 verification failed: expected {expected_sha256}, got {digest}")
    with open(dest_path, "wb") as f:
        f.write(data)


def parse_lockfile_blocks(lock_path: str) -> list[tuple[str, str]]:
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
            current.append(raw_line.rstrip("\n"))
            if stripped.endswith("\\"):
                continue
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


def write_locked_requirements(backend_dir: str, selected_ids: list, dest_path: str) -> str:
    """Write a subset of hash-pinned entries from backend/requirements*.txt for selected components."""
    wanted = set()
    for cid in selected_ids:
        wanted.update(COMPONENT_LOCK_NAMES.get(cid, set()))
    if "ocr" in selected_ids:
        torch_requirement()

    lock_paths = [os.path.join(backend_dir, "requirements.txt")]
    if "input" in selected_ids:
        lock_paths.append(os.path.join(backend_dir, "requirements-input.txt"))

    kept = []
    for path in lock_paths:
        for pkg_name, block_text in parse_lockfile_blocks(path):
            if pkg_name in wanted:
                kept.append(block_text)
    if not kept:
        raise RuntimeError(f"No hash-pinned requirements matched components: {selected_ids}")
    with open(dest_path, "w", encoding="utf-8") as f:
        f.write("\n".join(kept) + "\n")
    return dest_path


def resolve_model_asset(data_dir: str, config: dict, config_key: str, candidates: tuple[str, ...]) -> str:
    explicit = (config.get(config_key, "") or "").strip()
    if explicit and os.path.exists(explicit):
        return explicit
    for cand in candidates:
        p_cand = os.path.join(data_dir, "models", cand)
        if os.path.exists(p_cand):
            return p_cand
    return ""


def post_ocr_models_status(data_dir: str, config: dict, module_available_fn=is_module_available) -> dict:
    lm_path = resolve_model_asset(data_dir, config, "kenlm_model_path", ("ja_dialogue.klm", "ja_dialogue_lm.db"))
    cnn_path = resolve_model_asset(data_dir, config, "dakuten_cnn_model_path", ("dakuten_cnn.onnx", "dakuten_cnn.npz"))
    lm_ready = bool(lm_path)
    cnn_ready = bool(cnn_path)
    can_build_lm = module_available_fn("fugashi") and module_available_fn("unidic_lite")
    can_build_cnn = (
        module_available_fn("torch")
        and module_available_fn("numpy")
        and module_available_fn("PIL")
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


def append_install_log(install_state: dict, line: str) -> None:
    install_state["logs"].append(line)
    if len(install_state["logs"]) > 50:
        install_state["logs"].pop(0)


async def run_tracked_subprocess(plugin, cmd: list, env: dict, timeout: float) -> tuple[int, str]:
    """Run a subprocess while tracking it on plugin.install_process for cancellation."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    plugin.install_process = proc
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except BaseException:
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise
    finally:
        plugin.install_process = None
    return proc.returncode, stdout.decode(errors="replace")


async def verify_installer_runtime(plugin, python: str, env: dict) -> None:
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
        raise RuntimeError(f"Dependency setup requires standalone Python {expected} with pip. {detail}")
    plugin._diagnostic("installer.runtime", "pip", executable=python, python=expected)


async def prepare_installer_runtime(plugin) -> tuple[str, dict]:
    python, env = plugin._installer_runtime()
    temp_dir = os.path.join(plugin.data_dir, "installer-tmp")
    os.makedirs(temp_dir, exist_ok=True)
    env["TMPDIR"] = temp_dir
    runtime_dir = os.path.join(plugin.data_dir, "installer-venv")
    venv_python = os.path.join(runtime_dir, "bin", "python")

    if await plugin._is_venv_ready(venv_python, env):
        return venv_python, env

    plugin.install_state["current_step"] = "Preparing private Python environment and pip..."
    rc, out = await plugin._run_tracked_subprocess([python, "-I", "-m", "venv", "--clear", runtime_dir], env, 120)
    if rc != 0:
        rc2, out2 = await plugin._run_tracked_subprocess(
            [python, "-I", "-m", "venv", "--clear", "--without-pip", runtime_dir], env, 120
        )
        if rc2 != 0:
            raise RuntimeError("Could not prepare private pip environment: " + (out + "\n" + out2).strip()[-2000:])
        plugin.install_state["current_step"] = "Bootstrapping pip into private environment..."
        get_pip_path = os.path.join(temp_dir, "get-pip.py")
        try:
            await asyncio.to_thread(plugin._download_get_pip, get_pip_path)
        except Exception as e:
            hint = " (or install python3-venv)" if "ensurepip" in out else ""
            raise RuntimeError(f"Could not download pip bootstrapper{hint}: {e}") from e
        rc3, out3 = await plugin._run_tracked_subprocess(
            [venv_python, "-I", get_pip_path, "--no-cache-dir"], env, 180
        )
        if rc3 != 0:
            raise RuntimeError("Could not bootstrap pip into private environment: " + out3.strip()[-2000:])

    await plugin._verify_installer_runtime(venv_python, env)
    return venv_python, env


async def run_post_ocr_build_subprocess(
    plugin,
    backend_dir: str,
    force: bool = False,
    base_pct: int = 10,
    max_pct: int = 96,
) -> tuple[bool, str]:
    """Run backend/model_builder.py in isolated system Python and stream progress."""
    python, env = plugin._installer_runtime()
    cmd = [
        python, "-I", os.path.join(backend_dir, "model_builder.py"),
        "--py-modules", plugin.py_modules_dir,
        "--data-dir", plugin.data_dir,
        "--build", "all",
        "--threads", str(clamp_threads(plugin.config.get("ai_cpu_threads", 2))),
    ]
    if force:
        cmd.append("--force")

    plugin.install_state["current_step"] = "Building post-OCR dakuten models..."
    plugin.install_state["percent"] = base_pct
    plugin.install_state["logs"].append(f"Command: {' '.join(cmd)}")

    proc = await asyncio.create_subprocess_exec(
        *cmd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    plugin.install_process = proc
    span = max(1, max_pct - base_pct)
    mid_pct = base_pct + span // 2

    while True:
        line_bytes = await proc.stdout.readline()
        if not line_bytes:
            break
        line = line_bytes.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        plugin._diagnostic("installer.output", "model_builder", message=line[:4000])
        append_install_log(plugin.install_state, line)
        if "Downloading Tatoeba" in line:
            plugin.install_state["current_step"] = "Downloading Tatoeba corpus (3.4 MB)..."
            plugin.install_state["percent"] = base_pct + max(1, span // 10)
        elif "Tokenizing" in line:
            plugin.install_state["current_step"] = "Building 4-gram dialogue LM..."
            plugin.install_state["percent"] = base_pct + max(2, span // 4)
        elif "Trained LM" in line:
            plugin.install_state["current_step"] = "4-gram LM ready! Preparing Micro-CNN..."
            plugin.install_state["percent"] = mid_pct
        elif "Epoch " in line:
            ep_label = line.split(":", 1)[0].strip()
            plugin.install_state["current_step"] = f"Training Dakuten Micro-CNN ({ep_label})..."
            try:
                ep_num = int(ep_label.replace("Epoch", "").strip().split("/")[0])
                ep_tot = max(1, int(ep_label.split("/")[1]))
                plugin.install_state["percent"] = min(
                    max_pct - 1, mid_pct + int(((ep_num / ep_tot) * (max_pct - mid_pct)))
                )
            except Exception:
                pass
        elif "Saved Dakuten Micro-CNN" in line:
            plugin.install_state["current_step"] = "Dakuten Micro-CNN saved!"
            plugin.install_state["percent"] = max_pct

    await proc.wait()
    plugin.install_process = None
    if proc.returncode == 0:
        return True, ""
    tail = plugin.install_state["logs"][-1] if plugin.install_state["logs"] else f"rc={proc.returncode}"
    return False, f"model_builder exited with code {proc.returncode}: {tail}"


async def run_pip_install_task(
    plugin,
    backend_dir: str,
    packages: list,
    component_id: str,
    selected_ids: list | None = None,
    logger=None,
) -> None:
    """Background worker that runs pip install --target --require-hashes and streams progress."""
    try:
        if logger:
            logger.info(f"Decky Yomi: Starting in-UI download for: {packages}")
        os.makedirs(plugin.py_modules_dir, exist_ok=True)

        python, env = await plugin._prepare_installer_runtime()
        temp_dir = os.path.join(plugin.data_dir, "installer-tmp")
        os.makedirs(temp_dir, exist_ok=True)
        ids = selected_ids or (
            [c for c in COMPONENTS if c != "input" or plugin._can_build_evdev()]
            if component_id == "all"
            else [component_id]
        )
        req_path = os.path.join(temp_dir, f"locked-{component_id}.txt")
        plugin._write_locked_requirements(ids, req_path)
        cmd = [
            python, "-I", "-m", "pip", "install",
            f"--target={plugin.py_modules_dir}",
            "--no-cache-dir", "--upgrade", "--require-hashes", "--no-deps",
            "-r", req_path,
        ]

        plugin.install_state["logs"].append(f"Command: {' '.join(cmd)}")
        plugin.install_state["current_step"] = "Downloading packages from PyPI..."
        plugin.install_state["percent"] = 15

        proc = await asyncio.create_subprocess_exec(
            *cmd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        plugin.install_process = proc

        total_pkgs = len(packages)
        current_pkg_idx = 0
        while True:
            line_bytes = await proc.stdout.readline()
            if not line_bytes:
                break
            line = line_bytes.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            plugin._diagnostic("installer.output", "pip", message=line[:4000])
            append_install_log(plugin.install_state, line)

            if "Collecting " in line:
                pkg_name = line.split("Collecting ")[-1].split(" ")[0]
                current_pkg_idx += 1
                plugin.install_state["percent"] = min(85, int(15 + (current_pkg_idx / (total_pkgs + 1)) * 60))
                plugin.install_state["current_step"] = f"Collecting {pkg_name}..."
            elif "Downloading " in line:
                short_dl = line.split("/")[-1] if "/" in line else line
                plugin.install_state["current_step"] = f"Downloading: {short_dl[:50]}"
            elif "Installing collected packages:" in line:
                plugin.install_state["percent"] = 88
                plugin.install_state["current_step"] = "Unpacking & installing into py_modules..."
            elif "Successfully installed" in line:
                plugin.install_state["percent"] = 94
                plugin.install_state["current_step"] = "Installation successful!"

        await proc.wait()
        plugin.install_process = None

        if proc.returncode == 0:
            plugin.install_state["percent"] = 82 if component_id == "all" else 96
            plugin.install_state["current_step"] = "Reloading engines into memory..."
            if logger:
                logger.info("Decky Yomi: Pip completed. Reloading engines...")

            if plugin.py_modules_dir not in sys.path:
                sys.path.insert(0, plugin.py_modules_dir)
            importlib.invalidate_caches()
            await plugin._init_engines()

            readiness = await plugin.get_engine_status()
            required = ("ocr", "segmentation", "dictionary") if component_id == "all" else (component_id,)
            failed = [key for key in required if key in readiness and not readiness[key]]
            if failed:
                raise RuntimeError("Installed packages but engines failed to load: " + ", ".join(failed))

            if component_id == "all":
                post_status = plugin._post_ocr_models_status()
                if not post_status["ready"] and post_status["can_build"]:
                    ok, err_msg = await plugin._run_post_ocr_build_subprocess(force=False, base_pct=84, max_pct=98)
                    if ok:
                        await plugin.unload_ai_models()
                    elif plugin.install_state.get("error") == "Cancelled by user":
                        return
                    else:
                        warn = f"Warning: Post-OCR model build skipped ({err_msg}); core OCR is ready."
                        plugin.install_state["logs"].append(warn)
                        if logger:
                            logger.warning(f"Decky Yomi: {warn}")

            plugin.install_state["percent"] = 100
            plugin.install_state["status"] = "completed"
            plugin.install_state["current_step"] = "All components ready to use!"
            if logger:
                logger.info("Decky Yomi: In-UI download completed successfully!")
        elif plugin.install_state.get("error") != "Cancelled by user":
            plugin.install_state["status"] = "error"
            plugin.install_state["error"] = f"pip exited with code {proc.returncode}"
            plugin.install_state["current_step"] = "Installation failed. Check logs."
            if logger:
                logger.error(f"Decky Yomi: pip failed with rc={proc.returncode}")
    except Exception as e:
        if plugin.install_state.get("error") != "Cancelled by user":
            plugin.install_state["status"] = "error"
            plugin.install_state["error"] = str(e)
            plugin.install_state["current_step"] = f"Error: {e}"
            if logger:
                logger.error(f"Decky Yomi: In-UI install exception: {e}")


async def run_post_ocr_build_task(plugin, force: bool = False, logger=None) -> None:
    """Background task for building post-OCR LM and Dakuten Micro-CNN models."""
    try:
        ok, err_msg = await plugin._run_post_ocr_build_subprocess(force=force, base_pct=10, max_pct=96)
        if ok:
            await plugin.unload_ai_models()
            plugin.install_state["percent"] = 100
            plugin.install_state["status"] = "completed"
            plugin.install_state["current_step"] = "Post-OCR models built and ready!"
            if logger:
                logger.info("Decky Yomi: Post-OCR models built successfully!")
        elif plugin.install_state.get("error") != "Cancelled by user":
            plugin.install_state["status"] = "error"
            plugin.install_state["error"] = err_msg
            plugin.install_state["current_step"] = "Model build failed. Check logs."
            if logger:
                logger.error(f"Decky Yomi: Post-OCR model build failed: {err_msg}")
    except Exception as e:
        if plugin.install_state.get("error") != "Cancelled by user":
            plugin.install_state["status"] = "error"
            plugin.install_state["error"] = str(e)
            plugin.install_state["current_step"] = f"Error: {e}"
            if logger:
                logger.error(f"Decky Yomi: Post-OCR model build exception: {e}")
